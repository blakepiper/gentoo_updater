"""Fixed maintenance sequence. No commands or filenames accepted from the UI."""
import base64
from collections import defaultdict, deque
from dataclasses import dataclass, field
from enum import IntEnum
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parent))
from indexes import CACHE, manifest_names, timings
from system_support import (Layout, Preferences, preferences, portage_layout, detect_init,
                            detect_boot, check_boot_mounts, kernel_status)


class Stage(IntEnum):
    def __new__(cls, label):
        obj = int.__new__(cls, len(cls.__members__))
        obj._value_ = int(obj)
        obj.label = label
        return obj

    PREFLIGHT = 'Preflight'
    RESUME = 'Resume build'
    SYNC = 'Sync repositories'
    NEWS = 'Gentoo news'
    RESOLVE = 'Resolve world'
    BUILD = 'Build world'
    REBUILD = 'Rebuild libraries'
    ELF = 'ELF dependencies'
    DATABASE = 'Package database'
    PREVIEW = 'Preview cleanup'
    REMOVE = 'Remove orphans'
    BOOT = 'Bootloader'
    CACHE = 'Cache cleanup'
    KERNEL = 'Kernel status'
    CONFIG = 'Configuration'
    ADVISORIES = 'Security advisories'
    SERVICES = 'Service health'
    FINAL = 'Final dependencies'


STAGES = tuple(stage.label for stage in Stage)
FATAL = {Stage.PREFLIGHT, Stage.RESUME, Stage.SYNC, Stage.RESOLVE, Stage.BUILD}
CHECKS = {Stage.REBUILD, Stage.ELF, Stage.DATABASE, Stage.PREVIEW}
COMMON = 'emerge --ask=n --color=n --usepkg=n --jobs=1 --quiet-build=n '
WORLD = '-vuDU --with-bdeps=y @world'
# Retain host exclusions in both calculations and execution.
CLEAN = ('emerge --ask=n --color=n --quiet=n --depclean --with-bdeps=y '
         '--depclean-lib-check=y --deselect=n')
PREVIEW = CLEAN + ' --pretend'


def emit(kind, value):
    print(json.dumps([kind, value]), flush=True)


def cleanup_plan(out, limit=10):
    from portage.versions import catpkgsplit
    counts = re.findall(r'^Number to remove:[ \t]*(\d+)[ \t]*$', out, re.M)
    lists = re.findall(r'^All selected packages:[ \t]*(.*)$', out, re.M)
    if len(counts) != 1 or len(lists) > 1:
        raise ValueError('Unrecognized cleanup preview')
    n = int(counts[0])
    items = lists[0].split() if lists else []
    if n > limit or n != len(items) or len(set(items)) != n:
        raise ValueError('Large or incomplete cleanup list')
    for atom in items:
        if (not re.fullmatch(r'=[\w+.-]+/[\w+.-]+-\d[\w+.-]*', atom)
                or not catpkgsplit(atom[1:]) or atom.startswith(('=sys-kernel/', '=sys-boot/'))):
            raise ValueError('Protected or unexpected cleanup target: ' + atom)
    return sorted(items)


def package_state(db, world_dir=Path('/var/lib/portage')):
    """Include reinstalls of the same CPV and edits to selected packages/sets."""
    installed = {}
    for category in db.iterdir():
        if not category.is_dir() or category.name.startswith('.'):
            continue
        for pkg in category.iterdir():
            if pkg.is_dir() and not pkg.name.startswith('.'):
                installed[pkg] = (pkg.stat().st_ctime_ns, (pkg/'COUNTER').read_bytes())
    world = {}
    for path in (world_dir/'world', world_dir/'world_sets'):
        try:
            world[path] = (path.stat().st_ctime_ns, path.read_bytes())
        except FileNotFoundError:
            world[path] = None
    return installed, world


