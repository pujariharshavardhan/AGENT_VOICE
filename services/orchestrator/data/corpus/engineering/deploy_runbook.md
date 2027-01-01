---
title: Payments API — deploy runbook
owner: Platform team
acl: [all, eng]
version: 12
uri: aria://wiki/eng/payments-deploy
---
# Release 2026.11.3
## What changed in the deploy
The 2026.11.3 deploy of payments-api moved card tokenisation to the new vault service, raised the connection pool from 40 to 80, and enabled idempotency keys on refunds. Rollback is a single helm rollback to 2026.11.2.
## Known issues
Retry storms were seen in staging when the vault service was cold; a warm-up job now runs before traffic shifts.
