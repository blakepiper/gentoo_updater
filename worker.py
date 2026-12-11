"""Fixed maintenance sequence. No commands or filenames accepted from the UI."""
import base64, collections, fcntl, json, os, re, shutil, signal, statistics, subprocess, sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from system_support import (Preferences, preferences, portage_layout, detect_init,
                            detect_boot, check_boot_mounts, kernel_status)

cfg = Preferences()
boot = init = 'unknown'
layout = None

STAGES = ('Preflight', 'Resume build', 'Sync repositories', 'Gentoo news', 'Resolve world',
          'Build world', 'Rebuild libraries', 'ELF dependencies', 'Package database',
          'Preview cleanup', 'Remove orphans', 'Bootloader', 'Cache cleanup',
          'Kernel status', 'Configuration', 'Security advisories', 'Service health', 'Final dependencies')
COMMON = 'emerge --ask=n --color=n --usepkg=n --jobs=1 --quiet-build=n '
WORLD = '-vuDU --with-bdeps=y @world'
PREVIEW = 'emerge --color=n --pretend --depclean --with-bdeps=y'


def emit(kind, value):
    print(json.dumps([kind,value]), flush=True)

def package(name):
    return re.split(r'-(?=\d)',name.split(':')[0],maxsplit=1)[0]

def timings():
    starts, samples = {}, collections.defaultdict(list)
    path=layout.log
    if path.exists():
        with path.open(errors='replace') as stream:
            for line in stream:
                m=re.match(r'(\d+):\s+(>>> emerge|::: completed emerge) \(\d+ of \d+\) (\S+)',line)
                if not m: continue
                t,kind,pkg=m.groups()
                if kind.startswith('>'): starts[pkg]=int(t)
                elif pkg in starts:
                    elapsed=int(t)-starts.pop(pkg)
                    if elapsed>0: samples[package(pkg)].append(elapsed)
    return {p:statistics.median(v[-5:]) for p,v in samples.items()}

def cleanup_plan(out):
    count=re.search(r'Number to remove:\s*(\d+)',out)
    if not count: raise ValueError('Unrecognized cleanup preview')
    n=int(count[1])
    if not n: return []
    atoms=re.search(r'^All selected packages:\s*(.+)$',out,re.M)
    items=atoms[1].split() if atoms else []
    if n>cfg.max_remove or n!=len(items): raise ValueError('Large or incomplete cleanup list')
    for a in items:
        if not re.fullmatch(r'=[\w+.-]+/[\w+.-]+-\d[\w+.-]*',a) or a.startswith(('=sys-kernel/','=sys-boot/')):
            raise ValueError('Protected or unexpected cleanup target: '+a)
    return items

def caches():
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
    known=set()
    for repo in portage.settings.repositories:
        repo_dir=Path(repo.location)
        if not repo_dir.is_dir(): raise ValueError('Repository unavailable '+str(repo_dir))
        for manifest in repo_dir.glob('*/*/Manifest'):
            for line in manifest.read_bytes().splitlines():
                if line.startswith(b'DIST '): known.add(line.split()[1])
    if len(known)<20000: raise ValueError('Incomplete manifest inventory')
    cutoff=time.time()-cfg.distfile_days*86400
    for item in (root.iterdir() if root.is_dir() else ()):
        if item.name.startswith('.') or item.is_symlink() or not item.is_file(): continue
        if item.stat().st_ctime<cutoff and item.name.encode() not in known:
            print('Removing obsolete download',item,flush=True)
            item.unlink()
    root=paths.packages.resolve()
    if not (root/'Packages').is_file():
        print('No binary package index, skipping archive cleanup')
        return
    from portage.versions import cpv_getkey
    candidates=collections.defaultdict(list)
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
                print('Removing excess backup archive',p,flush=True)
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

def kernel():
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

def run(args):
    global conflict
    if isinstance(args,str): args=args.split()
    emit('cmd',' '.join(args))
    p=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,start_new_session=True)
    tail=b''
    try:
        while data:=p.stdout.read1(65536):
            emit('data',base64.b64encode(data).decode())
            block=tail[-128:]+data
            if b'dependency conflict' in block.lower() or b'skipped due to' in block.lower():
                conflict=True
            tail=(tail+data)[-262144:]
        rc=p.wait()
    except BaseException:
        for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):
            signal.signal(sig,signal.SIG_IGN)
        try:
            stop_group(p)
        except RuntimeError as e:
            print(str(e),file=sys.stderr,flush=True)
            raise SystemExit(1) from e
        raise
    finally:
        p.stdout.close()
    if rc==1 and args==['eselect','news','list'] and b'News items:' in tail:
        rc=0
    if rc: raise RuntimeError(f'{args[0]} exited {rc}')
    return tail.decode(errors='replace')

def internal(name):
    return run([sys.executable,'-IB',str(Path(__file__).resolve()),name])