# Portage inherits options stored with a resume list. Only resume ordinary
# source world updates. Unknown modes need an operator to inspect the queue.
RESUME_OPTIONS = {
    '--update': (True,), '--deep': (True,), '--reinstall': ('changed-use', 'always'),
    '--newuse': (True,), '--verbose': (True,), '--quiet': (True,),
    '--ask': (True,), '--color': ('y', 'n'), '--jobs': (1,),
    '--with-bdeps': ('y',), '--regex-search-auto': ('y', 'n'),
    '--quiet-build': ('y', 'n'), '--usepkg': (False,), '--buildpkg': (True,),
    '--resume': (True,), '--ignore-default-opts': (True,),
}


def resume_pending(database):
    from portage.versions import catpkgsplit
    pending = False
    for key in ('resume', 'resume_backup'):
        if key not in database:
            continue
        queue = database[key]
        error = RuntimeError(f'Unverified {key} queue. Review emerge --pretend --resume before updating.')
        if not isinstance(queue, dict) or not isinstance(queue.get('mergelist'), list):
            raise error
        if not queue['mergelist']:
            continue
        if pending or queue.get('favorites') != ['@world'] or queue.get('binpkgs', []) != []:
            raise error
        opts = queue.get('myopts')
        if isinstance(opts, list) and all(isinstance(k, str) for k in opts):
            opts = dict.fromkeys(opts, True)
        if not isinstance(opts, dict) or any(
                not any(type(v) is type(option) and v == option for option in RESUME_OPTIONS.get(k, ()))
                for k, v in opts.items()):
            raise error
        for row in queue['mergelist']:
            if (not isinstance(row, list) or len(row) != 4 or row[:2] != ['ebuild', '/']
                    or row[3] != 'merge' or not isinstance(row[2], str)
                    or '/' not in row[2] or not catpkgsplit(row[2])):
                raise error
        pending = True
    return pending


def caches(cfg, preview=False, index=None):
    import portage
    paths=portage_layout()
    root=paths.dist
    for cache in (root,paths.packages):
        if cache.resolve() in (Path('/'), Path('/var'), Path('/home'), Path('/usr'), Path('/etc'),
                               Path('/boot'), Path('/var/cache'), paths.tmp.resolve(), paths.db.resolve()):
            raise ValueError('Cache must be a dedicated directory')
    dist,packages=root.resolve(),paths.packages.resolve()
    if dist.is_relative_to(packages) or packages.is_relative_to(dist):
        raise ValueError('Overlapping package and download directories')
    known = manifest_names(portage.settings.repositories, None if preview else index)
    cutoff=time.time()-cfg.distfile_days*86400
    for item in (root.iterdir() if root.is_dir() else ()):
        if item.name.startswith('.') or item.is_symlink() or not item.is_file(): continue
        if item.stat().st_ctime<cutoff and item.name not in known:
            print('Would remove obsolete download' if preview else 'Removing obsolete download', item, flush=True)
            if preview: continue
            item.unlink()
    root=paths.packages.resolve()
    if not (root/'Packages').is_file():
        print('No binary package index, skipping archive cleanup')
        return
    from portage.versions import cpv_getkey
    candidates=defaultdict(list)
    changed=False
    try:
        for stanza in (root/'Packages').read_text().split('\n\n'):
            fields=dict(x.split(': ',1) for x in stanza.splitlines() if ': ' in x)
            cpv,rel=fields.get('CPV',''),fields.get('PATH','')
            if not re.fullmatch(r'[\w+.-]+/[\w+.-]+-\d[\w+.-]*',cpv): continue
            key=cpv_getkey(cpv)
            if not key or key==cpv: continue
            name=cpv.split('/')[1]
            p=root/rel
            if p.parent!=root/key or not re.fullmatch(re.escape(name)+r'-[0-9]+\.gpkg\.tar',p.name): continue
            if not p.is_file() or p.is_symlink() or p.resolve()!=p: continue
            db=paths.db/cpv
            # Installed versions are separate from the single rollback allowance.
            identity=None
            if db.exists():
                try: identity=(db/'BUILD_ID').read_text().strip()
                except FileNotFoundError: continue
                if not identity.isdigit() or not fields.get('BUILD_ID','').isdigit(): continue
                if identity==fields['BUILD_ID']: continue
                if p.name!=name+'-'+fields['BUILD_ID']+'.gpkg.tar': continue
            st=p.stat()
            candidates[key].append((st.st_mtime_ns,p,st.st_ctime_ns,db,identity))
        for archives in candidates.values():
            rollback=max(archives,key=lambda row:row[:2])[1]
            for _,p,ctime,db,identity in archives:
                if p==rollback or p.stat().st_ctime_ns!=ctime: continue
                if identity is None:
                    if db.exists(): continue
                elif (db/'BUILD_ID').read_text().strip()!=identity: continue
                print('Would remove excess backup archive' if preview else 'Removing excess backup archive', p, flush=True)
                if preview: continue
                p.unlink()
                changed=True
    finally:
        if changed: subprocess.run(['emaint','binhost','--fix'],check=True)

