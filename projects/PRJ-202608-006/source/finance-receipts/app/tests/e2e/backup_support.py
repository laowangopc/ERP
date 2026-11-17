"""Use the pinned real restic only with new synthetic repositories."""
import json
from finance_receipts.backup.restic import BackupService, SubprocessResticRunner
from finance_receipts.security.credentials import RESTIC_REPO_A_PASSWORD_ACCOUNT, RESTIC_REPO_B_PASSWORD_ACCOUNT
from support import PROJECT


def backup_and_restore(wb, root, repository_id):
    repositories = {name: root / f"repo-{name}" for name in ("A", "B")}
    for path in repositories.values():
        path.mkdir(parents=True)
    # Deliberately initialize only this repository; the other cannot satisfy it.
    runner = SubprocessResticRunner(PROJECT / ".runtime/tools/restic/0.19.1/restic.exe")
    account = {"A": RESTIC_REPO_A_PASSWORD_ACCOUNT, "B": RESTIC_REPO_B_PASSWORD_ACCOUNT}[repository_id]
    secret = "synthetic-rehearsal-" + repository_id
    wb.credentials.values[account] = secret
    result = runner.run(("init",), env={"RESTIC_REPOSITORY": str(repositories[repository_id]), "RESTIC_PASSWORD": secret}, timeout_seconds=30)
    assert result.returncode == 0 and not result.timed_out
    staging = root / "staging"
    staging.mkdir()
    service = BackupService(data_root=wb.root, repositories=repositories, credentials=wb.credentials, runner=runner, staging_parent=staging)
    backed = service.backup(repository_id)
    assert backed.verification_status == "VERIFIED"
    restored = root / "restore"
    restored.mkdir()
    result = service.restore(repository_id, backed.snapshot_id, restored)
    report = result.report
    (root / "restore-report.json").write_text(json.dumps({"repository": repository_id, "synthetic_only": True, "database_ok": report.database_ok, "audit_chain_ok": report.audit_chain_ok, "evidence_hashes_ok": report.evidence_hashes_ok, "manifest_ok": report.manifest_ok, "errors": report.errors}), encoding="utf-8")
    assert report.ok, report.errors
    report.close()
    return restored
