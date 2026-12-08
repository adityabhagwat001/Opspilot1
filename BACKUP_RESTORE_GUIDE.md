# OpsPilot Backup & Restore Guide

## 1. Backup Scope
All critical system, identity, governance, and audit records are covered:
- `users` (accounts, Argon2id/bcrypt hashes, verification state)
- `workspaces`, `workspace_members`, `workspace_invitations`
- `integration_connections` (encrypted secrets)
- `approval_requests`, `consumed_approval_tokens`
- `audit_logs`, `agent_conversations`, `monitored_repositories`, `workflow_failures`, `fix_proposals`

## 2. Encryption & Key Management
- Backups are encrypted at rest using authenticated symmetric encryption (`Fernet` / `MultiFernet`) keyed by `ENCRYPTION_KEY` (with rotation support via `ENCRYPTION_PREVIOUS_KEYS`).
- Unencrypted backups must **never** be committed to Git or stored in public buckets.
- Store `ENCRYPTION_KEY` in a separate secrets manager (e.g., AWS Secrets Manager / GCP Secret Manager / HashiCorp Vault) independent of the backup storage bucket.

## 3. Recommended Production Schedule
- **Automated Daily Full Backup:** `pg_dump` encrypted -> off-site object storage (S3/GCS with SSE-KMS and Object Lock), 30-day retention.
- **Point-in-Time Recovery (PITR):** Managed PostgreSQL WAL archiving (Neon / RDS / Cloud SQL) with 7–14 day PITR window.

## 4. Running Encrypted Backup & Isolated Restore Verification
```bash
python scripts/backup_and_verify_restore.py --output-dir ./backups --verify-restore
```
- The `--verify-restore` flag decrypts the backup into a temporary isolated directory, runs `PRAGMA integrity_check`, validates row counts across all critical tables, and never overwrites the live database.

