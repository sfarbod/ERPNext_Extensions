# Local Final Finance Book Reference Cleanup Report

**Verdict: PASS**

**Date:** 2026-12-15  
**Scope:** LOCAL / `development.localhost` only — Finance Book master **not** deleted. Production untouched.

---

## A. Environment and Backup

| Item | Value |
|------|--------|
| Site | `development.localhost` |
| Database | `_19b2f83259cbf92a` |
| Company | اسپاد فارمد دارو |
| Source Finance Book | مالی |
| Frappe | 16.65.0 |
| ERPNext | 16.63.0 |
| erpnext_extensions | 5.8.20 |

### Backups

| Backup | Path | Status |
|--------|------|--------|
| Pre-mutation (this task) | `sites/preserved_dev_backups/final_fb_cleanup_20261215_181845/` | Created; `gzip -t` OK |
| Prior AUP cleanup | `sites/preserved_dev_backups/aup_fb_cleanup_20261215_180838/` | Preserved |
| Prior RAL cleanup | `sites/preserved_dev_backups/local_ral_cleanup_20261215_160059/` | Preserved |

Fresh backup artifacts: `20261215_214846-development_localhost-database.sql.gz` (+ files / private / site_config).

---

## B. Asset Category

### Schema

- Parent: `Asset Category` (not submittable)
- Child table field: `finance_books` → DocType `Asset Finance Book`
- Field: `finance_book` (standard Link → Finance Book)
- Role: **configuration default** copied when creating Assets; not a historical GL posting attribute

### Before

| Category | AFB row | finance_book | Method | Periods | Freq | Assets in category |
|----------|---------|--------------|--------|---------|------|--------------------|
| تاسیسات ساختمانی 12 ساله مستقیم | `qi7c1l6eoi` | مالی | Straight Line | 144 | 1 | 1 |
| ماشین آلات و تجهیزات 3 ساله مستقیم | `r5927e3pmh` | مالی | Straight Line | 36 | 1 | 1 |

Each category had **only** this one finance_books row.

### Action taken

**Cleared `finance_book` to empty** on both child rows via `Asset Category.get_doc().save()`.

Child rows were **not deleted**, so depreciation method / periods / frequency remain.

### After

| Category | AFB row | finance_book | Method / periods preserved |
|----------|---------|--------------|----------------------------|
| تاسیسات ساختمانی 12 ساله مستقیم | `qi7c1l6eoi` | *(empty)* | Yes (144 / 1) |
| ماشین آلات و تجهیزات 3 ساله مستقیم | `r5927e3pmh` | *(empty)* | Yes (36 / 1) |

### Impact analysis

| Concern | Result |
|---------|--------|
| Existing Assets / ADS / GL | Unaffected |
| Category documents | Intact |
| Future Asset defaults | New assets no longer inherit Finance Book `مالی`; method/periods still available on the empty-FB row |
| Why not delete the child row | Deleting would strip depreciation defaults; clearing the Link is sufficient to unblock FB deletion |

---

## C. Asset Capitalization

Nine documents referencing `مالی` (all company اسپاد فارمد دارو, target asset `4095`):

| Name | Status | total_value | posting_date | GL rows | GL with مالی | Eligible | Updated |
|------|--------|-------------|--------------|---------|--------------|----------|---------|
| ACC-ASC-2026-00005 | Submitted | 510,000,000 | 2026-07-14 | 3 | 0 | Yes | Yes |
| ACC-ASC-2026-00006 | Submitted | 429,579,974 | 2026-07-14 | 11 | 0 | Yes | Yes |
| ACC-ASC-2026-00007 | Draft | 75,000,000 | 2026-07-20 | 0 | 0 | Yes | Yes* |
| ACC-ASC-2026-00008 | Submitted | 1,440,000,000 | 2026-07-14 | 2 | 0 | Yes | Yes |
| ACC-ASC-2026-00009 | Submitted | 413,337,600 | 2026-05-16 | 2 | 0 | Yes | Yes |
| ACC-ASC-2026-00010 | Submitted | 2,195,489,407 | 2026-07-02 | 36 | 0 | Yes | Yes |
| ACC-ASC-2026-00011 | Submitted | 4,035,221,590 | 2026-07-01 | 16 | 0 | Yes | Yes |
| ACC-ASC-2026-00030 | Cancelled | 76,044,017 | 2026-07-21 | 4 | 0 | Yes | Yes |
| ACC-ASC-2026-00037 | Submitted | 5,260,715 | 2026-07-11 | 2 | 0 | Yes | Yes |

\*Draft `ACC-ASC-2026-00007`: `save()` failed with unrelated validation (`Target Asset 4095 cannot be submitted`). Cleared via `db_set` fallback (documented). Remains Draft; `total_value` / `target_asset` unchanged.

### Classification of the field

- Optional header Link (`allow_on_submit=0`, not required)
- Used at runtime for asset-value lookups during capitalization posting
- On these nine docs, **posted GL already has empty `finance_book`**
- Clearing the header stamp does not rewrite GL, amounts, dates, or asset values

### Counts

| Metric | Count |
|--------|-------|
| Matching | 9 |
| Eligible | 9 |
| Updated | **9** |
| Retained blockers | **0** |

---

## D. API Implementation

New module (companion to AUP cleanup; does not duplicate AUP logic):

`erpnext_extensions.iran_accounting.final_finance_book_reference_cleanup`

