# ASRPlus Operator's Manual

## 1. About ASRPlus

ASRPlus lets an administrator monitor and manage several AllScan Reimagined
(ASR) nodes as one network. One node is the **master**. Every other node is a
**member**.

List servers in this order when planning or recording the network:

1. Master.
2. Members in the order in which they should appear on the dashboard.

The master reads status from each member and sends signed settings or commands
when an administrator asks for them. Members keep running their last verified
settings if the master is temporarily unavailable.

```text
Administrator browser
        |
        v
ASR sign-in on the master
        |
        v
ASRPlus master  ---- locked SSH connection ---->  Member 1
       |          status <---- / ----> command      ASR
       |
       +--------- locked SSH connection -------->  Member 2
                  status <---- / ----> command      ASR
```

The master opens each connection. A member does not log in to the master. ASR
remains the source of truth for node links, talkers, digital bridges,
Favorites, bridge clients, and bridge destinations.

## 2. System requirements

Use the detailed [System requirements](system-requirements.md) when choosing a
machine. The practical baseline is:

| Role | Minimum | Recommended |
|---|---|---|
| Member | 2 CPU cores, 1 GB RAM, 8 GB storage | Pi 3B+ or newer, 2 GB RAM, reliable flash or SSD |
| Master, up to 5 nodes without local digital bridges | 2 x86-class or 4 Pi 4-class cores, 2 GB RAM, nominal 32 GB SSD/eMMC | 4 modern cores, 4 GB RAM, 32 GB or larger SSD/eMMC |
| Master with local digital bridges | 4 real x86 cores, 4 GB RAM, 32 GB SSD | 4–8 x86 cores, 8 GB RAM, 64 GB or larger SSD |

A 1 GB Raspberry Pi 3B is suitable as a member, not as a multi-node master.
Digital bridges and vocoder emulation normally use more CPU than ASRPlus.

Each node also needs:

1. A working ASL3 and ASR installation, installed directly on the machine. A node where ASR runs in Docker can join only as a member (test stage): install with `sudo sh install.sh --docker` on the Docker host. The capacity limit, idle disconnect and exemptions work there too, with one Asterisk container restart (about a minute, you press "Restart now" and are warned first) when the limit is turned on or off. See the system requirements for what works there.
2. Python 3.9 or newer, PHP, systemd, and OpenSSH.
3. A stable node number and address reachable from the master.
4. Correct time synchronization. Signed commands reject excessive clock skew.
5. An ASR administrator account for the web pages.

## 3. Install and create a network

Installing the package turns every optional feature off. It does not create a
network until the setup command is run.

### 3.1 Install the package

On the master first, then on each member:

1. Install ASR and verify its dashboard and local node.
2. Unpack the ASRPlus package delivered with the signed ASR release.
3. Run `sudo ./install.sh` from that package directory.
4. Confirm the installer says ASRPlus is installed and off.
5. Run `sudo asrplus check`.

An installed ASRPlus is updated with the node's later signed ASR updates. The
updater backs up the previous ASRPlus files and restores them automatically if
the package check fails.

### 3.2 Create the master

On the first node:

1. Run:

   ```sh
   sudo asrplus create --node 2000 --name "My Network"
   ```

2. Replace `2000` with the local node number.
3. Read any hardware warning. Setup continues because CPU class and external
   storage cannot be judged from totals alone.
4. Run `sudo asrplus status` and confirm the node is shown as the master.
5. Open `/asr/asrplus/` and sign in with an ASR administrator account.

### 3.3 Join a member

For each member, one at a time:

1. On the member run:

   ```sh
   sudo asrplus join --node 2001 --address 192.168.1.11 --label "Workshop"
   ```

2. Copy the complete join code to the master.
3. On the master run `sudo asrplus approve <join-code>`.
4. Copy the complete approval code back to that member within one hour.
5. On the member run:

   ```sh
   sudo asrplus finish <approval-code> --allow-from 192.168.1.10
   ```

6. Use the master's address in `--allow-from` when a fixed address is
   available. This restricts the member's key to that source.
7. On both machines run `sudo asrplus check`.
8. On the master run `sudo asrplus status`. Confirm the member becomes online.
9. Repeat for the next member.

Remote bridge controls are off for each new member. The member's operator
opts in by adding `--allow-bridge-control` to `sudo asrplus join` on the
member. Only then can the master change that member's Net Bridge mode, connect
or disconnect a bridge, or kick a listed bridge client. The choice travels in
the join and approval codes and is checked on both nodes; joining again
without the option turns it off.

