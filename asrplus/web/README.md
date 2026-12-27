# ASRPlus web dashboard

A live page for your own ASRPlus network: one card per hub with its
connections, the current and recent talkers, Connect / Disconnect, and an
AllStarLink network map. It is off until ASRPlus is set up on the node.

Open it at `https://<your node>/asr/asrplus/`.

## Who can use it

Only someone signed in to ASR on that node with an **administrator** account.
Anyone else gets "Sign in needed" and no network data. It uses ASR's own
sign-in, whichever way you sign in to ASR; ASRPlus has no separate login.

Control requests must come from the page itself: the server checks the
browser's Origin against the page's host and requires the
`X-ASRPlus-Requested-With: control` header, so a link or form on another site
cannot run a command.

## Where the files go

Install the files in a folder **outside** ASR's web folder and link it in:

```
/var/www/html/asrplus/            real files (below)
/var/www/html/asr/asrplus  ->  /var/www/html/asrplus   (symbolic link)
```

Why: ASR replaces `/var/www/html/asr` as a whole every time it is installed,
updated or repaired (`scripts/asr-reapply.sh` builds a new folder and swaps it
in). Files copied straight into `/var/www/html/asr/asrplus` are lost then.
ASR's installer keeps exactly this one link, `asr/asrplus ->
/var/www/html/asrplus` (see `allowed_webroot_symlink` in
`scripts/asr-rollback.py`), and puts it back after an update. A repair that
runs `asr-reapply.sh` on its own does not, so the ASRPlus setup tool should
re-create the link if it is missing. The page must stay under `/asr/`,
because ASR's sign-in cookie is only sent to `/asr/` pages.

| File | Goes to | Mode |
|---|---|---|
| `index.php`, `api.php`, `asrplus-common.php`, `network-graph.php`, `node-info.php`, `asrplus.js`, `assist.js`, `assist-network.js`, `assist.css`, `asrplus.css` | `/var/www/html/asrplus/` | 0644 root:root |
| `assist/index.php`, `assist/api.php`, `assist/assist-settings.js` (Rules > ASR Assist) | `/var/www/html/asrplus/assist/` | 0644 root:root |
| `reports/index.php`, `reports/api.php`, `reports/export.php`, `reports/reports-common.php`, `reports/reports.js`, `reports/reports.css` | `/var/www/html/asrplus/reports/` | 0644 root:root |
| `asrplus-web.sudoers` | `/etc/sudoers.d/asrplus-web` (check with `visudo -cf` first) | 0440 root:root |
| `README.md` | not installed | |

## Pages and menu

The menu (`asrplus-shell.php`) lists Dashboard, ASR Assist and Nodes (each
shown only when its page is installed), Reports, Who can connect (`capacity/`
Station limit, `idle/`, `exempt/`, `bans/`), Shared with every node (`dtmf/`,
`favorites/`, `schedules/`, `fast/`), Alerts & email (`alerts/`), Updates &
backups (`updates/`, `settings-backups/`) and Appearance (themes, `branding/`,
Preferences). `capacity/`, `idle/` and `exempt/` share `capacity/capacity.js`
and `capacity/api.php`; each save sends only its own page's settings. Old
`#anchor` addresses that moved are redirected by `shell.js`.

`nodes/` (master) and `join/` (a node that is not set up) both call
`nodes/api.php`, which passes one request to the root helper
`asrplus-nodes --web` through one sudo rule. The helper keeps waiting join
requests in `/var/lib/asrplus/nodes-requests.json` (root only, no codes) and a
list of used-code hashes. `nodes/` sends a node that is not set up to `join/`.

## What it reads and runs

| What | Path | Notes |
|---|---|---|
| ASR | `/var/www/html/asr/include/common.php` | ASR must be installed. |
| Network file | `/etc/allscan-reimagined/asrplus-network.json` | Hub ids, names and nodes. Missing means "not set up". Must be readable by the web server (the setup tool writes it 0644). |
| Live status | `/run/allscan-reimagined/asrplus-status.json` | Written by `asrplus-status`. Older than 10 seconds is shown as out of date. |
| Control | `sudo -n /usr/local/sbin/asrplus-control` | JSON on stdin: `{hub, action, node, permanent, actor}`. |
| ASR Assist settings | `sudo -n /usr/local/sbin/asrplus-assist --web` | JSON on stdin. The panel's own switches are read from `/var/lib/asrplus/assist/panel.json` (0640 root:www-data). |
| Report database | `/var/lib/asrplus/reports/analytics.sqlite3` | Written by `asrplus-report-recorder`; 0640 root:www-data. Opened read-only. Missing means no report yet. |
| Today so far | `/var/lib/asrplus/reports/live-report.json` | Rewritten by the recorder every 30 seconds. |
| Activity log | `/var/lib/asrplus/activity/activity.jsonl` (+ `.1`) | Written by the control, bans, updates, rules and alerts helpers (root) after each button press; 0640 root:www-data. About 1 MiB per file, two files kept. |
| Map lookups | `https://stats.allstarlink.org/api/stats/<node>` | Public data only, cached 5 minutes, at most 12 lookups a minute. Cache in `/var/cache/asrplus-web` when the web server can write there, else its temp folder. |

Hub names come from each hub's `label` and the page title from the network
`name` in the network file. Nothing about any particular network is built in.

## What this build can do

- Connect and Disconnect (and Perm connect where the network file allows it).
- Drop a web/IaxRpt client from a hub, where the hub allows `drop-client`.
- Each hub's `actions` and `permanentLinks` in the network file turn these on
  or off per hub; `asrplus-control` enforces the same rules.

- ASR Assist: the same actions, typed or spoken in plain words, for any node.
- Bans, shared Favorites, DTMF buttons, bridge controls, schedules and updates
  are separate optional features, each off by default. See
  `docs/operators-manual.md`.

## Reports

`https://<your node>/asr/asrplus/reports/` (Menu > Reports on the dashboard).
Same sign-in rule as the dashboard: ASR administrators only; anyone else gets
"Sign in needed" and no data.

- **Today so far**: activity since local midnight, updated every 30 seconds.
- **Daily reports**: one report per day, saved after midnight.
- **Graphs**: by day or by hour, per hub, most active stations, and which
  hours or days were recorded.
- **Station history**: search by callsign or node number.
- **Activity log**: every button pressed on the ASRPlus pages (connect,
  disconnect, drop client, bans, rolling updates, rules, alerts): when, which
  ASR account, what, on which hub, and whether it worked. Reading a page is not
  logged. Same sign-in rule as the rest of Reports.
- **Download**: daily totals or station activity as CSV.

Report days follow the time zone stored with each report (the node's time
zone when the recorder wrote it). Clock times are shown in the browser's time
zone. Until the recorder has finished its first hour, the page says reports
have not started yet.
