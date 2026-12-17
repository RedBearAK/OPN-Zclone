# OPN-Zclone

Bootable copies of a running OPNsense firewall, on another drive or as files.

`opn-zclone` is a single shell script. It uses ZFS snapshots and `zfs send` to copy the system you are running onto a USB stick, an SSD in an enclosure, or any other drive that is big enough. If the internal drive dies, you boot from the copy. It can also save the system as a "bundle", a folder of files on an ordinary drive, and turn that back into a bootable drive later.

If you know Carbon Copy Cloner on the Mac, this is the same idea for OPNsense, in a terminal.

Common questions, such as which drives can stay plugged in and what to do when something broke, are answered in the [FAQ](FAQ.md).

> [!CAUTION]
> **This tool erases drives.** Every command that does so shows you the drive first and asks you to type a confirmation. Read what it shows. You use it at your own risk, and you should have a separate backup of your OPNsense configuration.

> [!WARNING]
> **Every clone, and every bundle you don't encrypt, contains all the secrets of the firewall it was made from:** the configuration, passwords and password hashes, VPN keys and certificates. Anyone who gets hold of the drive or the files can read them. Protect them as you protect the firewall itself. Before you give a drive away or throw it out, overwrite it with `opn-zclone wipe-drive` or destroy it; the [FAQ](FAQ.md#who-can-read-my-passwords-and-keys-on-a-clone-or-bundle) says what a wipe can and can't do.

## What it does

- Makes a bootable clone of the running system on a larger or smaller drive, and refreshes it later by sending only what changed
- Checks each copy against the system it was made from, read back from the drive, and shows the result in a short report
- Turns a clone back into a permanent internal drive with the standard OPNsense names
- Saves the system as a bundle, with optional encryption, and restores a bundle to a new bootable drive
- Rebuilds a dead firewall's drive from a bundle, with nothing but the bundle store and an OPNsense installer stick
- Keeps a set number of bundles, and can run unattended from the OPNsense cron page
- Keeps a clone drive that was left plugged in from being mounted over the running system at startup
- Overwrites a drive with zeros before it leaves your hands, or clears it quickly for reuse
- Refuses drives that belong to the running system or are in use (anything the system holds open: a mount, swap, a pool, an encrypted device)

It always copies the system it is running on. To copy a clone, boot from it.

## What you need

| Requirement | Details |
|---|---|
| System | OPNsense with a ZFS root. Developed on OPNsense 26.7 (FreeBSD 15.1) |
| Source drive | GPT, with an EFI system partition and the root pool on a partition. The standard ZFS install looks like this |
| Target drive | 12 GiB or more, with room for your data plus 30%, and the same sector size as the source drive |
| Encryption of bundles | The `age` program, only if you want it. OPNsense's package repository does not have it: download the `freebsd` build from the [age releases](https://github.com/FiloSottile/age/releases) and put its `age` file in `/usr/local/bin` |

Not supported: an encrypted root, whole-disk pools, more than one swap entry, and Linux. Only the boot partitions and the root pool are copied; other pools are not. A mirrored root becomes a single-drive clone.

Plain FreeBSD with a standard ZFS install has much the same layout, but this is **untested** there.

## Install

You need an OPNsense firewall installed on ZFS (the usual choice) and its shell as root: on the console or over SSH, log in as root and choose option 8, "Shell".

Paste this one line and press Enter:

```
fetch -o /tmp/opn-zclone https://github.com/RedBearAK/OPN-Zclone/releases/latest/download/opn-zclone && sh /tmp/opn-zclone install
```

It downloads the newest release and installs it. Nothing else is downloaded, no drive is touched and no question is asked. When it is done it lists what it did:

| What | Where |
|---|---|
| The command `opn-zclone` | `/usr/local/sbin/opn-zclone` |
| The boot guard, which keeps a clone drive left attached at boot from being mounted over the running firewall | `/usr/local/etc/rc.syshook.d/early/00-zclone-guard` |
| An action that a cron job in the web interface can run | `/usr/local/opnsense/service/conf/actions.d/actions_zclone.conf` |

Then type `rehash` once (the root shell only finds a new command after that), and start with:

```
opn-zclone list-drives
```

```
opn-zclone help
```

