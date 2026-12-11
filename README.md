<p align="center">
  <img src="assets/gentoo-terminal.svg" width="720" alt="Gentoo logo in purple ASCII terminal art">
</p>

# Gentoo Updater

A terminal dashboard for native Gentoo Linux. It resumes eligible world builds, syncs repositories, updates world, rebuilds preserved libraries, audits dependencies and services, and reports pending configuration changes.

**A live run changes packages without prompting.** Defaults enable dependency removal, cache pruning and GRUB configuration regeneration when GRUB is detected. Try the demo first and review the configuration on each host.

## Quick start

Run the demo from the checkout as a regular user. It uses simulated events and a temporary log, with no Portage or administrator access required.

```sh
./gentoo-update --demo
```

For a live installation, review the scripts, then run these commands from the checkout.

```sh
sudo ./install.sh
# Review /etc/gentoo-updater.ini before the first live run.
/usr/local/bin/gentoo-update
```

Use the full path if an older user-local launcher shadows the installed command. An optional Bash alias is `alias update='/usr/local/bin/gentoo-update'`. The installer leaves shell startup files and earlier user-local installations alone.

## Requirements

- Linux, Bash, GNU coreutils and Python 3.10+ with curses at `/usr/bin/python3`. A terminal with curses support enables the dashboard. Redirected output uses plain logs.
- For live runs, native Gentoo with Portage and its Python module, emerge, emaint, eselect news, glsa-check and find. Gentoo Prefix, alternate roots and remote targets are unsupported.
- GRUB hosts need grub-mkconfig. Service checks use rc-status on OpenRC or systemctl on systemd.
- Use sudo or doas with cached authentication that permits the subsequent noninteractive worker invocation. The launcher prefers sudo. Select doas explicitly with `GENTOO_UPDATER_AUTH=doas gentoo-update`. Install with `doas ./install.sh` if appropriate. Only the worker runs as root during updates.

## Host configuration

The installer copies [gentoo-updater.ini](gentoo-updater.ini) to `/etc/gentoo-updater.ini` on first install. Keep the file root-owned. Existing preferences survive upgrades. Unknown keys and invalid values stop the worker.

| Setting | Behavior |
| --- | --- |
| bootloader | Auto checks EFI loader information and common boot files. Only GRUB writes a configuration at `/boot/grub/grub.cfg`. systemd-boot, rEFInd and Limine leave entry management to the host. Ambiguous or unknown results request review. Use an explicit override for stale files or `none` for manual management. |
| init | Auto checks active systemd and OpenRC runtime directories. Set `systemd`, `openrc` or `none` to override. |
| kernel_dir | Absolute directory containing boot images. Defaults to `/boot`. |
| kernel_image | Auto looks for vmlinuz, kernel, bzImage or Image followed by a dash and the running release. Set a filename template containing `{release}` for custom kernels or `none` to skip the check. |
| initramfs | Auto checks common initramfs and initrd filenames. Use a template or `none` for embedded initramfs or kernels without one. |
| depclean / max_remove | Enable automatic dependency cleanup and limit removals to 1–10 packages. The final dependency preview is read-only and always runs. |
| cache_cleanup / distfile_days | Enable cache pruning and set minimum age for obsolete source downloads. Binary backups have a separate one-archive limit. |
| min_free_gib | Minimum free GiB on the root and Portage build filesystems. |

For example, a unified kernel image setup could use these entries in the existing maintenance section.

```ini
kernel_dir = /efi/EFI/Linux
kernel_image = gentoo-{release}.efi
initramfs = none
```

Confirm boot partitions are mounted. Preflight checks standard boot mount points listed in fstab. Detection is heuristic and cannot establish that a boot entry works. Uncomparable kernel releases request manual review.

The worker reads DISTDIR, PKGDIR, PORTAGE_TMPDIR, the installed package database and resume database locations from Portage. Only enable cleanup for dedicated local caches. Shared caches may contain files needed by other machines. Cleanup checks repository manifests and requires at least 20,000 distinct download names. Missing binary indexes skip archive pruning. Only indexed multi-instance GPKG archives with recognized paths are eligible.

## Upgrade and removal

Rerun `sudo ./install.sh` to upgrade when maintenance is idle. Run `sudo ./uninstall.sh` from the checkout to remove the launcher and program files. Configuration and logs remain. Both scripts accept an absolute `PREFIX` (default `/usr/local`) and a packaging `DESTDIR`. Use the same values for removal. The configuration path stays under `/etc` relative to the staging root.

## Tests

Run `python3 -B -m unittest -v` as a normal user on Gentoo with Portage installed. Tests use temporary caches and installation directories, mocked maintenance commands, and a pseudo-terminal for controls and interruption.

## Dashboard

At 96 columns and 15 rows or larger, maintenance appears on the left and live output on the right. Smaller windows stack the panels. Long output wraps in the dashboard. The log viewer splits exceptionally long lines into 64 KiB segments. The session log retains the original bytes.

## Controls

- L or V switches between the dashboard and full log.
- Page Up, Page Down and arrow keys navigate the log. Home jumps to the start. End resumes live output.
- D shows the command, package count and typical build time when available. S toggles resource metrics.
- Ctrl+C interrupts the session. The worker allows 15 seconds for interruption and 5 more for termination before forcing the command group to stop. If shutdown times out, check for running maintenance processes before retrying. After completion press Enter or Q to restore the terminal.

The live viewer strips terminal controls. Original command bytes, stage headings and the report are saved in private logs under `$XDG_STATE_HOME/gentoo-updater/ (default ~/.local/state/gentoo-updater/)` for 30 days. Resource peaks are sampled once per second. Timing estimates use medians from the last five package builds and ten successful runs of each stage. Timing history restarts with the revised stage order. First-run overall progress uses equal stage weights. Future runs use elapsed history. Unknown package times use the median of known packages if available.

## Recovery and cleanup

A pending @world queue is resumed before synchronization. Other queues stop the update for review with `emerge --pretend --resume`. An error during sync, resolution or the world build stops the run. Subsequent maintenance and audit issues appear in the report. Exit codes are 0 for success, 1 for failure, 2 for items to review and 130 for interruption.

Library rebuilding, ELF checks and package database checks precede removal. Failure of any of these blocks automatic removal, GRUB regeneration and cache cleanup while diagnostic checks continue. Automatic removal uses exact package versions from a preview. More than ten candidates, boot or kernel packages, dependency conflicts and unrecognized lists block automatic dependency removal. The cache pass keeps installed builds plus one backup archive per category/package across all slots, including kernel and boot packages. The most recently modified backup wins. There is no grace period for binary archives. Cleanup skips ambiguous installed build identities and never deletes boot files. Source downloads retain their separate 30-day and repository manifest protections. Kernel checking reports newer versions, unrecognized versions and missing boot files. It does not delete kernels or reboot. Configuration merges and news acknowledgements remain manual.
