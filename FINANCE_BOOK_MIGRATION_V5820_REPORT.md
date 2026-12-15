# Finance Book Migration v5.8.20 — Final Report

**App version:** `5.8.20`  
**Site validated:** `development.localhost` only  
**Production mutation:** **NONE** (not authorized)

---

## 1. Root cause and dependency analysis

### Why Account Explorer hid fixed-asset movements

When `Company.default_finance_book` is NULL/empty, Account Explorer
(`gle_filters._apply_finance_book_filters`) allows only GL rows with
empty/NULL `finance_book` (plus an explicitly selected book). Active GL for
depreciation/revaluation JEs had `finance_book = مالی`, so they were excluded.

Related investigation: `ACCOUNT_EXPLORER_V5820_ROOT_CAUSE_REPORT.md`.

### Why `مالی` was assigned

ERPNext v16 path:

```text
Asset Finance Book.finance_book
  → Asset Depreciation Schedule.finance_book  (copied from AFB row)
    → Journal Entry.finance_book              (setup_journal_entry_metadata)
      → GL Entry.finance_book                 (on submit / RAL)
```

Code: `erpnext.assets.doctype.asset.depreciation.setup_journal_entry_metadata`
sets `je.finance_book = depr_schedule_doc.finance_book`.

Asset Value Adjustment similarly carries `finance_book` into its Journal Entry.

**Company.default_finance_book** for `اسپاد فارمد دارو` was already **NULL** —
not the source of assignment. Assignment came from **Asset Finance Book** /
**ADS** / **AVA** rows naming `مالی`.

No Asset Category `finance_book` column; no custom field forcing `مالی`; Client /
Server Scripts mentioning “finance” were unrelated to Finance Book DocType.

---

## 2. Affected population (pre-migration inventory on development)

Company: **اسپاد فارمد دارو** · Source FB: **مالی**

| Object | Count (before FBM execute) | Notes |
|--------|----------------------------|--------|
| Active GL Entry (`finance_book=مالی`) | **350** (after pilot) / 352 original | Balanced debit=credit ≈ 297,481,273,742 |
| Journal Entry (docstatus&lt;2) | **175** | 174 Depreciation Entry + 1 revaluation-like `ACC-JV-1405-182340`; pilot already cleared `ACC-JV-1405-147807` |
| Asset Finance Book | **109** | Was 111 before pilot-era drift |
| Asset Depreciation Schedule | **110** | |
| Asset Value Adjustment | **1** | `fjfq1p7183` / asset `4095` |
| Draft JE with مالی | **0** | |
| Company default FB | **NULL** | |

Original examples:

- `ACC-JV-1405-182340` — revaluation/tسعیر-style JE, debit/credit **294,902,514,317**
- `ACC-JV-1405-147807` — depreciation JE, debit/credit **103,303,405** (pilot + full run)

Dry-run document: **FBM-00001** · plan_hash `389c8374b65493c335305d1309c3ea9c14fb64a859646c09800447a76a48df78` · blockers: none.

---

## 3. Finance Book assignment sources

| Source | Role for this company |
|--------|------------------------|
| `Asset Finance Book.finance_book` | Primary — named `مالی` on affected assets |
| `Asset Depreciation Schedule.finance_book` | Copied from AFB; feeds JE creation |
| `Asset Value Adjustment.finance_book` | Revaluation path |
| `Journal Entry.finance_book` | Stored on voucher; drives GL on submit/RAL |
| `Company.default_finance_book` | Already empty — not assigning |
| Asset Category | No finance_book field |
| Scheduled depreciation job | Uses schedule’s finance_book |

Clearing AFB + ADS (+ AVA) is required to prevent **future** assignment; clearing JE + RAL fixes **historical** GL.

---

## 4. ERPNext lifecycle correction design

