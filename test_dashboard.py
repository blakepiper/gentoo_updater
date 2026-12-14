import os, tempfile, unittest, subprocess, signal, time, pty, fcntl, termios, struct, select
from unittest.mock import patch
import worker as w, dashboard as d

class Tests(unittest.TestCase):
    def test_plan(self):
        self.assertEqual(w.cleanup_plan('Number to remove: 0'),[])
        self.assertEqual(w.cleanup_plan('All selected packages: =app-misc/example-1.0\nNumber to remove: 1'),['=app-misc/example-1.0'])
        for text in ['Number to remove: 11','All selected packages: =sys-kernel/gentoo-kernel-6.1\nNumber to remove: 1','unexpected']:
            self.assertRaises(ValueError,w.cleanup_plan,text)
        job=w.Maintenance(w.Preferences(depclean=True),conflict=True)
        with patch.object(job,'run') as run:
            self.assertEqual(job.stage(w.Stage.PREVIEW),'skip')
            run.assert_not_called()

    def test_checks(self):
        with tempfile.TemporaryFile() as log:
            ui=d.Dashboard(None,log)
            ui.write=lambda b: None
            ui.event('start',16)
            self.assertFalse(ui.warnings)
            ui.event('start',17)
            ui.event('finding',['Orphans remain',2])
            ui.lines=d.Lines()
            self.assertIn('Orphans remain',ui.warnings)
            ui.lines.append('origin')
            for n in range(35000): ui.lines.append(str(n))
            self.assertEqual(ui.lines[0],'origin')
            ui.lines.file.close()
    def test_compilation(self):
        with tempfile.TemporaryFile() as log:
            u=d.Dashboard(None,log)
            u.i=w.Stage.BUILD
            u.parse(b'>>> Emerging (1 of 2) cat/one-1\n>>> Compiling source ...\n')
            now=time.monotonic()
            estimate=u.estimate(now)
            u.parse(b'\x1b[32m[3/')
            u.parse(b'8]\x1b[0m Compiling C object foo.o\rwarning: foo\n')
            self.assertEqual(u.compilation,('Ninja 3/8',37))
            self.assertEqual(u.estimate(now),estimate)
            u.parse(b'[1/10] Building CXX object bar.o\n')
            self.assertEqual(u.compilation,('Ninja 1/10',10))
            u.parse(b'>>> Installing into image ...\n[2/10] Building foo\n')
            self.assertIsNone(u.compilation)
            u.parse(b'>>> Emerging (2 of 2) cat/two-1\n[  5%] Building C object foo.o\n')
            self.assertEqual(u.compilation,('CMake',5))
            u.parse(b'    Building [==>   ] 2/4: foo\r')
            self.assertEqual(u.compilation,('Cargo 2/4',50))
            u.event('end','ok')
            self.assertIsNone(u.compilation)

    def test_unknown_progress(self):
        for line in ('CC foo.o','[1/0] Building','[5/4] Linking','[101%] Built target',
                     '[ 50%] Downloading','Building something 2/3','[99999999999/9] test'):
            self.assertIsNone(d.compilation_progress(line),line)

    def test_times(self):
        with tempfile.TemporaryFile() as log:
            u=d.Dashboard(None,log)
            u.i=4
            u.parse(b'[ebuild U ] cat/one-1\n[ebuild U ] cat/two-2\n')
            u.times={'cat/one':25}
            u.i=5
            u.parse(b'>>> Emerging (1 of 2) cat/one-1::gentoo\n')
            self.assertIn('low confidence',u.estimate(time.monotonic())[1])
            self.assertIsNone(u.lines)
    def test_worker_failure(self):
        for failing,last,code in [(3,17,2),(5,5,1),(12,17,2)]:
            seen=[]
            def fake(i):
                seen.append(i)
                if i==failing: raise RuntimeError('simulated')
            job=w.Maintenance(w.Preferences())
            with patch.object(job,'stage',fake),patch.object(w,'emit'):
                self.assertEqual(job.execute(),code)
                self.assertEqual(seen[-1],last)

    def test_empty_resume(self):
        for target in ('@preserved-rebuild', '@world'):
            self.assertFalse(w.resume_pending({'resume':{'favorites':[target], 'mergelist':[]}}))

    def test_resume(self):
        import json
        for target in ('@world','app-editors/vim'):
            job=w.Maintenance(w.Preferences(),layout=unittest.mock.Mock())
            with patch.object(job,'run') as run:
                job.layout.resume.read_text.return_value=json.dumps({
                    'resume': {'favorites':[target], 'myopts':{}, 'mergelist':[['ebuild','/','app-editors/vim-9','merge']]}
                })
                if target=='@world':
                    job.stage(w.Stage.RESUME)
                    self.assertIn('--resume',run.call_args.args[0])
                else:
                    self.assertRaises(RuntimeError,job.stage,w.Stage.RESUME)
                    run.assert_not_called()

    def test_cache(self):
        import portage
        from pathlib import Path
        with tempfile.TemporaryDirectory() as td:
            root=Path(td)
            for folder in ('repo/cat/pkg','var/cache/distfiles','var/cache/binpkgs/cat/demo','var/db/pkg/cat/demo-2'):
                (root/folder).mkdir(parents=True)
            (root/'repo/cat/pkg/Manifest').write_text(''.join(f'DIST a{i} 1 X Y\n' for i in range(20001)))
            files=root/'var/cache/binpkgs'
            idx=''
            (root/'var/db/pkg/cat/demo-2/BUILD_ID').write_text('1')
            for i,(v,build) in enumerate([(1,1),(2,1),(2,2),(3,1),(3,2)]):
                path=f'cat/demo/demo-{v}-{build}.gpkg.tar'
                (files/path).touch()
                os.utime(files/path,(100+i,100+i))
                idx+=f'CPV: cat/demo-{v}\nPATH: {path}\nBUILD_ID: {build}\nSLOT: {v}\n\n'
            (files/'Packages').write_text(idx)
            from types import SimpleNamespace
            settings=SimpleNamespace(repositories=[SimpleNamespace(location=root/'repo')])
            paths=SimpleNamespace(dist=root/'var/cache/distfiles',packages=files,tmp=root/'tmp',db=root/'var/db/pkg')
            with patch.object(portage,'settings',settings),patch.object(w,'portage_layout',return_value=paths),patch.object(w.subprocess,'run') as cmd:
                w.caches(w.Preferences(),preview=True)
                cmd.assert_not_called()
                self.assertEqual(len(list((files/'cat/demo').iterdir())),5)
                w.caches(w.Preferences())
                self.assertEqual(sorted(p.name for p in (files/'cat/demo').iterdir()),
                                 ['demo-2-1.gpkg.tar','demo-3-2.gpkg.tar'])
                cmd.assert_called_once_with(['emaint','binhost','--fix'],check=True)
            self.assertFalse((files/'cat/demo/demo-1-1.gpkg.tar').exists())
            self.assertTrue((files/'cat/demo/demo-2-1.gpkg.tar').exists())

    def test_gates(self):
        job=w.Maintenance(w.Preferences(depclean=True),boot='grub',targets=['=cat/pkg-1'],
                          layout=unittest.mock.Mock(),snapshot=({},{}))
        with patch.object(w,'check_boot_mounts'),patch.object(job,'run') as cmd,patch.object(job,'internal') as internal,patch.object(w,'package_state',return_value=job.snapshot):
            for failed in w.CHECKS:
                job.issues={failed}
                for stage in (w.Stage.REMOVE,w.Stage.BOOT,w.Stage.CACHE):
                    self.assertEqual(job.stage(stage),'skip')
            cmd.assert_not_called()
            internal.assert_not_called()
            job.issues.clear()
            cmd.return_value='All selected packages: =cat/pkg-1\nNumber to remove: 1'
            for stage in (w.Stage.REMOVE,w.Stage.BOOT,w.Stage.CACHE): job.stage(stage)
            self.assertEqual(cmd.call_count,3)
            self.assertIn('--deselect=n',cmd.call_args_list[1].args[0])
            internal.assert_called_once_with('cache')

    def test_unknown_kernel(self):
        from pathlib import Path
        images=[Path('vmlinuz-'+os.uname().release),Path('vmlinuz-unrecognized')]
        with patch.object(w.Path,'glob',side_effect=lambda pattern:[p for p in images if p.match(pattern)]),patch.object(w.Path,'is_file',return_value=True):
            self.assertEqual(w.kernel(w.Preferences()),1)

    def test_long_line(self):
        with tempfile.TemporaryFile() as log:
            ui=d.Dashboard(None,log)
            ui.lines=d.Lines()
            for _ in range(32): ui.parse(b'x'*65536)
            self.assertLess(len(ui.pending),65536)
            self.assertEqual(len(ui.lines),32)
            ui.lines.file.close()

    def test_report_io_errors(self):
        from unittest.mock import Mock
        log=Mock()
        log.write.side_effect=OSError('disk full')
        ui=d.Dashboard(None,log)
        ui.w=Mock()
        ui.render=lambda done: True
        ui.results=dict.fromkeys(range(len(w.STAGES)),'skip')
        with patch.object(ui,'drive',return_value=0),patch.object(d,'inventory',return_value={}),patch.object(d.P,'write_text',side_effect=OSError('disk full')):
            report,rc=ui.run([])
        self.assertEqual(rc,2)
        self.assertTrue(any('Timing history write failed' in line for line in report))
        self.assertTrue(any('Log write failed' in line for line in report))

    def test_shutdown_bound(self):
        from unittest.mock import Mock
        proc=Mock(pid=555)
        with patch.object(w.os,'killpg') as send,patch.object(w.time,'monotonic',side_effect=range(0,200,30)):
            self.assertRaises(RuntimeError,w.stop_group,proc)
        self.assertEqual([c.args[1] for c in send.call_args_list],[signal.SIGINT,signal.SIGTERM,signal.SIGKILL])

    def test_logo(self):
        for room,height in [(6,0),(7,7),(17,7),(18,18),(30,18)]:
            rows=set()
            def put(y,text,col,bold,x):
                self.assertTrue(5<=y<5+room)
                self.assertTrue(0<x and x+len(text)<44)
                rows.add(y)
            d.draw_logo(put,5,5+room,44)
            self.assertEqual(len(rows),height)

    def test_terminal(self):
        for interrupt in (True,False):
            pid,fd=pty.fork()
            if pid==0:
                os.environ['TERM']='xterm-256color'
                os.execv('/usr/bin/python3',['python3','-I','dashboard.py','--demo'])
            data=b''
            try:
                events=[(1,b'd',54),(1,b'l',17),(.4,b'\x1b[5~',24),(.4,b'\x1b[Fl',34)]
                events+=[(1,b'\x03',24)] if interrupt else [(9,b's',28),(1,b'Q',28)]
                for delay,keys,h in events:
                    fcntl.ioctl(fd,termios.TIOCSWINSZ,struct.pack('HHHH',h,80 if h in (17,28) else 150,0,0))
                    os.write(fd,keys)
                    until=time.time()+delay
                    while time.time()<until:
                        if select.select([fd],[],[],.1)[0]:
                            try: data+=os.read(fd,65536)
                            except OSError: break
                self.assertIn(b'1049h',data)
                self.assertIn(b'1049l',data)
                self.assertIn(b'paused',data)
                self.assertIn('│'.encode(),data)
                self.assertIn(b'LIVE OUTPUT',data)
                self.assertIn(b'Ninja ',data)
                self.assertIn(b'oyddmdhs',data)
                self.assertIn(b'Interrupted' if interrupt else b'Finished',data)
            finally:
                os.close(fd)
                os.waitpid(pid,0)
if __name__=='__main__': unittest.main()
