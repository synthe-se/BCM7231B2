# AirTies AIR 7310T: custom firmware

Modern custom Linux for the AirTies AIR 7310T set-top box (Broadcom BCM7231B2),
replacing the stock Wyplay firmware. Mainline kernel, fully static userland,
Makefile-driven build, SSH-based iteration. Its jobs: an off-site **backup
target**, a SATA disk and chrooted SFTP accounts reached through a subnet route
on a tailnet node of the LAN (see [Backup target](#backup-target)), and the
house's **[Maison](https://github.com/synthe-se/maison)** server (see [Maison role](#maison-role)).

## Current stack

No distribution: the kernel, BusyBox and a handful of static daemons, built from source.

| Component | Version |
|-----------|---------|
| Kernel | Linux 7.4.x mainline, flashed as self-decompressing `vmlinuz` (ZBOOT; the raw vmlinux outgrew the 7 MB mtd4 when a WiFi stack was in) |
| Init, shell, tools | BusyBox 1.38.x (static, ash; `init` supervises sshd, crond and ntpd) |
| SSH | OpenSSH 10.x, built without OpenSSL (Ed25519 keys only; ChaCha20-Poly1305, post-quantum mlkem/sntrup KEX), seccomp pre-auth sandbox. Port 22: root, key only. Port 2222: the chrooted SFTP-only backup accounts |
| Disk tools | e2fsprogs 1.47.x (`mke2fs`, `e2fsck`, `tune2fs`), smartmontools 7.x (`smartctl`) |
| Rust | `scripts/rust-build.sh`: static MIPS32 R1 programs (nightly build-std, a custom target spec); `make maison` builds maison's backend from `MAISON_DIR` (default `../maison`) |
| Flash tools | mtd-utils on the box (it reflashes itself) |

All binaries are **statically linked** (musl, MIPS32 R1): the rootfs has no
shared libraries. Versions are pinned in the `Makefile`.

## Hardware

| Component | Detail |
|-----------|--------|
| **SoC** | Broadcom BCM7231B2, dual-core BMIPS4380 @ 594 MHz |
| **ISA** | MIPS32 Release 1 ONLY (R2 binaries crash with "Illegal instruction") |
| **RAM** | 2×256 MB (~500 MB usable) |
| **Flash** | 128 MB NAND (Toshiba TC58NVG0S3E), brcmnand-v5.0 controller |
| **Ethernet** | bcmgenet (GENET v2.9), internal 100 Mbps PHY |
| **SATA** | strict-ahci, 2 ports on the controller, one drive bay (2.5" fits). The link fails 8b/10b decoding at 6 and 3 Gbps (BadCRC, Dispar): forced to 1.5 Gbps (`libata.force` in the DTS bootargs) |
| **USB** | 2× EHCI + 2× OHCI |
| **UART** | 3× ns16550a, console on ttyS0 115200 8N1 |
| **Bootloader** | CFE v3.11 (boots raw ELF from NAND) |
| **Tuners** | 2× MxL101SF DVB-T into the XPT transport processor (driver: `make kernel DVB=1`) |
| No PCIe, no SD/MMC slot. | |

## Flash map (128 MB NAND)

```
Partition   Offset       Size    MTD    Notes
CFE         0x00000000   2 MB    mtd0   Bootloader (read-only)
ENV         0x00200000   1 MB    mtd1   CFE environment
ConfigFS    0x00300000   6 MB    mtd2   UBI: UBIFS /config (persistent overlays)
Reserve     0x00900000   10 MB   mtd3   Vendor data, left as is
Kernel      0x01300000   7 MB    mtd4   vmlinuz (self-decompressing ELF, max 7 MB)
RootFS      0x01a00000   70 MB   mtd5   UBI: UBIFS rootfs (volume "rootfs")
Recovery    0x06000000   28 MB   mtd6   UBI: UBIFS /opt (Maison role; held the vendor's recovery)
```

## Build

Everything runs through the top-level `Makefile` (`make help` for the list).
One Docker image (`airties-builder`) bakes the Bootlin `mips32el--musl`
toolchain; the kernel source tree persists in a Docker volume so rebuilds are
incremental (~1.5 min); source tarballs are cached in `build/dl/`.

```bash
make all            # kernel + rootfs UBI image: everything flashable
make kernel         # -> build_output/vmlinuz        (incremental)
make rootfs         # -> new_rootfs/                 (rootfs/ tree + binaries)
make ubi            # -> rootfs.ubifs, rootfs.ubi    (UBIFS rootfs; whole-mtd5 UBI image for CFE)
make busybox openssh mtdutils           # individual pieces
make e2fsprogs smartctl vykar-server     # backup target pieces
make tools                               # DVB userland (dvbzap, tunerd; DVB=1 kernel), not in the image
make maison                              # maison-backend from $(MAISON_DIR) -> build_output/

make kernel KERNEL_VERSION=7.4.1    # build another kernel version
make kernel DVB=1                   # with the DVB-T adapter driver
make kernel-clean                   # drop persistent kernel trees
```

### The rootfs

`rootfs/base/` holds the image's own files as they land on the box: init
scripts (`etc/init.d/rcS`, `rcK`), `inittab`, the link's watch
(`link-watch`), the watchdog's petter (`wdt-pet`), the status banner, the NTP hooks, the DHCP script. `rootfs/backup/`
is added with the backup role (`etc/init.d/backup`, `usr/sbin/disk-health`, `vykar-server-run`, `vykar-window`).
`scripts/mkrootfs.sh` copies both, then adds what depends on the build:
binaries, BusyBox links, accounts, `sshd_config`, keys, firmware version.

Boot: `rcS` mounts, brings up `/config` and its overlays, the network,
syslog, the link's watch and the backup disk; `init` then starts sshd, ntpd and crond
from `inittab` and restarts them if they exit. syslogd and klogd are needed
before `rcS` ends, when `init` starts nothing yet: `/usr/sbin/supervise`
keeps them up instead. Files rewritten at run time
(`resolv.conf`, the banner behind `/etc/issue` and `/etc/motd`) live in RAM,
never in flash.

### Device configuration baked into the rootfs

Personal files under `device/` (all gitignored, `.example` templates committed):

- `device/authorized_keys`: root's SSH keys (see below)
- `device/root-password`: root's password, generated on the first rootfs
  build (24 random characters, 0600); only its SHA-512 hash goes into the
  image. It is for the UART console: SSH takes keys only
- `device/vykar/<host>.pub`: one public key per server backing up to the box;
  each gets the account `vykar-<host>` (see [Backup target](#backup-target)).
  With it `device/vykar/<host>.token`: the server's token on its repository
- `device/vykar-window.pub`: the key of the machine that applies the retention;
  all it can do is open a maintenance window (`vykar-window`).
  No key, no backup role: the image stays a plain STB.

### SSH access

Key only: `device/authorized_keys` (gitignored) is baked into
`/root/.ssh/authorized_keys`. OpenSSH here is built without OpenSSL, so only
its `ssh-ed25519` lines are kept, and the build stops if there is none: an
image never locks you out. The host key (`/etc/ssh/ssh_host_ed25519_key`) is
generated on first boot onto the persistent `/etc` overlay: same identity
across reflashes. Console login (UART): root with `device/root-password`.

## Flash

### Iteration (box already running this firmware)

The box carries its own `flash_erase`/`nandwrite` and UBI tools, no CFE needed.
The targets reach it as `DEVICE` (default `airties`): an SSH host alias, so its
address stays in your `~/.ssh/config`:

```
Host airties
    HostName <the box's LAN address>
    User root
    IdentityFile ~/.ssh/id_ed25519
```

```bash
make ubi flash-rootfs         # rebuild rootfs -> new UBI volume, atomic swap -> reboot
make kernel flash-kernel      # rebuild kernel -> flash mtd4 via SSH -> reboot
make all flash-all            # both, one reboot
make check-overlay            # what the /config overlays hide of the image
make outdated                 # every pinned version against the latest upstream release
make flash-all DEVICE=192.168.2.1          # over the recovery cable
```

The NAND is reached through UBI only (bad blocks, wear levelling, power cuts):
mtd5 holds the rootfs as UBIFS in the UBI volume named `rootfs`, mounted
read-only **by that name** (`ubi.mtd=RootFS root=ubi0:rootfs rootfstype=ubifs`).
A rootfs update writes `rootfs_new`, swaps the names in one atomic `ubirename`
and reboots (a power cut at any point leaves a `rootfs` that boots), and the
next boot drops `rootfs_old`. Never by volume id: a root found by id lost it
in such a swap (panic loop, 2026-10-25). `/config` is UBIFS on mtd2 (UBI
device 1). There is no `mtdblock`.

The images travel with `scp` in SFTP mode (OpenSSH's `internal-sftp`; the
box has no `scp` binary).

`/config` (mtd2) is untouched by both: the `/etc` and `/root` overlays, and
sshd's host key, survive reflashes. The flip side: a file edited once on
the box hides every later version of it flashed with the image.
`make check-overlay` lists the overlays' files, flagging those (`HIDES
IMAGE`); delete one under `/config/overlay/` and reboot to get the image's
back.

### First flash / recovery (via CFE + TFTP)

```bash
make tftp       # stage artifacts in /private/tftpboot, start tftpd, print CFE cmds
make connect    # UART console (picocom, logged to logs/); Ctrl+C during boot -> CFE>
```

Direct Ethernet, Mac must be `192.168.2.2/24` (and macOS Internet Sharing OFF:
it steals 192.168.2.1; the macOS firewall must allow `/usr/libexec/tftpd`,
`make tftp` prints the commands):

```
CFE> ifconfig eth0 -addr=192.168.2.1 -mask=255.255.255.0 -gw=192.168.2.2
CFE> flash 192.168.2.2:rootfs-cfe.ubi nandflash0.rootfs -noheader
CFE> flash 192.168.2.2:vmlinuz nandflash0.kernel -noheader
CFE> boot nandflash0.kernel:
```

Original firmware backups live in `backup/` (`mtd4_backup.bin`,
`mtd5_backup.bin`); flash them the same way to restore stock.

## IPv6 guard

The kernel speaks IPv6 (Matter needs it), so the box takes a global address from the router's
advertisements, which only the router's own firewall keeps from the internet. `rcS` loads
`/etc/guard.nft` as soon as eth0 is up: from beyond the LAN (anything but `fe80::/10` and
`fc00::/7`), no new TCP connection and no mDNS. Stateless (no conntrack): a SYN without ACK is
dropped, the replies to the box's own connections pass.

## Maison role

The box serves [Maison](https://github.com/synthe-se/maison), the house's dashboard. The image
carries everything but Maison itself and the house's settings:

- **/opt** (UBIFS on mtd6, formatted once by `rcS`): Maison's backend, web app and state,
  pushed by Maison's `./deploy.sh` (same layout as on any host,
  `/opt/maison`), clapier's data (`/opt/clapier`: `overlay/`, `garenne.bin`, `clapier.conf`
  with its arguments for this house). Nothing of the house's is in the image.
- **Services**, from `inittab` (init restarts them), each waiting until its files exist:
  `maison-run` (user `maison`, group `dialout` for the Zigbee dongle), `mosquitto-run` (the
  Meross plugs' TLS broker: an nftables table lets only the plugs' addresses, Maison's
  `plugs.allow`, reach 8883, rebuilt before each start; no table, no broker), `clapier-run`
  (the Nabaztag's server, user `clapier`, port 80: `ip_unprivileged_port_start` is 80).
- **Kept apart from the backups**: Maison serves more clients than anything else here, so it
  runs with `no_new_privs`, 256 MB at most, and goes first when memory runs out. Its
  photos are a fixed-size ext4 image on the backup disk, mounted on `/srv/maison` without
  devices, setuid nor exec by the backup script: it can neither fill that disk nor read it
  (`/srv/backup` is 0711, every repository 0700 to its account). Without the disk, only the
  photos fail.
- `mdev` gives serial adapters to `dialout`; the CA bundle (curl.se's, `CACERT_DATE`) is
  `/etc/ssl/certs/ca-certificates.crt`.
- `maison-status` and `maison-logs [stack|backend|mosquitto|clapier]` (Maison's
  `deploy.sh status` and `logs` call them).

```bash
make maison MAISON_DIR=../maison   # the backend (Maison's deploy.env names it as BACKEND_BUILD)
make clapier CLAPIER_DIR=../clapier
make mosquitto nft cacert          # in the image (make rootfs needs them)
```

Rust programs go through `scripts/rust-build.sh`: nightly `build-std` against a MIPS32 R1
target spec, 64-bit atomics from the toolchain's `libatomic.a`, OpenSSL built here
(`OPENSSL_VERSION`, mosquitto's too), sized for the NAND (`opt-level=s`, fat LTO, stripped).
Each binary is refused if dynamic or if it holds one MIPS32 R2 instruction.

## Device network

`eth0` is the only link: DHCP, its lease kept and renewed by `udhcpc` for as long as the box
runs. Without a lease 6 s into the boot, the recovery address `192.168.2.1` (a direct cable,
CFE's subnet) comes up as the alias `eth0:0`. `link-watch` pings the gateway every minute: 3
minutes without an answer bring the link down and up and ask for a lease again, 8 reboot cleanly
(no lease, no gateway: nothing to restart, `udhcpc` keeps asking). SSH on port 22 (admin), backup SFTP on
port 2222 (backup role only; a second sshd that opens it once the backup
disk is mounted and the chroots exist, so port 22 never waits for the
disk). Nothing else listens.

## CFE reference

| Command | Description |
|---------|-------------|
| `show devices` | List flash devices |
| `printenv` / `setenv -p X Y` | CFE environment |
| `ifconfig eth0 -addr=X -mask=Y -gw=Z` | Configure network |
| `flash <tftp_url> <device> -noheader` | Flash from TFTP |
| `boot nandflash0.kernel:` | Boot kernel from NAND |

## Kernel notes

Config = `bmips_stb_defconfig` + `kernel/config/airties.config` (aggressively
minimal: no modules, no PCI, no debug; bcmgenet, brcmnand + UBI/UBIFS, AHCI,
EHCI/OHCI, ext4, devtmpfs), and `kernel/config/no-dvb.config` unless `DVB=1`.
DTS in `kernel/bcm7231.dtsi` + board file; edit then `make kernel` (the DTS is
re-copied every build).

For the backup target: `CONFIG_SECCOMP_FILTER` (OpenSSH's pre-auth sandbox;
without it the seccomp build of `sshd-auth` drops every connection),
`CONFIG_PREEMPT`, and zram swap (`CONFIG_BLK_DEV` + `CONFIG_ZRAM`, LZ4).

The kernel changes are a patch series in `kernel/patches/` (`git format-patch`
form), applied onto the kernel.org tarball by `scripts/kbuild.sh`; a patch that no
longer applies exactly stops the build. `upstream/` holds the ones written for
mainline, `local/` the board-only ones; `kernel/patches/README.md` has the
status of each and what is left to check before sending any (none is sent):

- **bcm7xxx**: the BCM7231 internal 40nm EPHY (PHY ID 0x600d8690)
- **bcmgenet**: no EEE register access on GENET v1/v2 (a fatal GISB bus error
  at link-up); the PHY polled on v2 (local: no link interrupt reached the MAC)
- **BMIPS**: ZBOOT (self-decompressing `vmlinuz`); the AIR 7310T board
- **RDC**: CFE's splash screen leaves the display running, and its RDC plays lists of register
  writes from RAM around 88 MB at every field. The vendor kernel kept that RAM for the video
  (`bmem`); here it is ordinary memory, so whatever a page there held was written to the SoC's
  registers. The board's quirk stops the RDC before the first page is used (local)
- **brcmstb_gisb**, **libahci**: two spurious boot messages
- the KIR and DVB drivers hooked into the build (local)

Vendor IRQ numbering is L1-bit + 1: subtract 1 when porting IRQs from the
stock 3.3.8 kernel to the DTS (GENET 24/25, SATA 40, USB 68-71).

## Backup target

The box can hold off-site copies of remote servers' backups (written with
[vykar](https://github.com/borgbase/vykar), encrypted client-side: the box
only ever sees ciphertext). Pieces, mostly started by `/etc/init.d/backup`
(backgrounded from `rcS`):

- **Disk**: ext4 labelled `backup`, mounted on `/srv/backup` (`e2fsck -p`
  first; exit code 4 or more leaves it unmounted for a human). `rcK`
  unmounts it before a reboot.
- **Repositories, append-only**: one `vykar-server --append-only` per host
  (`/usr/sbin/vykar-server-run`, kept up by `init`), on 8585 and up in the hosts'
  alphabetical order (`/etc/vykar/servers`), as the user `vykar-store`, which alone
  owns `/srv/backup/store/<host>`. A server adds snapshots; it cannot remove nor
  overwrite any. Measured over WiFi: ~9 MB/s in, 10 MB of memory. Its log:
  `/srv/backup/system/log/vykar-server.log`.
- **Retention**: applied by another machine (mailing-infra's
  `vykar-target-retention`, on the Mac Studio), through
  `ssh -L <port>:127.0.0.1:<port + 100> root@<box> <host>`: its key's forced
  command, `/usr/sbin/vykar-window`, serves that one repository without
  `--append-only`, on the loopback, with a one-time token, until the connection
  ends. It refuses while a backup runs. The state is in RAM: a reboot closes it.
- **Accounts**: `vykar-<host>` per `device/vykar/<host>.pub`, for the reports
  only (free space, `/disk-health`; nothing writable), locked in
  `/srv/backup/vykar-<host>` by OpenSSH (`ChrootDirectory`, `ForceCommand
  internal-sftp -d /repo`, no shell, no forwarding), keys in
  `/etc/ssh/vykar_authorized_keys/<account>` (`restrict`).
- **Clock**: no RTC. `ntpd` runs under `init`; its first sync marks the
  clock set (`/usr/sbin/ntp-event`), which the SMART report waits for (it
  carries its time).
- **Network path**: no tailnet node on the box. A tailnet node of the LAN
  advertises the box's address as a subnet route (`<box LAN address>/32`);
  the servers accept it and reach port 2222 through it.
  WireGuard ends on that node, SFTP stays end to end.
- **SMART**: `/usr/sbin/disk-health` (crond, hourly) drops `smartctl -j` in
  every chroot as `disk-health`, for the servers' monitoring to read over SFTP.
- **Logs**: once the disk is up, syslog goes to
  `/srv/backup/system/log/messages` (5 × 2 MB, `tail` it: `logread` has no
  buffer then), so a hang no longer takes the evidence with it. The backup
  script flags it and stops syslogd; `supervise` starts it again on the disk.
- **Link watch**: `/usr/sbin/link-watch` pings the gateway every minute (see
  [Device network](#device-network)). The hardware watchdog only catches a
  hung kernel, not a dead link.
- **Watchdog on health**: once `rcS` is done, `/usr/sbin/wdt-pet` takes
  `/dev/watchdog` from BusyBox's `watchdog` and pets it only while every
  beat in `/var/run/beat/` is fresh: `link-watch` (each turn) and
  `disk-beat` (a write + fsync on the disk every minute), 5 minutes each.
  A stuck loop or disk write means a hardware reset 60 s later. Killed
  without the magic close, it leaves the watchdog armed, so a hung reboot
  gets reset too. On 2026-11-16 BusyBox's daemon kept petting through a 6 h
  freeze (logging stopped, the WiFi's watch stuck before its reboot, no panic).
  Escape hatch if a beat goes stale at every boot: `touch /etc/wdt-pet.off`
  (persistent overlay) in the minutes after a boot.
- **pstore**: 1 MB of RAM at 128 MB (DT `reserved-memory/ramoops`) keeps the
  kernel log across a watchdog reset or a panic (not a power cut). `rcS`
  mounts `/sys/fs/pstore`; the backup script files it as
  `system/log/pstore-<time>/` and clears it.
- **Logs off the box**: with `/etc/log-collector` (one line, the address of a machine of the
  LAN that stays up), `syslogd` also sends every line there as it is logged (UDP 5514) and
  `flight-rec` one line a second (TCP 5515: interrupt counts per CPU, the disk's queue, memory,
  the age of the beats). `tools/log-collector.py` keeps both, a file a day in
  `~/Library/Logs/airties` (14 days), and when the beats stop, `events.log` says when and what
  still answers from outside (ping, ports 22 and 3033) every 5 s. The freezes (2026-10-25,
  11-16, 12-06 twice, all under disk load) left no kernel message and ended in a power cycle:
  the file on the disk stops a second or two early, pstore is empty. `make log-collector` runs
  the collector on this Mac, `make log-now` points the running box at it without a reboot.
  Found on 2026-12-22: the RDC (see [Kernel notes](#kernel-notes)). Any read that filled the page
  cache ended there within seconds, a plain `cat` included; the lockups in `e2fsck` at boot have
  the same signature.
- **SMART history**: `disk-health` also appends the counters that move
  before a failure (5, 187, 188, 196 to 199) to
  `system/log/smart-history.log`, one line an hour.

### Setting it up

```bash
make e2fsprogs smartctl vykar-server all
make flash-all
# once, on the box: format the disk (destroys it)
ssh root@<box> 'mke2fs -t ext4 -L backup -m 0 -T largefile /dev/sda && reboot'
# on a tailnet node of the LAN: route the box's address (approve it in the
# control server, or auto-approve it in its policy)
tailscale set --advertise-routes=<box LAN address>/32
# on each server: take the route
tailscale set --accept-routes
```

The servers then use `http://<box LAN address>:<port>` with their token, and
read the reports at `sftp://vykar-<host>@<box LAN address>:2222/`, with the
box's `/etc/ssh/ssh_host_ed25519_key.pub` in their `known_hosts`.

### Under sustained load

The first full copies froze the box twice (2026-10-12); what it takes now:

- SATA link forced to 1.5 Gbps (`libata.force`): 6 and 3 Gbps fail 8b/10b
  decoding on this board.
- `CONFIG_PREEMPT` + `rcutree.kthread_prio=10`: rtw88's USB TX work, network
  softirqs and the WireGuard/SSH crypto had starved the RCU kthread for 48 s.
- An RCU stall panics, and a panic reboots: on 2026-10-25 a CPU stuck for
  hours while the watchdog daemon, on the other one, kept petting.
- sshd reaps dropped sessions (`ClientAliveInterval 15`, `ClientAliveCountMax
  4`) and caps connection bursts (`MaxStartups 4:50:10`); clients should use
  one connection and long SFTP timeouts (vykar: `limits.connections: 1`,
  `sftp_timeout: 120`), or they reconnect every few seconds on a busy box.
- 64 MB of zram swap (LZ4) as a memory cushion; dirty data reaches the disk
  within 2 s so logs survive a power cut.

Since 2026-11-21 the box is on Ethernet: the USB WiFi dongle, then the heaviest load, is gone.

### Throughput

About **6 MB/s** end to end from a remote server (measured 2026-10-25),
the box's CPU the limit: raw TCP over the WiFi it then had did ~15 to 20 MB/s, SFTP
(OpenSSH ChaCha20-Poly1305 on a 594 MHz MIPS32) ~10 MB/s on the LAN. When the
box ran its own tailnet node it did 0.7 to 1 MB/s: Tailscale's userspace
wireguard-go (pure-Go ChaCha20-Poly1305, no crypto instructions) took 1.5 of
its 2 cores for 1.1 MB/s, before SSH. WireGuard now ends on the LAN node that
routes the box's address.
