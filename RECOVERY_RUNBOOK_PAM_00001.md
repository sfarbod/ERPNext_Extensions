# Production Recovery Runbook — PAM-00001 (erpnext_extensions 5.8.19)

**Site:** https://erp.espadpharmed.com  
**Migration:** `PAM-00001`  
**Completed RAL to reconcile:** `l5a1cj7iim`  
**Plan hash:** `00fc86ed10ef0d7d83fb9753e1541cc8f0c1d86b776dc634e32940c1f04095e6`  
**Mapping hash:** `407d10057e4c7a29ea7332a3e903dc92b7f9552f5bc6aeccdc74797459dfcb23`  
**Idempotency key:** `dryrun-00fc86ed10ef0d7d`

**Do not run this runbook until 5.8.19 is installed.**  
**Do not execute RAL again for the 50 vouchers in `l5a1cj7iim`.**

---

## Phase A — Preflight

1. Take an approved Production backup (site DB + files) per ops procedure.
2. Install / verify app version:

```bash
bench --site <production-site> list-apps | grep erpnext_extensions
# expect 5.8.19

bench --site <production-site> migrate
bench --site <production-site> clear-cache
# restart workers if required so RQ picks up new code
```

3. Capabilities check:

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.capabilities
Authorization: token <API_KEY>:<API_SECRET>
```

Expect:
- `api_version` contains `v1.1` (or newer)
- endpoint list includes `...api.reconcile_ral`
- `async_execute_default: true`
- masters out of scope

4. Inspect run + RAL (read-only):

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.status
{"migration_id": "PAM-00001"}
```

Confirm RAL `l5a1cj7iim` is Completed with 50 Reposted items (Desk or Resource API).

Expected pre-reconcile unique picture:
- Reposted: 950
- Audit-gap (Source Updated / Failed but RAL done): 50
- Not started: 57

---

## Phase B — Reconcile (no new RAL)

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.reconcile_ral
Authorization: token <API_KEY>:<API_SECRET>
Content-Type: application/json

{
  "migration_id": "PAM-00001",
  "ral_name": "l5a1cj7iim",
  "confirm": "RECONCILE_COMPLETED_RAL",
  "expected_plan_hash": "00fc86ed10ef0d7d83fb9753e1541cc8f0c1d86b776dc634e32940c1f04095e6",
  "expected_mapping_hash": "407d10057e4c7a29ea7332a3e903dc92b7f9552f5bc6aeccdc74797459dfcb23"
}
```

Success criteria:
- `executed_new_ral: false`
- `vouchers_newly_reconciled` ≈ 50 (or `idempotent_replay: true` on repeat)
- `unique_status_counts.Reposted` = **1000**
- Historical Failed `error_message` values remain on logs
- `last_ral` on run becomes `l5a1cj7iim`

Re-call `status` and confirm:
- Reposted: **1000**
- Pending / not started: **57**
- Failed (unresolved unique): **0**

If any validation fails, **STOP**. Do not resume.

---

## Phase C — Resume (57 only, async)

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.execute
Authorization: token <API_KEY>:<API_SECRET>
Content-Type: application/json

{
  "confirm": "EXECUTE_PARTY_ACCOUNT_MIGRATION",
  "idempotency_key": "dryrun-00fc86ed10ef0d7d",
  "migration_id": "PAM-00001",
  "plan_hash": "00fc86ed10ef0d7d83fb9753e1541cc8f0c1d86b776dc634e32940c1f04095e6",
  "update_party_masters": 0,
  "run_async": 1
}
```

Expect immediate response with `async: true`, `status: Queued`, `background_job_id`.

Poll:

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.status
{"migration_id": "PAM-00001"}
```

Until status is `Completed` or `Partially Completed` / `Failed`.

Constraints:
- Batches ≤ 50 unique vouchers
- Must **not** create RAL for the 1000 already-Reposted vouchers
- Only the 57 not-started vouchers may be source-updated + RAL’d
- Masters remain untouched

---

## Phase D — Verify

```http
POST /api/method/erpnext_extensions.iran_accounting.party_account_migration.api.verify
{
  "migration_id": "PAM-00001",
  "excel_path": "private/files/<approved-mapping-xlsx>"
}
```

Verify:
- All 1,057 eligible vouchers
- PI `credit_to` / PE `paid_to` / JE Account `account`
- Active mapped GL / PLE on old account = 0 where required
- Open Purchase Invoices (315 previously identified) outstanding + account OK
- Trial Balance debit = credit
- No Supplier Party Account master changes
- All RAL refs Completed

Do **not** treat the run as successful until verify passes.

---

## Rollback note

Document-scope rollback remains:

```http
POST .../api.rollback
{"confirm": "ROLLBACK_PARTY_ACCOUNT_MIGRATION", "migration_id": "PAM-00001"}
```

Require explicit approval. Rollback does not reverse Supplier masters.
Ultimate recovery: pre-change DB backup.
