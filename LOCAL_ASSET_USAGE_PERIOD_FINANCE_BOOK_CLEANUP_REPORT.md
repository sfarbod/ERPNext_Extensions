# Local Asset Usage Period Finance Book Cleanup Report

**Verdict: PASS** (Asset Usage Period / Replan Log scope)

**Date:** 2026-12-15  
**Scope:** LOCAL / `development.localhost` only — no Production deployment performed.

---

## A. Environment

| Item | Value |
|------|--------|
| Site | `development.localhost` |
| Database | `_19b2f83259cbf92a` |
| Company | اسپاد فارمد دارو |
| Source Finance Book | مالی |
| Frappe | 16.65.0 |
| ERPNext | 16.63.0 |
| erpnext_extensions | 5.8.20 |
| HRMS | 16.60.3 |

### Backups

| Backup | Path | Notes |
|--------|------|--------|
| Pre-mutation (this task) | `sites/preserved_dev_backups/aup_fb_cleanup_20261215_180838/` | DB + public/private files; `gzip -t` OK on database dump |
| Prior RAL cleanup (preserved) | `sites/preserved_dev_backups/local_ral_cleanup_20261215_160059/` | **Not restored / not overwritten** |

Fresh backup artifacts:

- `20261215_213839-development_localhost-database.sql.gz` (~593M)
- `...-files.tar` / `...-private-files.tar`
- `...-site_config_backup.json`

---

## B. Root Cause

### Actual field location

**`Asset Usage Period` has no `finance_book` column** (standard or custom).

The Link that blocked Finance Book master deletion lives on the child DocType:

| DocType | Field | Type | Notes |
|---------|-------|------|--------|
| **Asset Usage Replan Log** | `finance_book` | Link → Finance Book | Read-only audit stamp written at replan time |

Parent investigated:

| Parent AUP | Docstatus | Asset | Replan rows with مالی |
|------------|-----------|-------|------------------------|
| `AUD-AUP-2026-00136` | Submitted (1) | `4024` | **61** |

### Why مالی remained

After FBM-00003 cleared operational AFB / ADS / AVA / JE / GL references, these **historical replan audit rows** still stored `finance_book = مالی`. They do not drive depreciation math; they record the Finance Book context at replan.

### Dependency analysis (asset `4024`)

| Dependency | Finding |
|------------|---------|
| Asset Category | `ماشین آلات و تجهیزات 8 ساله مستقیم` (no change in this task) |
| Asset Finance Book (on Asset) | One row; `finance_book` already empty |
| Active ADS | `ACC-ADS-2026-15298` (submitted); 61 schedule rows; FB empty |
| Replan log amounts / old_ads / new_ads | Historically meaningful audit; **preserved** |
| GL / JE with مالی | 0 before and after |
| Downstream calc impact of clearing replan FB | **None** — stamp only |

### Why standard document `save()` was insufficient

Parent AUP is **submitted**. Child `finance_book` is **read_only**. Replan itself inserts children via `db_insert`. Clearing requires an auditable, controlled `db_set` on the child only (documented justification below).

---

## C. Implementation

### Approach chosen

Dedicated Web Service under `erpnext_extensions/iran_accounting/asset_usage_period_finance_book_cleanup/` (mirrors `finance_book_migration` patterns).

Standard ERPNext UI update of submitted AUP children was not viable without bypassing read-only / submitted constraints; a narrow, audited API is the least invasive supported path.

### API methods

Module path prefix:

`erpnext_extensions.iran_accounting.asset_usage_period_finance_book_cleanup.api`

| Method | Behavior |
|--------|----------|
| `dry_run` | Inventory + classify + plan hash; optional persist `AUP Finance Book Cleanup Run` |
| `execute` | Requires `confirm=EXECUTE_AUP_FINANCE_BOOK_CLEANUP`, `idempotency_key`, validated `plan_hash`; clears only child `finance_book` |
| `status` | Run counts / errors |
| `verify` | No remaining مالی on replan logs; protected fields unchanged |
| `recovery` | Guidance, or restore with `confirm=RESTORE_AUP_FINANCE_BOOK` from log before-images |
| `capabilities` | Tokens / endpoint list |

### `db_set` justification

- Parent submitted; child field read_only.
- Same family as replan_service `db_insert` for audit children.
- Clears **only** `Asset Usage Replan Log.finance_book`.
- Does not cancel/delete AUP, does not touch ADS amounts, Asset values, GL, or JE.

### Audit DocTypes

- `AUP Finance Book Cleanup Run` (`AUPFB-.#####`)
- `AUP Finance Book Cleanup Log` (per-row before-image: `previous_finance_book`)

### Files added / changed

```
erpnext_extensions/iran_accounting/asset_usage_period_finance_book_cleanup/
  __init__.py
  auth.py
  api.py
  service.py
  tests/__init__.py
  tests/test_aup_fb_cleanup.py
erpnext_extensions/erpnext_extensions/doctype/aup_finance_book_cleanup_run/
erpnext_extensions/erpnext_extensions/doctype/aup_finance_book_cleanup_log/
```

