# ASR #562 — Apache log storage exhaustion (investigation)
 
## Evidence, 2026-12-16
- Field report: Debian 13 ASL3, 32 MiB Apache log tmpfs full and logrotate failed before upgrading 8.8.2 to 8.9.2. Moving a verified old log enabled recovery. No causal evidence against the upgrade.
- ASR tracked source does not provision this mount or Apache rotation policy. ASL3 Pi Appliance documentation explicitly describes volatile logs to reduce media writes (https://allstarlink.github.io/install/debian/deb-appliance/); upstream discussion confirms Apache logs may be on tmpfs (https://community.allstarlink.org/t/asl2-running-out-of-disk-space-due-to-var-log-syslog/25077). Upstream Pi image build source explicitly appends a 32 MiB /var/log/apache2 tmpfs to /etc/fstab: https://github.com/AllStarLink/asl3-pi-image/blob/d36452e729ae00a5319f4ff88f97da707f309bef/modules/asl3/start_chroot_script#L65-L74. The capacity is an ASL3 image design choice, not an ASR installer setting. Exact tester configuration provenance remains unverified.
- Existing QA node 641893, Debian 12: Apache logs on ext4 root, not tmpfs; Apache-owned logrotate stanza daily, rotate 14, compress, delaycompress. Active access log was 206,035,430 bytes; logrotate executable and timer not found in the read-only probe. Apache/Asterisk active. This node is not a representative Pi appliance.
- Existing dev host, isolated Debian 13 ASR image, 32 MiB tmpfs, no network, 128 MiB container memory limit, no service entrypoint: actual host logrotate 3.22.0 with synthetic Apache-style policy failed at zero free bytes when gzip attempted to compress an old log. Both originals archived and SHA-256 verified outside tmpfs. Removing only the verified old synthetic log freed 8 MiB; forced fixture retry passed. Real Apache reload hooks deliberately excluded. Evidence: dev host QA directory asr-562-fixture-KNalbs/result-2.txt. Initial attempt failed due to fixture archive permissions; unprivileged rerun passed.
 
## Candidate ASR mitigation (not released)
Read-only filesystem capacity/inode check on /var/log/apache2 during the existing runtime health probe. Warn at 75%, critical at 90%; unknown is a warning. Report available MiB and safe operator action. No added polling, mount resizing, log enumeration, log deletion, rotation, reload, or OS policy changes. Thresholds are provisional; they cannot guarantee adequate compression headroom on all workloads. On shared filesystems the metric includes non-Apache data.
 
## Candidate qualification
- Existing post-boot health self-test and all 12 new storage assertions passed on dev host, candidate commit 4ed05db2d4f70138ac4dd65cc8406ad2cfc7b8ec.
- Actual 32 MiB tmpfs probe: healthy at 0%, warning at 75%, critical at 90% and 100%, healthy after synthetic file removal. No live paths or services involved. Evidence: asr-562-fixture-KNalbs/storage-probe.txt and source-tests.txt.

## Remaining qualification
Obtain tester mount source/options and fstab provenance, platform/image/package versions, effective Apache logrotate configuration, timer/cron schedule, failure journal and timestamped sizes/growth (metadata only). Evaluate polling-generated access traffic versus other writers without collecting IPs, URLs, or credentials. Check available space for compression, retention/rotation cadence and persistent archive policy with platform owner. Compare other supported appliance and ordinary Debian configurations. Do not edit package-owned policy until ownership and backup/recovery plan are verified. Test Debian 13 packaged logrotate, real Apache graceful reload and low-memory representative existing QA target before release; do not change production or create VMs. Keep separate from 8.9.3 unless evidence establishes release-blocking regression.

## Outcome for rc.1, 2026-12-18
- Cause on the ASR side: one open dashboard tab polled four fast activity feeds every 250 ms. Test node 641893's access log shows about 7,300 lines (2.1 MB) an hour while a tab was open and about 12 lines an hour without one; the four fast feeds were 95% of the lines.
- Fixed in #615: fast feeds run only for configured bridge kinds, and stop while the tab is hidden (#591). A node without bridges no longer polls them.
- This PR adds the read-only "Web log storage" health check with plain-language guidance.
- Remaining source-side mitigation: a configured bridge still performed one
  full read every 500 ms and one matching activity read every 250 ms. Bound
  both visible cadences to four seconds. That reduces their scheduled one-tab
  request rate from 360 to 30 per minute (about 92%), while visibility changes
  and bridge commands still refresh immediately. The fixture was not rerun;
  field confirmation on a Debian 13 Pi appliance remains required. ASR does
  not change the upstream tmpfs or package-owned logrotate policy.
