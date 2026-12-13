"""Host discovery. Importing this module does not require Portage or root."""
import configparser
import os
import re
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class Preferences:
    bootloader: str = 'auto'
    init: str = 'auto'
    kernel_dir: str = '/boot'
    kernel_image: str = 'auto'
    initramfs: str = 'auto'
    depclean: bool = True
    cache_cleanup: bool = True
    max_remove: int = 10
    min_free_gib: int = 5
    distfile_days: int = 30


def preferences(path=Path('/etc/gentoo-updater.ini')):
    if not path.exists():
        return Preferences()
    parser = configparser.ConfigParser(interpolation=None)
    with path.open() as stream:
        parser.read_file(stream)
    if parser.sections() != ['maintenance'] or parser.defaults():
        raise ValueError('Expected a single [maintenance] section')
    section = parser['maintenance']
    types = {f.name: f.type for f in fields(Preferences)}
    read = {str: section.get, bool: section.getboolean, int: section.getint}
    if set(section) - types.keys():
        raise ValueError('Unknown preferences ' + str(set(section) - types.keys()))
    cfg = Preferences(**{k: read[types[k]](k) for k in section})
    if cfg.bootloader not in ('auto','grub','systemd-boot','refind','limine','none'):
        raise ValueError('Invalid bootloader')
    if cfg.init not in ('auto','openrc','systemd','none'):
        raise ValueError('Invalid init')
    if not Path(cfg.kernel_dir).is_absolute():
        raise ValueError('kernel_dir must be absolute')
    for name in (cfg.kernel_image, cfg.initramfs):
        if name not in ('auto','none') and (name.count('{release}') != 1 or
                not re.fullmatch(r'[\w.+-]*\{release\}[\w.+-]*', name)):
            raise ValueError('Image filenames must contain one {release} placeholder')
    if not (1 <= cfg.max_remove <= 10 and cfg.min_free_gib >= 1 and cfg.distfile_days >= 1):
        raise ValueError('Invalid removal limit, disk threshold or retention period')
    return cfg


@dataclass(frozen=True)
class Layout:
    dist: Path
    packages: Path
    tmp: Path
    db: Path
    resume: Path
    log: Path


def portage_layout():
    import portage
    s = portage.settings
    if s['EROOT'] != '/':
        raise ValueError('Only native Gentoo root installations are supported')
    db = Path(portage.db['/']['vartree'].dbapi.getpath('category/package-1')).parents[1]
    paths = Layout(*(Path(s[k]) for k in ('DISTDIR','PKGDIR','PORTAGE_TMPDIR')),
                   db, Path(portage.mtimedb.filename),
                   Path(s.get('EMERGE_LOG_DIR') or '/var/log') / 'emerge.log')
    if any(not p.is_absolute() for p in vars(paths).values()):
        raise ValueError('Portage paths must be absolute')
    return paths


def detect_init(root=Path('/')):
    if (root/'run/systemd/system').is_dir():
        return 'systemd'
    if (root/'run/openrc/softlevel').exists():
        return 'openrc'
    return 'unknown'


def detect_boot(root=Path('/')):
    for var in (root/'sys/firmware/efi/efivars').glob('LoaderInfo-*'):
        try:
            info = var.read_bytes()[4:].decode('utf-16-le').lower()
        except (UnicodeError, OSError):
            continue
        for label in ('systemd-boot','grub','refind','limine'):
            if info.startswith(label):
                return label
        return 'unknown'
    found = set()
    for base in ('boot','efi','boot/efi'):
        for marker, label in (('grub/grub.cfg','grub'), ('loader/loader.conf','systemd-boot'),
                              ('EFI/systemd/systemd-boot*.efi','systemd-boot'),
                              ('EFI/refind/refind*.efi','refind'), ('limine.conf','limine'),
                              ('limine/limine.conf','limine')):
            if any(p.is_file() for p in (root/base).glob(marker)):
                found.add(label)
    return found.pop() if len(found) == 1 else 'unknown'


def check_boot_mounts(fstab=Path('/etc/fstab')):
    if fstab.is_file():
        for line in fstab.read_text().splitlines():
            parts = line.partition('#')[0].split()
            if len(parts) >= 2 and parts[1].rstrip('/') in ('/boot','/efi','/boot/efi'):
                if not os.path.ismount(parts[1]):
                    raise RuntimeError('Mount boot filesystem before updating ' + parts[1])


def kernel_status(cfg, running, compare):
    base = Path(cfg.kernel_dir)
    templates = ['vmlinuz-{release}','kernel-{release}','bzImage-{release}','Image-{release}']
    if cfg.kernel_image != 'auto':
        templates = [cfg.kernel_image]
    images = set()
    for template in templates:
        prefix, suffix = template.split('{release}')
        for p in base.glob(prefix + '*' + suffix):
            if p.is_file():
                images.add(p.name[len(prefix):len(p.name)-len(suffix)])
    print('Running:', running, 'Installed:', *sorted(images))
    review = False
    if running not in images:
        print('Running image absent from', base)
        review = True
    check_images = [running]
    for image in sorted(images - {running}):
        def version(value):
            return value.removesuffix('-gentoo-dist').removesuffix('-gentoo')
        result = compare(version(image), version(running))
        if result is None:
            print('Cannot compare kernel versions:', image, running)
            review = True
        elif result > 0:
            check_images.append(image)
            print('Newer kernel available:', image)
            review = True
    if cfg.initramfs != 'none':
        names = ['initramfs-{release}.img','initramfs-{release}', 'initrd-{release}',
                 'initrd.img-{release}','initrd-{release}.img']
        if cfg.initramfs != 'auto':
            names = [cfg.initramfs]
        for release in check_images:
            if not any((base / name.replace('{release}', release)).is_file() for name in names):
                print('Missing initramfs for', release)
                review = True
    return int(review)
