"""Regression checks with temporary files and no privileged commands."""
import base64
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import dashboard as ui
import indexes
import system_support as host
import worker as w
from worker import Stage


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = self.root/'db'
        self.db.mkdir()
        self.job = w.Maintenance(host.Preferences(depclean=True),
                                 layout=SimpleNamespace(db=self.db))
        self.plan = 'All selected packages: =cat/pkg-1\nNumber to remove: 1'
        self.queue = dict(mergelist=[['ebuild', '/', 'cat/pkg-1', 'merge']],
                          favorites=['@world'], myopts={'--update': True})

    def test_backup_and_ambiguous_resume(self):
        self.assertTrue(w.resume_pending({'resume_backup': self.queue}))
        self.assertTrue(w.resume_pending({'resume': {'mergelist': []}, 'resume_backup': self.queue}))
        for data in [
            {'resume': self.queue, 'resume_backup': self.queue},
            {'resume_backup': dict(self.queue, favorites=['other/target'])},
            {'resume': dict(self.queue, mergelist=[['ebuild','/alt','cat/pkg-1','merge']]),
             'resume_backup': self.queue},
            {'resume': dict(self.queue, myopts={'--nodeps': True})},
            {'resume': dict(self.queue, myopts=['--fetchonly'])},
            {'resume': dict(self.queue, mergelist=[['binary','/','cat/pkg-1','merge']])},
            {'resume': dict(self.queue, mergelist=[['ebuild','/','cat/pkg','merge']])},
            {'resume': dict(self.queue, mergelist=[['ebuild','/','cat/pkg-1','uninstall']])},
            {'resume': dict(self.queue, myopts=None)},
            {'resume': None},
        ]:
            with self.subTest(data=data), self.assertRaises(RuntimeError):
                w.resume_pending(data)

    def test_change_during_depclean(self):
        pkg = self.db/'cat/pkg-1'
        pkg.mkdir(parents=True)
        snapshot = w.package_state
        for changed in ('world', 'world_sets', 'COUNTER', 'plan', 'conflict'):
            (pkg/'COUNTER').write_text('1')
            self.job.conflict = False

            def update(command):
                self.assertEqual(command, w.PREVIEW)
                if changed == 'plan':
                    return self.plan.replace('pkg-1', 'other-1')
                if changed == 'conflict':
                    self.job.conflict = True
                else:
                    ((pkg if changed == 'COUNTER' else self.root)/changed).write_text('2')
                return self.plan

            with self.subTest(change=changed), patch.object(w, 'package_state', lambda db: snapshot(db, self.root)), \
                    patch.object(self.job, 'run', return_value=self.plan) as run:
                self.job.stage(Stage.PREVIEW)
                run.side_effect = update
                with self.assertRaises(RuntimeError):
                    self.job.stage(Stage.REMOVE)
                self.assertEqual(run.call_args_list, [call(w.PREVIEW), call(w.PREVIEW)])

    def test_invalid_lists(self):
        for text in (self.plan+'\nNumber to remove: 0', self.plan.replace('1\n','1 =cat/pkg-2\n'),
                     self.plan.replace('pkg-1','pkg-1garbage'), self.plan.replace('cat/', 'sys-boot/')):
            with self.assertRaises(ValueError):
                w.cleanup_plan(text)

    def test_default_and_preview(self):
        self.assertTrue(host.Preferences().depclean)
        self.assertTrue(host.Preferences().cache_cleanup)
        job = w.Maintenance(host.Preferences(), preview=True)
        with patch.object(w, 'emit'), patch.object(w, 'portage_layout'), \
                patch.object(job, 'run') as run, patch.object(job, 'internal') as internal:
            self.assertEqual(job.execute(), 0)
            run.assert_called_once_with(w.PREVIEW)
            self.assertIn('--pretend', w.PREVIEW)
            internal.assert_called_once_with('cache-preview')

    def test_worker_conflict_without_depclean(self):
        job = w.Maintenance(host.Preferences(depclean=False), boot='grub')
        proc = Mock()
        proc.stdout.read1.side_effect = [b'!!! update skipped d', b'ue to unsatisfied dependencies\n', b'']
        proc.wait.return_value = 0
        stage = job.stage

        def selected(step):
            if step in (Stage.BUILD, Stage.PREVIEW, Stage.REMOVE, Stage.BOOT, Stage.CACHE):
                return stage(step)
            return 'skip'

        with patch.object(w, 'emit') as emit, patch.object(job, 'stage', selected), \
                patch.object(w.subprocess, 'Popen', return_value=proc) as spawn:
            self.assertEqual(job.execute(), 2)
            self.assertEqual(spawn.call_count, 1)
            self.assertTrue(job.conflict)
            emit.assert_any_call('finding', ['Dependency conflict or skipped update', 1])

    def test_findings_across_chunks(self):
        for stage, data in [(Stage.NEWS, b'[2] N  Item'), (Stage.ADVISORIES, b'202611-01 [N]'),
                            (Stage.CONFIG, b'/etc/._cfg0000_name'), (Stage.SERVICES, b'failed')]:
            output = w.Output(stage)
            for byte in data + b'\n' + data + b'\n':
                output.feed(bytes([byte]), False)
            self.assertEqual(output.count, 2)

    def test_openrc_return_codes(self):
        self.job.init = 'openrc'
        with patch.object(self.job, 'run', side_effect=w.CommandError(['rc-status'], 1)):
            self.job.stage(Stage.SERVICES)
        with patch.object(self.job, 'run', side_effect=w.CommandError(['rc-status'], 2)):
            with self.assertRaises(w.CommandError):
                self.job.stage(Stage.SERVICES)

    def test_missing_new_initramfs(self):
        cfg = host.Preferences(kernel_dir=str(self.root))
        for name in ('vmlinuz-6.1', 'vmlinuz-6.2', 'initramfs-6.1.img'):
            (self.root/name).touch()
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(host.kernel_status(cfg, '6.1', lambda *_: 1), 1)
        self.assertIn('Missing initramfs for 6.2', output.getvalue())
        proc = Mock(stdout=io.BytesIO(output.getvalue().encode()))
        proc.wait.return_value = 1
        with patch.object(w, 'emit') as emit, patch.object(w.subprocess, 'Popen', return_value=proc):
            with self.assertRaises(w.CommandError):
                self.job.stage(Stage.KERNEL)
            emit.assert_any_call('reboot', 'review boot files before rebooting')
            self.assertNotIn('Reboot recommended', self.job.findings)

    def test_indexes_and_rotation(self):
        log, index = self.root/'log', self.root/'index'
        cpv = 'dev-python/module-2foo-1.2-r3'
        key = 'dev-python/module-2foo'
        self.assertEqual(indexes.package(cpv+'::gentoo'), key)

        def record(i):
            return f'100: >>> emerge (1 of 1) {cpv}\n{100+i}: ::: completed emerge (1 of 1) {cpv}\n'

        log.write_text(''.join(record(i) for i in range(1, 8)) + record(8)[:-1])
        self.assertEqual(indexes.timings(log, index), {key: 5})
        self.assertEqual(len(indexes.load(index)['samples'][key]), 5)
        with log.open('a') as stream:
            stream.write('\n')
        self.assertEqual(indexes.timings(log, index), {key: 6})
        log.rename(self.root/'old')
        log.write_text(record(15))
        self.assertEqual(indexes.timings(log, index), {key: 15})
        log.write_text(record(16))
        self.assertEqual(indexes.timings(log, index), {key: 16})
        index.write_bytes(b'corrupt')
        self.assertEqual(indexes.timings(log, index), {key: 16})

    def test_manifest_index(self):
        index = self.root/'index'
        folder = self.root/'cat/pkg'
        folder.mkdir(parents=True)
        manifest = folder/'Manifest'
        manifest.write_text(''.join(f'DIST f{i} 1 X Y\n' for i in range(20000)))
        repos = [SimpleNamespace(location=self.root)]
        known = indexes.manifest_names(repos, index)
        with patch.object(Path, 'read_bytes', autospec=True, side_effect=Path.read_bytes) as read:
            self.assertEqual(indexes.manifest_names(repos, index), known)
            read.assert_called_once_with(index)
        with manifest.open('a') as stream:
            stream.write('DIST new.tar 1 X Y\n')
        self.assertIn('new.tar', indexes.manifest_names(repos, index))
        manifest.unlink()
        with self.assertRaises(ValueError):
            indexes.manifest_names(repos, index)

    def test_install_marker_and_partial_install(self):
        env = dict(os.environ, DESTDIR=str(self.root), PREFIX='/opt/test')
        lib = self.root/'opt/test/lib/gentoo-updater'
        src = self.root/'src'
        src.mkdir()
        for name in ('worker.py','simulate.py','dashboard.py','system_support.py',
                     'install.sh','gentoo-update','gentoo-updater.ini'):
            shutil.copy(name, src)

        def install():
            return subprocess.run(['./install.sh'], cwd=src, env=env, capture_output=True)

        self.assertNotEqual(install().returncode, 0)
        self.assertFalse(lib.exists())
        shutil.copy('indexes.py', src)
        self.assertEqual(install().returncode, 0)
        (lib/'worker.py').write_text('original')
        (lib/'.installed').write_text('another application')
        self.assertNotEqual(install().returncode, 0)
        self.assertEqual((lib/'worker.py').read_text(), 'original')

    def test_tail(self):
        tail = w.Tail(100)
        data = b''
        for length in (1, 100, 3, 240, 20, 50, 30):
            block = b'a'*length + b'\n'
            data += block
            tail.append(block)
            self.assertEqual(tail.text().encode(), data[-100:])

    def test_invalid_history_and_progress(self):
        self.assertEqual(ui.valid_history([]), {})
        for invalid in ([], [None], [float('nan')], [float('inf')], '12', [-1], [True], [1]*11):
            self.assertEqual(ui.valid_history({'BUILD': invalid, 'BOOT': [2]}), {'BOOT': [2]})
        dashboard = ui.Dashboard(None, None)
        self.assertIsNone(dashboard.lines)
        dashboard.i = Stage.BUILD
        dashboard.plan = ['cat/a', 'cat/b']
        dashboard.parse(b'>>> Emerging (3 of 2) cat/pkg-1\n')
        self.assertEqual(dashboard.count, 0)
        dashboard.estimate(1)
        cached = dashboard.plan_cache
        dashboard.estimate(2)
        self.assertIs(cached, dashboard.plan_cache)

    def test_shutdown_drain(self):
        log = io.BytesIO()
        dashboard = ui.Dashboard(None, log)
        dashboard.plain = False
        event = json.dumps(['data',base64.b64encode(b'last diagnostic').decode()]).encode()+b'\n'
        dashboard.consume(event[:12])
        proc = Mock(returncode=130)
        proc.poll.return_value = 130
        with tempfile.TemporaryFile() as pipe:
            proc.stdout = pipe
            pipe.write(event[12:])
            pipe.seek(0)
            dashboard.shutdown(proc)
        self.assertIn(b'last diagnostic', log.getvalue())

    def test_display_failure_keeps_draining(self):
        log = io.BytesIO()
        dashboard = ui.Dashboard(None, log)
        dashboard.plain = False
        dashboard.w = Mock()
        dashboard.render = Mock(side_effect=RuntimeError('broken display'))
        with patch.object(dashboard, 'shutdown') as shutdown:
            rc = dashboard.drive(['/usr/bin/python3', '-IB', '-c',
                                  'print(\'["data", "bG9nZ2Vk"]\')'])
        self.assertEqual(rc, 0)
        shutdown.assert_not_called()
        self.assertTrue(dashboard.display_failed)
        self.assertEqual(log.getvalue(), b'logged')

    def test_filesystem_deduplication(self):
        layout = SimpleNamespace(tmp=Path('/build'), dist=Path('/dist'), packages=Path('/pkg'))
        devices = iter([1,2,3,3])
        with patch.object(host, 'portage_layout', return_value=layout), \
                patch.object(Path, 'stat', side_effect=lambda: SimpleNamespace(st_dev=next(devices))), \
                patch.object(shutil, 'disk_usage', return_value=SimpleNamespace(free=42)):
            self.assertEqual(ui.filesystems(), {Path('/'):42, Path('/build'):42, Path('/dist'):42})

    def test_cache_downloads(self):
        import portage
        dist = self.root/'dist'
        dist.mkdir()
        paths = SimpleNamespace(dist=dist, packages=self.root/'pkg', tmp=self.root/'tmp', db=self.db)
        for name in ('current','old','recent'):
            (dist/name).touch()
        stamp = (dist/'old').stat().st_ctime
        real_stat = Path.stat

        def stat(p, **kwargs):
            if p == dist/'old' or p == dist/'current':
                return os.stat_result((*real_stat(p, **kwargs)[:9], int(stamp-40*86400)))
            return real_stat(p, **kwargs)

        with patch.object(w, 'portage_layout', return_value=paths), \
                patch.object(w, 'manifest_names', return_value={'current'}), \
                patch.object(portage, 'settings', SimpleNamespace(repositories=[])), \
                patch.object(Path, 'stat', stat):
            w.caches(host.Preferences(), preview=True)
            self.assertTrue((dist/'old').exists())
            w.caches(host.Preferences())
        self.assertEqual(sorted(p.name for p in dist.iterdir()), ['current', 'recent'])
