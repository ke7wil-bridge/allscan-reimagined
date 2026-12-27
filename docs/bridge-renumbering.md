# Renumbering saved bridges (issue 866)

Change the **Bridge AllStar Node** of a saved Standard DMR, YSF, P25, NXDN or M17 bridge in Settings and press Save. ASR changes every place the number lives as one step: the `rpt.conf` stanza and node-list line, the lifecycle ownership record (and its block checksum), the installation record, and Settings. Several bridges can change in one Save, including swaps and chains (for example 1002→1008 and 1007→1002 together). AllStar restarts once; bridges that were linked are linked again on their new numbers.

- Everything is checked first (numbers unique, not the main node, not 1999, not already defined by something else). Any refusal says why and nothing is saved.
- If anything fails after the change starts, every file is put back and AllStar is restarted on the old numbers.
- D-Star, Zello, Beacon and Net Bridge cards are not renumbered here and say so in plain words.
- Backups of each changed file are kept under `/var/lib/allscan-reimagined/bridge-setup/backups/<time>-renumber/`.
- Helper: `scripts/asr-bridge-renumber.py` (`self-test`), reached through `asr-bridge-setup-helper.py bridge-renumber-plan|bridge-renumber`.
