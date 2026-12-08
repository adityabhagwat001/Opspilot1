# OpsPilot Enterprise IAM Implementation Progress

- **Original Branch:** `main`
- **Baseline Commit:** `94e2a49` (`Update README with operational truthfulness, workspace HMAC, and test suite updates`)
- **Development Branch:** `feature/enterprise-iam`

## Phase Checklist
- [x] **Phase 0 — Git preparation**: Verified clean working tree, recorded baseline `94e2a49`, created and switched to `feature/enterprise-iam`.
- [x] **Phase 1 — Repository analysis**: Inspected `models.py`, `auth.py`, `company.py`, `deps.py`, `security.py`, `config.py`, `db.py`, `frontend` auth/company pages, and existing test suites.
- [ ] **Phase 2 — Database architecture**: Extend `User`, `Workspace`, `WorkspaceMember`, `WorkspaceInvitation`; add `OrganizationDomain` & `AuthSession`; add Alembic + safe column migration.
- [ ] **Phase 3 — Organization and administrator verification**: DNS TXT challenge generation & backend verification, manual fallback, domain uniqueness, verification status enforcement.
- [ ] **Phase 4 — Employee onboarding**: Disable unrestricted `/register/individual`, enforce domain-checked & HR-confirmed invitations, token_hash-only storage, read-only `/invite/validate`, resend, atomic acceptance.
- [ ] **Phase 5 — Authentication and authorization**: Short-lived access tokens, refresh token rotation + reuse detection, TOTP MFA enrollment/verification/recovery, session listing/revocation, membership_status checks.
- [ ] **Phase 6 — AI and integration security**: Verify `get_current_workspace_member` / LangGraph / FastMCP / approval revalidation on deactivated members & unverified orgs.
- [ ] **Phase 7 — Frontend implementation**: Update `LoginPage.tsx` (Org Register + Org Login only), add `AcceptInvitePage.tsx`, upgrade `CompanyManagementPage.tsx` (Team Management, DNS verification, MFA, Sessions).
- [ ] **Phase 8 — Employee lifecycle and monitoring**: Suspension, offboarding (session/refresh/approval revocation), reactivation, last-admin protection, ownership transfer, comprehensive audit logging.
- [ ] **Phase 9 — Testing**: Comprehensive IAM, MFA, invitation, offboarding, multi-tenant isolation, and regression tests.
- [ ] **Phase 10 — Documentation**: Update README, API/migration/rollback/RBAC/security docs.
- [ ] **Phase 11 — Final Git validation**: Secret check, diff review, final report, await user approval before push/PR.
