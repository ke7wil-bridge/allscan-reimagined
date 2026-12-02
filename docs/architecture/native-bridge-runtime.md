# Native bridge runtime requirement

ASR supports native ASL3 as the default and an explicitly configured container-host backend where qualified. Docker being installed does not select the container backend.

Native provisioning uses independent managed DMR, YSF, P25, NXDN and M17 runtimes. Optional external runtime integrations have their own installation and qualification requirements. The provisioning backend must validate resource ownership, local node and port collisions, supported architecture, package integrity and plan freshness. Credentials stay in protected runtime configuration.

A native activation failure must roll back without silently switching to a container backend. Each runtime must preserve its service boundaries, health checks, audit records, safe updates and rollback. The optional container-host backend uses the explicit provisioning profile and restricted host broker.