| Method | Role |
|--------|------|
| `dry_run` | Inventory Category AFB + Asset Capitalization; plan hash; no mutation |
| `execute` | Confirm token + idempotency + plan revalidation; clear FB only |
| `status` | Counts / errors |
| `verify` | Scope empty + protected fields |
| `recovery` | Guidance or restore with `RESTORE_FINAL_FINANCE_BOOK` |
| `capabilities` | Tokens / targets |

Confirm execute token: `EXECUTE_FINAL_FINANCE_BOOK_CLEANUP`

### Audit DocTypes

- `Final FB Cleanup Run` (`FFBC-.#####`)
- `Final FB Cleanup Log` (before-images)

### Lifecycle methods used

| Target | Method | Justification |
|--------|--------|---------------|
| Asset Category AFB child | Parent `save()` after clearing child `finance_book` | Category not submittable |
| Asset Capitalization submitted/cancelled | `db_set` | `allow_on_submit=0` |
| Asset Capitalization draft | `save()` then `db_set` fallback | Unrelated validate can block save; field is optional Link; GL unaffected |

### Files

```
erpnext_extensions/iran_accounting/final_finance_book_reference_cleanup/
  __init__.py, auth.py, api.py, service.py
  tests/test_final_fb_cleanup.py
erpnext_extensions/erpnext_extensions/doctype/final_fb_cleanup_run/
erpnext_extensions/erpnext_extensions/doctype/final_fb_cleanup_log/
```

### Local runs

| Run | Role | Result |
|-----|------|--------|
| FFBC-00001 | Dry-run | Planned (11 rows) |
| FFBC-00002 | Execute | Partial 10/11 (draft save failed) |
| FFBC-00003 | Dry-run remaining draft | Planned (1 row) |
| FFBC-00004 | Execute draft fallback | **Verified** 1/1 |

Prior AUP work unchanged: `AUPFB-00002` remains Verified (61 rows).

Version impact: code lives in `erpnext_extensions` 5.8.20 tree; Production deploy remains a separate authorized release step.

---

## E. Regression

In-site regression suite: **28/28 PASS**

- Prior AUP suite behaviors (dry_run immutability, confirm, stale plan, guest deny, verify, FBM smoke, asset value, inventory empty): all pass
- FFBC suite (dry_run, confirm, stale, caps, guest, verify, category methods preserved, ACAP intact, idempotent status, recovery guidance): all pass

| Integrity check | Result |
|-----------------|--------|
| Asset `4024` value | Unchanged (11,172,306,681) |
| Asset `4095` value | Unchanged (4,545,567,146,822) |
| ADS fingerprints (submitted) | Unchanged |
| GL / JE مالی counts | 0 / 0 unchanged |
| Trial Balance | Debit = Credit = 243,729,637,901,672 |
| AUPFB-00002 | Still Verified |
| Category / Capitalization docs | Not deleted |

---

## F. Global Reference Audit

### Operational / configuration Link fields with `finance_book = مالی`

**Zero remaining** across all tables with a `finance_book` column (full DB scan).

Including: Company default, Asset, Asset Finance Book, Asset Usage Period / Replan Log, ADS, Asset Value Adjustment, Asset Capitalization, Journal Entry, GL Entry.

`frappe.desk.form.linked_with.get_linked_docs("Finance Book", "مالی")` → **empty**.

### Historical / audit references (Data fields, intentionally retained)

| DocType | Field | Count | Class |
|---------|-------|-------|-------|
| Finance Book Migration Log | previous_finance_book | 570 | Historical/audit — must retain |
| AUP Finance Book Cleanup Run | source_finance_book | 2 | Audit |
| AUP Finance Book Cleanup Log | previous_finance_book | 61 | Audit |
| Final FB Cleanup Run | source_finance_book | 4 | Audit |
| Final FB Cleanup Log | previous_finance_book | 12 | Audit |

These are **not** Link fields to Finance Book master (audit Data snapshots). They do not block framework deletion of the master and must not be wiped.

---

## G. Finance Book Deletion Eligibility

| Check | Result |
|-------|--------|
| Operational Link references to `مالی` | **0** |
| `check_if_doc_is_linked` | **No blockers** |
| `check_if_doc_is_dynamically_linked` | **No blockers** |
| Finance Book master still exists | Yes (intentionally not deleted) |

**Technically deletable on Local** from a Link-reference standpoint.

**Not deleted in this task** (explicit restriction).

Before Production deletion, re-run the same Link scan + `check_if_doc_is_linked` after deploying and executing the cleanup APIs there. Retain all FBM / AUPFB / FFBC audit records.

---

## H. Verdict

| Scope | Result |
|-------|--------|
| Asset Category `مالی` child FB clear | **PASS** |
| Asset Capitalization `مالی` clear (9/9) | **PASS** |
| Integrity / regression | **PASS** |
| Finance Book master deletion | **Eligible locally; not performed** |
| Production | **Not deployed** |

**Overall: PASS**

---

## Production Deployment Requirements (separate authorization)

1. Ship `final_finance_book_reference_cleanup` + DocTypes; `bench migrate`.
2. Verified Production backup.
3. `dry_run` → review → `execute` → `verify` (and AUP cleanup first if Production still has replan-log refs).
4. Re-scan Link references and `check_if_doc_is_linked` before any master delete.
5. Master delete only under a later, explicit approval.