| Document | Procedure | GL | Amounts / dates |
|----------|-----------|-----|-----------------|
| Journal Entry (submitted) | `db_set finance_book=""`, then **Repost Accounting Ledger** | Cancelled old GL kept; new active GL without FB | Preserved |
| Journal Entry (draft) | `db_set finance_book=""` only | N/A until submit | Preserved |
| Asset Finance Book | `db_set finance_book=""` | N/A | N/A |
| Asset Depreciation Schedule | `db_set finance_book=""` | N/A | Schedule amounts unchanged |
| Asset Value Adjustment | `db_set finance_book=""` | Linked JE handled via JE path | Preserved |

**Not used:** cancel/amend JE, direct SQL on `tabGL Entry`, deleting historical rows.

**Pilot (dev):** `ACC-JV-1405-147807` — RAL `c4smae91bk` Completed; amounts unchanged; active FB empty.

**Rollback:** Not automatically supported. Recovery = re-run scoped execute for remaining failures / reverse migration with source=`""` target=`مالی` only if explicitly approved. Original JE names preserved (no amend).

---

## 5. Web-service API

Module: `erpnext_extensions/iran_accounting/finance_book_migration/`

| Method | Path |
|--------|------|
| dry_run | `erpnext_extensions.iran_accounting.finance_book_migration.api.dry_run` |
| execute | `...api.execute` |
| status | `...api.status` |
| verify | `...api.verify` |
| recovery | `...api.recovery` |
| capabilities | `...api.capabilities` |

Auth: Administrator / System Manager / Accounts Manager.  
Confirm: `EXECUTE_FINANCE_BOOK_MIGRATION` or `EXECUTE_FINANCE_BOOK_CONFIG_ONLY`.  
Audit DocTypes: **Finance Book Migration Run**, **Finance Book Migration Log**.  
RAL helper reused: `party_account_migration.ral_runner.create_and_run_ral`.

---

## 6. Dry-run evidence (development)

```text
migration_id: FBM-00001
plan_hash: 389c8374b65493c335305d1309c3ea9c14fb64a859646c09800447a76a48df78
je: 175 submitted / 0 draft
afb: 109  ads: 110  ava: 1
gl active on مالی: 350 rows, debit=credit=297481273742
blockers: []
dry_run mutated data: No
```

Post-execute dry_run: **0** JE / AFB / ADS / AVA / active GL on `مالی`.

---

## 7. Development execution evidence

| Field | Value |
|-------|--------|
| Run | **FBM-00002** |
| Idempotency key | `fbm-dev-full-20261215-a` |
| Mode | async RQ long |
| Config clears | 109 AFB + 110 ADS + 1 AVA = Success |
| JE clears | 175 Success |
| RAL batches | 4 (`fj9ii93be8`, `fjqs8mgv0r`, `fk4504ug4i`, `fkhnp5q0e6`) — all **Completed** |
| After active debit/credit on مالی | **0** |
| Final status | **Verified** |

**Note:** First execute marked RAL log rows Failed because item status is ERPNext’s **`Reposted`**, not `completed`. GL was actually correct. Code now accepts `reposted`. Counters on FBM-00002 corrected after independent verify. **No Production call was made.**

Duplicate execute with same idempotency key returned existing run (idempotent).

---

## 8. Independent SQL reconciliation

After execute + verify:

| Check | Result |
|-------|--------|
| Active GL with `finance_book=مالی` | **0** |
| Open JE with `finance_book=مالی` | **0** |
| AFB / ADS / AVA on مالی | **0 / 0 / 0** |
| Sample JE FB empty | Yes (182340, 147807) |
| Sample active GL FB empty | Yes |
| Debit = credit preserved | Yes (both samples) |
| Cancelled GL may still show مالی | Yes (expected; RAL does not rewrite cancelled rows) |
| `gl_entry_any` reference count | **584** (includes cancelled) → blocks FB delete |

Verify API: **passed=True** (all checks).

---

## 9. Future depreciation / revaluation prevention

| Control | State after migration |
|---------|------------------------|
| AFB `مالی` | Cleared |
| ADS `مالی` | Cleared (sample ADS FB = `""`) |
| AVA `مالی` | Cleared |
| Company default | Still empty |
| `future_depreciation_would_assign_mali` | **False** |

