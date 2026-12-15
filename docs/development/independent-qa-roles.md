# Independent ASR QA/QC roles and scope

## Owner-approved standing QA/QC role — December 8, 2026

Adam (N7XAK, @adamkelly26-dotcom) is officially recognized as an independent AllScan Reimagined QA/QC tester alongside Thomas (@rickedtt).

Adam's role follows his December 5–6 collaboration proposal: read-only public ASR repository access, independent source review, regression and functional testing, installer and upgrade validation, security/privacy review, desktop/mobile usability testing, and reproducible defect reports with suggested fixes. His AI assistants may help within the same scope.

### Access and authority

- Public ASR source, public issues, and isolated local copies/test environments only. No private Netoholics repository access or production credentials.
- Adam is explicitly authorized to file new public ASR bug reports, QA findings and enhancement issues directly under his GitHub account, and comment on existing public issues with test evidence or suggested fixes. No advance owner approval is required for ordinary issue submissions.
- No code write, branch modification, merge, release, deployment, moderation, administrative, or repository-wide issue triage/management authority granted.
- The owner retains development and release decisions. Suggested fixes are advisory; no direct repository changes without separate explicit owner authorization.
- Do not create or start additional VMs on the shared development server. Use only specifically authorized existing test environments or Adam's own isolated systems. Do not modify live nodes or disrupt nets without authorization.
- Report version/commit, platform, expected/actual behavior, reproducible steps, PASS/FAIL/NOT TESTED, and redacted evidence. Never publish credentials or private operational data.

### Coordination

Thomas retains the existing assigned acceptance work; Adam may provide independent ASR field QA, review and additional evidence on agreed public issues. This recognition does not reinstate the former mandatory two-tester gate or invalidate already accepted results. Adam is not assigned private Netoholics duties.

Prior field QA: Beta 8.7.2 to 8.8.2 browser upgrade passed; observations tracked in #454, #455 and #456. Actual rollback and separate stock AllScan post-update verification were not performed in that report.

This issue is a standing role and QA coordination record, not a release blocker or a request to grant write access.

Historical owner authorization: [ASR issue #491](https://github.com/ke7wil-bridge/allscan-reimagined/issues/491). Closure of the tracking issue does not terminate the role or confer additional access.
