# ASRPlus capacity reporting integration

This candidate adds a read-only Capacity Management module to the existing authenticated ASRPlus page. It consumes the same strict aggregate admission telemetry schema as Issue #18; it does not infer classes from the visible connection list or the older configured `capacity` value.

For MasterHub, Phoenix, UK, Kentucky and future Texas, the module displays:

- ordinary pending plus established against the ordinary limit of 60;
- verified-whitelist total;
- verified infrastructure total, including authenticated inter-hub links,
  verified digital bridges and verified Broadcastify;
- physical total and remaining ordinary slots; and
- cumulative capacity rejections and security denials, kept distinct.

The parser rejects extra/duplicate/missing fields, identity mismatch, a limit
other than the configured owner-approved 60, booleans/negative/malformed
counts, invalid generations, future timestamps and stale samples. Missing,
invalid, stale and explicitly unavailable files render “Capacity data
unavailable”; they never reuse the connection count or show zero. The browser
converts the recorded epoch to the viewer's local time. No station identity,
credential, raw journal, policy member or control action is accepted by this
path.

## Production gate

The five fixed-name files must be published outside the web root by the separately reviewed admission telemetry publisher. The ASRPlus status service receives read-only access to that directory. Before deployment, back up the status builder, config, unit, PHP/JS/CSS and generated status; rerun the talker and capacity self-tests; lint PHP/JavaScript; verify the unit; and test authenticated desktop/mobile rendering plus unauthenticated denial. Texas must remain explicitly unavailable until operational.

Deploy this presentation in the coordinated window only with its matching telemetry schema/publisher. Immediate acceptance requires exact parity with each hub's source aggregate, correct class/physical arithmetic, cumulative rejection counters, local-time display, unavailable behavior, no control regression and no exposure through unauthenticated endpoints. Stop rollout on mismatch. Rollback restores the backed-up status/UI/config/unit files and generated snapshot without changing Asterisk, admission enforcement, routing or PR #6.

No production files, services or timers are changed by this branch.
