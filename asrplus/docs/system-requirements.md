# ASRPlus system requirements

ASRPlus uses one node as the master. The master polls every member, stores the
network view, serves the dashboard, and runs optional reports and backups.
Members run ASL3 and ASR normally and add only the small ASRPlus agent.

ASR and ASL3 should be installed directly on each machine. A node where ASR
runs in Docker can only be a **member** for now (test stage): install with
`sudo sh install.sh --docker` on the Docker host (ASR's container profile must
exist). It gets status, signed link/unlink, Drop Client, network bans, fleet
updates (queued with ASR's host container updater, which updates ASRPlus on the
host too), the capacity limit, idle
disconnect and exemptions. The capacity limit needs one restart of the node's
Asterisk container when it is turned on and one when it is turned off (about
a minute each; calls on that node drop; the master's "Restart now" button asks
first), and a Compose-managed container whose ASL3 release ASRPlus ships a
module for. Automatic settings backups, the test-restore check and Restore settings also work there: the node
reads and restores the Asterisk and ASR settings folders named in ASR's own Docker profile, keeps its
key on the node, and its archives are interchangeable with a native node's. Not yet on Docker: being a
master, the ASRPlus page, EchoLink logging, full (Restic) backups, bridge controls and the live talker feed. A plain install on a Docker
node still refuses and changes nothing.

These baselines come from read-only measurements of a five-node master, an
x86 member, and a small two-core x86 master. They are planning limits, not a
promise that unrelated bridge or radio software will fit on the same machine.

## Minimum and recommended machines

| Role | Network | Minimum | Recommended |
|---|---|---|---|
| Member | Any supported size | 2 CPU cores, 1 GB RAM, 8 GB storage | Raspberry Pi 3B+ or newer, 2 GB RAM, reliable flash or SSD |
| Master | Up to 5 nodes, no local digital bridges | 2 x86-class cores or 4 Pi 4-class cores, 2 GB RAM, nominal 32 GB SSD/eMMC | 4 modern cores, 4 GB RAM, 32 GB or larger SSD/eMMC |
| Master | 6–20 nodes, or reports/backups used heavily | 4 modern cores, 4 GB RAM, 32 GB SSD | 4–8 cores, 8 GB RAM, 64 GB or larger SSD |
| Master with local DMR/YSF/P25/NXDN bridges | Up to 5 nodes | 4 real x86 cores, 4 GB RAM, 32 GB SSD | 4–8 x86 cores, 8 GB RAM, 64 GB or larger SSD |

Use SSD or eMMC for a master. Reports, logs, and backups create sustained and
burst writes; an inexpensive SD card is a poor master disk.

### Raspberry Pi 3B

A Pi 3B or 3B+ is suitable as a member when it already runs ASL3 reliably. Do
not use its 1 GB model as a multi-node master. A five-node master adds roughly
300 MB of resident ASRPlus processes before Asterisk, Apache/PHP, the operating
system, VPN software, reports, or backup bursts. A Pi 4-class machine with at
least 2 GB is the practical low end for a small master.

## What adds load

1. Asterisk and local digital bridges are normally the largest load. DMR,
   YSF, P25, NXDN and vocoder emulation can cost more CPU than ASRPlus itself.
2. Live updates (on by default) add one persistent feed per member. They can be
   turned off on a small master; ordinary status polling continues, a few seconds late.
   A Docker member keeps two `docker exec` clients open for it, about 30 MB of memory each.
3. Each open dashboard adds Apache/PHP polling work. Close unattended browser
   sessions on a constrained master.
4. Reports and automatic backups add short CPU, compression, and disk-write
   bursts. Schedule them off peak, reduce retention, or leave the optional
   features off on small storage.
5. A larger network adds polling and status work per member. Move the master
   to a larger machine before adding digital bridges or many nodes.

## Setup warning

`sudo asrplus create` checks the machine it is about to make the master. It
warns when it can verify fewer than two logical CPUs, less than 2 GB RAM, or a
root filesystem smaller than the usable size expected from nominal 32 GB
storage. The check is advisory because CPU class and external storage cannot
be judged reliably from those numbers alone.
