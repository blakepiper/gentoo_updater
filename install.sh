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
marker="$lib/.installed"
recognized_installation() {
    [[ -f $marker && ! -L $marker ]] && cmp -s "$marker" <(printf '%s\n' gentoo-updater)
}
if [[ -L $lib || -L $bin || -L $conf ]] ||
   { [[ -e $lib || -e $bin ]] && ! recognized_installation; }; then
    echo 'Refusing to replace an unrelated installation or a symlink.' >&2
    exit 1
fi
/usr/bin/python3 -I -B -c 'import sys,curses; assert sys.version_info >= (3,10), "Python 3.10+ required"'
mkdir -p "${lib%/*}" "${bin%/*}" "${conf%/*}"
stage=$(mktemp -d "$lib.XXXXXXXX")
launcher=
config=
files=(worker.py dashboard.py system_support.py indexes.py simulate.py)
cleanup_staging() {
    local file
    for file in "${files[@]}"; do
        if [[ -f $stage/$file ]]; then unlink "$stage/$file"; fi
    done
    for file in "$launcher" "$config" "$stage/.installed"; do
        if [[ -f $file ]]; then unlink "$file"; fi
    done
    if [[ -d $stage ]]; then rmdir "$stage"; fi
}
trap cleanup_staging EXIT
install -m 0644 "${files[@]}" "$stage/"
printf '%s\n' gentoo-updater > "$stage/.installed"
launcher=$(mktemp "$bin.XXXXXXXX")
install -m 0755 gentoo-update "$launcher"
if [[ ! -e $conf ]]; then
    config=$(mktemp "$conf.XXXXXXXX")
    install -m 0644 gentoo-updater.ini "$config"
    mv -nT "$config" "$conf"
fi
if [[ -d $lib ]]; then
    # Preserve unrelated files on upgrade. Each replacement is atomic.
    for file in "${files[@]}"; do
        mv -T "$stage/$file" "$lib/$file"
    done
else
    # A first install is only visible once its marker and modules are ready.
    chmod 0755 "$stage"
    mv -T "$stage" "$lib"
fi
mv -T "$launcher" "$bin"
echo "Installed $bin"
