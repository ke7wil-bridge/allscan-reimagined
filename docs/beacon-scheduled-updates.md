# Scheduled Beacon update discovery (#511)

This initial slice is read-only. The vendor manifest is compared to the
installed binary. A changed digest is not proof of a newer version and is
not permission to install. The checker never reads the enrollment config
or invokes the installer, and logs no vendor response body.

Run `python3 scripts/asr-beacon-update-check.py` to get a JSON result.
A matching artifact requires no action. A changed artifact requires the
operator's authorized key and the existing official installer workflow.
See #432 for the binding vendor contract. Unattended installation remains
blocked pending an upstream-approved noninteractive authorization path.

Optional example units in scripts/systemd are not automatically installed
or enabled by ASR. Their default schedule is 03:35 local time. On MasterHub
use an explicit America/Phoenix override, within its 03:00–03:45 slot.
Do not enable a persistent catch-up timer for a future disruptive update.
No global maintenance override is needed for read-only discovery.

Remaining: authenticated Settings status, operator notification, package
lifecycle integration, vendor-approved unattended update and real upgrade
and rollback qualification. No vendor runtime or credential is bundled.
