"""Trusted local integration adapters for ASR #568 (source qualification only).

No CLI for mutation. Existing authorization, systemd ownership and operation-
specific verification remain the responsibility of installed entry points.
"""
import re
import uuid

# Stable namespace and source identities prevent duplicate execution on retry.
NAMESPACE = uuid.UUID("65c7308a-ef4e-4df0-8386-7ad25d05e89d")
JOB = re.compile(r"[0-9]{8}-[0-9]{6}-[a-f0-9]{8}")
BACKUP = re.compile(r"[A-Za-z0-9._-]{1,96}")
SNAPSHOT = re.compile(r"[a-f0-9]{64}")
BACKUP_SNAPSHOT = re.compile(r"[a-f0-9]{8,64}")


def request_id(kind, reference):
    return str(uuid.uuid5(NAMESPACE, kind + ":" + reference))


def valid_job(job):
    if not isinstance(job, str) or not JOB.fullmatch(job):
        raise ValueError("Invalid existing updater job identity.")
    return job


def public_update_proven(job, evidence):
    """Match the independent #555 completion proof, not just worker exit."""
    return (isinstance(evidence, dict) and evidence.get("ok") is True
            and evidence.get("node") == "641890" and evidence.get("jobId") == job
            and isinstance(evidence.get("installedVersion"), str)
            and isinstance(evidence.get("sha256"), str)
            and SNAPSHOT.fullmatch(evidence["sha256"]) is not None
            and all(evidence.get(key) is True for key in
                    ("healthVerified", "storageVerified", "backupVerified",
                     "echoLinkVerified", "configurationVerified")))


def run_public_virtual_update(coordinator, backend, job):
    """Candidate hook around the already owner-authorized #555 worker.

    Call only from the existing qualified job runner; never from queue/status
    routes. The coordinator is outermost; backend retains its own legacy locks.
    """
    job = valid_job(job)
    with coordinator.admit("install", request_id("install", job), reference=job) as op:
        # Queued job authorization and exact release verification stay in #555.
        if backend.read_status(job).get("state") != "queued":
            op.cancel_before_start()
            raise RuntimeError("Existing updater job is not queued.")
        op.start()
        result = backend.run_job(job)
        if result != 0:
            return result
        if not public_update_proven(job, backend.public_completion_evidence(job)):
            return 1
        op.finish_verified()
        return 0


def run_public_virtual_rollback(coordinator, backend, job):
    """Same admission and recovery binding as an update, for a user rollback."""
    job = valid_job(job)
    with coordinator.admit("install", request_id("install", job), reference=job) as op:
        status = backend.read_status(job)
        if status.get("state") != "queued" or status.get("rollback") is None:
            op.cancel_before_start()
            raise RuntimeError("Existing rollback job is not queued.")
        op.start()
        result = backend.run_rollback(job)
        if result != 0:
            return result
        evidence = backend.public_rollback_evidence(job)
        if not (isinstance(evidence, dict) and evidence.get("ok") is True
                and evidence.get("jobId") == job and evidence.get("echoLinkVerified") is True
                and evidence.get("healthVerified") is True):
            return 1
        op.finish_verified()
        return 0


def recover_public_virtual_update(backend, job):
    """Recover the exact bound job; never start or replay an update."""
    job = valid_job(job)
    status = backend.read_status(job)
    if status.get("state") == "complete" and status.get("rollback") is not None:
        evidence = backend.public_rollback_evidence(job)
        return "succeeded" if evidence.get("ok") is True and evidence.get("jobId") == job else None
    if status.get("state") == "complete":
        return ("succeeded" if public_update_proven(
            job, backend.public_completion_evidence(job)) else None)
    if (status.get("state") == "failed" and status.get("manualInterventionRequired") is False
            and status.get("restoration") in ("not_needed", "succeeded")):
        # The job refused before changing anything, or its own recovery
        # already restored the node. Clear only on fresh independent proof.
        evidence = backend.public_failure_evidence(job)
        return ("recovered" if isinstance(evidence, dict) and evidence.get("ok") is True
                and evidence.get("jobId") == job and evidence.get("healthVerified") is True
                and not backend.active_jobs() else None)
    if not backend.requires_recovery(status):
        return None
    # The #555 integration must add expected_job and validate it while holding
    # its own guard. Never call the existing unbound recovery entry point.
    outcome = backend.recover(expected_job=job)
    if (outcome.get("ok") is True and outcome.get("jobId") == job
            and outcome.get("status") in ("restored", "not_needed")
            and not backend.active_jobs()):
        return "recovered"
    return None


def backup_proven(result):
    return (isinstance(result, dict) and result.get("ok") is True
            and result.get("status") == "verified"
            and isinstance(result.get("snapshot_id"), str)
            and BACKUP_SNAPSHOT.fullmatch(result["snapshot_id"]) is not None)


def run_verified_backup(coordinator, reference, execute, verify):
    """Wrap one outer backup/capture; nested captures must not reacquire.

    execute() runs as the existing backup user and returns the exact invocation
    result; verify() must independently bind the snapshot to this invocation
    and prove worker/cgroup completion, returning the unique full snapshot ID.
    Never use a stale status file alone.
    """
    if not isinstance(reference, str) or not BACKUP.fullmatch(reference):
        raise ValueError("Invalid backup invocation identity.")
    with coordinator.admit("backup", request_id("backup", reference),
                           reference=reference) as op:
        op.start()
        result = execute()
        if not backup_proven(result):
            raise RuntimeError("Backup completion could not be verified.")
        full_id = verify(reference, result)
        if (not isinstance(full_id, str) or not SNAPSHOT.fullmatch(full_id)
                or not full_id.startswith(result["snapshot_id"])):
            raise RuntimeError("Backup identity could not be verified.")
        op.finish_verified()
        return result


def run_scheduled_reboot(coordinator, invocation, boot_id, blockers, request):
    """Candidate hook; blockers and request are existing trusted host functions."""
    if not isinstance(invocation, str) or not BACKUP.fullmatch(invocation):
        raise ValueError("Invalid reboot invocation identity.")
    if str(uuid.UUID(boot_id)) != boot_id:
        raise ValueError("Invalid boot identity.")
    reference = invocation + ":" + boot_id
    with coordinator.admit("reboot", request_id("reboot", invocation),
                           reference=reference) as op:
        reasons = blockers()
        if reasons:
            op.cancel_before_start()
            return {"status": "deferred", "reasons": reasons}
        op.start()
        request()
        # Successful systemctl request is not proof of a completed reboot.
        return {"status": "requested"}


def recover_reboot(reference, current_boot_id, verify_health):
    """Only a changed boot ID plus trusted health/idle-worker proof may clear."""
    try:
        invocation, previous = reference.split(":")
        if not BACKUP.fullmatch(invocation) or str(uuid.UUID(previous)) != previous:
            return None
        if str(uuid.UUID(current_boot_id)) != current_boot_id or previous == current_boot_id:
            return None
    except (ValueError, AttributeError):
        return None
    return "succeeded" if verify_health(invocation, previous, current_boot_id) is True else None
