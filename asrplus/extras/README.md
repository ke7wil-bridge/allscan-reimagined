# ASRPlus extras

Optional tools that are not part of the ASRPlus package: `package/assemble.sh`
does not ship them and nothing installs or starts them. Each is off until a site
installs it by hand.

## m17-origin

For a node that hears a station through a relay node's M17 bridge. `publish.py`
runs on the relay node and, only when the bridge state and ASR's own connection
data agree, sends who spoke to `receive.py` on the dashboard node over one SSH
stream. The dashboard collector reads the receiver's file through the
`externalM17` dashboard setting.

Both read `/etc/asrplus/m17-origin.json` (root owned, not group or world
writable):

```json
{"origin": "1990", "bridge": "1005", "relay": "1998", "requires": ["1997"],
 "ssh": {"host": "dashboard.example", "user": "asr-m17-origin",
         "identityFile": "/etc/asrplus/m17-origin.key",
         "knownHostsFile": "/etc/asrplus/m17-origin.known_hosts"}}
```

`ssh` is needed on the relay only. `requires` lists other nodes that must also be
linked before anything is sent. On the dashboard node, restrict the sender's key
to the receiver (`command="/usr/bin/python3 /opt/asrplus/extras/receive.py",restrict`),
create `/var/lib/asrplus-origin`, and set `externalM17.evidence` to
`/var/lib/asrplus-origin/evidence.json`.

## net-catalog

`net_catalog.py` reads the YSF, P25, NXDN and M17 host lists ASR already has
installed and writes only designators and names (never addresses) to
`/run/asrplus/net-catalog.json`, leaving out destinations that a fixed bridge
uses. The dashboard does not read this file yet.
