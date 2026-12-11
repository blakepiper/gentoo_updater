#!/bin/bash
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
prefix=${PREFIX:-/usr/local}
dest=${DESTDIR:-}
[[ $prefix == /* && ( -z $dest || $dest == /* ) ]] || exit 2
if [[ -z $dest && $EUID != 0 ]]; then
    echo 'Run install.sh as root or use DESTDIR for staging.' >&2
    exit 1
fi
umask 022
lib="$dest$prefix/lib/gentoo-updater"
bin="$dest$prefix/bin/gentoo-update"
conf="$dest/etc/gentoo-updater.ini"
if [[ -L $lib || -L $bin || -L $conf || ( ! -f $lib/.installed && ( -e $lib || -e $bin ) ) ]]; then
    echo 'Refusing to replace an unrelated installation or a symlink.' >&2
    exit 1
fi
/usr/bin/python3 -I -B -c 'import sys,curses; assert sys.version_info >= (3,10), "Python 3.10+ required"'
install -d -m 0755 "$lib"
install -m 0644 worker.py dashboard.py system_support.py simulate.py "$lib/"
if [[ ! -e $conf ]]; then
    install -D -m 0644 gentoo-updater.ini "$conf"
fi
install -D -m 0755 gentoo-update "$bin"
printf '%s\n' gentoo-updater > "$lib/.installed"
echo "Installed $bin"
