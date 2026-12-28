# ASRPlus

ASRPlus lets one ASR node, the master (also called the controller), show and
manage several ASR nodes as one network. The first node you set up is the
master: it reaches out to the others over SSH. No member can log in to it. It is off by default. This folder holds the ASRPlus code that ships inside
ASR releases (assembled by `package/assemble.sh`); it is installed only when an
administrator chooses to, and it updates with the node's signed ASR updates.

Start with the [Operator's Manual](docs/operators-manual.md) and review the
[System requirements](docs/system-requirements.md) before choosing the master.

- `common/asrplus_network.py`: the network definition. It lists which nodes
  form the network and what each one accepts. It replaces the hub names and
  node numbers that were hard-coded in the helpers. A missing or invalid file
  refuses every command.
- `common/`: command signing, native link results, callsign-only client drop.
- `controller/asrplus-control`: authorizes, signs and queues control requests.
  The controller node runs its own commands directly, and each ban reaches
  every node that allows bans.
- `controller/asrplus-remote-endpoint`: the master's side. `--pull-loop`
  (the `asrplus-puller` service) reaches each member over its pinned SSH key
  (one thread per member, host key pinned, ControlMaster), stores its status,
  delivers queued signed commands and the member's signed settings, and records
  the signed acknowledgments. Its older push verbs (member to controller) stay
  for installs set up before the pull model. Optional site extensions load
  only from a root-owned `/opt/asrplus-site/asrplus_site_hooks.py`.
- `common/asrplus_update_status.py`, `common/asrplus_release_check_request.py`:
  update projection helpers used by the endpoint.
- Rolling updates (`common/asrplus_update_manager.py`,
  `controller/asrplus-update-manager`, the dashboard's Updates page and
  `asrplus update ...`): off by default, master only. Each node shows a status light
  (up to date / update available / updating / update failed / not known yet) built
  from data the manager already holds, with no extra remote calls. During a rollout the
  overview also gives each node's `progress` (`step` of `steps`, `label`, `percent`,
  `stopped`, and while it is updating `stepEpoch`/`checkedEpoch`) and the whole
  rollout's `run.progress` (`percent`, `nodes`, `finished`, `skipped`, `failed`,
  `currentNode`). Percent counts finished steps only: sending the update, ASR's own
  updater steps, then the check afterwards. The operator picks which
  nodes take part and their order (master first by default, then the members; the operator can reorder); each member's
  signed `fleetUpdates` setting follows that list and the member enforces it.
  A check is one signed release lookup for the whole network (no package
  download). A rollout pins that release's version and checksum, sends each
  node a signed `asr-update-start`, follows it with `asr-update-observe`, and
  moves on only after the node reports the new ASR version in fresh status for
  a settling period and the package's own updater reported this rollout's ASRPlus result (updated to the version the node now reports, or already current; a failure holds the node); the master
  updates itself the same way. Failures hold the rollout (a retry never passes over a failed ASRPlus update; retry, skip,
  cancel); pause and an optional window stop new nodes starting. Only final releases roll out unless the operator
  chooses to include beta and release candidates (a node installs exactly the release its master pinned). Traffic does
  not hold an update. It refuses to turn on where another update system runs.
  The member side is `common/asrplus_update_executor.py` (checks) and
  `common/asrplus_update_broker_client.py` (hands the pinned release to ASR's
  own updater, which verifies its signature again).
  One node can also be updated by itself (`start` with `nodes`) or taken back one
  ASR version (`rollback` with `node` and the `version` shown); each overview
  node's `updateNow` and `rollback` say whether that is available and why not.
  A rollback is a signed `asr-rollback-start`/`asr-rollback-observe` pinned to
  both versions; the member checks it like an update and runs only ASR's own
  rollback (`common/asrplus_rollback.py`). ASRPlus is never moved back.
