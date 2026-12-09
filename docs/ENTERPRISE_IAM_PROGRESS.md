# OpsPilot Enterprise IAM Implementation Progress

- **Original Branch:** `main`
- **Baseline Commit:** `94e2a49` (`Update README with operational truthfulness, workspace HMAC, and test suite updates`)
- **Development Branch:** `feature/enterprise-iam`

## Phase Checklist
- [x] **Phase 0 — Git preparation**: Verified clean working tree, recorded baseline `94e2a49`, created and switched to `feature/enterprise-iam`.
- [x] **Phase 1 — Repository analysis**: Inspected `models.py`, `auth.py`, `company.py`, `deps.py`, `security.py`, `config.py`, `db.py`, `frontend` auth/company pages, and existing test suites.
- [x] **Phase 2 — Database architecture**: Extended `User`, `Workspace`, `WorkspaceMember`, `WorkspaceInvitation`; added `OrganizationDomain` & `AuthSession`; added Alembic migration `0001_enterprise_iam.py` + `db.py` column migration.
- [x] **Phase 3 — Organization and administrator verification**: Implemented DNS TXT challenge generation & backend verification (`dns_verification.py`), manual fallback, duplicate domain prevention, and unverified-org operational block (`get_verified_workspace_member`).
- [x] **Phase 4 — Employee onboarding**: Disabled `/api/auth/register/individual` (`403`), enforced verified domain matching, HR record confirmation, duplicate invite prevention, hashed-only token storage, read-only `/invite/validate`, resend, and atomic single-use acceptance.
- [x] **Phase 5 — Authentication and authorization**: Added RFC 6238 TOTP MFA (`totp.py`, `/mfa/enroll`, `/mfa/verify-setup`, `/mfa/challenge`, `/mfa/disable`), OAuth2 refresh-token rotation + reuse detection (`/refresh`, `/sessions`), and active `membership_status` enforcement.
- [x] **Phase 6 — AI and integration security**: Enforced `get_verified_workspace_member` on `/api/chat/message`, `/api/integrations`, `/api/approvals/{id}/approve`, and revalidated requester active membership + org verification inside `ApprovalService.approve_and_execute`.
- [x] **Phase 7 — Frontend implementation**: Added `AcceptInvitePage.tsx` (`/accept-invite`), updated `LoginPage.tsx` (MFA challenge + DNS TXT display), upgraded `CompanyManagementPage.tsx` (Org Verification, HR-confirmed invites, viewer role, Resend/Revoke, Suspend/Reactivate, MFA & Sessions).
- [x] **Phase 8 — Employee lifecycle and monitoring**: Implemented suspension, offboarding (session/refresh/approval revocation), reactivation, ownership transfer, last-admin protection, and audit logging.
- [x] **Phase 9 — Testing**: Verified `test_enterprise_iam_security.py` + 75 tests across 11 suites passing, plus `npm run build` (`tsc -b && vite build`) passing.
- [x] **Phase 10 — Documentation**: Updated progress & migration/rollback documentation.
- [x] **Phase 11 — Final Git validation**: Verified `main` untouched at `94e2a49` and all changes committed on `feature/enterprise-iam`.