#### Joining from the web pages

The same steps work from the browser, with no terminal. All of it needs an ASR
administrator account.

1. On the new node open ASRPlus. A node that is not set up opens **Join a
   network**. Enter its node number and address, tick the bridge-control box only
   if the master should be allowed to control its bridges, and choose **Make my
   join code**. The page shows the code and a fingerprint.
2. On the master open **Nodes** and paste the code under **Add a node**. It
   waits under **Waiting for your approval** with the same fingerprint.
3. Choose **Approve**. The box shows the node, its address and its fingerprint
   in groups of four. Tick "The new node shows this same fingerprint" only after
   you have read it on the new node's page. The approval code then appears once,
   with the master's own fingerprint beside it.
4. Paste the approval code into step 2 on the new node and choose **Check this
   code**. It shows the network name, the master's node number and the master's
   fingerprint, and changes nothing yet. Tick "The master shows this same
   fingerprint" and choose **Finish joining**. The code must arrive within one
   hour.

If a join code names a node that is already on the network, the waiting request
says it replaces that node. A node the master has removed can leave from its own
Join page with **Leave this network** (the same as `sudo asrplus off --yes`). If the station limit is installed on that node, the page says so and asks first: leaving then also turns the limit off and restarts Asterisk, and it is refused while a station is connected. The **Approve** dialog on the master says when the new node will get the station limit too (it starts after that node's Asterisk restarts). **Remove** stays disabled until the node number is typed.
If a code is refused as expired and you know it is new, check the date and time
on the node.

A join code works once and lasts one hour; an expired, used or damaged code is
refused with a plain reason. Remote bridge control stays off unless the new
node ticked the box. **Remove** on the Nodes page asks you to type the node
number. Every approve, dismiss, remove and join step is written to the activity
log (Reports) with who did it; codes are never logged or stored.

Approving the same member again rotates its command key. Removing a member
revokes its master-side key and status.

### 3.4 Set node order

The Dashboard lists the master first, then the members in the order they were
approved. The update order is separate: a member approved after rolling updates
were turned on is not included until you tick it on the Updates page. Rolling updates default to the master first and then the members in that
order; you can reorder them on the Updates page. The Updates page rolls out final releases only; choose "Include beta and release candidates" to roll out a pre-release, and check the release shown before you start. Never edit generated key or integrity files to change display order.

### 3.5 Adopt an existing network

Use adoption when the nodes already run another ASRPlus layout.

1. Install side by side:

   ```sh
   sudo ./install.sh --side-by-side
   ```

2. Describe site-owned features in the root-owned adoption profile.
3. Run `sudo asrplus adopt scan --profile <profile>`.
4. Review every **adopt**, **replace**, and **leave alone** decision.
5. Run apply only after the scan is correct:

   ```sh
   sudo asrplus adopt apply --node 2000 --name "My Network" \
     --profile <profile> --yes
   ```

6. Run `sudo asrplus adopt verify`.
7. Confirm the old features marked **leave alone** still work unchanged.

If the network already runs its own capacity limit, exemptions, refusal
recording, or idle disconnect, name where each value lives in the adoption
profile (a file and key, or a value you state). The scan shows what it found.
Apply copies those same values into ASRPlus but holds every member: capacity
and idle disconnect stay off or watch-only, so the existing system keeps doing
the work until you move a node over. Rollback removes everything adopt added. If adopt fails part-way, or the node does not check out right afterwards, adopt puts everything back by itself and says so.

Every member receives the master's values, so compare them first. On each
member, copy the same profile over, install side by side, and run
`sudo asrplus adopt values --node 2001 --profile <profile>`. It changes nothing
and prints no keys. Save each result on the master, for example as
`/etc/asrplus/adopt-values/2001.json`, and name it in the profile's import
block: `"memberValues": {"2001": "/etc/asrplus/adopt-values/2001.json"}`. The
scan then says "the same", or names what differs, and apply refuses until the
difference is settled. A member you have not compared is listed as **NOT
COMPARED**. Values you typed into the profile are not read on any node. Keep the
saved results in place: verify reads them again.

Adoption keeps existing command keys, backs up changed files, and leaves
unsupported site features alone. To undo it, use
`sudo asrplus adopt rollback --yes`.

## 4. Dashboard

Open `/asr/asrplus/` on the master and sign in through ASR.

### 4.1 Header and status

The header shows how many hubs are online and the number of user connections.
Internal links between the network's own hubs and configured bridge transports
are not counted as users. A stale or missing feed is shown as unavailable; it
is never presented as live.

### 4.2 Talkers

Talker cards show current and recent transmitters from ASR's authoritative
feed. The hub name says where the station was heard. **TX** means the station
originated on that hub. **RELAY** means that hub is carrying traffic that
originated elsewhere. An unknown identity remains unknown rather than being
guessed from a directory or old event.

### 4.3 Hub cards and connection tables

Each hub card shows:

1. Hub name and node number.
2. Online, stale, TX, relay, or idle state.
3. ASRPlus version and pending settings or backup warnings.
4. Established connections and connections still trying to form.
5. Disconnect or client-drop controls allowed for that hub.

Link buttons follow ASR's own: Connect (both ways), Monitor (listen only),
Local monitor (hear this node's audio only), and a Permanent version of each.
The master sends only the chosen mode; the member picks the matching control
itself.

Use the column headings to sort a desktop table. On a phone, use the Sort
picker. Selecting a node places it in Command Center. A connection command is
not reported as successful until a newer status snapshot confirms the link
change.

### 4.4 Bridge cards

Bridge cards are discovered from each node's ASR configuration. They show the
current destination, bridge state, and current connected-client roster when
ASR has an authoritative roster.

For an installed Net Bridge, administrators can:

1. Select an installed mode.
2. Pick an approved destination or catalog entry.
3. Connect or disconnect. Connecting a card whose mode is not the active Net
   Bridge mode switches the mode first, the same way ASR does.

Administrators can also Kick a listed client on the same bridges where ASR
itself shows Kick: Zello, and standard bridge cards whose ASR Kick adapter is
running. Net Bridge cards have no Kick button.

These remote controls are available only for members whose operator turned on
bridge control when joining.

Each bridge card on a node's own ASR dashboard also keeps **Recent Activity**:
the connects, disconnects and transmissions of the last 24 hours, each with its
time. See the ASR Ops Manual, section 5.

A mode switch plus connect can take up to about two minutes on a slow node.
The page waits for newer ASR bridge status before confirming the requested
result. A queued request is not proof that the digital network accepted it.

### 4.5 Menu

The menu has Dashboard, ASR Assist (when its page is installed), Nodes (when
its page is installed), and the groups below. The page you are on is the
headline; above it the header shows "your network > group". Pages of the same
group are chips under the header; a page that has several sections (Reports,
Alerts & email) shows an "On this page" row instead. Preferences (under
Appearance) controls browser-only display choices. Open ASR returns to the
ordinary ASR dashboard.

[screenshot: ASRPlus menu with all groups open]

| Group | Pages |
| --- | --- |
| Reports | Today so far, Daily reports, Graphs, Station history, Who pressed what (activity log), Download |
| Who can connect | Station limit, Idle disconnect, Always allowed, Bans |
| Shared with every node | Keypad (DTMF) buttons, Shared Favorites, Schedules, Live talker updates |
| Alerts & email | Alerts, Where to send, Report email, Settings change check, Recent messages |
| Updates & backups | Update all nodes, Settings backups |
| Appearance | Theme (five colour themes), Logo & name, Preferences |

Old addresses still work: the old `capacity/#idle-title`, `capacity/#exempt-title`
and `updates/#fast-title` links open the new Idle disconnect, Always allowed and
Live talker updates pages.

Every page needs an ASR administrator account. Every optional feature on these
pages is **off by default** and does nothing until you turn it on. The one
exception is the ASR Assist panel on the dashboard, which is shown until you
hide it (section 4.7).

### 4.6 Reports and the Activity log

**Reports** show what the network recorded: today so far, one report per day,
graphs for a date range, a station search by callsign or node number, and
CSV downloads (daily totals, station activity) that open in any spreadsheet.
Report dates follow the master's time zone. Clock times are shown in your
browser's time zone.

[screenshot: Reports, Today so far]

**Activity log** (Reports > Who pressed what) lists every button pressed on the
ASRPlus pages: which ASR account pressed it, when, which hub or node, and what
happened. The result is one of **done**, **queued** (accepted, not yet
confirmed), **failed**, **refused**, or **uncertain**. Pick a date range, or
type an account, hub or node to narrow the list. The log is not a feature you
switch on: the control helpers write to it after each request. It is kept small:
when the file passes 1 MB it is set aside as an older file, replacing the
previous older file, so about two files' worth is kept. If the page says
the web server cannot read the log, run `sudo asrplus check` on that node.

[screenshot: Activity log with a date range and an account filter]

### 4.7 ASR Assist

The **ASR Assist** panel is under the Command Center. Open it, type what you
want, and press **Send**. Use a node's name or its number.

| Say | What happens |
| --- | --- |
| connect 12345 using *node* | That node connects to 12345. |
| connect 12345 to 54321 using *node* | That node connects to both, which joins them. |
| disconnect 12345 from *node* | That node drops 12345. |
| monitor 12345 using *node* | That node only listens to 12345. |
| connect all nodes to 12345 | Every node connects (turn this on first, below). |
| disconnect 12345 from all nodes | Every node that has 12345 drops it (same switch). |
| kick W1AW on *node* | Removes that station from a bridge. |
| ban W1AW for 1 hour | Network ban, when ban sharing is on. |
| list schedules, pause schedule *name* for 1 hour | Schedules, when schedule control is on. |
| who is connected, who is talking, where is W1AW, network status | Answers from the live page. |

If you do not say a node, the one picked in the Command Center is used. If none
is picked, ASR Assist asks. It acts at once, with no second question.

ASR Assist can do only what the dashboard buttons can do. A node that has a
control turned off still refuses it. It says a node is connected only after that
node confirms it. With "all nodes", a node that already reaches the place you
named is left alone so the audio cannot loop. It never drops every link at once.

To speak instead of typing, open **Menu > Preferences** and turn on **Talk to
ASR Assist**. Your browser may send your speech to its maker (Google or Apple).

[screenshot: ASR Assist panel on the dashboard]

Open **Rules > ASR Assist** to choose what it may do:

1. **On the ASRPlus dashboard** hides the panel or turns off one kind of
   command. **Commands for more than one node at once** is off by default.
2. **On the nodes** is covered in section 5.14.

## 5. Optional features

Every feature in this section is **off by default**. Enable only the features
the network needs, then verify every selected node reports the applied setting.

### 5.1 Capacity limit and refusal message

The capacity limit is **off by default**. It limits ordinary stations on each
selected node before a new link is admitted. The network's own nodes and
configured bridge nodes do not consume a slot.

1. Open **Who can connect > Station limit**.
2. Select the nodes and limit.
3. Choose count-only or enforce.
4. Review the exact app_rpt change shown for each node.
5. Apply the setting.
6. If **Restart needed** appears, use the page's restart action at a safe time.

ASRPlus never restarts Asterisk merely because the limit changed. If the
admission service is unavailable while enforcement is on, new stations are
refused and existing stations stay connected.

The refusal recording is **off by default**. The administrator may type text
and choose an installed voice, or upload a supported recording. ASRPlus makes
one bounded u-law file, distributes it by signed hash, plays it once to a
capacity-refused caller, then hangs up. It is never played for a ban or other
security refusal.

### 5.2 Whitelist and exemptions

Whitelist sharing is **off by default**. Open **Who can connect > Always allowed** to list bridge nodes and optional allowed stations. The network's
own nodes are always exempt.

1. List each bridge node. Bridges are always exempt.
2. Optionally turn the whitelist on and add stations. Each entry applies only
   to the way that station connects: AllStar node numbers, EchoLink callsigns,
   or app and IAX callsigns. A node number does not exempt an EchoLink or app
   caller with the same name.
3. Save and confirm every node reports the new list.

The master signs the list with its own key, and members accept it only when
the signature checks. A damaged, unsigned, or older list is refused and the
member keeps its last verified list, including during a master outage. With no
verified list, a bridge or whitelisted station simply counts as an ordinary
caller. The list can never exempt everyone. Exempt stations are also protected
from idle disconnect.

### 5.3 Idle disconnect

Idle disconnect is **off by default** and requires the capacity engine.

1. Open **Who can connect > Idle disconnect**.
2. Start with **Watch only**.
3. Set the first and second utilization thresholds and idle times.
4. Review the protected nodes, minimum interval, and hourly maximum.
5. Observe candidates before selecting **On**.

ASRPlus never disconnects a network node, configured bridge, outbound link,
EchoLink station, protected node, station currently transmitting, or station
whose activity cannot be proved. A missing log, unsynchronized clock,
maintenance lock, or mismatched ledger stops action. Use
`sudo asrplus-capacity idle pause` for an immediate local pause.

### 5.4 Rolling updates

The Update Manager on the master rolls a signed ASR release out to the nodes one
at a time. Rolling updates are **off by default**.

1. Open **Updates & backups > Update all nodes**.
2. Turn the feature on for the participating nodes.
3. The master is first by default, then the members. Reorder them if you
   need a different rollout order. Each node shows a light: green up to date,
   amber update available or updating, red update failed, grey not known yet.
4. Check for an update. A check does not download or install it.
5. Review the pinned version and checksum.
6. Start the rollout.

[screenshot: Rolling updates, Nodes and order]

Under **When**, choose **Any time** or a daily window (default 3 to 4 PM) in a
time zone you set. A new node only starts inside the window. Traffic never
holds an update: only the node's web page restarts. **Settle each node for**
(1, 2, 5 or 10 minutes) is how long a node must stay healthy before the next
one starts. **Releases** chooses final releases only, or also beta and release
candidates.

`sudo asrplus update show` lists each node's step and percent and the overall
percent. Percent counts finished steps, so a slow node such as a Raspberry Pi can
stay on one number for several minutes while it installs.

Only one node starts at a time. The next node waits for the previous node to
report the new ASR version and healthy ASRPlus status. Pause stops new nodes
from starting. Retry, skip, or cancel a held node only after reading its
result. If ASR updated but ASRPlus did not, retry only checks the node again: it
holds until ASRPlus on that node is repaired (run `sudo ./install.sh --upgrade`
from the release's `payload/asrplus` folder there). You can also skip the node;
its ASRPlus is tried again with the next ASR release. If a node's progress cannot be read
several times in a row, the rollout holds, though the install may still be
running there. Another maintenance owner or update system causes a refusal.

### 5.5 Schedule control

Schedule control is **off by default** and master-only. It controls only cron
files and systemd timers explicitly allowed in each node's root-owned schedule
list.

1. On each node, use the schedule helper to review suggested candidates and
   allow only the required named schedule or timer.
2. Open **Schedules** on the master.
3. Turn schedule control on.
4. Pause or resume a listed cron schedule, or enable, disable, pause, or resume
   a listed timer.

[screenshot: Schedules page with a timed pause]

A pause can last until you resume it, or 30 minutes, 1, 4, 12 or 24 hours. A
timed pause ends by itself on the node, even if the master is off, the node was
restarted, or schedule control has been turned off since. The page shows when it
ends; **Resume** ends it early. A disabled timer cannot be paused for a set time.

ASRPlus does not accept arbitrary unit names or commands. Timers required to
keep the node reachable or to apply updates and capacity settings cannot be
listed.

### 5.6 Network bans

Network ban sharing is **off by default**.

1. Open **Who can connect > Bans**.
2. Turn **Share bans with every node** on and save.
3. Under **Ban a station**, choose **Callsign** or **Node number**, who, how
   long, and (node bans only) an optional reason.
4. Verify each node's state under **Current bans**.

A callsign ban keeps that person off AllStar, EchoLink and your bridges. A node
ban blocks one AllStar node. Nodes of this network cannot be banned. A ban made
on a node is always applied on that node. While sharing is **off**, nothing is
sent to other nodes, and they refuse network bans. Bans already made stay where
they are.

[screenshot: Bans page with a current ban]

ASR owns the actual ban lists. ASRPlus asks ASR's installed helpers to apply or
remove the rule on participating nodes. A member whose signed ban-sharing
setting is off refuses the network ban.

### 5.7 Shared DTMF buttons

Shared DTMF buttons are **off by default**.

1. Open **Shared with every node > Keypad (DTMF) buttons**.
2. Import one node's current ASR buttons if desired.
3. Add, remove, and order up to 24 buttons. A command starts with `*` and
   uses only 0-9, A-D, `*`, `#` and `;`.
4. Turn sharing on and save.

[screenshot: DTMF buttons list]

Each node preserves its own previous list before the first shared list is
applied. Turning sharing off restores that node's saved list. Changes made
locally while sharing is on are replaced by the next master save.

### 5.8 Shared Favorites

Shared Favorites are **off by default**.

1. Open **Shared with every node > Shared Favorites**.
2. Review each node's fingerprint and state: in sync, differs, or offline.
3. When lists differ, open reconciliation.
4. Select the winning entries or choose one complete node list.
5. Review the resulting list and apply it.

ASRPlus compares the expected fingerprint again before writing. It never
silently overwrites a locally changed list. An offline node receives the
approved list after it returns. A node still running an older ASR gets a plain
"needs update" message and stays online. More detail is in
`shared-favorites.md`.

[screenshot: Shared Favorites with one node differing]

### 5.9 Alerts and report email

Alerts are **off by default** and master-only.

1. Open **Alerts & email > Where to send**.
2. Configure at least one supported encrypted email or HTTPS channel.
3. Send a test message.
4. Set thresholds, reminders, and quiet hours.
5. Turn alerts on.

Supported channel types are Email, ntfy, Telegram, Discord, and a Slack-style
webhook. Passwords, tokens and webhook addresses are stored root-only on the
master and never shown again. **Send a test to all** checks every channel that
is on.

[screenshot: Alerts, Where to send]

Optional checks, each with its own switch, cover: a node stops reporting, the
master's status feed goes stale, a node nears its capacity limit, callers are
refused at the limit, an idle station is disconnected, a node's radio software
(app_rpt) is not running, an update failed, a settings backup fails or is
missed, and a problem clears.

ASRPlus sends one notice when a problem begins and one when it clears. Quiet
hours delay notices; they do not discard an active problem.

**Report email** (Alerts & email > Report email) is **off by default**. Turn on
**Email reports**, then choose **Daily report** (sent after each day ends),
**Weekly summary** and its weekday, the time to send, and how many busiest
stations to list (0 to 25). Tick which email channels receive it; with none
ticked it goes to every email channel that is on. **Send a test report** checks
delivery. It never sends reports from before it was turned on, sends each
report once, and retries a failed send for two hours.

[screenshot: Report email settings]

The **settings change check** (formerly the settings file guard) (Alerts & email > **Settings change check**)
is **off by default** and needs Alerts to be on. List up to 20 files, one full
path per line under `/etc` or `/opt`; the page suggests the Asterisk and ASR
configuration files. It checks them about once a minute and sends an alert when
one changes, is removed, or has its owner or permissions changed without your
approval. A file is approved as it is when you add it. It only looks; it never
repairs or restores a file. Use **Accept current files** only after verifying
the change is intended.

[screenshot: Settings change check]

### 5.10 Live talker updates

Live talker updates are **off by default**. Turn them on under
**Shared with every node > Live talker updates** (**Follow talkers as they change**, then Save).
Normally the dashboard learns who is talking each time it asks a node for its
status. When enabled, the master opens one extra read-only feed to each member;
only who is talking and who is linked is sent early, and commands and settings
use the normal requests. The page shows how many nodes are sending live updates
right now. If a feed stalls or ends, ASRPlus deletes
its live cache and returns to ordinary polling. Turn this feature off first on
a constrained master.

### 5.11 Settings backups

Automatic settings backups are **off by default** on every node.

1. Open **Updates & backups > Settings backups**.
2. Enable the required nodes.
3. Set the node-local backup hour and retention from 1 to 30 copies.
4. Verify each node shows a current backup and local timestamp.

These backups contain selected Asterisk, ASR, and ASRPlus settings. They are
encrypted with a node-local key and bound to that machine. They are not full
disk backups, do not include signing or SSH keys, and do not leave the node
unless off-node copies are turned on. Losing the node-local encryption key
loses access to the copies. Keep a separate tested full-system backup.

**Back up now.** Administrators see **Back up settings now** while settings
backups are on. It runs one extra backup right away, then returns to the
schedule. Requests are limited to one every ten minutes.

**Check and restore settings** (administrators only, backups on). The page
shows a light for the last check of the newest copy; **Check newest backup now**
runs it on demand. To restore, select **Restore settings** on a node's row,
choose a copy (a member restores its newest copy the next time it contacts the
master), and confirm once. Before changing anything the node saves an encrypted
safety copy of its current settings. Files are replaced one at a time; if any
step fails, every changed file is put back. Services pick up restored files
when they next reload. A restore never restarts them.

Optional **off-node copies** (off by default) are set on each node's own
Settings backups page: a folder or USB drive under /media, /mnt or /srv, a
Windows/Samba (SMB) or NFS share, an SFTP server, S3-compatible storage (B2,
Wasabi, AWS), or an rclone remote (Google Drive, Dropbox, OneDrive). Network
shares need `cifs-utils` / `nfs-common` and rclone needs a remote you set up
as root; ASRPlus installs neither. Use **Test
destination** after saving. Credentials stay root-only on the node and are
never shown again. A failed copy never affects the local backup. Keep a copy
of the node's backup encryption key somewhere safe. If the copies on the node
are gone, use **Restore from an off-node copy** on that node's page: show the
copies, **Check this copy**, then **Restore settings from this copy**.

Optional **full backups with restic** (off by default, separate section on the
same page) make an encrypted, de-duplicated backup of the whole node once a day
at the hour you choose (node local time) to a folder or drive, a Windows or NFS share, SFTP,
S3-compatible storage or an rclone remote, keeping the most recent, daily and weekly copies you
set. restic (and rclone) are optional tools you install yourself; ASRPlus only
detects them and says "restic is not installed" until they are present. The
repository password is made on the node and kept root-only; keep a copy. A failed
full backup raises the existing backup alert and never affects the local settings
backups. **Back up this node now** runs one full backup on demand.

To restore settings from a full backup, use **Restore settings from a full
backup** on that node's page (shown once a full backup destination is saved
and restic is installed): **Show full backups**, **Check this backup** (changes
nothing and lists which files differ), then **Restore settings from this
backup** and confirm. Only settings files are restored, never the operating
system, keys, logs, or data. A whole-machine restore is done with restic
directly.

### 5.12 Network logo and name

The custom logo and name are **off by default**.

1. Open **Appearance > Logo & name**.
2. Choose a PNG, JPEG, or WebP no larger than 10 MB.
3. Set the display name if it should differ from the network name.
4. Turn branding on.

The browser shrinks the image to header size (at most 512 pixels tall) and the
server writes a new PNG without metadata. A wide logo with a see-through or
dark background works best. SVG is not accepted. Leave the name empty to keep
the network's own name. Only ASRPlus pages change; nodes are never touched.
**Use the ASR logo** resets it.

[screenshot: Logo & name page]

### 5.13 EchoLink identity logging

EchoLink identity logging is **off by default** and local to each node. Use:

```sh
sudo asrplus echolink-logging status
sudo asrplus echolink-logging on
sudo asrplus echolink-logging off
```

Enable it only when ASR's EchoLink session sampler and the private rotated
debug log are installed. Do not run it beside another owner of the same log.

### 5.14 ASR Assist on your nodes

Each node's own ASR page has its own ASR Assist. Setting it from the master is
**off by default**.

1. Open **Rules > ASR Assist** and go to **On the nodes**.
2. Turn on **Set ASR Assist on the nodes ticked below** and tick the nodes.
3. Choose whether it is on, and where answers come from. **Quick answers** is
   free, needs no AI and is enough for node commands.
4. For a model on your own computer, enter an address every ticked node can
   reach. Tick only what the model may see.
5. Press **Save and send**, then wait until each node says **Set from here**.

[screenshot: ASR Assist settings page]

Each node keeps its own settings aside first. Untick a node, or turn this off,
and that node gets them back. Changes made on a ticked node are replaced by the
master's settings. **Needs a newer ASRPlus** means that node must be updated
first; nothing is sent to it.

A cloud model's API key is never sent from the master. Enter it on each node
under **Settings > My Account > ASR Assist settings**.

From a terminal on the master, `sudo asrplus-assist show` prints the state and
`sudo asrplus-assist off` gives every node its own settings back.

## 6. Security model

ASR administrator sign-in protects every ASRPlus page. A read-only or signed-
out user cannot read network status or send a command.

Each member has two independent protections:

1. A pinned SSH host key and a restricted login that can run one forced
   ASRPlus endpoint command only.
2. A unique command key used to sign short-lived commands, settings, and
   acknowledgments.

The member checks its identity, node number, command type, timestamp,
signature, and settings revision. A valid SSH key without a valid signature
cannot change the node. Helpers accept fixed actions and validated values;
callers cannot supply a program path or arbitrary arguments.

Protect these files as root-only secrets:

- `/etc/asrplus/keys/`
- `/etc/asrplus/command.key`
- `/etc/asrplus/master-ssh-key`
- `/etc/asrplus/agent-ssh-key`
- alert channel credentials and node-local backup keys

Do not copy keys into tickets, screenshots, repositories, or chat. Reapprove a
member to rotate its command key after suspected exposure.

## 7. Routine operation

1. Check the Dashboard for offline nodes, stale status, settings drift, and
   backup warnings.
2. Run `sudo asrplus status` on the master when a member is missing.
3. Run `sudo asrplus check` on the affected node.
4. Review Alerts and Updates recent activity before retrying a command.
5. Treat **queued** or **acknowledged** as pending. Wait for confirmed live
   status.
6. Keep the master first in records and, by default, in rolling update order.
7. Test full-system restore separately from ASRPlus settings backups.

## 8. Troubleshooting

### 8.1 Page asks for sign-in

1. Open `/asr/` on the master.
2. Sign in with an ASR administrator account.
3. Return to `/asr/asrplus/`.
4. If access is still refused, verify the ASR account has administrator
   permission.

### 8.2 Member is offline

1. On the master run `sudo asrplus status`.
2. On the member run `sudo asrplus check`.
3. Verify the member's SSH service and clock.
4. Verify the master can reach the member address used during approval.
5. Check that the member still has the restricted master key and command key.
6. Reapprove only if key rotation is intended.

### 8.3 Settings pending, failed, or differ

1. Run `sudo asrplus policy show` on the master.
2. Verify the member is online and its clock is correct.
3. Read the member's refusal message before changing the policy.
4. Use `sudo asrplus policy rollback <node>` to issue the previous settings as
   a new signed revision.
5. Use reset only when the node should return to defaults.

### 8.4 Link or bridge command not confirmed

1. Do not press the action again while the page says pending.
2. Wait for a newer hub or bridge status snapshot.
3. Open ordinary ASR on that node and check the source status there.
4. Check destination permission, installed helper readiness, and digital
   network credentials.
5. Retry only after the earlier request has a final refusal or timeout.

### 8.5 Rolling update is held

1. Open **Updates & backups > Update all nodes** and read **What happened**.
2. Identify whether the node is offline, busy with another maintenance owner,
   missing an approved release, or failed its post-update health check.
3. Correct that condition on the node.
4. Retry that node. Skip it only when the rest of the network may safely run a
   newer version.
5. Cancel when the pinned release should not continue.

### 8.6 Capacity or idle controls refuse to start

1. Run `sudo asrplus-capacity check` on the node.
2. Confirm its ASL3 release has an exact supported module.
3. Confirm another capacity or idle system does not own the node.
4. Apply settings, then perform the explicit Asterisk restart if shown.
5. Keep idle disconnect in Watch only until activity evidence is complete.

### 8.7 Backup warning

1. Open **Settings backups** and read the node-local status.
2. Verify free space, node clock, encryption key, and readable source files.
3. Do not delete older copies to hide a failed new backup.
4. Repair the cause and let the next bounded schedule window retry, or use
   **Back up settings now**.
5. To recover settings after damage, use **Restore settings** (section 5.11).

## 9. Recovery and rollback

### 9.1 ASRPlus package update rollback

The package upgrader keeps its backup under `/var/backups/asrplus` and restores
it automatically when file or service verification fails. Read
`/var/lib/asrplus/self-update.json` for the recorded result before attempting a
manual repair.

### 9.2 Policy rollback

On the master:

```sh
sudo asrplus policy show
sudo asrplus policy rollback <node-or-all>
```

Rollback issues the previous settings as a newer signed revision; it does not
weaken replay protection.

### 9.3 Adopt rollback

Run `sudo asrplus adopt verify` first. To restore the pre-adopt files and units:

```sh
sudo asrplus adopt rollback --yes
```

Verify the legacy services and route after rollback.

### 9.4 Master unavailable

Members keep their last verified policies. Local emergency controls remain:

- `sudo asrplus-capacity idle pause`
- `sudo asrplus-capacity off`
- local ASR controls and service management

Do not create a second master with copied keys. Restore the original master or
build a new network and approve each member again.

## 10. Remove ASRPlus

Remove members first and the master last.

### 10.1 Remove a member

1. On the master run `sudo asrplus remove <node>`.
2. On that member run `sudo asrplus off --yes`.
3. From the unpacked package run `sudo ./install.sh --remove`. This also deletes the old settings files in `/etc/asrplus`, `/etc/asrplus-capacity` and `/etc/asrplus-idle`, so a new network starts clean.
4. Verify ASR and Asterisk still operate normally.

### 10.2 Remove the master

1. Confirm every member has been removed or intentionally moved.
2. Turn off capacity or other local ASRPlus-owned enforcement and complete any
   required Asterisk restart.
3. Run `sudo asrplus off --yes`.
4. Run `sudo ./install.sh --remove`.
5. Verify `/asr/asrplus/` is gone and ordinary `/asr/` still works.

The remover deletes only files and service units proven to belong to this
package. It refuses while ASRPlus is still configured, while adopted state has
not been rolled back, or while the capacity module remains installed.
