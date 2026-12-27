# ASRPlus test build: tester checklist

ASRPlus lets one of your ASR nodes (the **controller**) show and control your
other ASR nodes (the **members**) on one page. This is an early test build.
It is off until you set it up, and you can turn it off at any time.

What you need:

- ASR already installed and working on every node, directly on the machine. A Docker node can only be a member (test stage): `sudo sh install.sh --docker` on the Docker host; a plain install there refuses and changes nothing. On a Docker member, turning the capacity limit on stages the module and waits: press "Restart now" on the node (calls drop about a minute), then check the limit counts and refuses, and that turning it off and restarting again brings the stock module back.
- The controller must be reachable from each member over SSH (port 22) on
  your own network. Members never need to be reachable from outside.
- About 10 minutes for the first two nodes.

Everything below is typed on the node named in each step. Each node creates
its own keys. Nothing is shared with anyone outside your network.

## 1. Install on every node

Copy `asrplus-test-<version>.tar.gz` to each node, then:

    tar xzf asrplus-test-<version>.tar.gz
    cd asrplus-test-<version>
    sudo ./install.sh

- [ ] It says "installed and off" on every node.

## 2. Make the controller

On the node you want in charge (use its own node number and any name you like):

    sudo asrplus create --node 2000 --name "My Network"

- [ ] It says the network is set up.
- [ ] Sign in to ASR on that node and open `/asr/asrplus/`. You see your
      network with the controller node on it.

## 3. Add each member

On the member (its node number, and its own address on your network, as the controller reaches it):

    sudo asrplus join --node 2001 --address 192.168.1.11

It prints a line starting with `sudo asrplus approve ASRPLUS-JOIN-1:`.
Copy that whole line and run it on the **controller**. The controller prints
a line starting with `sudo asrplus finish ASRPLUS-OK-1:`. Copy that whole line
and run it on the **member** within one hour.

- [ ] The member says it is now a member of your network.
- [ ] Within a few seconds the member shows on the controller's ASRPlus page.
- [ ] Repeat for each member.

## 4. Try it

On the controller's ASRPlus page:

- [ ] Each node shows its current links, and they update when you change a
      link on that node.
- [ ] Connect a member to another node from the page. The link appears on
      the member within a few seconds.
- [ ] Disconnect it again from the page.
- [ ] Open **ASR Assist** under the Command Center. Type "connect 2000 using"
      and a member's name (use any node you may link to). The panel says the
      member is connected, and the link shows on the member's card.
- [ ] Type "disconnect 2000 from" and the same name. The link goes away.
- [ ] Menu > Rules > ASR Assist: turn on commands for more than one node, save,
      reload the dashboard, and try "who is connected" and "disconnect 2000 from
      all nodes".
- [ ] Key up on a member. The talker shows on the page.
- [ ] Turn a member off (or unplug its network). The page shows it offline
      within about 30 seconds, and back online when it returns.
- [ ] Reboot the controller and a member. Everything comes back by itself.
- [ ] Open the menu: Dashboard, Reports, Who can connect, Shared with every node, Alerts & email, Updates & backups, Appearance. Each page's name is its headline, and an old link such as `capacity/#idle-title` lands on the Idle disconnect page.
- [ ] Open **Reports** from the dashboard menu (controller only, ASR admin
      sign-in). "Today so far" fills in as links and talking happen. Daily
      and hourly reports appear after the first full day or hour. Check that
      links, talkers and any time a node was offline show up, and try
      Download CSV.

Handy commands on any node:

    sudo asrplus status     # what this node is and what it can see
    sudo asrplus check      # look for setup problems

## 5. Remove a member, or turn it all off

- Remove one member (on the controller): `sudo asrplus remove 2001`
- Turn ASRPlus off on a node and delete its keys: `sudo asrplus off --yes`
- Remove the program too: `sudo ./install.sh --remove` (after `off`; it also clears the old settings files so a new network starts clean)

- [ ] After `remove`, that member can no longer reach the controller.

## Optional features

Bans, shared settings, schedules, alerts and rolling updates are all off until
you turn them on from the menu. See `docs/operators-manual.md`.

## Reporting a problem

Open https://github.com/ke7wil-bridge/allscan-reimagined/issues/new/choose and
pick **Bug report**. Put "ASRPlus test" and the version from the `VERSION`
file in the title. Include the output of `sudo asrplus status` and
`sudo asrplus check` from the nodes involved.

**Never paste** the join or approval codes, anything from `/etc/asrplus/`,
or `/root/.ssh/` into a report. The issues page is public.