To make a bundle on a schedule, go to System > Settings > Cron in the web interface, add a job, and choose the command "opn-zclone: bundle to the store drive".

Running the install line again does no harm: it changes only what is missing or out of date.

On plain FreeBSD (not OPNsense) the same line installs only the command, without the boot guard and the cron action. Plain FreeBSD is untested.

### When the firewall can't look up names

Only the download needs DNS. Making clones and bundles needs no network at all. If the install line stops with "Transient resolver failure" or another resolver error, there are two ways around it.

**The firewall still reaches the internet:** use a public DNS server for the download, then put the firewall's own setting back. Quad9 (`9.9.9.9`) is the example here; any public DNS server your network lets through will do.

```
cp -p /etc/resolv.conf /tmp/resolv.conf.saved
echo "nameserver 9.9.9.9" > /etc/resolv.conf
fetch -o /tmp/opn-zclone https://github.com/RedBearAK/OPN-Zclone/releases/latest/download/opn-zclone && sh /tmp/opn-zclone install
cp -p /tmp/resolv.conf.saved /etc/resolv.conf
```

Run the last line even if the download fails. OPNsense writes this file itself, so its DNS settings in the web interface are not changed. `opn-zclone update` works the same way: use it in place of the third line.

**The firewall has no internet access:** download `opn-zclone` from the [newest release](https://github.com/RedBearAK/OPN-Zclone/releases/latest) on another computer and copy it over. With SSH turned on in OPNsense, and the firewall's own address in place of `192.168.1.1`:

```
scp opn-zclone root@192.168.1.1:/tmp/
```

Then, in the firewall's shell:

```
sh /tmp/opn-zclone install
```

### Why the boot guard matters

OPNsense imports every ZFS pool it finds when it starts, and mounts what is in them. With a clone plugged in, the clone's `/var/log`, `/tmp` and other folders can end up mounted over those of the running system. The guard runs early in the startup and takes such pools out again. It is part of the system, so clones made after it is installed carry it too.

It is a safety net. The normal practice is still to unplug a clone drive when the run is done.

## Update

Nothing checks for updates or updates by itself. To see whether a newer version exists:

```
opn-zclone update --check
```

To update:

```
opn-zclone update
```

It downloads the newest release, checks that the download is whole, shows what changed since your version, and asks you to type `yes`. Until you do, nothing is changed. It will not update while another opn-zclone command is running (a clone or a bundle in progress).

The version it replaces is kept. If the new one gives you trouble, go back with:

```
opn-zclone update --undo
```

Running `--undo` again goes forward to the newer version.

A firewall without internet access can be updated from a file you copied onto it (for example with `scp`):

```
opn-zclone update /tmp/opn-zclone
```

About trust: releases are not signed. The checksum that `update` compares only shows that the download arrived undamaged; it does not prove who made the file. You are trusting this GitHub repository, as you do with the first install line.

If you changed the cron action file yourself (for example to add `--recipient`), `install` and `update` leave your file alone and say so. To get the stock file back, remove it and run `opn-zclone install`.

## Clones

Set up a new clone drive. This erases it, then makes the first full copy:

```
opn-zclone create-clone
```

You pick the drive from a list and give it a name. If the drive still holds a system or another pool, the command shows what is on it and asks for the drive's name too before it erases it (as `create-store` and `restore-bundle` do). To refresh it later, plug it in and run:

```
opn-zclone refresh-clone
```

Unplug the drive when it tells you to, and keep it somewhere safe: a clone is never encrypted, and it holds every secret the firewall has.

If the clone and the system no longer have a snapshot in common, for example on a drive made by `restore-bundle`, the clone cannot be refreshed. `refresh-clone` then says so and offers to rebuild it from scratch. The drive is not bootable until that has finished.

### The check after each copy

Every `create-clone`, `refresh-clone` and `create-primary` ends with a check of the copy. The clone is first read back from the drive in full (`zpool scrub`), then compared with the snapshot that was sent, not with the running system, which has already moved on. The result fits in a few lines:

```
               SOURCE                         CLONE
               zroot, 16 Dec 00:44            zclone-backup on da0
  Datasets     14                      ====   14
  Files        90,579 (1.9 GiB)        ====   90,579 (1.9 GiB)
  Version      OPNsense 26.7           ====   OPNsense 26.7
  Settings     config.xml 29f1e050     ====   config.xml 29f1e050
  EFI boot     958e3805, BIOS e3af     ====   958e3805, BIOS e3af
  Starts from  ROOT/default            ====   ROOT/default
  Uses         its own EFI and swap    ====   its own EFI and swap

  MATCH  7 of 7 the same. Whole clone read back from the drive, 0 errors.
```

| Row | What is compared |
|---|---|
| Datasets | Every dataset, with the ID of its snapshot, its mountpoint and canmount |
| Files | Name, type, permissions, owner, size and modification time of every file of the system's root, less the few files the clone must have of its own (`/etc/fstab`, `zpool.cache`, a rewritten `loader.conf`) |
| Version | The OPNsense and FreeBSD versions |
| Settings | A checksum of `/conf/config.xml` |
| EFI boot | A checksum of the EFI partition as read from each drive, and of the legacy boot code where there is some |
| Starts from | The boot environment each one starts from |
| Uses | Each one's `/etc/fstab` names the EFI and swap partitions of its own drive, and the clone's loader does not name the source's pool |

A row that differs shows a red `=/=` instead of the green `====`, and the last line says `DIFFERENT`, names the rows and says not to rely on the clone; up to five files that differ are listed below it. A read or checksum error found while reading the clone back makes it fail too. The command then ends with exit status 1.

The report says the copy is the same as the source in the ways that matter. Only starting from it proves that your firmware boots it, so try that once (below).

To check a clone drive later without changing anything on it:

```
opn-zclone verify-clone
```

It compares the clone with the firewall as it was when the clone's last copy was checked, so boot environments deleted or activated since, or boot files updated since, do not make it differ. It reads the clone's snapshots back from the drive. A clone that has been started since its copy will differ in Files, because the running system writes to its own files, and can differ in EFI boot, because its EFI partition is marked as in use.

**When the internal drive has failed:** plug in the clone and choose it in the firmware's boot menu. The firewall runs from it as it was at the last refresh. To move to a new internal drive, install the drive, boot from the clone, and run:

```
opn-zclone create-primary
```

That copies the running clone to the new drive under the standard names and checks the copy. The old internal drive can be used again too: the command shows what is on it and asks for the drive's name as well before it erases it. Shut down, unplug the clone, and start from the new drive. If the check does not pass, keep running from the clone.

Booting from a clone has been tried on a real firewall and in a virtual machine, and it came up normally. `create-primary` has been tried in the virtual machine. Try booting from your clone once before you need it, because firmware differs.

### Drives for a clone that stays attached

The safe habit is to unplug a clone when the run is done. If you want to leave one attached anyway, install the boot guard, and choose a drive that your firmware won't start from on its own.

A USB drive tells the system that it is either "removable" or "fixed". Most ordinary sticks say removable. SSDs in enclosures say fixed, and so do some fast sticks. On the one firewall where this was tried, the firmware started from a fixed clone ahead of the internal drive, and left two removable ones alone. It did start from the Samsung below when that was put first in the firmware's boot order, and went back to the internal drive once the order was changed back. Other firmware can behave differently. `opn-zclone list-drives` shows the word for each attached drive.

| Drive | Says it is | Restart with the clone attached | First full copy |
|---|---|---|---|
| Samsung BAR Plus, 128 GB | removable | started from the internal drive | about 2 minutes |
| Kingston DataTraveler 2.0, 16 GB | removable | started from the internal drive | about 27 minutes |
| Lexar JumpDrive D50E, 128 GB | **fixed** | not tried | under a minute |
| NVMe SSD in a USB enclosure (Realtek RTL9210) | **fixed** | **started from the clone** | not recorded |

The copies were 4 to 6 GiB, made with different versions of the script, so take the times as a rough guide. The same model can change inside from one size or batch to the next: check yours with `list-drives`, then restart once while you are there to watch.

If you have tried another drive, please [open an issue](https://github.com/RedBearAK/OPN-Zclone/issues) with its model and size, the word `list-drives` shows, and which drive the firewall started from.

## Bundles

A bundle holds the whole system as files. There is no ZFS pool on the drive, so it can stay plugged in.

Format a drive as a bundle store (this erases it), then make a bundle:

```
opn-zclone create-store
opn-zclone create-bundle
```

The store is mounted for the run and unmounted afterwards. You can also give a folder on an NFS mount or on another pool instead of using a store drive.

| To do this | Run |
|---|---|
| List the bundles | `opn-zclone list-bundles` |
| Keep the newest 5 of each system | `opn-zclone set-keep 5` |
| Encrypt with a passphrase | `opn-zclone create-bundle --encrypt` |
| Encrypt to an `age` key, for unattended runs | `opn-zclone create-bundle --recipient AGEKEY` |
| Delete older bundles when space runs out | `opn-zclone create-bundle --auto-prune` |

> [!WARNING]
> **An unencrypted bundle contains every secret the firewall has:** the configuration, VPN keys, certificates and password hashes. Only root can read it on the firewall, but anyone who holds the drive can. Even with encryption, the `manifest` file stays readable and shows the host name and serial numbers.

### Restoring a bundle

> [!NOTE]
> Restoring has been tested on a real firewall, where the restored drive matched the running system. Starting from a restored drive has been tested in a virtual machine.

On a running OPNsense system with `opn-zclone` installed, with the store and the new drive plugged in:

```
opn-zclone restore-bundle
```

You choose the bundle, then the drive. The checksums are verified before the drive is erased. At the end, as with `rescue`, the whole pool is read back from the drive and its boot files are compared with the bundle. It says `MATCH`; if it says `DIFFERENT` or `FAILED`, do not rely on that drive. For a bundle encrypted with a passphrase, the passphrase is asked for after that; if you mistype it, run the restore again. Each bundle also carries a copy of the script and a `README.txt` with the steps for doing it by hand.

### When the firewall's drive has died and you only have a bundle store

`rescue` puts a bundle onto a new internal drive from OPNsense's own installer stick. It needs no network, no second computer and no clone.

> [!IMPORTANT]
> **Do this once, while the firewall still works:** run `opn-zclone create-bundle` with version 20261215.6 or newer. That puts a copy of the script at the top of the store, and a copy of `age` too when the bundle is encrypted. A store that only has bundles from older versions lacks it. Keep an installer stick with the store: the "serial" or "vga" image from [opnsense.org](https://opnsense.org/download/), of the same release as the bundle or newer.

When the drive has died:

1. Put the new drive in, plug in the installer stick and the store, and start the firewall from the stick.
2. Log in as `root` with the password `opnsense`, and choose `8` (Shell).
3. Type these two lines:

   ```
   mount -o ro /dev/gpt/zclone-store /mnt
   sh /mnt/opn-zclone rescue
   ```

4. Choose the bundle, then the drive. The installer stick, the store and any drive in use are never offered, and the list says why each was left out.
5. Read what it shows and type what it asks for. A drive that still holds a system takes two answers: the drive's name, then `zroot`.
6. Wait for `MATCH`. The whole pool has then been read back, and its boot files compared with the bundle. If it says `DIFFERENT` or `FAILED`, do not rely on that drive.
7. Type `shutdown -p now`, remove the stick and the store, and start the firewall. It comes up as a normal installation with the bundle's settings.

A bundle encrypted with a passphrase asks for it twice: once as a test before anything is erased, and again for the copy. A bundle encrypted to a key needs `--identity FILE` at the end of the second line, with the key file on another stick. Mount that stick first, on a folder you make under `/tmp`; the rest of the installer system is read-only.

> [!WARNING]
> **If the old drive is still in the firewall,** do not start with it attached. In a test, the firewall then ran the old drive's system, although it was started from the restored drive. `rescue` names such a drive before it begins and again at the end. Disconnect it, switch it off in the BIOS, or clear it with the command that `rescue` prints, in the same shell, before you shut down. For an old built-in drive named `nda0`, that is `sh /mnt/opn-zclone clear-drive nda0`.

> [!IMPORTANT]
> **If the new firewall is a different machine,** check which network port is LAN and which is WAN before you connect the cables. OPNsense remembers ports by name, and the same name can be another socket on another board.

`rescue` has been tested in a virtual machine, not yet on a real firewall.

### From the cron page

Add a job under **System > Settings > Cron** with the command "opn-zclone: bundle to the store drive". To try it first in the shell: `configctl zclone bundle`. It uses `--auto-prune`, which deletes the oldest bundles of this system when the store is full. The newest one is kept.

### Several firewalls, one store

Bundles are grouped by the system's host UUID, and pruning only touches the group of the system it runs on. That UUID can come from the board's firmware, and some boards ship with the same placeholder. If two of your systems show the same group in `list-bundles`, give one of them its own with `--group NAME` on every run.

## All commands

```
opn-zclone help
opn-zclone status
```

`opn-zclone` alone, or `opn-zclone help`, shows one screen of commands grouped by task: Clones, Bundles, Store drive, Any drive, Drive has died, and This program. `opn-zclone help COMMAND` (or `COMMAND --help`) explains one command: what it does, its options, what it erases and an example. `opn-zclone help all` prints everything. `status` shows the list of clones, the last runs, and whether the guard is installed.

The command names used up to version 20261215.6 (`register-clone`, `run-clone` or `run`, `unregister-clone`, `init-store`, `make-primary`, `unmount-store`, `wipe-store` and `restore-bundle --stock`) still work. `wipe-store` and `--wipe` used to clear only the partition table and labels; they now overwrite the whole drive, which takes much longer.

## Remove

opn-zclone has no uninstall command. As root, in the shell:

1. Forget each clone drive. This removes the snapshots kept on the firewall for it, which would otherwise go on using space. The drive does not have to be plugged in:

   ```
   opn-zclone forget-clone
   ```

   To erase a clone drive at the same time, plug it in and add `--wipe`, which overwrites all of it with zeros, or `--clear`, which only clears it for reuse.

2. Remove the boot guard, while the command is still there:

   ```
   opn-zclone remove-guard
   ```

3. Delete the cron job in System > Settings > Cron, if you made one.

4. Remove the command and the cron action, and let the firewall's background service (configd) forget the action:

   ```
   rm /usr/local/sbin/opn-zclone /usr/local/opnsense/service/conf/actions.d/actions_zclone.conf
   ```

   ```
   service configd restart
   ```

5. Remove the records opn-zclone keeps (the list of clones, the log, the version kept for `--undo`):

   ```
   rm -r /var/db/zclone
   ```

Unless you add `--wipe` or `--clear`, your clone drives and your bundle store are not touched by any of this. A clone drive stays bootable; a bundle store keeps its bundles.

## Running the tests

The tests are in the `tests` folder. They run the script itself in a shell, against stand-ins for the FreeBSD tools it calls (`zfs`, `zpool`, `gpart`, `diskinfo` and the rest). The stand-ins answer from files in a temporary folder, so no drive is touched and no root is needed.

They need Python 3, with nothing beyond its standard library, and a POSIX sh: dash when it is installed, `/bin/sh` otherwise. Install dash for a full run: where `/bin/sh` is bash, two tests of a check that is interrupted fail. Some stand-ins use the GNU forms of `stat`, `sed` and `date`, so the tests run on Linux, not on FreeBSD or macOS.

From the top of the repository:

```
python3 -m unittest discover -s tests
```

## Names

The script was called `zclone` before it was published, and the things it creates still are: drive labels start with `zclone-`, bundles are in `zclone-bundles`, and its records are in `/var/db/zclone`. It has no connection with other projects called zclone.

## Sponsor / Donate

A tool like this takes a lot of time to get right: it runs as root, it erases drives, and a copy that only looks good is worse than none. If OPN-Zclone saved your firewall, or just lets you sleep better, and you would like me to keep maintaining and improving it, you can throw some money at me on one of these platforms:

<a href="https://www.buymeacoffee.com/RedBearAK"><img src="https://img.buymeacoffee.com/button-api/?text=Buy%20me%20a%20coffee&emoji=&slug=RedBearAK&button_colour=865e3c&font_colour=ffffff&font_family=Bree&outline_colour=ffffff&coffee_colour=FFDD00" /></a>

https://buymeacoffee.com/RedBearAK

[![ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/G2G34VVZW)

https://ko-fi.com/RedBearAK

## License

GPL-3.0-or-later. See [LICENSE](LICENSE).
