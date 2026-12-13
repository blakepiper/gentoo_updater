#!/bin/bash
set -euo pipefail
prefix=${PREFIX:-/usr/local}
dest=${DESTDIR:-}
[[ $prefix == /* && ( -z $dest || $dest == /* ) ]] || exit 2
if [[ -z $dest && $EUID != 0 ]]; then
    echo 'Run uninstall.sh as root or use DESTDIR for staging.' >&2
    exit 1
fi
lib="$dest$prefix/lib/gentoo-updater"
bin="$dest$prefix/bin/gentoo-update"
if [[ -L $lib || -L $lib/.installed || ! -f $lib/.installed || $(<"$lib/.installed") != gentoo-updater ]]; then
    echo 'No recognized installation at this prefix.' >&2
    exit 1
fi
for file in "$bin" "$lib"/{dashboard,simulate,system_support,worker,indexes}.py "$lib/.installed"; do
    if [[ -f $file || -L $file ]]; then unlink "$file"; fi
done
rmdir --ignore-fail-on-non-empty "$lib"
echo 'Removed updater. Local configuration and user history were preserved.'