---

## D. Execution (Local)

| Metric | Count |
|--------|-------|
| Matching replan log rows | 61 |
| Eligible | 61 |
| Blocked | 0 |
| Successfully updated | **61** |
| Failed | 0 |
| Skipped | 0 |
| Parent AUP documents | 1 (`AUD-AUP-2026-00136`) — **retained, still submitted** |
| Retained blockers | 0 |

| Run | ID | Status |
|-----|-----|--------|
| Dry-run persist | `AUPFB-00001` | Planned |
| Execute | `AUPFB-00002` | **Verified** |
| Plan hash | `5b4f33ae8630c668a5af3f57a7996026b324e8835938202fe527bc7642b31f06` | |

Idempotent re-execute with same `idempotency_key` returned existing Completed run (no double-clear side effects).

---

## E. Regression and Integrity

| Check | Result |
|-------|--------|
| AUP header (asset, dates, mode, %, company, docstatus) | Unchanged |
| AUP not deleted | Pass (128 AUP docs remain; target intact) |
| Replan protected fields (old/new ads, amounts, schedule_date) | Fingerprint equal |
| All 61 `finance_book` cleared to empty | Pass |
| ADS schedule fingerprint (`ACC-ADS-2026-15298`, 61 rows) | Equal |
| Asset `4024` values (`value_after_depreciation` 11,172,306,681) | Equal |
| GL Entry count / مالی refs | Unchanged (0 مالی) |
| Journal Entry مالی | Unchanged (0) |
| Trial Balance (company, non-cancelled GL) | Debit = Credit = 243,729,637,901,672 |
| Finance Book Migration API `capabilities` | Still works |
| Asset Category `finance_books` rows | **Untouched** (still 2 — by design) |

### Automated / in-site tests

- Unit module: `.../tests/test_aup_fb_cleanup.py` (dry_run, confirm, stale hash, permissions, capabilities, recovery guidance).
- `bench run-tests` hit an unrelated ERPNext `UOM Conversion Factor` DuplicateEntry bootstrap error on this site.
- In-site regression script: **15/15 PASS** (dry_run immutability, auth, stale plan, verify, FBM smoke, asset value, Asset Category untouched).

---

## F. Asset Category (read-only)

Asset Category has **no scalar `finance_book` field**. References are on child table **`finance_books` → Asset Finance Book**.

| Asset Category | AFB child name | finance_book | Method / periods |
|----------------|----------------|--------------|------------------|
| تاسیسات ساختمانی 12 ساله مستقیم | `qi7c1l6eoi` | مالی | Straight Line / 144 |
| ماشین آلات و تجهیزات 3 ساله مستقیم | `r5927e3pmh` | مالی | Straight Line / 36 |

### Inheritance / impact

- These rows are **category defaults** for new asset depreciation books.
- Local assets under those categories currently show **0** Asset-level AFB rows still pointing at مالی.
- Clearing category AFB defaults can affect **future** asset creation / schedule generation if blank FB is required by company policy; it does **not** rewrite historical GL by itself.
- **Not modified in this task.**

### Additional remaining Local مالی references (out of scope)

| DocType | Count | Notes |
|---------|-------|-------|
| Asset Finance Book (parenttype Asset Category) | 2 | Above |
| Asset Capitalization | 9 | Mix of draft/submitted/cancelled; separate cleanup |

### Recommended next step

1. Dedicated, auditable cleanup for **Asset Category → finance_books** (clear or remap مالی → target FB), with impact review on future depreciation defaults.
2. Separate investigation/API for **Asset Capitalization.finance_book** (submitted docs need lifecycle-safe handling).
3. Only then attempt Finance Book master `مالی` deletion / archive, after `check_if_document_is_linked` is clean.

---

## G. Verdict

| Scope | Result |
|-------|--------|
| Local AUP / Replan Log مالی cleanup | **PASS** |
| Finance Book master removable globally | **Not yet** — Asset Category AFB + Asset Capitalization remain |
| Production | **Not deployed** — requires separate explicit authorization |

---

## Production Deployment Requirements (for a later authorized change)

Do **not** run on Production until explicitly approved. When authorized:

1. Deploy `erpnext_extensions` build containing `asset_usage_period_finance_book_cleanup` + audit DocTypes; `bench migrate`.
2. Site-specific verified backup (DB + files).
3. Call `api.dry_run` → review plan hash / counts → `api.execute` with confirm token + idempotency key → `api.verify`.
4. Confirm Production inventory matches Local pattern (replan child, not AUP header).
5. Keep Asset Category / Asset Capitalization as **separate** authorized follow-ups before deleting Finance Book `مالی`.
6. Never use raw SQL UPDATE/DELETE; never delete AUP documents to clear the stamp.
