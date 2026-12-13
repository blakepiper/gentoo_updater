import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import system_support as host
import worker


class Portability(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def make(self, name, data=''):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data)
        return path

    def test_detection(self):
        self.assertEqual(host.detect_init(self.root), 'unknown')
        self.make('run/openrc/softlevel')
        self.assertEqual(host.detect_init(self.root), 'openrc')
        (self.root/'run/systemd/system').mkdir(parents=True)
        self.assertEqual(host.detect_init(self.root), 'systemd')
        for marker, loader in [('efi/EFI/refind/refind_x64.efi','refind'),
                               ('boot/limine.conf','limine'),
                               ('boot/loader/loader.conf','systemd-boot')]:
            path = self.make(marker)
            self.assertEqual(host.detect_boot(self.root), loader)
            path.unlink()
        self.make('boot/grub/grub.cfg')
        self.assertEqual(host.detect_boot(self.root), 'grub')
        self.make('efi/loader/loader.conf')
        self.assertEqual(host.detect_boot(self.root), 'unknown')
        var = self.make('sys/firmware/efi/efivars/LoaderInfo-test')
        var.write_bytes(bytes(4) + 'systemd-boot 257'.encode('utf-16-le'))
        self.assertEqual(host.detect_boot(self.root), 'systemd-boot')

    def test_missing_boot(self):
        fstab = self.make('fstab', 'LABEL=esp /boot/efi vfat defaults 0 2\n')
        with patch.object(os.path, 'ismount', return_value=False):
            self.assertRaises(RuntimeError, host.check_boot_mounts, fstab)

    def test_platform_commands(self):
        job=worker.Maintenance(host.Preferences())
        with patch.object(job,'run') as run:
            for loader in ('systemd-boot','refind','limine','none'):
                with patch.object(job,'boot',loader):
                    self.assertEqual(job.stage(worker.Stage.BOOT),'skip')
            with patch.object(job,'boot','unknown'):
                self.assertRaises(RuntimeError, job.stage, worker.Stage.BOOT)
            run.assert_not_called()
            for init, binary in [('systemd','systemctl'), ('openrc','rc-status')]:
                with patch.object(job,'init',init):
                    job.stage(worker.Stage.SERVICES)
                    self.assertEqual(run.call_args.args[0].split()[0],binary)

    def test_custom_kernel(self):
        self.make('efi/linux-6.12-local.efi')
        prefs = host.Preferences(kernel_dir=str(self.root/'efi'),
                                 kernel_image='linux-{release}.efi',initramfs='none')
        self.assertEqual(host.kernel_status(prefs,'6.12-local',None),0)
        self.make('boot/kernel-6.12')
        self.make('boot/initrd.img-6.12')
        prefs = host.Preferences(kernel_dir=str(self.root/'boot'))
        self.assertEqual(host.kernel_status(prefs,'6.12',None),0)

    def test_settings(self):
        self.assertEqual(host.preferences(Path('gentoo-updater.ini')), host.Preferences())
        for invalid in ['depclean = maybe','max_remove = 100','kernel_image = ../{release}',
                        'bootloader = other','unknown = 1','distfile_days = 0']:
            path = self.make('prefs','[maintenance]\n'+invalid)
            self.assertRaises(ValueError,host.preferences,path)
        path = self.make('prefs','[maintenance]\ndepclean=no\ncache_cleanup=no\n')
        job=worker.Maintenance(host.preferences(path))
        for stage in (worker.Stage.PREVIEW,worker.Stage.REMOVE,worker.Stage.CACHE):
            self.assertEqual(job.stage(stage),'skip')

    def test_portage_paths(self):
        fake = SimpleNamespace(settings=dict(DISTDIR='/srv/download',PKGDIR='/srv/pkg',
            PORTAGE_TMPDIR='/build',EROOT='/'),mtimedb=SimpleNamespace(filename='/db/mtime'),
            db={'/':{'vartree': SimpleNamespace(dbapi=SimpleNamespace(getpath=lambda p:'/db/vdb/'+p))}})
        with patch.dict('sys.modules',portage=fake):
            paths = host.portage_layout()
        self.assertEqual((paths.dist,paths.packages,paths.tmp,paths.db,paths.resume),
                         tuple(map(Path,('/srv/download','/srv/pkg','/build','/db/vdb','/db/mtime'))))

    def test_installer(self):
        env = dict(os.environ, DESTDIR=str(self.root), PREFIX='/opt/test prefix')
        def script(name):
            subprocess.run(['./'+name+'.sh'],env=env,check=True,capture_output=True)
        script('install')
        conf = self.make('etc/gentoo-updater.ini','[maintenance]\ndepclean=no\n')
        script('install')
        launcher = self.root/'opt/test prefix/bin/gentoo-update'
        subprocess.run([launcher,'--help'],check=True,capture_output=True)
        self.assertIn('depclean=no',conf.read_text())
        extra = self.make('opt/test prefix/lib/gentoo-updater/local')
        script('uninstall')
        self.assertTrue(extra.exists() and conf.exists())
        self.assertFalse(launcher.exists())


if __name__ == '__main__':
    unittest.main()
