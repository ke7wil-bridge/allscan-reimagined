<?php
// AllScan Reimagined operator instructions
require_once('../include/common.php');
$html = new Html();
$msg = [];

asInit($msg);
asrInitAuthenticatedUser($msg);
if(!adminUser())
	asExit('Admin permission required.');
pageInit();
?>
<main class="asr-instructions-page">
	<header class="asr-instructions-intro">
		<p class="asr-instructions-eyebrow">AllScan Reimagined</p>
		<h1>Help &amp; Instructions</h1>
		<p>This guide explains the ASR dashboard, Settings, bridges, sign-in, updates, and recovery in plain language. Everything is done from this web page unless a step says it needs a terminal.</p>
	</header>

	<nav class="asr-instructions-jump" aria-label="Instruction topics">
		<a href="#getting-started">Getting Started</a>
		<a href="#dashboard-controls">Dashboard &amp; Controls</a>
		<a href="#appearance-access">Settings, Menus &amp; Themes</a>
		<a href="#bridge-cards">Digital Bridge Status</a>
		<a href="#bridge-setup">Bridge Setup Wizard</a>
		<a href="#dmr-security">TGIF DMR Security</a>
		<a href="#net-bridge">Unified Net Bridge</a>
		<a href="#standard-bridges">Standard Digital Bridges</a>
		<a href="#client-management">Clients, Kicks &amp; Bans</a>
		<a href="#lookup-map">Lookup &amp; Map</a>
		<a href="#updates">Update Notices</a>
		<a href="#configuration-backup">Configuration Backup</a>
		<a href="#rollback">Rollback</a>
		<a href="#diagnostics">Diagnostics &amp; Help</a>
	</nav>

	<section id="getting-started" class="asr-instructions-section">
		<h2>Getting Started</h2>
		<p>RC.1.1 keeps the original AllScan and AllScan Reimagined side by side:</p>
		<div class="asr-instructions-compare">
			<article>
				<h3>Original AllScan</h3>
				<p><strong>/allscan/</strong> is the stock AllScan interface. ASR does not replace it.</p>
			</article>
			<article>
				<h3>AllScan Reimagined</h3>
				<p><strong>/asr/</strong> is the Reimagined dashboard and its administration pages.</p>
			</article>
		</div>
		<p>Both interfaces use the same AllScan users, Favorites, database, and node settings, but their login sessions are separate. Signing in to one path does not automatically sign you in to the other.</p>
		<p class="asr-instructions-callout"><strong>Saving changes:</strong> Each Settings category says what its Save button saves. Rolling back has its own confirmation and is never started by a Settings save.</p>
		<p>Open an old tab and see a notice at the bottom of the screen saying the tab is running an older version? Choose <strong>Refresh now</strong>. The notice sits at the bottom so it never covers your node name.</p>
	</section>

	<section id="dashboard-controls" class="asr-instructions-section">
		<h2>Dashboard, Talkers, Node Controls &amp; Favorites</h2>
		<div class="asr-instructions-topic-grid">
			<article><h3>Talker Cards</h3><p>The Talkers area shows who is talking now and the last five stations heard, with the time each was heard and how long they talked. The Talkers checkbox shows or hides it, and this browser remembers your choice.</p></article>
			<article><h3>Authoritative Talker Identity</h3><p>ASR shows the station that is really talking, not the node or bridge carrying the audio. A Zello user appears by username. A DMR ID is shown as a callsign when it can be looked up, and as a number when it cannot. If ASR has no evidence, the card stays blank rather than guessing.</p></article>
			<article><h3>System Health &amp; Integrity</h3><p>Open <strong>Admin → System Health &amp; Integrity</strong>. The opening summary explains whether the checked core services are responding. Open <strong>Node operation</strong> or <strong>Installed files and settings</strong> for plain-language explanations of problems and recommended actions. A yellow or red alert does not necessarily mean your radio is offline; reports may be old, incomplete, or limited to one connection. These checks do not test live audio. Expand <strong>Technical details</strong> only for troubleshooting.</p><p><strong>Web log storage</strong> warns when the space for web server logs is filling up. Your radio is not affected, but a full log space can stop the dashboard recording activity. If you see it, ask your administrator to check log cleanup. Closing dashboard tabs you are not using slows the growth. Nodes that only answer over HTTPS are checked automatically, and an address published through Tailscale Serve is trusted automatically, so neither needs a setting.</p><p>If your saved settings need approval, review them in Settings, then open <strong>Review and approve settings → Open settings review</strong>. Review the node and bridge information, and check advanced settings separately (passwords are not shown). If changes are intentional, check the confirmation box and select <strong>Approve reviewed settings</strong>. Approval records your reviewed settings without changing them or restarting anything. The automatic report updates on its next check. If a change is unexpected, do not approve it. Use a known-good backup instead. If the approval workflow is unavailable, contact your administrator. Docker installations cannot confirm host health or approve settings through this panel; use host monitoring instead.</p></article>
			<article><h3>Node Controls</h3><p>Enter an AllStar node number and choose Connect or Disconnect, then <strong>Go</strong>. <strong>Disc before Conn</strong> disconnects your ordinary AllStar links first. <strong>Perm</strong> makes the connection permanent. This browser remembers your choices. <strong>Commands</strong> opens your custom commands, which administrators can add, edit, reorder or remove. The <strong>Disconnect</strong> button on a row ends that link straight away and does not ask first.</p></article>
			<article><h3>Favorites</h3><p>The Favs checkbox opens the Favorites module and is remembered by the browser. One click selects a Favorite and copies its node into Node Controls; <strong>double-click connects once</strong>. Manage Favorites can reorder entries, edit descriptions and colors, import Supermon favorites without replacing your changes, and reset the list. Status marks show linking, recent transmissions, a busy receiver and scanning.</p></article>
			<article><h3>Dashboard Layout</h3><p>Talkers, Node Controls, Favorites, Connection Status, and Digital Bridge Status can be reordered with their six-dot handles. Module order and open/closed UI preferences are browser-local, so changing browsers or devices can have a different layout.</p></article>
		</div>
	</section>

	<section id="appearance-access" class="asr-instructions-section">
		<h2>Settings, Menus, Themes &amp; Access</h2>
		<p>The current Settings interface is organized into <strong>My Account</strong>, <strong>Settings Home</strong>, <strong>Appearance &amp; Display</strong>, <strong>Bridges</strong>, <strong>Lookup &amp; Map</strong>, <strong>Access &amp; Administration</strong>, and <strong>System &amp; Recovery</strong>.</p>
		<div class="asr-instructions-topic-grid">
			<article><h3>Appearance &amp; Display</h3><p>Header title and logo, station display filters, and Display Performance live here. The title can use <strong>{CALLSIGN}</strong> and <strong>{NODE}</strong>. Low-Power Node Mode reduces how often the node is polled on small computers. Each viewer can independently select <strong>Reduce browser activity</strong> under Menu → Theme.</p></article>
			<article><h3>Access &amp; Administration</h3><p>Choose whether ASR and the original AllScan page require sign-in. Administrator Tools links to Users, Advanced Configuration, and Performance Stats. Existing users and permissions are kept when you change who must sign in.</p></article>
				<article><h3>Passkeys (optional)</h3><p>A passkey lets you sign in with Face ID, Touch ID, Windows Hello or a security key instead of a password. Your password always keeps working and is how you recover from a lost device. Passkeys need the node to be reached over HTTPS at a proper web address, and an administrator with terminal access switches them on. When they are on, <strong>Settings → My Account → Manage Passkeys</strong> lists yours. To add one, enter your password and a name. If you already have a passkey, ASR first asks you to confirm with it, so someone who only knows your password cannot quietly add their own. When a passkey is added from one browser, your other browsers show a one-time <strong>New passkey on your account</strong> notice. Choose <strong>Review passkeys</strong>, or <strong>I added this</strong> if it was you. If it was not you, remove the passkey and change your password. A passkey sign-in lasts at most seven days, each device signs in separately, and a new browser tab asks you to confirm it is you.</p></article>
			<article><h3>Themes &amp; ST:ASL</h3><p>Theme selection is a browser preference rather than a node-level Settings value. Available themes include Dark Side, Bright Side, Deep Ocean, Matrix, and ST:ASL. ST:ASL uses four desktop header controls—<strong>Menu</strong>, <strong>Resources</strong>, <strong>Theme</strong>, and <strong>Lookup</strong>—while Menu opens the same shared menu hierarchy used by the other themes.</p></article>
			<article><h3>Menu, Resources &amp; Support</h3><p>The menu has Admin, Theme, Resources, Lookup, Support &amp; Feedback, and <strong>Donate to ASR</strong>. Support &amp; Feedback is for bugs, questions and feature requests. Donate to ASR is optional and separate from support.</p></article>
			<article><h3>ASR Assist (optional)</h3><p>ASR Assist answers questions about your node. It is off until you turn it on at <strong>Settings → My Account → ASR Assist</strong>. <strong>Quick answers</strong> are free and never leave your node. You can also use <strong>a cloud model</strong> with your own account and key, which may cost money. Only the items you tick are shared, and passwords and keys never are. The full step-by-step guide is <strong>docs/asr-assist-guide.md</strong> on GitHub (github.com/ke7wil-bridge/allscan-reimagined).</p></article>
		</div>
	</section>

	<section id="bridge-cards" class="asr-instructions-section">
		<h2>Digital Bridge Status &amp; Bridge Cards</h2>
		<p>Digital Bridge Status contains the configured bridge cards. Standard cards stay on one fixed destination. The unified Net Bridge lets operators choose among the modes you installed. Cards show only what ASR can verify and never invent talkers, clients or activity.</p>
		<dl class="asr-instructions-definitions">
			<div><dt>Talking</dt><dd>Shows the current inbound digital source when the bridge supplies fresh evidence. Relay means local AllStar audio is being sent outward through the bridge.</dd></div>
			<div><dt>Last Talker</dt><dd>The most recent verified inbound talker for that bridge. Stale or fallback local identity is not treated as a remote talker.</dd></div>
			<div><dt>Connected Clients</dt><dd>Shows real remote clients only when that bridge provides a supported roster. Local loopback plumbing is not counted as a public client. Administrator Kick/Ban controls appear only when that backend supports them.</dd></div>
			<div><dt>Live Audio Meters</dt><dd>Each bridge's Settings editor shows two meters: <strong>Mode → AllStar</strong> moves when a station keys up on that mode (measured after gain), and <strong>AllStar → Mode</strong> moves when AllStar or another bridge talks (measured before gain). The AllStar → Mode meter stays still while you key the same mode, because AllStar does not echo a station back to its own bridge, so test it by keying AllStar or a different mode.</dd></div>
			<div><dt>Recent Activity</dt><dd>Recent evidence-backed bridge activity. Missing data remains empty rather than being invented.</dd></div>
			<div><dt>Fixed Bridge Recovery</dt><dd>A Standard Bridge can optionally restore a missing local fixed link. If Asterisk already maintains a native permanent link, ASR stays out of the way. Net Bridges are excluded.</dd></div>
		</dl>
		<p><strong>Maintain bridge friendly names</strong> preserves configured Connection Status labels across updates and restarts. Startup bridge summary is optional and announces only configured Standard bridges that are actually established.</p>
		<p><strong>Deleting a card:</strong> ASR removes managed bridge resources only when bridge-specific ownership is proven. Otherwise it removes ASR metadata and leaves pre-existing services, Asterisk configuration, files, ports, packages, and shared components untouched.</p>
	</section>

	<section id="bridge-setup" class="asr-instructions-section">
		<h2>Bridge Setup Wizard &amp; Safety</h2>
		<p>Open <strong>Settings → Bridges → + Add Bridge</strong>. Choose <strong>Standard Bridge</strong> for one fixed digital destination, or <strong>Net Bridge</strong> when operators need to switch among the digital modes you install. The wizard checks your system, previews its plan, makes a backup, applies the change, checks that it started, and undoes a failed installation.</p>
		<p>One node can hold up to <strong>100 bridge cards</strong>. At the limit, <strong>+ Add Bridge</strong> and <strong>Save All Bridge Changes</strong> stop with a clear message and change nothing; remove a card you no longer use to make room. A very long list is sent to the server as one piece, so nothing is silently cut off.</p>
		<p><strong>Adding a network to the Net Bridge.</strong> Choose <strong>DMR</strong>, pick the network (not TGIF; TGIF is on the main Net Bridge), then set <strong>Bridge Type</strong> to <strong>Net Bridge (shared, node 1999)</strong>. The card is named “&lt;network&gt; Net Bridge” and the ESSID box shows 31 to 36. Click <strong>Check Plan</strong>, then install. A network you add this way never becomes the selected Net mode by itself and does not restart AllStar; pick it on the Net Bridge card when you want to use it. If the plan says the DMR ID and ESSID are already used on that network’s server, type a different ESSID.</p>
		<ol class="asr-instructions-steps">
			<li>Select the bridge and its type. For Net Bridge, check only the modes the node will use; for example, check DMR and YSF and leave P25, NXDN, and M17 unchecked.</li>
			<li>Complete the visible fields. Station callsign is the node owner’s callsign. DMR ID is the registered numeric radio ID used by DMR and the other digital gateway modes. Destination means the starting talkgroup or reflector for that mode. Host and port identify that mode’s network endpoint.</li>
			<li>For TGIF, choose Legacy when no personal hotspot key is used, or Secured when TGIF issued a hotspot key. A hotspot key is not the TGIF website password. Seven-digit subscriber IDs may use a unique ESSID when another hotspot is online; six-digit repeater IDs must be used unchanged with no ESSID.</li>
			<li>Select <strong>Check Setup</strong>. This validates and previews; it does not install the bridge. Correct any named field before continuing.</li>
			<li>Select <strong>Install Bridge</strong> and keep the page open until completion. The install button applies the previewed plan, so a separate <strong>Save All Bridge Changes</strong> click is not required for the managed installation.</li>
			<li>Reload the dashboard, confirm the expected card and modes appear, then make a short two-way audio test. Use Bridge Diagnostics if the card is not ready or audio works in only one direction.</li>
		</ol>
		<ul class="asr-instructions-list">
			<li><strong>Add another DMR network to the Net Bridge.</strong>
				<ol class="asr-instructions-list">
					<li>Open <strong>Settings</strong>, then <strong>Bridges</strong>, then <strong>+ Add Bridge</strong>.</li>
					<li>Set <strong>Bridge</strong> to <strong>DMR</strong>.</li>
					<li>Set <strong>DMR Network</strong> to the network you want: FreeDMR, DMR+ / IPSC2, System X, AmComm, VKDMR or ADN / Custom.</li>
					<li>Set <strong>Bridge Type</strong> to <strong>Net Bridge</strong>. It is greyed out while TGIF is the chosen network, because the TGIF Net Bridge already exists. Pick another network first.</li>
					<li>Pick your <strong>Server</strong> from the list, or choose <strong>Other / enter my own</strong> to type an address.</li>
					<li>Leave <strong>ESSID</strong> as suggested. The Net Bridge numbers are FreeDMR 31, DMR+ 32, System X 33, AmComm 34, VKDMR 35 and ADN / Custom 36 (TGIF is 01).</li>
					<li>Choose <strong>Check Setup</strong>, review the plan, then choose <strong>Install Bridge</strong>.</li>
					<li>To switch the Net Bridge to the new network, pick it in the <strong>Mode</strong> box on the dashboard. Only one Net Bridge mode runs at a time, and the 12 standard bridges stay up.</li>
				</ol>
			</li>
			<li><strong>DMR networks.</strong> Each DMR bridge can use its own network: TGIF, System X, AmComm, VKDMR, FreeDMR, DMR+ or a custom network. Pick it under <strong>DMR Network</strong> in the setup form. Every bridge keeps its own server, password and options. Bridges that used TGIF before this was added are moved over automatically and a backup is kept. After updating, check that each DMR bridge shows the right network and connects.</li>
				<li><strong>What the DMR form fills in, and where to find the rest.</strong> Pick the network, then pick your server from the <strong>Server</strong> list (each list is the network&rsquo;s own published list; choose <em>Other / enter my own</em> to type an address). The server&rsquo;s address, its port (62031, or 55555 for DMR+ and VKDMR) and the network&rsquo;s public password fill in for you, and you can change any of them. The form also fills in your DMR ID, your callsign as the network username and Timeslot 2. For DMR+ and VKDMR it fills in the network options <code>StartRef=4000;RelinkTime=15;UserLink=1;</code> (also when you add the network to a Net Bridge; VKDMR also fills in its server and port by itself, even if you leave Server / Host blank): these drop your link to a talkgroup after 15 minutes of silence and return to the default (4000 means unlinked), so leave them unless your network&rsquo;s admin says otherwise. A password you typed yourself is never replaced. You still enter the talkgroup. VKDMR lists its hotspot server (hot.vkdmr.com, port 55555); Custom DMR has no list, so type the server address and password your network gave you. TGIF has no shared password: use your own hotspot security key. The <strong>Hotspot ESSID</strong> box is optional. Left blank, a seven-digit DMR ID gets a fixed ESSID for each network, whether or not it is free: TGIF 1, FreeDMR 11, DMR+ 12, System X 13, AmComm 14, VKDMR 15, custom 16. A Net Bridge starts 20 higher (31 to 36) so it never matches a Standard bridge of the same network. Each login to a network needs its own number. Six-digit repeater IDs use no ESSID.
				<ul class="asr-instructions-list">
					<li>Where the lists come from (checked 2026-12-27): FreeDMR, System X and AmComm follow each network&rsquo;s own pages, and ADN&rsquo;s 43 servers match its own site. AmComm&rsquo;s password and the ADN hosts come from the Pi-Star host file. <strong>The DMR+ list comes from the Pi-Star host file, not from DMR+ itself.</strong> Lists go out of date, so <em>Other / enter my own</em> is always there. No BrandMeister server is listed. <strong>Keep my talkgroup connected</strong> (FreeDMR and System X only, where the network documents it) stays joined to the talkgroup you entered even when nobody is talking: the form writes TS2=&lt;talkgroup&gt;; into Network Options for you (TS1= for timeslot 1) and never changes text you typed yourself. It also works when you edit an installed card whose Network Options box is empty. AmComm and ADN do not show it because we have not confirmed how they take it.</li>
					<li>TGIF: <a href="https://tgif.network/help.php" target="_blank" rel="noopener">security key</a> and <a href="https://tgif.network/help_centre.php" target="_blank" rel="noopener">help centre</a>.</li>
					<li>FreeDMR: <a href="https://www.freedmr.uk/index.php/freedmr-hosts/" target="_blank" rel="noopener">host list</a> with each server, port and password.</li>
					<li>System X (FreeSTAR): <a href="https://freestar.network/systemx-dmr/" target="_blank" rel="noopener">server, port and password</a>.</li>
					<li>AmComm: <a href="https://wiki.amcomm.network/en/eget-connected" target="_blank" rel="noopener">getting connected</a>.</li>
					<li>VKDMR: <a href="http://hot.vkdmr.com/" target="_blank" rel="noopener">dashboard</a>. Options are usually <code>StartRef=4000;RelinkTime=15;UserLink=1;</code>.</li>
					<li>ADN Systems (use Custom DMR): <a href="https://adn.systems/?p=268" target="_blank" rel="noopener">Pi-Star settings</a> and <a href="https://adn.systems/?p=311" target="_blank" rel="noopener">WPSD settings</a>.</li>
					<li>DMR+: pick a master from the list (taken from the Pi-Star host file, which carries the DMR+ IPSC2 masters). Options are explained <a href="https://freestar.network/?p=6274" target="_blank" rel="noopener">here</a>.</li>
				</ul>
			</li>
			<li><strong>Changing a bridge number.</strong> Edit the node number on a card and save. Your links drop for about a minute and come back by themselves. Every card has a Remove button, and a saved card stays where it was.</li>
			<li><strong>Updates.</strong> Use <strong>Admin → Update ASR</strong>. When a release supports a newer original AllScan version, the same job checks, backs up and updates both together.</li>
			<li>Use the unified <strong>Net Bridge</strong> choice for the outbound selectable bridge. Its private AllStar transport node is managed internally rather than chosen during normal operation.</li>
			<li>Standard bridges normally stay on one destination. Display-only cards monitor externally installed services without operating them.</li>
			<li>Do not share USRP, TLV, DMR-network, MQTT, emulator, or vocoder ports between active bridge instances.</li>
			<li>ASR never adopts a pre-existing bridge resource merely because a path, unit name, node, or port matches. It verifies ownership and records which resources it manages; a verified external adoption does not transfer ownership of the vendor runtime.</li>
			<li>Use Bridge Diagnostics after saving to verify configuration, services, paths, and optional client sources without displaying credentials.</li>
		</ul>
	</section>

	<section id="dmr-security" class="asr-instructions-section">
		<h2>TGIF DMR Security — Standard and Net Bridges</h2>
		<p>A TGIF Hotspot Security Key is the password used by the bridge itself when it connects to TGIF. It is <strong>not</strong> your TGIF website password, and it is <strong>not</strong> a Static Talkgroups API token. Secured connection is recommended and is required for secure-only talkgroups and TGIF static talkgroups.</p>
		<ol class="asr-instructions-steps">
			<li>Sign in at <strong>tgif.network</strong> with your callsign and TGIF website password.</li>
			<li>Open your callsign menu, choose <strong>User Security</strong>, find the correct DMR ID, and use the copy button to copy its Hotspot Security Key.</li>
			<li>In ASR, open <strong>Settings → Bridges → + Add Bridge</strong>. For a fixed bridge choose <strong>DMR → Standard Bridge → TGIF</strong>. For the selectable bridge choose <strong>Net Bridge</strong>, enable DMR, and use the <strong>DMR / TGIF Security</strong> box.</li>
			<li>Choose <strong>Secured (recommended; hotspot key)</strong> and paste the copied key into <strong>TGIF Hotspot Security Key</strong>. Never enter the TGIF website password in this field.</li>
			<li>For a Net Bridge, enter a dedicated hotspot ESSID from 01 through 99 that is not active on another hotspot or production bridge. The exact TGIF endpoint is the base seven-digit DMR ID followed by that two-digit ESSID; for example, DMR ID <code>1234567</code> with ESSID <code>02</code> is <code>123456702</code>. Do not reuse an active endpoint or create another ESSID merely because you are replacing a token.</li>
			<li>Open TGIF <strong>Self Care → Static TG API Tokens</strong> and create a device-scoped token for that exact Net Bridge endpoint. TGIF shows a long one-time secret beginning with <code>TGIFSTG1</code> and a separate short hexadecimal Token ID. Paste the <strong>long TGIFSTG1 secret</strong> into ASR’s <strong>TGIF Static TG API token</strong> field; the short Token ID will not authenticate. A Standard Bridge does not need this token unless ASR will change its TGIF static talkgroup.</li>
			<li>Select <strong>Check Setup</strong>, then <strong>Install Bridge</strong>. Reload the dashboard and verify that the bridge becomes ready. Standard DMR connects to its fixed talkgroup; Net DMR stays unlinked until you select an outgoing talkgroup on its card. Then perform a short authorized inbound and outbound audio test.</li>
		</ol>
		<p class="asr-instructions-callout"><strong>Replace a key or token later:</strong> Open <strong>Settings → Bridges</strong>, expand the installed DMR bridge, and use <strong>DMR / TGIF Security</strong>. Paste only the credential that changed, leave the other field blank, and select <strong>Save and verify DMR security</strong>. ASR keeps the blank credential unchanged, stores replacements root-only, and never displays them again. No terminal editing or bridge reinstall is required.</p>
		<p class="asr-instructions-callout"><strong>Legacy connection:</strong> TGIF currently permits the shared legacy password for general compatibility, but legacy connections cannot use secure-only talkgroups or TGIF static talkgroups. Use it only when you deliberately need legacy compatibility.</p>
		<p class="asr-instructions-callout"><strong>Static talkgroups:</strong> TGIF’s device-scoped Static TG API token is a separate credential. Do not paste that token into the Hotspot Security Key field.</p>
		<p class="asr-instructions-callout"><strong>Protected TGIF destinations:</strong> TGIF does not allow protected destinations such as 9, 777, 4000, 9990, or 31000 through the Static TG API. Use an authorized ordinary talkgroup when testing the token.</p>
	</section>

	<section id="net-bridge" class="asr-instructions-section">
		<h2>Unified Net Bridge</h2>
		<p>The Net Bridge uses its own private AllStar connection and is separate from any fixed or home reflector setup. Install one or more of DMR, YSF, P25, NXDN, and M17; you do not have to install all five. For a DMR-and-YSF-only bridge, check only <strong>DMR</strong> and <strong>YSF</strong>. Only one installed mode is active at a time, and each installed mode keeps its own last-used destination.</p>
		<div class="asr-instructions-compare">
			<article><h3>Selectable Modes</h3><p><strong>DMR</strong> uses a talkgroup. <strong>YSF</strong> uses a five-digit reflector ID plus its published name, host, and port. <strong>P25</strong> and <strong>NXDN</strong> use numeric destinations plus host and port. <strong>M17</strong> uses a reflector, module, host, and port. The dashboard lists only modes that are installed.</p></article>
			<article><h3>Mode Switching</h3><p>Selecting a mode safely stops the previous backend, reconfigures the Net Bridge for the selected mode, starts the selected backend, and verifies readiness. DMR starts unlinked until you explicitly connect to a talkgroup. If a switch fails, ASR rolls back or leaves the Net Bridge safely disconnected.</p></article>
		</div>
		<ol class="asr-instructions-steps">
			<li>Select DMR, YSF, P25, NXDN, or M17 on the Net Bridge card.</li>
			<li>Enter the destination required by that mode. DMR accepts a valid talkgroup; YSF accepts a valid reflector; P25/NXDN accept their destination; M17 uses reflector plus module.</li>
			<li>Select Connect. During a mode handoff the button shows <strong>Waiting…</strong> until the Net Bridge belongs to the requested mode, then <strong>Connecting…</strong> while the backend connection is underway. Wait for bridge-side and AllStar-side evidence; command acceptance alone is not proof of a completed connection.</li>
			<li>Use Disconnect when finished. Changing digital destination and linking ordinary AllStar nodes are separate operations.</li>
		</ol>
		<p><strong>YSF destinations:</strong> Enter the exact published reflector name or its five-digit ID from the installed YSFHosts catalog. Use <strong>Custom Reflectors</strong> only when the reflector is missing from that catalog, with one entry per line in the form <code>NAME | 5-DIGIT ID | HOSTNAME OR IP | PORT | OPTIONAL DESCRIPTION</code>. ASR blocks a custom entry that duplicates the installed catalog before switching modes. Importing a public list does not repair a failed mode activation.</p>
		<p class="asr-instructions-callout"><strong>Reset a stuck Net Bridge:</strong> Open <strong>Settings → Bridges</strong> and select <strong>Reset Net Bridge runtime</strong>. Confirm the warning. ASR disconnects the current digital session, restarts only the Net Bridge services, and restores its private connection. Installed modes, TGIF credentials, dashboard order, Standard bridges, Zello, and other settings are preserved.</p>
		<p class="asr-instructions-callout"><strong>If the mode selector returns to the previous mode:</strong> rollback worked and the requested backend did not become ready. Copy the inline error, then open <strong>Settings → Diagnostics → Bridge Diagnostics</strong>. Services for modes that are not selected are expected to be inactive; do not reinstall or replace the reflector list until the actual switch error is known.</p>
		<p class="asr-instructions-callout"><strong>Loop safety:</strong> Do not point the Net Bridge at the same destination already carried by a fixed bridge on the node. That can create an audio feedback loop.</p>
	</section>

	<section id="standard-bridges" class="asr-instructions-section">
		<h2>Standard Digital Bridges</h2>
		<p>Standard cards are for fixed/home or externally managed bridge paths. DMR, YSF, P25, NXDN, M17, D-Star, Zello, and QSO One Beacon can be represented when their backend is installed and provides the required evidence.</p>
		<h3>Change a Standard TGIF DMR talkgroup</h3>
		<p>Changing the fixed talkgroup on an ASR-managed Standard DMR bridge is a normal reconfiguration. You do not need to delete the bridge or edit Linux files.</p>
		<ol class="asr-instructions-steps">
			<li>Open <strong>Settings → Bridges → + Add Bridge</strong>.</li>
			<li>Select <strong>DMR</strong>, <strong>Standard Bridge</strong>, and <strong>TGIF</strong>.</li>
			<li>Enter the new <strong>TGIF Talkgroup</strong>. Keep the same callsign, DMR ID, connection method, ESSID, and hotspot key unless those items also changed. Leave the private bridge node on Automatic.</li>
			<li>Select <strong>Check Setup</strong>, review the plan, then select <strong>Install Bridge</strong>. ASR recognizes its existing managed TGIF bridge, reuses it, updates the destination, and restarts the managed runtime.</li>
			<li>Reload the dashboard and make a short inbound and outbound audio test on the new talkgroup.</li>
		</ol>
		<p class="asr-instructions-callout"><strong>Important:</strong> The <strong>Session Talkgroup</strong> under TGIF website sign-in changes only the talkgroup whose connected-station roster is displayed. It does not change where bridge audio is sent. Use the guided Standard DMR procedure above to change the actual bridge talkgroup.</p>
		<ul class="asr-instructions-list">
			<li><strong>DMR/TGIF:</strong> TGIF website session authentication and the DMR network connection are separate. Secured DMR uses the configured hotspot key; legacy operation can use the DMR identity without a personal key.</li>
			<li><strong>YSF:</strong> tunable YSF paths can import a YSF Plain Text host list. The list is a snapshot; re-import it when a newly registered reflector is missing. A rejected upload never erases the previous valid list.</li>
			<li><strong>P25/NXDN/M17:</strong> use isolated resources and valid destinations. M17 requires its reflector/module and a qualified Codec2/USRP audio path.</li>
			<li><strong>D-Star:</strong> needs a USB AMBE stick (such as a DVstick-30 or ThumbDV) plugged into the node, because D-Star voice cannot be converted in software. Plug in the stick, open <strong>Settings → Bridges → + Add Bridge</strong>, choose <strong>D-Star (USB AMBE stick)</strong>, pick the stick, and enter the reflector (such as XLX307), its module and its address. Your callsign comes from Settings. Leave the stick speed on Automatic. One D-Star bridge per node. On a Docker install, plug the stick into the host computer. If the stick is unplugged, the card says so and the bridge resumes by itself when it is plugged back in.</li>
			<li><strong>Zello:</strong> ASR can configure and manage an authorized, externally supplied Zello runtime on a supported native ASL3 host, or on a Docker node after an administrator has done the one-time host install (until then the Zello choice stays greyed out). The runtime is not bundled. Use a dedicated authorized account that is not active in another client or bridge. Choose Zello in the Standard Bridge setup wizard and provide the channel, account credentials, developer issuer and private key from your authorized provider. Review Check Setup, install only when the runtime is verified, and test both audio directions. Protect all credentials and never include them in support requests. Existing externally managed paths may still be monitored.</li>
			<li><strong>QSO One Beacon:</strong> Use the Standard Bridge setup wizard and an authorized room link. In QSO One, open your room → Linked systems → AllStar and copy command #1 or your link key. Paste it into the masked <strong>QSO One Beacon Link Key or Install Command</strong> field; ASR extracts only the key and does not retain it. Leave the private node blank on a fresh installation to use the default. Check Setup, review the plan, approve the official installer download, and separately approve activation and any Asterisk restart when the node is idle. Beacon 1.1.8 or newer is required. Use the Advanced controls to check status, update via the official installer, or remove an owned installation; an adopted external runtime can be detached without deleting it. Leave the key blank to adopt or resume a completed download. Verify the room, local link, and two-way audio. Daily Beacon discovery and guarded binary-only update evaluation default to enabled on new installations and upgrades. Use Settings → Bridges → Beacon → Manage guarded Beacon update schedule to opt out of automatic application; the administrator choice is retained across upgrades while discovery remains available. Only reviewed, checksum-verified updates may be installed under fresh maintenance and idle-state admission; failed updates roll back and reconnect. Unsupported changes require the official manual procedure.</li>
		</ul>
	</section>

	<section id="client-management" class="asr-instructions-section">
		<h2>Connected Clients, Manage Clients, Kicks &amp; Bans</h2>
		<p>Client controls are capability-driven. A bridge shows only the client information and actions its qualified backend supports; an empty or unavailable roster is not replaced with guessed data.</p>
		<ul class="asr-instructions-list">
			<li><strong>Connected Clients:</strong> expands the current supported roster on a bridge card. Infrastructure and health-probe identities are excluded where the backend identifies them.</li>
			<li><strong>Manage Kicks &amp; Bans:</strong> is administrator-only. Kick removes the selected current session from that bridge when supported and takes effect at once. Ban is a global ASR callsign/prefix rule enforced by supported backends; protected service identities cannot be banned. Choosing a ban length (15 minutes, 1 hour, 1 week, 30 days or permanent) applies the ban with one click. There is no second confirmation. The <strong>Bans</strong> tab lists current bans and lets you remove them.</li>
			<li><strong>Disconnect:</strong> Disconnect, Kick and Drop Client act immediately without asking. Only Restart Asterisk still asks you to confirm.</li>
			<li><strong>Recent Activity:</strong> shows recent evidence-backed activity for that bridge. It is history, not a substitute for the live direction or current talker.</li>
		</ul>
	</section>

	<section id="lookup-map" class="asr-instructions-section">
		<h2>Lookup &amp; Station Map</h2>
		<p>Lookup refreshes connected-station information in place and shows the update time in the viewer’s local time. Public node and callsign links open their appropriate lookup services; private four-digit bridge nodes are not treated as public AllStar lookup targets.</p>
		<p>The station map uses orange approximate markers. QRZ XML coordinates are preferred when valid credentials are saved. Without QRZ, ASR can use a public city/region fallback. Browser-visible coordinates are rounded, fallback requests are rate-limited, and the cache survives package updates.</p>
	</section>

	<section id="updates" class="asr-instructions-section">
		<h2>Update Notifications</h2>
		<p>Administrators see a compact <strong>Update available</strong> notice in the dashboard header. Select <strong>Details</strong> or <strong>Admin → Update ASR</strong> to check the current eligible version. The live check controls the version displayed, and archive links appear only when the scheduled release details match the checked version and checksum. The reminder dismisses only the checked version. <strong>What’s New</strong> from the menu describes the installed release; the update dialog can show verified notes for the offered package. Follow the progress instructions and reload only after confirmed completion. Every release is digitally signed and ASR refuses one that is not.</p>
		<p><strong>Before updating,</strong> make an encrypted configuration backup. <strong>After updating,</strong> check that your bridges connect and pass audio.</p>
		<h3>For administrators with terminal access</h3>
		<ul class="asr-instructions-list">
			<li><strong>For a terminal package installation, start in a root shell.</strong> Run <code>sudo -i</code> first, then confirm the prompt begins with <code>root@</code> and ends with <code>#</code>. Stop if it does not.</li>
			<li><strong>Check root before preflight.</strong> Run <code>[ "$(id -u)" -eq 0 ] || { echo "ERROR: Root is required. Run sudo -i first." &gt;&amp;2; exit 1; }</code> before the package lint and self-tests.</li>
			<li><strong>Use the complete release command.</strong> Copy the full install block from that release so the package URL, SHA-256 check, preflight tests, and interactive <code>bash ./install.sh</code> stay together.</li>
			<li><strong>Fresh installation.</strong> If stock <code>/allscan/</code> is absent, ASR offers to run the official AllScan installer first. It verifies the installed stock version and an exact compatibility layer before creating <code>/asr/</code>. Declining or failing that step leaves <code>/asr/</code> uninstalled; review the official installer output before retrying.</li>
			<li><strong>No bridge is required.</strong> ASR installs normally without a configured digital bridge; bridge-specific service checks run only for bridge types present in Settings.</li>
			<li>The node checks for releases only occasionally. Opening more browser tabs does not create more checks.</li>
			<li><strong>Nothing installs automatically.</strong> The notice is informational and installation still requires deliberate manual approval.</li>
			<li>If GitHub is offline, rate-limited, or the release is incomplete, ASR quietly keeps the previous valid result instead of displaying an unverified package.</li>
			<li>For a first installation or terminal recovery, use the published ASR bootstrap command, which selects and verifies the release package and checksum before launching the supported installer. Follow the interactive prompts. For a manual package installation, use the exact release archive and checksum, package lint and self-tests.</li>
		</ul>
	</section>

	<section id="configuration-backup" class="asr-instructions-section">
		<h2>Configuration Backup &amp; Recovery</h2>
		<p>Open <strong>Settings → System &amp; Recovery</strong>. Choose a unique backup passphrase, keep it separately, and select <strong>Download Encrypted Backup</strong>. Existing <code>.asrb</code> files can be validated without displaying credentials, and your display preferences can be restored from one. An incorrect passphrase is rejected.</p>
		<p>HTTP installations encrypt the backup passphrase and administrator password confirmation in the browser before submission; the archive remains AES-256-GCM encrypted. This prevents passive network capture of those secrets, but HTTP cannot stop an active attacker from replacing the page or its public key. Prefer HTTPS on shared or untrusted networks and verify the node address before entering passwords.</p>
		<p>The terminal backup utility remains available for offline use but is not required for browser downloads or validation. Keep archives out of web directories, email, diagnostics, and issue attachments. There is no passphrase recovery.</p>
	</section>

	<section id="rollback" class="asr-instructions-section">
		<h2>Rolling Back ASR</h2>
		<p>Open <strong>Admin → Settings</strong>, then choose <strong>System &amp; Recovery</strong>. Rollback can offer up to the five newest valid previous ASR versions.</p>
		<ol class="asr-instructions-steps">
			<li>Select the previous version.</li>
			<li>Select <strong>Roll Back to Selected Version</strong>.</li>
			<li>Review the current and target versions, then confirm.</li>
			<li>Keep the page open while ASR creates a new safety backup and restores the selected version.</li>
		</ol>
		<p>Rollback preserves users, Favorites, the database, Reimagined settings, bridge settings, map cache, and protected secrets. It does not use the normal Save button, and unsaved settings edits are not saved during rollback.</p>
		<p class="asr-instructions-callout"><strong>Note:</strong> If the restored version predates the on-screen rollback feature, this menu will no longer appear there. The safety backup and command-line recovery helper remain available.</p>
	</section>

	<section id="diagnostics" class="asr-instructions-section">
		<h2>Diagnostics, Refreshing &amp; Support</h2>
		<ul class="asr-instructions-list">
			<li><strong>Normal refresh:</strong> Reload the page after saving settings.</li>
			<li><strong>Hard refresh:</strong> Use Ctrl+Shift+R on Windows/Linux or Command+Shift+R on Mac. On a phone, close the ASR tab and reopen it.</li>
			<li><strong>Bridge Diagnostics:</strong> Check card configuration, services, paths, and client sources without revealing credentials.</li>
			<li><strong>Performance Stats:</strong> Review browser-feed and server-cache performance when status is slow.</li>
			<li><strong>Support &amp; Feedback:</strong> Report a bug, ask a question, or suggest a feature from the main menu. Review the public issue text and any screenshots before submitting.</li>
			<li><strong>Support ASR:</strong> The optional Donate to ASR item opens the contribution dialog. Donations are never required for updates, support, or normal ASR operation.</li>
			<li>If DMR audio is distorted, use Bridge Diagnostics to identify the affected bridge and direction. Confirm that its dedicated runtime is healthy and investigate before changing gains or restarting services.</li>
			<li>If TX Active never appears, confirm the dedicated bridge log is current and readable.</li>
		</ul>
	</section>
</main>
<?php asExit(); ?>