- Network bans (`common/asrplus_bans.py`, `setup/asrplus-bans`, the dashboard's
  Bans page): off by default, master only. ASR keeps the ban lists and always
  applies a ban on the node where it is made; ASRPlus never edits a list. While
  sharing is on, ASR's own ban helpers on the master send each ban or unban to
  every node that allows bans, as a signed command. The switch is the master's
  `/etc/asrplus/bans.json` plus each member's signed `banSharing` setting, so
  a member refuses network bans while it is off. The page shows the master's
  current bans (callsigns and AllStar nodes), bans or removes one through
  ASR's helpers, and shows each node's state. The ban helpers themselves ship
  with ASR (not with this package). Networks adopted from an older ASRPlus
  start with sharing off until the operator turns it on.
- Shared DTMF buttons (`common/asrplus_dtmf.py`, `setup/asrplus-dtmf`, the
  dashboard's DTMF buttons page): off by default, master only. The operator
  keeps one list of up to 24 custom DTMF buttons (ASR's Custom Cmd menu, same
  rules as ASR's own editor). With sharing on, the master sends it to every
  member as the signed `sharedDtmf` setting, and every node (the master too)
  writes exactly that list into ASR's settings database (`cfg` rows 12 and 15
  only). Each node keeps its own list aside (root-only file) the first time and
  puts it back when sharing is turned off. A node that never had sharing on is
  never touched. Edits made in ASR on a node stay until the master next saves.
- ASR Assist for the whole network: a dashboard panel for plain typed or spoken
  commands on any node, and one page that can set each node's own ASR Assist.
  See "ASR Assist panel" below.
- Schedule control (`common/asrplus_schedules.py`, `setup/asrplus-schedules`,
  `asrplus-schedules-apply.service`, the dashboard's Schedules page): optional,
  off by default, master only. While on, the master can pause and resume the
  cron schedules, and enable, disable, pause or resume the systemd timers, that
  each node lists, from one page. What may be touched is decided on each node,
  never by the master: the node's root-owned `/etc/asrplus/schedule-control.json`
  lists schedule names (each one plain file directly in `/etc/cron.d`) and timer
  units, set with `asrplus-schedules allow schedule|timer ...` (`suggest` shows
  candidates). The timers that keep a node connected to the master (agent,
  puller, capacity apply, update manager) can never be listed. A pause only
  prefixes each job line with `#asrplus-paused# `; resume removes exactly that
  marker, so nothing is lost. Pausing a timer stops it until the node
  restarts; disabling it also stops it at boot. A pause may carry a length
  (`pause-30`, `-60`, `-240`, `-720`, `-1440` minutes): the node stores the end in
  `/var/lib/asrplus-schedules/until.json` and `asrplus-schedules-resume.timer`,
  enabled only while one is waiting, ends it. The switch is the master's
  `/etc/asrplus/schedules.json` plus each member's signed `scheduleControl`
  setting. A change to a member is one signed `schedule-set` command (the
  request helper never accepts it); the sandboxed agent hands it to a root
  oneshot unit, and the page shows the result in the member's next report.
  The Netoholics Monday net-link crontab entries can be moved to a file in
  `/etc/cron.d` and listed here (site setup, not part of the package).
- Report email (`common/asrplus_report_mail.py`, the Alerts page's Report email
  section, `asrplus-alerts reports on|off|test`): optional, off by default,
  master only, read-only. Rides the alerts timer and the alerts email channels
  (only email carries reports). When on, it emails the recorder's daily report
  after each day ends at the chosen time in the recorder's time zone, and a
  weekly summary on the chosen weekday if wanted. One mail per report; reports
  from before it was turned on are never sent; a failed send is retried every
  15 minutes for two hours, then one note is kept in Recent messages.
- Settings file guard (`common/asrplus_drift.py`, the Alerts page's Settings file
  guard section, `asrplus-alerts drift on|off|accept`): optional, off by default,
  master only, read-only. Watches up to 20 chosen files under /etc or /opt
  (Asterisk and ASR settings are suggested) and alerts through the Alerts
  channels when one changes, is removed, or changes owner or permissions. A file
  is approved as it is when added; "Accept current files" approves the present
  state. It never changes or restores a file.
- Live updates (`common/asrplus_fast.py`, `setup/asrplus-fast`, the Updates
  page's Live updates section): on by default, master only,
  read-only. While on, the puller keeps one extra SSH request open to each member
  (same pinned key, same forced command, `talkers-stream`). The member sends its
  talker list from its own watcher file the moment it changes, plus a one-second
  heartbeat, one feed at a time, ten minutes per connection. The master checks
  each frame (node, order, clock skew), cleans the rows exactly like a status
  request, stamps arrival time itself, and writes `/var/lib/asrplus/fast-talkers/
  <node>.json`, which the dashboard collector already prefers when fresh. Only the
  talker list and, when the set of linked stations or the current talker changes
  (at most twice a second), and up to five times a second on a native member for five seconds
  from the start of a connect or disconnect command, one full status that the master checks and stores like
  a status request, so the connected-stations table follows too. Commands and
  settings keep using signed requests. Commands do not wait for a status request: the
  puller sends each one the moment it is queued, on its own thread per member. On a
  Docker member the watcher follows ASR's talker file through one long `docker exec`
  instead of a new one every two seconds. While the feed is open it also keeps one read-only
  `docker exec` open per container (`ContainerReader`): they answer the few fixed file
  reads and `rpt lstats` a status needs, wait without using the processor, and end with the
  feed. After a connect or disconnect Asterisk is asked ten times a second for up to
  about five seconds, and a status goes out when its answer changes and once a second.
  A status request outside the feed starts all its container reads at once. Limits: one feed per member, a full status at
  most twice a second (built beside the feed, so a slow Asterisk never stalls it),
  frames capped (256 KB talkers, 1 MB status), a stalled feed is dropped after 4 s and
  retried with a growing wait (2 s up to 60 s), and the member ends a feed after ten
  minutes or if its write is stuck. A member can refuse feeds by creating
  `/etc/asrplus/no-fast-feed`. If the feed drops, stalls or is switched off its file is
  removed and the dashboard goes back to status requests; an old talker is never
  shown as live. Nothing on a node is changed, and nothing needs installing on
  members beyond the normal ASRPlus package.
- Network alerts (`common/asrplus_alerts.py`, `setup/asrplus-alerts`,
  `asrplus-alerts.timer`, the dashboard's Alerts page): optional, off by
  default, master only, read-only. Every minute while on, the master reads what
  it already has (members' pushed status, its own status feed, capacity counts,
  idle disconnects) and sends one notice when a problem starts and one when it
  clears: a node not reporting, the master's feed stale, a node at or over a
  percent of its capacity limit (clears 5 points lower), callers refused at the
  limit, an idle disconnect (off by default). Refused and idle notices need a
  baseline and come at most hourly per node. Optional reminders, quiet hours
  (problems still there when they end are sent then) and a test button.
  Channels: email through a relay (always STARTTLS or SSL/TLS, never plain),
  ntfy, Telegram, Discord and Slack-style webhooks, all https only, no
  redirects. Settings and secrets stay in `/etc/asrplus/alerts.json` (0600);
  the page only learns whether a secret is set.
- Network logo and name (`common/asrplus_branding.py`, `setup/asrplus-branding`,
  `web/logo.php`, the Logo & name page under Theme in the menu): optional, off
  by default, master only, never changes a node. The page takes a PNG, JPEG or
  WebP up to 10 MB and shrinks it in the browser to at most 1536 by 512 pixels;
  the helper then accepts only a plain 8-bit PNG within those limits, decodes
  every pixel row and writes a new PNG with no metadata (no SVG, and nothing on
  the node parses JPEG or WebP). While on, every ASRPlus header and the
  dashboard footer show that logo and, if set, that name instead of ASR's logo
  and the network's name. Reset goes back to the ASR logo. Files:
  `/var/lib/asrplus/branding/branding.json` and `logo.png`, root:www-data 0640.
  Sites that keep their own header through a site pack are not changed.
- EchoLink identity logging (optional, off by default): on an ASRPlus node
  with EchoLink, use `sudo asrplus echolink-logging on|off|status`. This local
  administrator switch ships a module-scoped logging service; it does not
  start the native ASR identity sampler or change existing callsign display.
  It requires ASR 8.9 or later with the installed EchoLink session sampler
  and an existing private dedicated Asterisk debug log
  (`/var/log/asterisk/asr-echolink-identity.log`, root-owned mode 0640,
  configured for DEBUG, with normal log rotation). It refuses to enable
  when another logging service owns the feature or the logger cannot be
  verified. Do not use it alongside independently managed EchoLink debug.
  On members the existing ASR session authority must already be working to
  supply verified callsigns. Turning it off stops only the package's logging
  service; it does not remove old logs or turn off native ASR identity display.
- `common/asrplus_policy.py`, `common/asrplus_policy_store.py`: signed per-node
  settings. The master signs a numbered policy per member (HMAC under its own
  command key and a tag no command uses); the member checks identity, signature
  and that the revision only goes up, applies it atomically, keeps the last good
  copy, enforces from verified files only, and reports its revision and hash.
  The dashboard shows a note per node when settings are pending, failed or
  different. Settings come from a fixed registry (`SETTINGS`); every future
  toggle registers there and is enforced on the node, so it keeps working while
  the master is offline. `asrplus policy show|set|rollback|reset` runs on the
  master.
- `member/asrplus-agent --endpoint`: the one command a member's pinned key can
  run (through one exact sudo rule for the locked `asrplus` login). Requests:
  `status`, `command`, `policy` and a one-time `enroll` that delivers the node's
  command key inside the one-hour approval window. Commands and settings need a
  valid signature; the SSH key alone changes nothing.
- `member/asrplus-agent`: one agent for every member node. Config flags
  replace the separate per-site variants: `allowedActions`, `permanentLinks`,
  `pushStatus`, `controlPolling`, `banBroker`, `controlHelper` and an optional
  root-owned `siteHooks` module. Update commands run only once the Update
  Manager helpers are installed; otherwise they fail closed.
- `controller/asrplus-status`: builds the dashboard snapshot
  (`/run/allscan-reimagined/asrplus-status.json`) from every hub's status
  feed. The hub list, names and nodes come from the network definition. An
  optional `/etc/allscan-reimagined/asrplus-dashboard.json` adds the
  controller's own `statusFile`, per-hub feed paths and site options
  (`bridgeDestinations`, `iaxClientContext`, `externalM17`). Unknown keys or
  hubs fail closed. Admission (capacity) telemetry shows only when a
  root-owned `/opt/asrplus-site/asrplus_collector_hooks.py` provides it.
- `common/asrplus_site.py`: the shared, trust-checked site hooks loader.
- `VERSION`, `package/`: the ASRPlus package. A copy rides inside every
  signed ASR release, and ASR's installer runs `install.sh --upgrade` after
  each ASR update, so ASRPlus is updated on every node with its ASR update,
  in the same order. `package/upgrade.py` only updates an ASRPlus this package
  installed (never installs, never touches one set up another way, never
  downgrades), keeps a backup in `/var/backups/asrplus`, checks the new files
  and that running services stay up, and puts the backup back if not. The
  result is in `/var/lib/asrplus/self-update.json`; the dashboard shows each
  node's ASRPlus version and marks a node still waiting for its update.
- Docker members (`common/asrplus_runtime.py`, test stage): `install.sh --docker`
  on the Docker host of an ASR Docker node (ASR's root-owned container profile
  required; never auto-picked) installs host-only and writes
  `/etc/asrplus/runtime.json`. The agent then reaches the containers only
  through fixed tables: allowlisted `asterisk -rx` in the Asterisk container,
  read-only `cat` of fixed ASR files and ASR's own helpers (as `www-data`, like
  ASR's page) in the web container, and fleet updates queued with ASR's host
  container updater. No page or sudo rule in the web container; no container
  gets the Docker socket. After a successful ASR update the container updater
  also runs the release's `install.sh --upgrade` on the host (a transient
  systemd unit, outside the updater's read-only sandbox), so ASRPlus moves with
  ASR and the master's Update Manager can confirm the node; an ASRPlus problem
  never undoes ASR. `--upgrade` also writes the Docker service drop-ins if an
  older install lacks them. Docker masters, the page, EchoLink
  logging, backups and bridge controls refuse plainly or are not wired yet.
- Capacity limit, idle disconnect and exemptions on a Docker member
  (`common/asrplus_capacity_docker.py`): `asrplus-capacityd` runs on the Docker
  host as it does natively. ASRPlus never edits the operator's image or compose
  file. It stages the shipped patched `app_rpt.so` (it must match the
  container's exact ASL3 release and stock hash) under
  `/var/lib/asrplus-capacity-docker/` and writes ONE ASRPlus-owned compose override
  there that mounts the module read-only over the stock one, plus the service's
  socket folder and the idle activity-log folder. `rpt.conf` (the container's
  bind-mounted settings folder, from ASR's profile) gets the one marked
  `capacity_socket` line. The container is recreated once, from the master's
  "Restart now" button (calls on that node drop for about a minute; the limit
  starts as soon as it is back), and once more when the limit is turned off
  (override and line removed, so the stock module in the image runs again).
  Until that last recreate the staged files stay: a plain container restart keeps the
  old mounts, and Asterisk could not start again if their files were gone.
  The service unit runs as a fixed system account `asrplus-capacity` (a dynamic user can
  come out owned by nobody on a runtime folder) with the container's asterisk group number as
  its own group, so its socket is born in that group (mode 0660, never chowned, never world-connectable); the
  service also answers only the allowed container accounts (SO_PEERCRED).
  Refused (nothing changed): another module mount, no single Compose project, no
  Compose plugin, no shipped module for the release. A rebuilt image drops the
  override; a container recreated by hand without it is reported with a restart
  prompt. Idle and exemptions reuse the same service; their Asterisk commands go
  through `docker exec`. Tests: `tests/test_capacity_docker.py`.
- Adopting an existing ASRPlus (`common/asrplus_adopt.py`): for a network
  that already runs its own ASRPlus pieces. `install.sh --side-by-side`
  installs the files and a second page at `/asr/asrplus-next/` and replaces
  nothing. `asrplus adopt scan` (read-only) says what it would adopt, replace
  or leave alone; `adopt apply` imports the node list and keeps the existing
  command keys where they are, snapshots everything left alone and backs up
  whatever it changes in `/var/lib/asrplus-adopt`; `adopt verify` proves
  nothing left alone has changed; `adopt rollback --yes` restores it all. A failed or unverified `adopt apply` undoes itself automatically.
  Features the package cannot run yet are described in an operator profile
  (`--profile`) and are always left alone, so no feature stops on the switch.
  Because pieces left alone are not this package's, an adopted node does not
  self-update with ASR until it is fully on the package.
  The profile's optional `import` block (`common/asrplus_adopt_import.py`)
  says where the network's own capacity limit, exemptions, refusal recording
  (with its pinned hash) and idle tiers live. The scan shows those values;
  apply copies exactly those values into the master's capacity settings and
  each keyed member's signed settings as "held": capacity, refusing and idle
  enforcement stay off, so the network's own system keeps doing the work.
  Every held member gets the master's values: `adopt values` (read-only, run on
  a member) prints that member's own, and `memberValues` in the import block
  names the copies on the master. A difference refuses the apply and names the
  hub and the setting; a member without a copy is reported as not compared.
  Tiers given in stations must convert to a percent exactly, or the import is
  refused. A malformed or changed source refuses the whole apply with a plain
  message and changes nothing; existing ASRPlus capacity files are never
  overwritten; `adopt verify` re-reads the sources and checks the signed
  settings; `adopt rollback --yes` removes it all.
- Capacity limit (optional, off by default; `common/asrplus_capacity*.py`,
  `member/asrplus-capacityd`, `setup/asrplus-capacity`, `capacity/`): caps
  how many stations can connect to each chosen node, checked by app_rpt
  before a link is accepted, so the limit is exact. The master's Capacity
  limit page (or `asrplus-capacity set`) picks the nodes, one limit for the
  network, and refuse-when-full or count only. Members get it as signed
  settings; nodes of the network never use a slot. On a node it installs a
  patched app_rpt built for that exact ASL3 release (`capacity/build-module.sh`;
  the stock module is kept by a dpkg diversion and ASL3 Asterisk is held), a
  hardened admission service, and one marked rpt.conf line. It never restarts
  Asterisk: the page shows "Restart needed" and the operator presses Restart.
  Optional refusal message (off by default, `common/asrplus_capacity_recording.py`):
  the administrator types a message and picks a voice installed on the master,
  or uploads a recording; the master renders one u-law file (15 s at most)
  and every included node gets that same file in its signed settings, checked
  by hash. A refused caller hears it once, then is hung up; established
  stations are never touched. Turning it off removes the file at once (no
  Asterisk restart).
  A node whose app_rpt is not the stock one, or that already has its own
  capacity limit, is refused and left alone; adopt never takes a capacity
  limit over. If the service is down, new stations are refused and connected
  ones stay. A station is refused with a hang-up (a recording comes later).
  `asrplus-capacity off` turns it off on a node whose master is gone.
- Exemptions (`asrplus-capacity exempt ...` or the Capacity limit page): this
  network's own nodes are always exempt from the capacity limit and idle
  disconnect (`capacityExempt` in each node's settings, from the network
  definition). The operator also lists their bridge nodes (always exempt) and an
  optional whitelist (off by default; exempt only while it is on). Whitelist
  entries are scoped per ingress: AllStar node numbers (native and outbound
  links), EchoLink callsigns (EchoLink callers only) and app stations
  (callsigns from the AllStar web/phone apps and IAX accounts; `public`,
  `iaxrpt`, `iax-client`). A station is exempt only for the way it is listed;
  `system-iax` is never exempt. Bridges and the whitelist travel as a separate
  list signed with the master's Ed25519 key (`common/asrplus_exempt_list.py`,
  SSHSIG namespace `asrplus-exemptions-v1`; members pin that key at `finish`
  in `/etc/asrplus/master-signing.pub`; a member that joined earlier takes it
  from its login list only if that file and every folder up to `/` are
  root-owned, not group/other-writable and not symlinks). A member with no
  pinned key works exactly as before: it uses bridges and whitelisted node
  numbers from the HMAC-signed `capacityExempt` (the master still sends that
  form) and shows "Using the older settings check; join again to use the
  signed exemption list." EchoLink and app entries need the signed list. A
  pinned member takes only the network's own nodes (`capacityNetwork`) from
  the HMAC settings and everything else from the signed list. A node refuses a list that is
  unsigned, damaged, signed by another key or older than the last one it
  verified, and keeps its last verified list; with none, it has no extra
  exemptions. Exemptions only ever name stations, so a bad list never admits
  everyone and never locks anyone out: at worst an exempt station uses an
  ordinary slot. The signature is checked when settings are applied, not while
  a caller waits. Idle disconnect never disconnects a whitelisted EchoLink or
  app station (same verified or last-good list). Saving a list that cannot be signed changes nothing. Removing
  an entry revokes it with the next signed revision. EchoLink exemptions are
  qualified by offline behavioral tests (`tests/test_exempt.py`), not yet on a
  live EchoLink node.
- Idle disconnect (optional, off by default; `common/asrplus_idle.py`,
  `asrplus-idle.timer`, the Capacity limit page or `asrplus-capacity idle ...`):
  only on nodes with the capacity limit. Two tiers, each with its own switch
  and thresholds: at or above a percent of the limit (defaults 90 % and 96 %),
  a station that has not transmitted for a set time (defaults 120 and 60
  minutes) may be disconnected; never-transmitted stations first, then the
  longest idle; one at a time within a minimum interval and an hourly cap.
  Modes: off, watch only (shows who would go, never acts) and on. Idle time
  comes from the node's own app_rpt activity log: if the node has none,
  ASRPlus adds a marked log-only `archivedir` block to that node's rpt.conf
  stanza (an Asterisk restart from the page starts it; ASRPlus keeps 15 days).
  Never touched: nodes of this network, outbound links, EchoLink, private
  nodes, a protected list, anyone transmitting, or any station whose activity
  cannot be proved (missing log, Asterisk restarted, identity not matching the
  admission ledger). Any error, an unsynchronized clock, an ASR install or
  `asrplus-capacity idle pause` means no action. A node that already runs its
  own idle disconnect is refused and left alone.
- `tests/`: offline tests using documentation node numbers. The release gate
  runs every `tests/test_*.py`.

The older copies under `scripts/asrplus-*` and `ops/asrplus/` stay in place
until each piece moves over. No site names, addresses or keys belong here:
every key is generated on the node and the network file is local to each
controller.


### Remote bridge control

New member nodes leave remote bridge control **off**. The local operator
can opt in when joining with `sudo asrplus join --node <node> --address <address>
--allow-bridge-control`. The join and approval codes carry the same choice;
the member rejects an approval that changes it. Only an opted-in member
advertises the corresponding master controls and accepts signed bridge
commands. Local bridge operation and ordinary AllStar linking are unaffected.
Network-wide ban sharing remains a separate, default-off setting. Existing
explicitly authorized member configurations remain authorized.

## ASR Assist panel
The dashboard has an "ASR Assist" panel under the Command Center. It
understands plain commands, typed or spoken, for every node of the network.

- `web/assist-network.js`: pure functions. Works out which node a phrase means,
  which node does the connecting, and the steps to take. Touches neither the
  page nor the network.
- `web/assist.js`: the panel. Runs those steps only through the dashboard's own
  `control()`, `bridgeControl()`, Bans and Schedules paths, so each node's
  off-by-default switches, the signed helpers and the live-status checks all
  still apply. It never talks to the network itself. No confirm taps.
- `web/assist.css` and the one mount point `#asr-assist-place` in `index.php`:
  the panel moves by moving that one line.

What it understands:

- Links: "connect 54321 using NODE", "connect 12345 to 54321 using NODE" (NODE
  holds both links), "connect NODE to 54321", "disconnect 54321 from NODE",
  "monitor" and "local monitor". NODE is a node's name or number. With no node
  said, the one picked in the Command Center is used; with none picked it asks.
  A node outside the network is never used to connect.
- More than one node: "connect all nodes to 54321", "disconnect 54321 from all
  nodes", "connect all nodes together". Off by default (ASR Assist page). A node
  that already reaches the target is left alone, so links do not loop. There is
  no "disconnect everything".
- Bridges, only where the node allows bridge controls: "kick W1AW" (add "from
  DMR" when needed), "net mode YSF", "net connect to 12345", "net disconnect";
  add "on NODE". Net Bridge connect and mode are refused for all nodes at once,
  because the same digital talkgroup on several linked nodes makes a loop.
- Bans and schedules, through those pages' own requests and switches: "ban W1AW
  for 1 hour", "unban W1AW", "list schedules", "pause schedule NAME for 1 hour",
  "disable timer NAME".
- Questions, answered from the live page: "who is connected", "who is talking",
  "where is W1AW", "network status", "help".

"Queued" is not success: the panel says a node is connected only after the node
confirmed it. Spoken digits work and node numbers are read digit by digit.
Microphone and read-aloud are in Preferences, per browser, shared with ASR.

### ASR Assist settings
Rules > ASR Assist (`web/assist/`, `setup/asrplus-assist`,
`common/asrplus_assist.py`, `common/asrplus_assist_format.py`), master only:

- On the ASRPlus dashboard: show the panel, and which kinds of command it may
  run. On by default except commands for more than one node. Saved in
  `/var/lib/asrplus/assist/panel.json`; a damaged file turns everything off.
- On the nodes: off by default. Sends one set of settings for each node's own
  ASR Assist (on/off, where answers come from, model, what the model may see) to
  the ticked nodes as the signed `assistSettings` policy setting. Each node
  checks it again, keeps its own settings aside in a root-only file, and gets
  them back when it is unticked or the feature is turned off.
- The cloud API key is never read, sent or changed; it is entered in ASR on each
  node. A member with an older ASRPlus is never sent the setting and shows
  "Needs a newer ASRPlus".

`sudo asrplus-assist show` prints the state and `sudo asrplus-assist off` gives
every node its own settings back.
