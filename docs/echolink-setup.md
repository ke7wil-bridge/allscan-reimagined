# EchoLink setup (#160)

Admins open **Settings → Bridges → Open EchoLink Setup**.

## What it does

- Shows whether the ASL3 EchoLink driver (`chan_echolink.so`) is installed,
  enabled in `modules.conf`, and running.
- Shows the current `echolink.conf` settings. The password is never shown; the
  dialog only says whether one is saved. Leave the password blank to keep it.
- **Install and enable / Save station details** writes `echolink.conf`, sets
  `load = chan_echolink.so` so EchoLink starts after a restart, and loads the
  driver. If the driver does not start, the previous files are restored.
- **Disable EchoLink** unloads the driver and sets `noload`.
- **Restore** puts back any earlier backup. A backup of all three files
  (`echolink.conf`, `modules.conf`, `rpt.conf`) is taken before every change.
  The oldest backup, from before ASR first changed EchoLink, is always kept.
- **Run diagnostics** checks the driver, UDP ports, the directory server and
  whether the node is listed in the EchoLink directory.

Reloading the EchoLink driver drops active EchoLink connections, so the dialog
asks first. AllStar links stay up.

## Audio gain

| Control | ASL3 setting | Direction |
|---|---|---|
| RX | `erxgain` in the node stanza of `rpt.conf` | EchoLink → AllStar |
| TX | `etxgain` in the node stanza of `rpt.conf` | AllStar → EchoLink |

Values are in dB, from -20 to +12 in 0.5 dB steps. ASL3 defaults are -3 and +3.
Saving runs `module reload app_rpt.so`, which applies the gain without dropping
links. Above +6 dB the dialog warns that loud audio may clip.

The `gain` setting in `echolink.conf` is antenna gain for the directory
listing, not audio.

## Network

Forward UDP 5198-5199 to the node and allow outbound TCP 5200.

## Security

- The password reaches the root helper (`allscan-reimagined-echolink-setup`)
  only on stdin, never on the command line.
- Status, diagnostics, the audit log (`/var/log/allscan-reimagined/echolink-audit.jsonl`)
  and errors never contain it.
- Backups are root-only (`0700` directory, `0600` files) under
  `/var/lib/allscan-reimagined/echolink-backups`.
- Docker installs work through the ASR host service: ASR edits the Asterisk configuration folder that is mounted
  into the Asterisk container and reloads EchoLink inside that container. Backups and the audit log stay on the
  Docker host. If EchoLink was already set up by hand, ASR shows it as configured, backs it up before the first
  change, and asks before changing it.