def linkage():
    import portage
    links=portage.db['/']['vartree'].dbapi._linkmap
    links.rebuild()
    broken=links.listBrokenBinaries()
    for path,names in broken.items(): print(path,', '.join(sorted(names)))
    print('Unresolved ELF objects:',len(broken))
    return int(bool(broken))

def kernel(cfg):
    from portage.versions import vercmp
    return kernel_status(cfg,os.uname().release,vercmp)

def interrupt(*_):
    raise KeyboardInterrupt

def stop_group(proc):
    for sig,seconds in ((signal.SIGINT,15),(signal.SIGTERM,5),(signal.SIGKILL,2)):
        try: os.killpg(proc.pid,sig)
        except ProcessLookupError:
            proc.poll()
            return
        deadline=time.monotonic()+seconds
        while time.monotonic()<deadline:
            proc.poll()
            try: os.killpg(proc.pid,0)
            except ProcessLookupError: return
            time.sleep(.1)
    raise RuntimeError('Maintenance subprocess still present after shutdown')

class CommandError(RuntimeError):
    def __init__(self, args, returncode):
        self.command = tuple(args)
        self.returncode = returncode
        super().__init__(f'{args[0]} exited {returncode}')


class Tail:
    def __init__(self, limit=262144):
        self.parts = deque()
        self.size = 0
        self.limit = limit

    def append(self, data):
        self.parts.append(data)
        self.size += len(data)
        while self.size - len(self.parts[0]) >= self.limit:
            self.size -= len(self.parts.popleft())

    def text(self):
        return b''.join(self.parts)[-self.limit:].decode(errors='replace')


# Only these commands supply line-oriented audit findings. Build output is
# streamed without decoding or retaining it in the privileged worker.
FINDINGS = {
    Stage.NEWS: ('News', re.compile(rb'\]\s+N\s+')),
    Stage.CONFIG: ('Config files', re.compile(rb'^/etc/')),
    Stage.ADVISORIES: ('Review GLSAs', re.compile(rb'\d{6}-\d+')),
    Stage.SERVICES: ('Check services', re.compile(rb'\S')),
}


class Output:
    def __init__(self, stage):
        self.rule = FINDINGS.get(stage)
        self.count = 0
        self.partial = b''
        self.overlap = b''
        self.conflict = False

    def feed(self, data, emerge):
        if emerge and not self.conflict:
            block = self.overlap + data.lower()
            self.conflict = b'dependency conflict' in block or b'skipped due to' in block
            self.overlap = block[-32:]
        if self.rule:
            lines = (self.partial + data).split(b'\n')
            self.partial = lines.pop()[-65536:]
            self.count += sum(bool(self.rule[1].search(line)) for line in lines)


