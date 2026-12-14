<p align="center">
  <img src="assets/gentoo-terminal.svg" width="720" alt="Gentoo logo in purple ASCII terminal art">
</p>

# Gentoo Updater

A terminal dashboard for native Gentoo Linux. It resumes eligible world builds, syncs repositories, updates world, rebuilds preserved libraries, audits dependencies and services, and reports pending configuration changes.

**A live run changes packages without prompting.** Automatic dependency removal and cache pruning are enabled by default. GRUB configuration is regenerated when GRUB is detected. Upgrades preserve explicit settings, including `depclean = no`. Try the demo first and review the configuration on each host.

## Quick start

Run the demo from the checkout as a regular user. It uses simulated events and a temporary log, with no Portage or administrator access required.

```sh
./gentoo-update --demo
```

For a live installation, review the scripts, then run these commands from the checkout.

```sh
sudo ./install.sh
# Review /etc/gentoo-updater.ini before the first live run.
/usr/local/bin/gentoo-update --preview
/usr/local/bin/gentoo-update
```

The installed `--preview` mode uses the normal authentication and session log. It runs only a global dependency preview and a cache scan against current local data, even if cleanup is disabled. It does not sync, resume, build, remove packages, change boot files, delete cache entries or repair indexes. Review the candidate list in the log. Live runs recalculate candidates after updating and apply the configured limits.

Use the full path if an older user-local launcher shadows the installed command. An optional Bash alias is `alias update='/usr/local/bin/gentoo-update'`. The installer leaves shell startup files and earlier user-local installations alone.

## Requirements

- Linux, Bash, GNU coreutils, cmp and Python 3.10+ with curses at `/usr/bin/python3`. A terminal with curses support enables the dashboard. Redirected output uses plain logs.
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
| depclean / max_remove | Set `depclean = no` to disable automatic dependency cleanup. `max_remove` limits removals to 1–10 packages. The final dependency preview is read-only and always runs. |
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

Rerun `sudo ./install.sh` to upgrade when maintenance is idle. Run `sudo ./uninstall.sh` from the checkout to remove the launcher and program files. Configuration, logs and disposable indexes under `/var/cache/gentoo-updater/` remain. First installations stage the modules and marker together, so an interrupted installation can be retried. An existing directory without a recognized installer marker requires manual inspection. Both scripts accept an absolute `PREFIX` (default `/usr/local`) and a packaging `DESTDIR`. Use the same values for removal. The configuration path stays under `/etc` relative to the staging root.

## Tests

Run `python3 -B -m unittest -v` as a normal user on Gentoo with Portage installed. Tests use temporary caches and installation directories, mocked maintenance commands, and a pseudo-terminal for controls and interruption.

## Dashboard

At 96 columns and 15 rows or larger, maintenance appears on the left and live output on the right. Smaller windows stack the panels. Long output wraps in the dashboard. The log viewer splits exceptionally long lines into 64 KiB segments. The session log retains the original bytes, including output received during shutdown. Redirected runs skip scrollback storage. If rendering fails, maintenance continues and the dashboard reports the display failure. The summary reports free space changes once per distinct filesystem containing the root, build directory or caches. Worker findings determine review status even when the dashboard is disabled.

During a build, a second bar replaces the phase label when the live output includes Ninja target counts (including Meson with Ninja), CMake percentage lines or Cargo building counters. It shows the current build pass and can restart within a package. Targets take different amounts of time, so this bar does not affect the overall estimate. Builds without recognized counters keep the phase label. Run `./gentoo-update --demo` to see all three formats and the fallback.

## Controls

- L or V switches between the dashboard and full log.
- Page Up, Page Down and arrow keys navigate the log. Home jumps to the start. End resumes live output.
- D shows the command, package count and typical build time when available. S toggles resource metrics.
- Ctrl+C interrupts the session. The worker allows 15 seconds for interruption and 5 more for termination before forcing the command group to stop. If shutdown times out, check for running maintenance processes before retrying. After completion press Enter or Q to restore the terminal.

The live viewer strips terminal controls. Original command bytes, stage headings and the report are saved in private logs under `$XDG_STATE_HOME/gentoo-updater/ (default ~/.local/state/gentoo-updater/)` for 30 days. Resource peaks are sampled once per second. Timing estimates use medians from the last five package builds and ten successful runs of each stage. Stage history now uses names in `durations-v3.json` and starts fresh after upgrade. The worker indexes complete emerge log records incrementally and refreshes manifest entries when their file metadata changes. It rebuilds missing or damaged indexes. First-run overall progress uses equal stage weights. Future runs use elapsed history. Unknown package times use the median of known packages if available.

## Recovery and cleanup

The worker checks both Portage resume lists before synchronization. It resumes a single nonempty source build for `@world` only when every merge targets the native root and all saved options are recognized. It skips empty lists. Ambiguous, unrelated or unsupported queues stop the update for review with `emerge --pretend --resume`. An error during sync, resolution or the world build stops the run. Subsequent maintenance and audit issues appear in the report. Exit codes are 0 for success, 1 for failure, 2 for items to review and 130 for interruption.

Library rebuilding, ELF checks and package database checks precede removal. Failure of any of these blocks automatic removal, GRUB regeneration and cache cleanup while diagnostic checks continue. The worker compares the installed package database, counters, world file and world sets before and after a repeated global preview. A changed state or target list cancels removal. It passes exact versions with `--deselect=n` to preserve world selections. The resume command ignores `EMERGE_DEFAULT_OPTS` and uses the validated saved options. Dependency cleanup honors host exclusions and explicitly enables library checks. Keep other Portage operations idle because the updater lock cannot prevent external changes between the last check and emerge starting. More than ten candidates, boot or kernel packages, dependency conflicts and unrecognized lists block automatic dependency removal.

The cache pass keeps installed builds plus one backup archive per category/package across all slots, including kernel and boot packages. The most recently modified backup wins. There is no grace period for binary archives. Cleanup skips ambiguous installed build identities and never deletes boot files. Source downloads retain their separate 30-day and repository manifest protections. The kernel check verifies the configured initramfs for both running and newer kernels. Missing files or uncomparable versions request manual review before rebooting. It does not delete kernels or reboot. Configuration merges and news acknowledgements remain manual.
