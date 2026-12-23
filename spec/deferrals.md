# Controlled Deferral Register — AI for E-Commerce

> Governed by `CONV §6` (Risk-Based Rigor — Standard tier deferral cap `<= 10`, non-floor `Minor` defects only, explicit human approval and expiry date required).
>
> Automated verification command:
> `uv run --directory backend --no-sync python ../.agents/skills/sdd-conventions/scripts/check_skills_consistency.py --deferrals ../spec/deferrals.md --cap 10`
>
> **Active deferrals**: `4 / 10` (Closed Beta `v0.1.0-rc3`, human-approved at Stage 2 Gate `A4` on `2026-12-22`). Zero-Deferral Floor items (security, privacy, PII, secrets, CVEs, cost/spend cap, AI grounding/hallucination, HTTP 500, CI/probe gates, and `§5A` legal floor) are never eligible for deferral.

| ID | Severity | Category | Reason | Owner | Expiry | Approved By |
|:---|:---|:---|:---|:---|:---|:---|
| F-25 | Minor | Database / GA Scale | Alembic migrations deferred for Closed Beta (minSize=1 single task); required before GA Multi-AZ (minSize>=2) | Project Owner | 2027-02-28 | Project Owner (Stage 2 A4, 2026-12-22) |
| F-58 | Minor | Performance / GA Scale | Closed Beta steady spend is $0.64-$1.12/d (<= $5/d cap); pre-LLM L2 ordering optimization for GA $40/d and 120 req/s White-Friday peak deferred to GA readiness | Project Owner | 2027-02-28 | Project Owner (Stage 2 A4, 2026-12-22) |
| F-83-SSE | Minor | Frontend Ops / Feature Flag | Build-time NEXT_PUBLIC_CHAT_STREAMING toggle acceptable for Closed Beta; runtime SSE kill-switch deferred to post-beta | Project Owner | 2027-02-28 | Project Owner (Stage 2 A4, 2026-12-22) |
| F-84 | Minor | Infra / Multi-Region | Single-region Closed Beta deployment; adding AWS::Region suffix to global IAM RoleName for multi-region DR deferred to GA | Project Owner | 2027-02-28 | Project Owner (Stage 2 A4, 2026-12-22) |