Future JE creation reads `depr_schedule_doc.finance_book` → empty → GL without `مالی`.

No change to ERPNext Finance Book feature for other companies.

---

## 10. Finance Book deletion / deactivation eligibility

- Finance Book DocType has **no `disabled` field**.
- `reference_counts.gl_entry_any = 584` (cancelled historical GL still name `مالی`).
- **Do not delete** Finance Book `مالی` while cancelled GL references remain.
- Supported posture: leave master unused; never delete historical GL to force deletion.
- Recommendation: keep master; operational use removed.

---

## 11. Account Explorer validation

AE filter semantics **unchanged** (correct behavior once FB attribution is fixed).

| Check | Result |
|-------|--------|
| `get_voucher_summary` for `ACC-JV-1405-182340` | **ok** (rows returned) |
| `get_voucher_summary` for `ACC-JV-1405-147807` | **ok** |
| Active GL finance_book empty → included when default FB is NULL | Yes |
| Broaden AE to include all FBs indiscriminately | **Not done** (not required) |

---

## 12. Exact files changed

```text
erpnext_extensions/__init__.py                          # 5.8.20
erpnext_extensions/iran_accounting/finance_book_migration/
  __init__.py, api.py, auth.py, constants.py, inventory.py, service.py
  _dev_validate.py, tests/test_finance_book_migration.py
erpnext_extensions/erpnext_extensions/doctype/finance_book_migration_run/
erpnext_extensions/erpnext_extensions/doctype/finance_book_migration_log/
RELEASE_5_8_20.md
FINANCE_BOOK_MIGRATION_V5820_REPORT.md
ACCOUNT_EXPLORER_V5820_ROOT_CAUSE_REPORT.md             # prior investigation
```

Unrelated untracked (`desk_timeline_lazy/`, etc.) **not** included in commit.

---

## 13. Test results

| Case | Result |
|------|--------|
| Dry-run no mutation | Pass |
| Reject named target FB | Pass (ValidationError) |
| Execute require confirm | Pass |
| Unauthorized (Guest) | **AUTH_DENIED_OK** |
| Idempotent re-execute | Returns existing Verified run |
| Revaluation JE 182340 | Amounts + empty FB + AE visible |
| Depreciation JE 147807 | Same |
| AFB / ADS / AVA cleared | Pass |
| Active GL on مالی = 0 | Pass |
| Future ADS would not assign مالی | Pass |
| Verify passed | Pass |
| FB master delete eligibility | Not deletable (cancelled GL refs) |
| bench run-tests module | Blocked by unrelated ERPNext UOM bootstrap DuplicateEntry on this site — exercised via execute/API instead |

---

## 14. Git commit and working-tree status

See commit created with this release (message references v5.8.20 Finance Book Migration).  
**No push. No deploy.**

---

## 15. Production execution instructions (requires separate approval)

1. Deploy/install `erpnext_extensions` **5.8.20** on Production (**install alone does not mutate**).
2. Obtain written approval for accounting correction scope (company, source FB `مالی`, document types).
3. As privileged user, call **dry_run** with company + source FB; review plan, blockers, amounts; retain `plan_hash` / `migration_id`.
4. Call **execute** with `confirm=EXECUTE_FINANCE_BOOK_MIGRATION`, new `idempotency_key`, `plan_hash`, prefer `run_async=1`.
5. Poll **status** until Completed/Partial; inspect Migration Logs + RAL refs.
6. Call **verify**; confirm active GL on `مالی` = 0 and sample amounts.
7. Spot-check Account Explorer voucher / GL for known JEs.
8. **Do not delete** Finance Book `مالی` while cancelled GL references remain.
9. If partial failure: use `recovery` guidance; re-run execute with `voucher_nos` allowlist for remaining items.

**Forbidden without new approval:** production execute, production RAL, production FB delete, direct SQL on Production.