@dataclass
class Maintenance:
    cfg: Preferences
    preview: bool = False
    layout: Layout | None = None
    boot: str = 'unknown'
    init: str = 'unknown'
    current: Stage = Stage.PREFLIGHT
    targets: list = field(default_factory=list)
    snapshot: tuple | None = None
    issues: set = field(default_factory=set)
    findings: set = field(default_factory=set)
    conflict: bool = False

    def finding(self, name, count=1):
        self.findings.add(name)
        emit('finding', [name, count])

    def run(self, args):
        if isinstance(args, str):
            args = args.split()
        emit('cmd', ' '.join(args))
        output = Output(self.current)
        tail = Tail() if self.current in (Stage.PREVIEW, Stage.REMOVE, Stage.FINAL,
                                          Stage.KERNEL, Stage.NEWS) else None
        p = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, start_new_session=True)
        try:
            while data := p.stdout.read1(65536):
                emit('data', base64.b64encode(data).decode())
                output.feed(data, args[0] == 'emerge')
                if tail:
                    tail.append(data)
            rc = p.wait()
        except BaseException:
            for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                signal.signal(sig, signal.SIG_IGN)
            try:
                stop_group(p)
            except RuntimeError as exc:
                print(exc, file=sys.stderr, flush=True)
                raise SystemExit(1) from exc
            raise
        finally:
            p.stdout.close()
        output.feed(b'\n', False)
        if output.count:
            self.finding(output.rule[0], output.count)
        if output.conflict and not self.conflict:
            self.conflict = True
            self.finding('Dependency conflict or skipped update')
        text = tail.text() if tail else ''
        if rc == 1 and args == ['eselect', 'news', 'list'] and 'News items:' in text:
            rc = 0
        if self.current == Stage.KERNEL and rc in (0, 1) and 'Running:' in text:
            if 'Missing initramfs' in text or 'Cannot compare' in text or 'Running image absent' in text:
                emit('reboot', 'review boot files before rebooting')
            elif 'Newer kernel available:' in text:
                emit('reboot', 'recommended')
                self.finding('Reboot recommended')
            elif not rc:
                emit('reboot', 'no newer kernel detected')
        if rc:
            raise CommandError(args, rc)
        return text

    def internal(self, name):
        return self.run([sys.executable, '-IB', str(Path(__file__).resolve()), name])

    def preflight(self):
        self.layout = portage_layout()
        if self.preview:
            return
        check_boot_mounts()
        self.boot = detect_boot() if self.cfg.bootloader == 'auto' else self.cfg.bootloader
        self.init = detect_init() if self.cfg.init == 'auto' else self.cfg.init
        emit('cmd', f'Detected bootloader {self.boot}, init {self.init}')
        tools = 'emerge emaint glsa-check eselect find'.split()
        if self.boot == 'grub':
            tools.append('grub-mkconfig')
            if not Path('/boot/grub').is_dir():
                raise RuntimeError('Missing /boot/grub')
        for tool in tools:
            if not shutil.which(tool):
                raise RuntimeError('Missing ' + tool)
        if not self.layout.db.is_dir():
            raise RuntimeError('Missing package database')
        for path in (Path('/'), self.layout.tmp):
            if shutil.disk_usage(path).free < self.cfg.min_free_gib * 2**30:
                raise RuntimeError(f'Less than {self.cfg.min_free_gib} GiB free on {path}')
        try:
            emit('history', timings(self.layout.log, CACHE/'timings-v1.json'))
        except (OSError, ValueError):
            emit('history', {})

    def resume(self):
        try:
            database = json.loads(self.layout.resume.read_text())
        except FileNotFoundError:
            return 'skip'
        if not isinstance(database, dict):
            raise ValueError('Invalid Portage resume database')
        if not resume_pending(database):
            return 'skip'
        self.run(COMMON + '--ignore-default-opts --resume')

    def preview_cleanup(self):
        if not self.preview and not self.cfg.depclean:
            return 'skip'
        if self.conflict:
            return 'skip'
        if not self.preview:
            self.snapshot = package_state(self.layout.db)
        text = self.run(PREVIEW)
        if self.preview:
            return
        self.targets = cleanup_plan(text, self.cfg.max_remove)

    def remove(self):
        if not self.cfg.depclean or not self.targets or self.conflict or self.issues & CHECKS:
            return 'skip'
        if self.snapshot is None or package_state(self.layout.db) != self.snapshot:
            raise RuntimeError('Package or world state changed after preview')
        targets = cleanup_plan(self.run(PREVIEW), self.cfg.max_remove)
        if self.conflict or targets != self.targets or package_state(self.layout.db) != self.snapshot:
            raise RuntimeError('Dependency plan or package state changed. Removal cancelled.')
        self.run([*CLEAN.split(), *targets])

    def stage(self, stage):
        self.current = stage
        if self.preview and stage not in (Stage.PREFLIGHT, Stage.PREVIEW, Stage.CACHE):
            return 'skip'
        if stage == Stage.PREFLIGHT:
            self.preflight()
        elif stage == Stage.RESUME:
            return self.resume()
        elif stage == Stage.SYNC:
            self.run('emerge --sync')
        elif stage == Stage.NEWS:
            self.run('eselect news list')
        elif stage == Stage.RESOLVE:
            self.run(COMMON + '--pretend ' + WORLD)
        elif stage == Stage.BUILD:
            self.run(COMMON + WORLD)
        elif stage == Stage.REBUILD:
            self.run(COMMON + '@preserved-rebuild')
        elif stage == Stage.ELF:
            self.internal('links')
        elif stage == Stage.DATABASE:
            errors = []
            for check in ('world', 'merges', 'binhost'):
                try:
                    self.run('emaint ' + check + ' --check')
                except CommandError:
                    errors.append(check)
            if errors:
                raise RuntimeError('Check failed: ' + ', '.join(errors))
        elif stage == Stage.PREVIEW:
            return self.preview_cleanup()
        elif stage == Stage.REMOVE:
            return self.remove()
        elif stage == Stage.BOOT:
            if self.conflict or self.issues & (CHECKS | {Stage.REMOVE}):
                return 'skip'
            if self.boot == 'unknown':
                raise RuntimeError('Bootloader unknown or ambiguous. Review boot entries.')
            if self.boot != 'grub':
                return 'skip'
            check_boot_mounts()
            self.run('grub-mkconfig -o /boot/grub/grub.cfg')
        elif stage == Stage.CACHE:
            if self.preview:
                self.internal('cache-preview')
            elif (not self.cfg.cache_cleanup or self.conflict
                  or self.issues & (CHECKS | {Stage.REMOVE, Stage.BOOT})):
                return 'skip'
            else:
                self.internal('cache')
        elif stage == Stage.KERNEL:
            if self.cfg.kernel_image == 'none':
                return 'skip'
            self.internal('kernel')
        elif stage == Stage.CONFIG:
            self.run('find /etc -name ._cfg* -print')
        elif stage == Stage.ADVISORIES:
            self.run('glsa-check -n -l affected')
        elif stage == Stage.SERVICES:
            if self.init == 'none':
                return 'skip'
            if self.init == 'systemd':
                self.run('systemctl --failed --no-legend --plain --no-pager')
            elif self.init == 'openrc':
                try:
                    self.run('rc-status --crashed')
                except CommandError as exc:
                    if exc.returncode != 1:
                        raise
            else:
                raise RuntimeError('Unknown init system. Review services manually.')
        elif stage == Stage.FINAL:
            text = self.run(PREVIEW)
            result = re.search(r'^Number to remove:\s*(\d+)', text, re.M)
            if not result:
                raise ValueError('Unrecognized dependency report')
            if int(result[1]):
                self.finding('Orphans remain', int(result[1]))

    def execute(self):
        for stage in Stage:
            emit('start', stage)
            try:
                result = self.stage(stage) or 'ok'
            except Exception as exc:
                self.issues.add(stage)
                result = 'failed' if stage in FATAL else 'warn'
                emit('error', str(exc))
            emit('end', result)
            if result == 'failed':
                return 1
        return 2 if self.issues or self.findings else 0


def main():
    if os.geteuid() != 0:
        raise SystemExit('Requires root privileges')
    os.chdir('/')
    cfg = preferences()
    os.environ.update(NOCOLOR='true', LC_ALL='C.UTF-8')
    args = sys.argv[1:]
    if args == ['links']:
        return linkage()
    if args == ['kernel']:
        return kernel(cfg)
    if args in (['cache'], ['cache-preview']):
        return caches(cfg, args == ['cache-preview'], CACHE/'manifests-v1.json')
    if args not in ([], ['--preview']):
        raise SystemExit('Unknown worker mode')
    with open('/run/gentoo-maintenance.lock', 'a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            emit('error', 'Already running')
            return 1
        return Maintenance(cfg, preview=bool(args)).execute()


if __name__ == '__main__':
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, interrupt)
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
