# OpsPilot Disaster Recovery Plan

## 1. Recovery Objectives (Targets)
- **RPO (Recovery Point Objective):**
  - Production PostgreSQL with WAL/PITR: **<= 5 minutes** (target; verified only after managed DB PITR test)
  - Encrypted daily snapshot fallback: **<= 24 hours**
- **RTO (Recovery Time Objective):**
  - Application server / container restart: **<= 5 minutes**
  - Database restore from encrypted backup into isolated instance: **<= 30 minutes** (local SQLite isolated restore measured in milliseconds; full production PostgreSQL restore depends on dataset size)

## 2. Failure Scenarios & Playbooks

| Scenario | Immediate Containment | Recovery Procedure |
| :--- | :--- | :--- |
| **Database Failure / Corruption** | Route traffic to maintenance mode; stop writers. | Restore latest verified encrypted backup (`scripts/backup_and_verify_restore.py` / `pg_restore`) or Neon/RDS PITR into a new instance; update `DATABASE_URL`; verify `/readyz`. |
| **Application Server Failure** | Load balancer removes unhealthy instance (`/readyz` fails). | Roll out known-good container image tag; verify `/health` and `/readyz`. |
| **Credential / Secret Exposure** | Revoke compromised PAT / API key / JWT signing key immediately. | Rotate `SECRET_KEY`, `OPSPILOT_APPROVAL_SECRET`, `ENCRYPTION_KEY` (keep old key in `ENCRYPTION_PREVIOUS_KEYS` during re-encryption), and GitHub/SMTP/LLM keys; review `audit_logs`. |
| **Failed Database Migration** | Halt deployment; **never** reset production DB. | Run `alembic downgrade -1` or restore pre-migration encrypted snapshot. |
| **LLM / GitHub / MCP Outage** | Circuit-break external calls; preserve pending approvals. | OpsPilot falls back safely without executing unapproved writes; retry only idempotent read syncs. |

