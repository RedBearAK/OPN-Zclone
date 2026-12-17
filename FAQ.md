# Frequently asked questions

The [README](README.md) explains how to install and use `opn-zclone`. This page answers common questions about it.

**Something broke**

- [My firewall's drive died. What do I do?](#my-firewalls-drive-died-what-do-i-do)
- [An update broke OPNsense, but the drive is fine. Do I need this tool?](#an-update-broke-opnsense-but-the-drive-is-fine-do-i-need-this-tool)
- [I've been running from my clone by accident. What now?](#ive-been-running-from-my-clone-by-accident-what-now)

**Choosing what to make**

- [Clone or bundle: which do I want?](#clone-or-bundle-which-do-i-want)
- [What can I prepare today?](#what-can-i-prepare-today)
- [How big does the drive have to be?](#how-big-does-the-drive-have-to-be)
- [Can one drive hold both a clone and bundles?](#can-one-drive-hold-both-a-clone-and-bundles)
- [Can I have several clones or stores?](#can-i-have-several-clones-or-stores)
- [Can I start my clone on different hardware?](#can-i-start-my-clone-on-different-hardware)

**Unplugging drives and restarting**

- [Can I unplug the drive as soon as the command finishes?](#can-i-unplug-the-drive-as-soon-as-the-command-finishes)
- [I restarted with a clone attached. Is that a problem?](#i-restarted-with-a-clone-attached-is-that-a-problem)
- [The drive was unplugged, or the power failed, in the middle of a run. What now?](#the-drive-was-unplugged-or-the-power-failed-in-the-middle-of-a-run-what-now)

**Trusting the copy**

- [What does MATCH prove, and what doesn't it prove?](#what-does-match-prove-and-what-doesnt-it-prove)
- [How do I test a clone?](#how-do-i-test-a-clone)
- [Why does it want to rebuild my clone from scratch?](#why-does-it-want-to-rebuild-my-clone-from-scratch)
- [Who can read my passwords and keys on a clone or bundle?](#who-can-read-my-passwords-and-keys-on-a-clone-or-bundle)

**Everyday use**

- [Does the firewall stay online while it is copied?](#does-the-firewall-stay-online-while-it-is-copied)
- [How long does a copy take?](#how-long-does-a-copy-take)
- [How often should I make a copy, and can it be automatic?](#how-often-should-i-make-a-copy-and-can-it-be-automatic)
- [Do I still need a backup of my configuration?](#do-i-still-need-a-backup-of-my-configuration)
- [Can I use it on plain FreeBSD, or with a mirror?](#can-i-use-it-on-plain-freebsd-or-with-a-mirror)
- [Is this like Carbon Copy Cloner?](#is-this-like-carbon-copy-cloner)

## Something broke

### My firewall's drive died. What do I do?

It depends on what you have:

| You have | Do this |
|---|---|
| A clone | Plug it in and choose it in the firmware's boot menu. The firewall is back as it was at the last refresh. Move to a new internal drive when it suits you: [Clones](README.md#clones) in the README |
| A bundle store | Put in a new drive and restore the bundle with an OPNsense installer stick: [the steps](README.md#when-the-firewalls-drive-has-died-and-you-only-have-a-bundle-store) |
| Only a configuration backup | Install OPNsense on a new drive and restore the configuration. This tool can't help there |

### An update broke OPNsense, but the drive is fine. Do I need this tool?

Perhaps not. If you made a snapshot under **System > Snapshots** in OPNsense before the update, start from that snapshot instead. It is on the drive you already use, so it is quicker.

A clone made before the update also works, and it doesn't depend on the internal drive at all. Start from it and the firewall runs as it was at the last refresh.

Refreshing the clone just before an update gives you that way back. Don't refresh it afterwards until you know that the update works.

### I've been running from my clone by accident. What now?

Nothing is lost. The clone is a complete system, and your changes since that start are on it. The internal drive still holds the system as it was before.

To see which drive you are running from, look at the first lines of:

```
opn-zclone list-drives
```

`Source: pool zroot` is normally the internal drive. `Source: pool zclone-` and a name is a clone.

**If you don't need what changed since then:** shut down, unplug the clone, and start the firewall. It runs from the internal drive again, with its older settings.

**If you want to keep the changes,** copy the clone back onto the internal drive:

1. While still running from the clone, run:

   ```
   opn-zclone create-primary
   ```

2. Choose the internal drive. The command shows what is on it. Because it holds a system, you type the drive's name first and then `zroot`. **This erases the old system on it.**
3. Wait for `MATCH`. If it says anything else, keep running from the clone.
4. Shut down, unplug the clone, and start the firewall.

This needs version 20261215.6 or newer on the clone itself, which has the version from its last refresh. Check with `opn-zclone version`, and run `opn-zclone update` if it is older. Older versions refuse to overwrite the old internal drive. On 20261215.6 the command is still called `make-primary`.

## Choosing what to make

### Clone or bundle: which do I want?

A clone if you want to be running again in minutes. A bundle if you want several older copies, or a drive that can stay plugged in. Having both is best.

| | Clone | Bundle |
|---|---|---|
| What it is | A drive the firewall can start from | A folder of files on an ordinary drive |
| When the internal drive dies | Start from it | Restore it to a drive first |
| How many copies | One per drive, the latest | As many as fit |
| Time for the next copy | Short: only what changed is sent | A full copy each time |
| Can stay plugged in | No | Yes |
| Can run from cron | No | Yes |
| Can be encrypted | No | Yes, with `age` |

Either one, unless it is an encrypted bundle, holds [every secret the firewall has](#who-can-read-my-passwords-and-keys-on-a-clone-or-bundle).

### What can I prepare today?

1. Make a clone, and start from it once to see that your firmware can.
2. Make a bundle, and set how many to keep.
3. Keep an OPNsense installer stick with the bundle store, of the same OPNsense release as your newest bundle or newer. With those two you can rebuild the firewall without a network or another computer.
4. If you encrypt your bundles, keep the passphrase or the key file somewhere other than on the firewall.

### How big does the drive have to be?

What counts is the space in use, not the size of the internal drive. A large drive can be copied to a small one.

- **Clone:** at least 12 GiB, with room for the data in use plus 30%, and for swap: 2 GiB on a drive under 32 GiB, 8 GiB on a larger one. `opn-zclone` refuses a drive that is too small before it erases anything.
- **Bundle store:** room for one bundle more than you keep, because a new one is written before an old one is deleted.

To see how much is in use, look under `ALLOC` in:

```
zpool list
```

As an example, here is a real home firewall with six plugins:

| | Size |
|---|---|
| Internal drive | 466 GiB |
| In use | 5.4 GiB |
| Its clone | on a 16 GB USB stick |
| One bundle | 5.3 GiB |
| Five bundles | about 27 GiB, on a 64 GB drive |

Intrusion detection logs, packet captures and many old boot environments are what usually make a system bigger.

### Can one drive hold both a clone and bundles?

No. Each takes over the whole drive. Bundles can also go to a folder on an NFS share or on another ZFS pool instead of a drive of their own.

### Can I have several clones or stores?

Yes. Each clone drive has its own name, and each is refreshed separately. You can keep one at home and one elsewhere, for example.

You can own several bundle stores too, but they all carry the same label, so plug in only one at a time.

### Can I start my clone on different hardware?

Usually, if it is another 64-bit Intel or AMD computer. The same goes for a drive restored from a bundle. The network ports are the main thing to check.

> [!WARNING]
> **LAN and WAN can swap places without any message.**
>
> OPNsense recognizes network ports by name, such as `igc0` and `igc1`, not by their physical position or MAC address. If the other computer has ports with the same names in a different order, your LAN settings end up on the port you thought was WAN. OPNsense won't ask or warn you.
>
> Before you connect anything:
>
> 1. Unplug all network cables, start the computer from the clone, and watch the console. If it says "Default interfaces not found", press a key within 7 seconds (see below).
> 2. Above its menu, the console shows which port name is LAN and which is WAN. Write them down, and choose **8) Shell**.
> 3. Plug a cable from a switch or a computer, not the modem, into one port at a time. After each, type `ifconfig` and the LAN port's name, for example `ifconfig igc0`. When it says `status: active`, you have found LAN. Find WAN in the same way.
> 4. Plug each cable into the port with the right name, the modem last. Nothing in OPNsense has to change.

To give LAN and WAN to other ports instead, use **Interfaces > Assignments** in the web interface. The console's option 1, "Assign interfaces", sets WAN to DHCP, which loses PPPoE or static settings, and removes any other interface you don't enter again.

If a port name in the settings doesn't exist on the new computer, OPNsense doesn't stop and wait for you, as it does when you restore a configuration backup. It gives you 7 seconds to press a key and assign the ports yourself. After that it makes the first port LAN and the second WAN, sets WAN to DHCP, removes the other interfaces from the settings, saves that and carries on. Either way, check the WAN settings afterwards. The clone's earlier settings are still under **System > Configuration > History**.

Don't run the clone and the original on the same network at the same time. They have the same addresses, certificates and VPN identities.

OPNsense's documentation covers the rest: [interfaces](https://docs.opnsense.org/manual/interfaces.html), [configuration backups](https://docs.opnsense.org/manual/backups.html) and [installation](https://docs.opnsense.org/manual/install.html).

## Unplugging drives and restarting

### Can I unplug the drive as soon as the command finishes?

Yes. Every command unmounts what it used before it ends, with one exception: a store you mounted yourself with `mount-store` stays mounted until you run `opn-zclone umount-store`.

| After | Unplug it? | Can it stay attached through a restart? |
|---|---|---|
| `create-clone`, `refresh-clone`, `verify-clone` | Yes, do it right away | No |
| `create-bundle`, `create-store` | If you like | Yes |
| `restore-bundle` (makes a clone) | Yes, unless you are about to start from it | No |
| `create-primary` | Unplug the clone you started from, after shutting down | The new drive stays in |

If a command ends with an error, read its last lines before you unplug anything.

### I restarted with a clone attached. Is that a problem?

With the boot guard installed, normally not. `install` puts it there on OPNsense.

Without it, OPNsense finds the clone's pool when it starts and can mount the clone's folders, such as `/var/log` and `/tmp`, over those of the running system. The guard takes the clone's pool out again early in the startup. To see whether it is installed:

```
opn-zclone status
```

There is a second risk that the guard can't remove: the firmware may choose to start from the clone instead of the internal drive. So unplug clones when the run is done. If you want to leave one attached anyway, some drives are a better choice than others: [Drives for a clone that stays attached](README.md#drives-for-a-clone-that-stays-attached). If it has already happened, see [I've been running from my clone by accident](#ive-been-running-from-my-clone-by-accident-what-now).

### The drive was unplugged, or the power failed, in the middle of a run. What now?

Your running system isn't damaged. It is only read during a copy, apart from a few snapshots and records the tool keeps.

- **A clone:** don't rely on it until a run has finished with `MATCH`. Plug it in and run `opn-zclone refresh-clone` again. It carries on from the last complete copy, or offers to rebuild the clone if it has to. That works for a first copy too. If it doesn't know the drive, the run stopped very early: set the drive up again with `create-clone`.
- **A bundle:** make a new one with `opn-zclone create-bundle`. An unfinished bundle can't be restored by mistake. `opn-zclone list-bundles` shows it separately, with how to delete it, because it still takes up space.
- **A restore:** run it again. The drive can't be used until it has finished.

If a later command says that a clone pool is still imported, run:

```
opn-zclone cleanup-clone
```

If a command hangs because the drive was pulled out while it was in use, restart the firewall with that drive unplugged.

A power failure during `create-bundle` or `create-primary` can also leave a snapshot on the firewall, such as `zroot@bundle-20261215174500`, which goes on using space. Nothing else is wrong with it. `opn-zclone status` lists such snapshots, and the next `create-bundle` or `create-primary` removes them when it starts, unless another run of opn-zclone is active then or the snapshot has a hold.

## Trusting the copy

### What does MATCH prove, and what doesn't it prove?

It proves that the whole clone could be read back from the drive without errors, and that it matches the snapshot it was made from: the same datasets with the same snapshot in each, and the same OPNsense version, settings and boot files. For the files of the system itself, it also compares the name, type, permissions, owner, size and time of each one, apart from the few files a clone needs of its own. ZFS checks the contents with its own checksums as they are read back.

It doesn't prove that your computer's firmware can start from that drive. Only starting from it shows that.

### How do I test a clone?

Choose a time when the network can be down for some minutes.

1. Shut down the firewall, plug in the clone, and choose it in the firmware's boot menu.
2. Check which drive it runs from with `opn-zclone list-drives`. The first line should say `Source: pool zclone-` and the clone's name.
3. Check that your network works.
4. Shut down, unplug the clone, and start the firewall as usual.

Anything that changes while it runs from the clone stays on the clone. The next `opn-zclone refresh-clone` puts it back in step with the firewall.

### Why does it want to rebuild my clone from scratch?

Because the clone and the firewall no longer have a snapshot in common, so there is nothing to send only the changes from. This happens with a drive made by `restore-bundle`, or when the snapshots were deleted on the firewall.

A rebuild erases the clone and makes a full copy, and the drive can't be started from until that is done. You are asked first. If it is your only copy, make a bundle before you agree.

### Who can read my passwords and keys on a clone or bundle?

Anyone who gets hold of it, unless it is an encrypted bundle.

> [!WARNING]
> A clone, or a bundle that isn't encrypted, contains all the same secrets as the firewall it was made from: the configuration, passwords and password hashes, VPN keys and certificates. Keep it where you would keep a key to your house.
>
> Before you give the drive away or throw it out, overwrite it with `opn-zclone wipe-drive` (`forget-clone --wipe` for a clone), or destroy it. That writes zeros over every sector and stops ordinary recovery. USB sticks and SSDs keep spare areas that no overwrite reaches: for complete certainty, destroy the drive, or encrypt bundles from the start (`create-bundle --encrypt`).
>
> `clear-drive` and `forget-clone --clear` only make a drive ready for reuse, in seconds: the data can still be recovered afterwards.

`opn-zclone` can't encrypt a clone.

It can encrypt a bundle, with `create-bundle --encrypt` or `--recipient`. The bundle's `manifest` file still stays readable and shows the host name and serial numbers.

## Everyday use

### Does the firewall stay online while it is copied?

Yes. The copy is made from a ZFS snapshot while everything keeps running. It uses the drive and some processor time, so a small firewall may feel slower during a long copy.

### How long does a copy take?

Mostly it depends on the drive you copy to. With the 5.4 GiB firewall from the table above:

| | Time |
|---|---|
| Refreshing a clone on a slow USB stick | about 5 minutes, and about 5 more for the check |
| Full copy to an NVMe drive in a USB enclosure | under a minute |

### How often should I make a copy, and can it be automatic?

Refresh a clone before every OPNsense update and after changes you would hate to repeat.

Bundles can be automatic: add the job "opn-zclone: bundle to the store drive" under **System > Settings > Cron**. Once a week is plenty for most home firewalls. Clones are meant to be refreshed by hand, because the drive should be unplugged in between.

### Do I still need a backup of my configuration?

Yes. A configuration backup is tiny, can be kept anywhere, and can be restored on any new OPNsense installation. Download one now and then under **System > Configuration > Backups**. A clone or a bundle brings back the whole system, including plugins, packages and your own files, which a configuration backup doesn't contain.

### Can I use it on plain FreeBSD, or with a mirror?

Plain FreeBSD with a standard ZFS installation has much the same layout, but nobody has tested it there as far as we know. The boot guard and the cron action are for OPNsense only.

A mirrored system can be copied. The clone is then a single drive, not a mirror.

### Is this like Carbon Copy Cloner?

Yes, it's the same idea: a copy of the whole system that you can start from, refreshed by sending only what changed. Here it's for OPNsense, and in a terminal.
