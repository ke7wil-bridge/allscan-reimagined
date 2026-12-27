# AllScan Reimagined Ops Manual

A guide for the people who run an AllScan Reimagined (ASR) node. You do not need to know Linux, files, services or network ports. Everything here is done from the dashboard in your web browser. The last section is for administrators who have terminal access and want the exact commands.

The same information is available inside the dashboard at **Menu → Admin → Help & Instructions**. The screenshots here use made-up example data.

## Contents

1. [What ASR is](#1-what-asr-is)
2. [The dashboard](#2-the-dashboard)
3. [The menu](#3-the-menu)
4. [Connecting, disconnecting, kicking and banning](#4-connecting-disconnecting-kicking-and-banning)
5. [Digital bridges](#5-digital-bridges)
6. [Settings](#6-settings)
7. [Signing in, and passkeys](#7-signing-in-and-passkeys)
8. [System Health & Integrity](#8-system-health--integrity)
9. [Updating, backing up and rolling back](#9-updating-backing-up-and-rolling-back)
10. [Lookup and the station map](#10-lookup-and-the-station-map)
11. [EchoLink](#11-echolink)
12. [When something looks wrong](#12-when-something-looks-wrong)
13. [For administrators with terminal access](#13-for-administrators-with-terminal-access)

## 1. What ASR is

ASR is a modern dashboard for an AllStarLink node. It sits next to the original AllScan page. It does not replace it.

- **/asr/** is the Reimagined dashboard.
- **/allscan/** is the original AllScan page. It is left as it was.

Both use the same users, Favorites and node settings. Their sign-ins are separate, so signing in to one does not sign you in to the other.

## 2. The dashboard

![The ASR dashboard on a desktop screen](images/admin-guide/dashboard.png)

From top to bottom:

- **Header.** Your node name, the time, and a colour key: green is idle, red is a station transmitting, amber is audio being relayed. Administrators also see an **Update available** notice here when a new version is ready.
- **Talkers.** The station talking now, and the last five stations heard, each with the time and how long they talked. Use the **Talkers** checkbox to hide or show this area.
- **Command Center.** The list of everything linked to your node, plus the controls to connect and disconnect.
- **Digital Bridge Status.** One card for each digital bridge you have set up (see [section 5](#5-digital-bridges)).

The order of these areas can be changed with the six-dot handle next to each title. Your layout is remembered by that browser only. Another browser or phone starts with the standard layout.

### Phones and tablets

The dashboard fits a phone screen. The main menu is the button with three bars in the top right.

![The dashboard on a phone](images/admin-guide/mobile-dashboard.png)

![The main menu on a phone](images/admin-guide/mobile-menu.png)

### Newer version waiting in your browser

If an old browser tab is still open after the node has been updated, a notice appears at the bottom of the screen saying the tab is running an older version. Choose **Refresh now**. It sits at the bottom so it does not cover your node name.

## 3. The menu

Open **Menu** at the top right. Administrators see these items.

| Item | What it is for |
|---|---|
| Admin | The administrator tools listed below |
| Theme | Pick a colour theme, and **Reduce browser activity** for this browser |
| Resources | Links to helpful AllStar sites |
| Lookup | Look up connected stations (see [section 10](#10-lookup-and-the-station-map)) |
| Support & Feedback | Report a problem, ask a question or suggest a feature |
| Donate to ASR | Optional. Never needed for updates, support or any feature |
| Logout | Sign out of this browser |

![The Admin menu opened](images/admin-guide/admin-menu.png)

**Menu → Admin** contains:

- **My Account**, **Settings**, **Manage Favorites**
- **Help & Instructions**, the in-dashboard version of this guide
- **System Health & Integrity**
- **Update ASR**
- **Node Status**
- **Restart Asterisk** (it asks you to confirm first)
- **Passkeys**, shown when passkey sign-in is switched on

A small yellow or red dot on **Menu** and **Admin** means something needs your attention. It is shown to administrators only. See [section 8](#8-system-health--integrity).

## 4. Connecting, disconnecting, kicking and banning

**Connect to a node.** In the Command Center, type the node number, leave the action on **Connect**, and choose **Go**.

- **Perm** makes the connection permanent.
- **Disc before Conn** disconnects your ordinary AllStar links first, then connects the new one.
- Your choices are remembered by that browser.

**Favorites.** Tick **Favs** to open your Favorites. Click one to copy its node number into the box. Double-click to connect once. **Manage Favorites** (Menu → Admin) lets you reorder, rename, colour and import them.

**Disconnect.** The **Disconnect** button on a row ends that link straight away. It does not ask first. Connect again if you disconnected by mistake.

**Kick.** Kick removes one person's current session from a bridge. They can reconnect. It is also immediate.

**Ban.** Ban stops a callsign from connecting. Open it from a row's **Ban** button, from a bridge client, or from **Manage Kicks & Bans**. You pick how long: 15 minutes, 1 hour, 1 week, 30 days or permanent. **One click on a length applies the ban. There is no second confirmation.** Open **Manage Kicks & Bans** and look at the **Bans** tab to see and remove bans.

Good to know:

- A ban applies to all the places ASR can enforce it, not only the bridge you clicked from. Some places cannot enforce bans. ASR tells you when a ban was only partly applied.
- Some service and test identities cannot be banned.
- Only **Restart Asterisk** still asks you to confirm.

## 5. Digital bridges

A bridge links your AllStar node to a digital mode: DMR, YSF, P25, NXDN, M17, D-Star, Zello, QSO One Beacon and EchoLink-style paths. D-Star needs a USB AMBE stick (such as a DVstick-30 or ThumbDV) plugged into the node; pick **D-Star (USB AMBE stick)** in **+ Add Bridge**. Zello needs your own Zello developer credentials (see below). On a Docker node the **Zello** choice in **+ Add Bridge** stays greyed out until the host has been updated once by an administrator (issue #891); after that it works like any other node. You do not need any bridge to use ASR.

**Zello fields.** *Username*, *Password* and *Channel* belong to a dedicated Zello account for the bridge (never one that is also signed in elsewhere). *Developer Issuer* and *Developer Private Key* come from your developer account on Zello's developer site (developers.zello.com): open your developer credentials, copy the issuer value, and paste the private key as PEM text (it starts with `-----BEGIN PRIVATE KEY-----`). Leave *WebSocket Endpoint* as `wss://zello.io/ws`. ASR keeps the password and key in a private file the web page cannot read and never shows them again. On Docker nodes the Zello bridge runs beside your Asterisk container with no other network access except Zello itself; it comes back by itself after a reboot or when the Asterisk container is recreated. **Remove Zello** in Settings undoes the install.

To add a network to the Net Bridge, choose **DMR**, pick the network (not TGIF; TGIF is on the main Net Bridge), then set **Bridge Type** to **Net Bridge (shared, node 1999)**. The card is named "<network> Net Bridge" and the ESSID box shows 31 to 36. A network added this way never becomes the selected Net mode by itself and does not restart AllStar; pick it on the Net Bridge card when you want it. If the plan says the DMR ID and ESSID are already used on that network's server, type a different ESSID.

![Digital Bridge Status cards](images/admin-guide/bridge-cards.png)

Each card shows:

- **Talking** and **Last Talker**, who is on now and who was last. A blank means ASR has no fresh information. It does not guess.
- **Connected Clients**, the people on that bridge, when the bridge can report them.
- **Recent Activity**, a short history of connects, disconnects and transmissions, each with its time. Rows are kept for 24 hours at most on every bridge card, so no date is shown. Zello and D-Star bridges without a reflector roster show CONN/DISC when the bridge's own AllStar link goes up or down; individual Zello users' connects are not shown. Net Bridge cards work the same way: they show CONN/DISC when the card's own digital link goes up or down, not for individual users.
- **Reconnect** or **Disconnect**, to control the bridge link.

### Standard bridge or Net Bridge

- A **Standard Bridge** stays on one fixed destination, such as one talkgroup or reflector.
- A **Net Bridge** lets operators pick among the modes you installed. Only one mode is active at a time, and it remembers the last destination for each. Do not point a Net Bridge at the same destination that a fixed bridge on your node already carries. That creates an audio loop.
- The Net Bridge Mode box lists full mode names, such as DMR, YSF, P25, NXDN and M17. The Net Bridge card has two Remove buttons (top right and below its header); both remove the whole Net Bridge after you confirm and Save. The list follows the order of your bridge cards on the dashboard (drag a card and the list follows); modes without a card of their own come after. A custom DMR network that points at an ADN server is named ADN. The DMR mode can use any DMR network you have set up, each with its own server and password. Switching modes takes a short while, and the card shows when the new mode is connected. A Standard YSF bridge's reflector is never joined by the Net Bridge. On Docker nodes the same controls work, and managed DMR bridges can be installed, edited and removed from the Admin page. The M17 bridge links itself again after the node reboots. Removing a DMR network other than TGIF needs no TGIF account check; ASR only requires it to be disconnected first.

### Adding a bridge

1. Open **Menu → Admin → Settings**, then **Bridges**, then **+ Add Bridge**.
2. Choose Standard Bridge or Net Bridge, then fill in the fields shown. Each field has a short explanation.
3. Choose **Check Setup**. This only checks and shows a plan. It installs nothing.
4. Choose **Install Bridge** and keep the page open until it finishes. ASR makes a backup first and undoes the change if it fails. The status under the button is amber with a spinner while it runs, green when it succeeds, and red if it fails. After a successful install, Settings reloads at the new bridge card with a confirmation.
5. Reload the dashboard, check the card, then make a short two-way audio test.

### Add another DMR network to the Net Bridge

Shortcut: **+ Add Another DMR Network** on the same page opens this form already set to DMR and Net Bridge, with the first network that has no Net Bridge yet. Or do it by hand:

1. Open **Settings**, then **Bridges**, then **+ Add Bridge**.
2. Set **Bridge** to **DMR**.
3. Set **DMR Network** to the network you want: FreeDMR, DMR+ / IPSC2, System X, AmComm, VKDMR or ADN / Custom.
4. Set **Bridge Type** to **Net Bridge**. It is greyed out while TGIF is the chosen network, because the TGIF Net Bridge already exists. Pick another network first.
5. Pick your **Server** from the list, or choose **Other / enter my own** to type an address.
6. Leave **ESSID** as suggested. The Net Bridge numbers are FreeDMR 31, DMR+ 32, System X 33, AmComm 34, VKDMR 35 and ADN / Custom 36 (TGIF is 01).
7. Choose **Check Setup**, review the plan, then choose **Install Bridge**.
8. To switch the Net Bridge to the new network, pick it in the **Mode** box on the dashboard. Only one Net Bridge mode runs at a time, and the 12 standard bridges stay up.

### DMR networks

Each DMR bridge can use its own network. The choices include TGIF, System X, AmComm, VKDMR, FreeDMR, DMR+ and a custom network. Each bridge keeps its own server address, password and options. Bridges set up on earlier versions that used TGIF are moved over automatically, and a backup is kept.

After updating, check that each DMR bridge shows the right network and connects.

What the form fills in: pick the network, then pick your server from the **Server** list. Each list is the network's own published list (choose **Other / enter my own** to type an address). The server's address, its port (62031, or 55555 for DMR+ and VKDMR) and the network's public password fill in for you, and you can change any of them. A password you typed yourself is never replaced. The form also fills in your DMR ID, your callsign as the network username and Timeslot 2. For DMR+ and VKDMR it fills in the network options `StartRef=4000;RelinkTime=15;UserLink=1;` (also when you add the network to a Net Bridge, and the backend fills them in if they arrive blank), which drop your link to a talkgroup after 15 minutes of silence and return to the default (4000 means unlinked); leave them unless your network's admin says otherwise. You still enter the talkgroup. VKDMR lists its hotspot server (hot.vkdmr.com, port 55555) and fills it in by itself, even if Server / Host is left blank; Custom DMR has no list, so type the address and password your network gave you. TGIF has no shared password: use your own hotspot security key. The **Hotspot ESSID** box is optional. Left blank, a seven-digit DMR ID gets a fixed ESSID for each network, whether or not it is free (TGIF 1, FreeDMR 11, DMR+ 12, System X 13, AmComm 14, VKDMR 15, custom 16). A Net Bridge starts 20 higher (31 to 36) so it never matches a Standard bridge of the same network. Each login to a network needs its own number. Six-digit repeater IDs use no ESSID.

**Keep my talkgroup connected** (FreeDMR and System X only, because those networks document it): tick it to stay joined to the talkgroup you entered even when nobody is talking. The form writes `TS2=<talkgroup>;` into Network Options for you (`TS1=` if you chose timeslot 1). Text you typed in Network Options is never changed. It works the same when you edit an installed card whose Network Options box is empty. AmComm and ADN do not show it because we have not confirmed how they take it.

Where the server lists come from (checked 2026-12-27): FreeDMR, System X (FreeSTAR) and AmComm lists follow each network's own published pages, and ADN's 43 servers match its own site. AmComm's password and the ADN hosts come from the Pi-Star `DMR_Hosts.txt` host file. **The DMR+ list comes from Pi-Star's host file, not from DMR+ itself**, and Pi-Star is a third party. Server lists go out of date, so **Other / enter my own** is always there. TGIF has no published list. VKDMR's hotspot server comes from its own hotspot guide (which points to hot.vkdmr.com) plus the Pi-Star host file for the port and public password. No BrandMeister server is in any list. Each entry names its country or region; a few DMR+ entries do not state one ("Region not stated").

Where to find them:

- TGIF: <https://tgif.network/help.php> (security key), <https://tgif.network/help_centre.php>
- FreeDMR: <https://www.freedmr.uk/index.php/freedmr-hosts/> (every server, port and password)
- System X (FreeSTAR): <https://freestar.network/systemx-dmr/>
- AmComm: <https://wiki.amcomm.network/en/eget-connected>
- VKDMR: <http://hot.vkdmr.com/>; options usually `StartRef=4000;RelinkTime=15;UserLink=1;`
- ADN Systems (choose Custom DMR): <https://adn.systems/?p=268> (Pi-Star), <https://adn.systems/?p=311> (WPSD)
- DMR+: pick a master from the list (taken from the Pi-Star host file); options: <https://freestar.network/?p=6274>

To change a bridge number, edit it on the card and save. Links drop for about a minute and return by themselves.

For TGIF, use the **hotspot security key** from your TGIF account. It is not your TGIF website password. The Net Bridge also needs a TGIF Static TG token for its own hotspot number. The setup form explains where to find each one.

### Replacing a password or key later

Open **Settings → Bridges**, open the DMR bridge and use **DMR / TGIF Security**. Fill in only what changed. A blank field keeps the saved value. Saved secrets are never shown again.

### Deleting a bridge card

ASR removes only what it installed for that bridge. Anything that was already on your node, or that ASR cannot prove it installed, is left alone.

## 6. Settings

Open **Menu → Admin → Settings**. The categories are:

- **My Account.** Your own sign-in details.
- **Settings Home.** An overview.
- **Appearance & Display.** Header title and logo, which stations are shown, and **Low-Power Node Mode** for small computers.
- **Bridges.** Add, edit and remove bridges. Includes **Bridge Diagnostics**.
- **Scheduling.** Timed connections and system timers. See [Scheduling](#scheduling).
- **Lookup & Map.** Optional QRZ details that make the station map more exact.
- **Access & Administration.** Who must sign in, plus **Users** and **Advanced Configuration**.
- **System & Recovery.** Software update, encrypted backup, and rolling back.

Each section has its own **Save** button, and it says what it saves. Updating and rolling back are never started by a Save.

Themes are a per-browser choice (Menu → Theme), not a node setting.

**ASR Assist** (optional, off by default) is under **My Account**. It answers questions about your node using Quick answers or a cloud model. See the [ASR Assist guide](asr-assist-guide.md).

### Scheduling

Open **Menu → Admin → Settings → Scheduling**. Here you can connect, monitor or disconnect a node at a set time, daily or on chosen weekdays. Times use the node's own time zone. Schedules run only while the scheduler is enabled; **Disable Scheduler** keeps them but stops them running.

- **Preview next runs (24 hours)** lists what is due in the next 24 hours, with the time and a countdown. If nothing is due, it says why. It sends nothing to your node.
- **Test now**, on a saved schedule, runs it once right away after you confirm. This is a real command, not a rehearsal. It is not offered for schedules that disconnect everything or disconnect first.

Recent runs and errors are listed on the same page. **System Timers** is for the computer's own timed jobs.

## 7. Signing in, and passkeys

You sign in with your AllScan username and password. Nothing about this has changed.

### Passkeys (optional)

A passkey lets you sign in with Face ID, Touch ID, Windows Hello or a security key instead of typing a password. They are optional and off by default. Your password always keeps working, and it is how you recover if you lose a device.

Passkeys need your node to be reached over **HTTPS** at a proper web address, not a bare number address. Your administrator switches them on (see [section 13](#13-for-administrators-with-terminal-access)). When they are on, you will see **Passkeys** under Menu → Admin, and the sign-in page offers both choices.

To add a passkey:

1. Open **Menu → Admin → Settings → My Account → Manage Passkeys**.
2. Enter your current password and a name for the new passkey, such as "Phone".
3. If you already have a passkey, ASR first asks you to confirm with one you already have. This stops someone who only knows your password from quietly adding their own.
4. Follow your device's prompt to create the new passkey.

If a passkey is added from one browser, your other browsers show a one-time notice titled **New passkey on your account**. It lists the passkey. Choose **Review passkeys** to look at the list. If it was you, choose **I added this**. If it was not you, remove the passkey and change your password right away. Browsers that have never looked before simply record your existing passkeys without a notice.

Removing a passkey needs only your password, so a lost phone can never lock you out.

How long you stay signed in:

- A passkey sign-in lasts at most seven days. Using the dashboard does not extend it.
- Each device has its own sign-in. Signing out ends only that browser.
- A new browser tab asks **Confirm it's you** and needs your passkey again.
- The sign-in also ends early if you sign out, remove that passkey, or change your password, or if your account is disabled or passkeys are turned off.

Some phone launchers and in-app browsers do not support passkeys. Use your password there.

## 8. System Health & Integrity

Open **Menu → Admin → System Health & Integrity**.

![System Health & Integrity](images/admin-guide/system-health.png)

The top line tells you whether the core node services are responding. Then open:

- **Node operation.** Problems with the node, its connections and bridges.
- **Installed files and settings.** Problems with the installation or with saved settings.

Each item explains what happened and what to do next. **Technical details** is only for troubleshooting or for showing your administrator.

Things to remember:

- A yellow or red mark does not mean your radio is off the air. These checks do not test live audio.
- A report can be old or incomplete. If it says so, wait for the next one before acting.
- A bridge that is simply not connected, or a provider that did not answer, is not the same as a broken node.

### Checks that run by themselves

- **Web log storage.** Warns when the space for web server logs is filling up. On small computers this space can be limited. Your radio is not affected, but a full log space can stop the dashboard from recording activity. If you see this warning, ask your administrator to check log cleanup. Closing dashboard tabs you are not using also slows the growth.
- **HTTPS-only nodes.** If your node only answers over HTTPS, the dashboard check works out the right address and certificate by itself. Most nodes need no setting.
- **Tailscale Serve.** If you reach your dashboard through Tailscale Serve, ASR trusts that address automatically, so saving settings and rolling back work from it.
- **Bridges.** Zello, Beacon and EchoLink get checks that look at the outside connection as well as the local link. Broadcastify can optionally be checked too.

### Approving saved settings

If a check says your saved settings changed since they were last approved:

1. Open **Review and approve settings**, then **Open settings review**.
2. Look at the node and bridge details shown. Passwords are not shown, so check the advanced settings in Settings separately.
3. If the changes are yours and correct, tick the confirmation box and choose **Approve reviewed settings**.
4. If you do not recognise a change, do not approve it. Restore from a known-good backup instead.

Approving only records what you reviewed. It changes nothing and restarts nothing. The report updates on its next automatic check.

On Docker installs, the node cannot report host health here. Use your host's own monitoring.

## 9. Updating, backing up and rolling back

### Update notice

Administrators see **Update available** in the header when a new version is ready. Nothing installs by itself. Choose **Details**, or **Menu → Admin → Update ASR**. The notice is checked at a low rate, so having more tabs open does not make more checks. If the check cannot reach the internet, ASR quietly keeps the last good result.

**What's New** shows what changed in the version you are running.

### Updating

1. Open **Menu → Admin → Update ASR**.
2. Choose **Check for Update**.
3. Choose **Run Preflight**. It checks disk space, compatibility and whether a restart is needed. Problems are shown before anything changes.
4. Choose **Install verified update**, then **Confirm update**.
5. Keep the page open and do not close it while it runs. Reload only after it says it is finished.

Every release is digitally signed, and ASR refuses a package that is not. ASR makes a rollback backup first. If the update or its health check fails, ASR puts the previous version back and tells you whether that worked.

Before updating, make a configuration backup. After updating, check that your bridges connect and pass audio.

### Configuration backup

Open **Settings → System & Recovery**.

1. Choose a long passphrase and keep it somewhere safe. There is no way to recover a lost passphrase.
2. Choose which Favorites lists to include.
3. Choose **Download Encrypted Backup**.

The backup file ends in `.asrb`. It can contain passwords, so keep it private. Do not email it or attach it to a support request.

You can also **Validate Encrypted Backup** to check that a file and passphrase work. It changes nothing. From a backup you can restore only your display preferences (header title, friendly names and low-power mode) from the browser.

### Rolling back

Open **Settings → System & Recovery → Roll Back ASR Version**.

1. Pick a previous version. Up to the five newest valid ones are offered. On Docker nodes the one previous version saved by the last browser update is offered; if none can be used, the page says why.
2. Choose **Roll Back to Selected Version**.
3. Check the current and target versions, then confirm.
4. Keep the page open until it says it completed.

Rolling back keeps your users, Favorites, settings, bridges and saved secrets. A normal Save never starts a rollback.

## 10. Lookup and the station map

Open **Lookup** from the header or the menu. It shows the stations connected to your node and refreshes by itself every 15 seconds without reloading the page. Times are shown in your own time zone.

- **View Station Map** shows an orange marker for each station that has an approximate location. Locations are rounded to a general area, never an exact address.
- **View Network Map** shows the AllStarLink network map for your node.

Locations come from QRZ if you saved your QRZ details under **Settings → Lookup & Map**. Without QRZ, ASR falls back to the public city and region, looked up slowly so it does not overload the public service.

## 11. EchoLink

Open **Settings → Bridges → Open EchoLink Setup**. You can install and enable EchoLink, change its settings, run a check, turn it off, and restore an earlier backup. A backup is made before every change, and the password is never shown.

You can set the audio level in each direction (EchoLink to AllStar, and AllStar to EchoLink). Saving a level does not drop your links. Reloading the EchoLink driver does drop active EchoLink connections, so the page asks first.

Your internet router must pass EchoLink's traffic to your node. Your administrator can set that up. On Docker installs EchoLink Setup works through the ASR host service.

## 12. When something looks wrong

| What you see | What to try |
|---|---|
| The page looks old or a button does nothing | Choose **Refresh now** if it is shown. Otherwise do a hard refresh: Ctrl+Shift+R (Windows, Linux) or Command+Shift+R (Mac). On a phone, close the tab and open it again. |
| A bridge card says **Not linked** | Choose **Reconnect**. If it will not stay up, open **Settings → Bridges → Bridge Diagnostics**. |
| A bridge mode will not switch | The selector goes back to the old mode when the new one did not start. Copy the message shown and open **Bridge Diagnostics**. Services for modes you did not select are supposed to be stopped. |
| A Net Bridge is stuck | Open **Settings → Bridges** and choose **Reset Net Bridge runtime**. Your modes, passwords and other bridges are kept. |
| Audio is distorted | Open **Bridge Diagnostics** to find the bridge and direction before changing any levels. |
| The dashboard is slow | Open **Performance Stats** from **Settings → Access & Administration**. Close tabs you are not using. |
| Health shows a yellow or red dot | Open **System Health & Integrity** and read the explanation. |
| You lost a phone with a passkey | Sign in with your password and remove that passkey under **Passkeys**. |
| Something else | Use **Menu → Support & Feedback**. Look over any screenshot before sending, and never include passwords, keys or backup files. |

## 13. For administrators with terminal access

Everything above is done in the browser. These items need a terminal on the node. Use an account that can run commands as the administrator (root).

### First installation and terminal recovery

Run once on the node. The command downloads the published release, checks its digital signature and checksum, and starts the installer. Follow the prompts.

```bash
curl -fsSLo /tmp/asr-bootstrap.sh https://raw.githubusercontent.com/ke7wil-bridge/allscan-reimagined/main/bootstrap.sh && sudo bash /tmp/asr-bootstrap.sh
```

If stock AllScan is not installed, the installer offers to run the official AllScan installer first. If you decline or it fails, ASR is not installed.

If `/var/tmp` is too small or cannot run programs, add `ASR_STAGE_DIR=/some/writable/dir TMPDIR=/some/writable/dir` after `sudo env`.

### Switch passkeys on or off

```bash
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py enable --origin https://node.example.org
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py status
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py list --user NAME
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py revoke --user NAME
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py revoke-sessions
sudo python3 /opt/allscan-reimagined/current/scripts/asr-passkeys.py disable
```

Use the exact HTTPS address people will type. Users must open the dashboard at that address. `disable` takes effect at once and leaves password sign-in untouched.

### HTTPS health check

Most HTTPS-only nodes need nothing. If the health check cannot verify your certificate, see `docs/system-health-integrity.md` for the optional host-name and certificate overrides. Never turn off certificate checking.

### HTTPS through a local proxy

Tailscale Serve on the node itself is trusted automatically at install and update, on port 443 or any other port. If you add or change a Serve port later, run the update again or add the name by hand. For another local HTTPS proxy, add its exact public host name, one per line, to `/etc/allscan-reimagined-trusted-loopback-tls-hosts`. Include the port when the address has one other than 443, for example `node.example.ts.net:8443`.

If the HTTPS proxy runs on another computer (for example, a virtual machine reached through Serve on its host), also add the one address the proxy connects from to `/etc/allscan-reimagined-trusted-proxies`. Never list a range. Both files must be owned by root and not writable by others.

### Web log space

If the **Web log storage** check warns, move old web server logs to permanent storage, then check that log rotation works. Do not delete logs you have not archived.

### Docker installs

Docker installs follow `docs/container-browser-updates.md`. The Docker control socket is never given to the web container. System Health cannot report host health there. EchoLink Setup works through the ASR host service.

**HTTPS through Tailscale Serve (or another proxy) on a Docker install.** Saving Settings, adding a bridge and backup restore check that the page's address matches the one the browser used. In Docker the proxy reaches the container through the Docker gateway, so ASR trusts two root-owned lists inside the container, written at every container start:

- `/etc/allscan-reimagined-trusted-proxies`: the container's own default gateway, the only proxy address ASR trusts. Never a range.
- `/etc/allscan-reimagined-trusted-loopback-tls-hosts`: the exact public host names. Set `ASR_TRUSTED_TLS_HOSTS=node.example.ts.net` in `.env` (comma separated for several), or put them, one per line, in the root-owned file `/etc/allscan-reimagined/trusted-tls-hosts` (kept across updates), or let the host service write `/run/allscan-reimagined-host/trusted-tls-hosts`. Names you add to the file by hand are kept.

Nothing is trusted from request headers alone. If saving over HTTPS says "Bridge setup request was not authorized", check that the name in your browser's address bar is listed, then restart the container.

### Other references

- `docs/browser-install-update.md`: installation, browser updates and recovery in detail
- `docs/echolink-setup.md`: EchoLink files, ports and gain settings
- `docs/beacon-operator-guide.md`: QSO One Beacon install, update and removal
- `docs/global-connection-bans.md`: how bans are enforced
- `docs/lookup-map.md`: map sources and rate limits
- `docs/passkeys.md`: passkey design and security