def stage(i):
    global targets,layout,boot,init
    if i==0:
        layout=portage_layout()
        check_boot_mounts()
        boot=detect_boot() if cfg.bootloader=='auto' else cfg.bootloader
        init=detect_init() if cfg.init=='auto' else cfg.init
        emit('cmd',f'Detected bootloader {boot}, init {init}')
        tools='emerge emaint glsa-check eselect find'.split()
        if boot=='grub':
            tools.append('grub-mkconfig')
            if not Path('/boot/grub').is_dir(): raise RuntimeError('Missing /boot/grub')
        for tool in tools:
            if not shutil.which(tool): raise RuntimeError('Missing '+tool)
        if not layout.db.is_dir(): raise RuntimeError('Missing package database')
        for path in (Path('/'),layout.tmp):
            if shutil.disk_usage(path).free<cfg.min_free_gib*2**30:
                raise RuntimeError(f'Less than {cfg.min_free_gib} GiB free on {path}')
        try: emit('history',timings())
        except OSError: emit('history',{})
    elif i==1:
        try: resume=json.loads(layout.resume.read_text()).get('resume')
        except FileNotFoundError: return 'skip'
        # Portage can retain the last target after all merges finish.
        if not resume or not resume.get('mergelist'): return 'skip'
        if resume.get('favorites')!=['@world'] or resume.get('myopts',{}).get('--buildpkgonly'):
            raise RuntimeError('Existing unrelated resume queue. Review emerge --pretend --resume before updating.')
        run(COMMON+'--resume')
    elif i==2: run('emerge --sync')
    elif i==3: run('eselect news list')
    elif i==4: run(COMMON+'--pretend '+WORLD)
    elif i==5: run(COMMON+WORLD)
    elif i==6: run(COMMON+'@preserved-rebuild')
    elif i==7: internal('links')
    elif i==8:
        errors=[]
        for check in ('world','merges','binhost'):
            try: run('emaint '+check+' --check')
            except RuntimeError: errors.append(check)
        if errors: raise RuntimeError('Check failed: '+', '.join(errors))
    elif i==9:
        if not cfg.depclean: return 'skip'
        result=run(PREVIEW)
        if conflict: raise ValueError('Dependency conflict. Automatic removal disabled.')
        targets=cleanup_plan(result)
    elif i==10:
        if not cfg.depclean or not targets or conflict or any(j in issues for j in (6,7,8,9)): return 'skip'
        run(['emerge','--ask=n','--depclean','--with-bdeps=y',*targets])
    elif i==11:
        if conflict or any(j in issues for j in (6,7,8,9,10)): return 'skip'
        if boot=='unknown': raise RuntimeError('Bootloader unknown or ambiguous. Review boot entries.')
        if boot!='grub': return 'skip'
        check_boot_mounts()
        run('grub-mkconfig -o /boot/grub/grub.cfg')
    elif i==12:
        if not cfg.cache_cleanup: return 'skip'
        if conflict or any(j in issues for j in (6,7,8,9,10,11)): return 'skip'
        internal('cache')
    elif i==13:
        if cfg.kernel_image=='none': return 'skip'
        internal('kernel')
    elif i==14: run("find /etc -name ._cfg* -print")
    elif i==15: run('glsa-check -n -l affected')
    elif i==16:
        if init=='none': return 'skip'
        if init=='systemd':
            run('systemctl --failed --no-legend --plain --no-pager')
            return
        if init!='openrc': raise RuntimeError('Unknown init system. Review services manually.')
        try: run('rc-status --crashed')
        except RuntimeError as e:
            if str(e)!='rc-status exited 1': raise
    elif i==17: run(PREVIEW)

def main():
    global conflict,targets,issues,cfg
    conflict=False
    targets=[]
    issues=[]
    if os.geteuid()!=0: raise SystemExit('Requires root privileges')
    os.chdir('/')
    cfg=preferences()
    os.environ.update(NOCOLOR='true',LC_ALL='C.UTF-8')
    if len(sys.argv)>1:
        return {'links':linkage,'kernel':kernel,'cache':caches}[sys.argv[1]]()
    lock=open('/run/gentoo-maintenance.lock','a')
    try: fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError: emit('error','Already running'); return 1
    fatal=False
    for i,name in enumerate(STAGES):
        emit('start',i)
        try: result=stage(i) or 'ok'
        except Exception as e:
            issues.append(i)
            fatal=i in (0,1,2,4,5)
            result='failed' if fatal else 'warn'
            emit('error',str(e))
        emit('end',result)
        if fatal: break
    return 1 if fatal else 2 if issues else 0

if __name__=='__main__':
    signal.signal(signal.SIGINT,interrupt)
    signal.signal(signal.SIGTERM,interrupt)
    signal.signal(signal.SIGHUP,interrupt)
    try: sys.exit(main())
    except KeyboardInterrupt: sys.exit(130)
