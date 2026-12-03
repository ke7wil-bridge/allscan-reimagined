# Opt-in private ASRPlus login

Normal ASR authentication is unchanged. The packaged compatibility models support an optional rolling private session (365 days, renewed after 30 days). This is intended only for a dedicated trusted private HTTPS proxy, not a public or shared listener. A long-lived token increases the impact of theft; use only where this lifetime is explicitly approved. Treat the token like a credential. Logout deletes its server-side record; expiry, password changes, account deletion/recreation, and permission changes are checked against authoritative server state. Disabling an account advances its authentication revision, so re-enabling it cannot revive an old private session even if the token was never presented while disabled. Do not restore stale session databases from backup.

## Configuration (after release qualification)

Provision a dedicated loopback-bound Apache listener reachable only through the approved authenticated VPN HTTPS proxy. Do not enable the policy on a wildcard or publicly proxied virtual host. Do not use Host, X-Forwarded-For or any client-controlled header to grant policy. Both server and peer addresses must be loopback; a proxy configuration that replaces REMOTE_ADDR must be qualified separately. The local web worker must have PHP PDO SQLite support.

Create a persistent directory outside the web root owned by the web worker, mode 0700 (for example /var/lib/allscan-reimagined/private-login). Configure the following server-controlled Apache environment variables only on the dedicated listener, adapting the directory to the installation:

```apache
SetEnv ASR_PRIVATE_LOGIN 1
SetEnv ASR_PRIVATE_SESSION_DB /var/lib/allscan-reimagined/private-login/sessions.sqlite3
```

The database is created with restrictive permissions. This local configuration and database are outside the replaced ASR web tree. A failed or unsafe session store rejects private authentication rather than falling back to public credentials. A user must sign in once to establish a private token; the legacy cookie cannot be upgraded without credentials. Use the same isolated listener for login, dashboard and API paths. Retain CSRF protection in the external login adapters; an expired submission must be rejected and redirected to a fresh form, not replayed. Keep the session store out of reports, logs, and public backups. Reapplying private-login support over a release that lacks it advances every existing account revision, preventing tokens from reviving after rollback and reinstall. Revoke all private sessions by disabling the private listener policy and deleting its session records while the listener is offline; ordinary authentication then remains unchanged.

## Verification / rollback

Run the isolated PHP lifecycle test against every packaged compatibility model. Before enabling the policy on a node, qualify the private proxy topology, stale login and logout forms, cookie attributes and public isolation using real HTTP requests. Verify login, API, dashboard, logout, scheduled integrity reapply, update and rollback in disposable QA. Do not change the immutable installed release or bypass integrity verification. Existing external ASRPlus login adapters and proxy configurations are site-specific and must be qualified separately. To roll back, remove the opt-in from the private listener, validate Apache configuration, reload, and clear private cookies/sign in using ordinary authentication. No production node configuration is changed by this code alone.
