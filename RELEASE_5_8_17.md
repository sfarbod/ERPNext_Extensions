# erpnext_extensions 5.8.17 — Asset Depreciation posting guard signature fix

## Overview

Release **5.8.17** fixes Asset Depreciation execution failure on ERPNext ≥16.54
(including live **16.63.0**). The nightly scheduler and manual
`make_depreciation_entry` paths failed with a `TypeError` inside the
`erpnext_extensions` depreciation idempotency monkey-patch.

Application version: `erpnext_extensions.__version__ = "5.8.17"`.

## A. Diagnosis

### Exact error

```text
TypeError: guarded_make_journal_entry_for_depreciation() missing 2 required
positional arguments: 'debit_account' and 'accounting_dimensions'
```

Seen repeatedly in Error Log on `development.localhost` during
`post_depreciation_entries` (e.g. 2026-12-08 00:03), for thousands of Assets
(`depr_entry_posting_status = Failed`, ~2992 Assets; ~3017 due unposted ADS rows).

### Failing path

1. Scheduled Job `erpnext.assets.doctype.asset.depreciation.post_depreciation_entries`
2. → `book_depreciation_entries` → `_make_depreciation_entry`
3. → `_make_journal_entry_for_depreciation` (replaced by
   `guarded_make_journal_entry_for_depreciation` via Iran bootstrap /
   `before_job`)
4. Core passes the **≥16.54** positional shape (no `sch_start_idx` /
   `sch_end_idx`). The guard still declared the **≤16.53** signature, so Python
   bound `depr_cost_center`… into the sch-index slots and raised `TypeError`
   before any JE body ran.

### Reproducibility

Global and deterministic whenever the idempotency patch is installed (Desk /
RQ workers via `before_request` / `before_job`). Bench console without bootstrap
used native Core and appeared healthy — masking the defect until the scheduler
ran.

Confirmed on:

| App | Version |
|---|---|
| Frappe | 16.65.0 |
| ERPNext | 16.63.0 |
| HRMS | 16.60.3 |
| erpnext_extensions | 5.8.16 → 5.8.17 |

### Root cause

Custom code defect in
`erpnext_extensions.asset_usage_depreciation.services.depr_posting_guard`
(introduced with v5.3.29 idempotency). ERPNext commit `b997fba39e` (first
tagged in **v16.54.0**) removed `sch_start_idx` / `sch_end_idx` from
`_make_journal_entry_for_depreciation`. The guard was not updated.

Not caused by scrap/restore, AVA, ADS normalize, configuration, or Asset data
inconsistency. Automatic booking was enabled; scheduler job was not stopped.

### Accounting impact of the failure

No duplicate or partial depreciation JEs from the TypeError path (failure was
pre-body). Due rows simply remained unposted; Assets marked `Failed`.

## B. Resolution

### Code fix

`depr_posting_guard.py`:

- Capability-adapt to Core signature via `inspect` (`core_uses_sch_idx`).
- Accept both legacy (7 trailing args) and current (5 trailing args) call shapes.
- Forward to captured Core with the matching arity.
- Preserve idempotency (link existing JE by Asset + schedule_date; skip
  duplicates; campaign claim skip).
- Capture `_ORIGINAL_CORE` on install so tests cannot leave a mock forward
  target installed.
- Skip future schedule dates; rely on `resolve_existing_je_for_row` for linked /
  cancelled JE handling.

No change to depreciation formulas, AVA, scrap JE construction, or historical
GL. Scrap/restore accounting unchanged; an integration test was updated so it
posts due catch-up depreciation **before** measuring restore VAD (catch-up
during scrap is correct once posting works again).

### Configuration / data

No SQL mutations. No bulk status rewrite. After deploy, the next successful
`post_depreciation_entries` run will post due rows and set
`depr_entry_posting_status` back to Successful for Assets that post cleanly.

## C. Tests

Environment: `development.localhost` — ERPNext 16.63.0 / Frappe 16.65.0.

Ran via direct `unittest` (bench `run-tests` blocked by unrelated ERPNext UOM
fixture `DuplicateEntryError` during preload).

| Suite | Result |
|---|---|
| `test_depr_posting_guard_v5817` | **9 passed**, 0 failed, 0 skipped |
| `test_ads_amount_normalize` | passed |
| `test_accounting_amounts` | passed |
| `test_depr_reset_rebuild` | passed |
| `test_scrap_sub_precision_vad_v5746` | passed |
| `test_disposal_revalued_gross_v5746` | passed (2061 assertion updated for catch-up) |
| `test_ava_life_final_reval_v5740` | passed except 1 skipped |

**Totals for this combined run:** ran **53**, **passed 52**, **failed 0**,
**skipped 1** (`test_normalize_ads_document_uses_vad_for_full_unposted` —
replan fixture company is not IRR). Skipped is **not** counted as passed.

New coverage highlights:

1. Current Core call shape forwards without TypeError
2. Legacy Core call shape still forwards sch indices
3. Future schedule dates skipped
4. Existing JE linked; Core not called
5. Campaign claim skips Core
6. Install binds `_CORE_USES_SCH_IDX=False` on live 16.63
7. Live `make_depreciation_entry` no TypeError
8. Repeated posting creates no duplicate JEs

Manual canary: Asset `1207` / ADS `ACC-ADS-2026-09824` — after fix,
`make_depreciation_entry` → `depr_entry_posting_status=Successful`.

## D. Compatibility

| ERPNext | `_make_journal_entry_for_depreciation` | Guard behaviour |
|---|---|---|
| ≤16.53 (allow-listed 16.51–16.53) | includes `sch_start_idx` / `sch_end_idx` | legacy forward |
| ≥16.54 (16.54–16.55, 16.60–16.63) | no sch indices | current forward |

No unconditional override of newer Core disposal/scrap behaviour.

## E. Upgrade and validation (Development)

```bash
# 1. Update app to 5.8.17 on develop and restart workers so before_job reloads
bench --site development.localhost clear-cache
bench restart

# 2. Confirm patch signature
bench --site development.localhost console
```

```python
from erpnext_extensions.asset_usage_depreciation.services.depr_posting_guard import (
    install_depreciation_idempotency_patch, _CORE_USES_SCH_IDX
)
import erpnext.assets.doctype.asset.depreciation as m
import inspect
install_depreciation_idempotency_patch()
assert _CORE_USES_SCH_IDX is False
assert "sch_start_idx" not in inspect.signature(
    __import__(
        "erpnext_extensions.asset_usage_depreciation.services.depr_posting_guard",
        fromlist=["_core_make_journal_entry_for_depreciation"],
    )._core_make_journal_entry_for_depreciation
).parameters
```

```bash
# 3. Post due depreciation for one ADS (replace name)
bench --site development.localhost execute \
  erpnext.assets.doctype.asset.depreciation.make_depreciation_entry \
  --kwargs "{'depr_schedule_name': 'ACC-ADS-YYYY-NNNNN'}"

# 4. Or run the scheduled method once
bench --site development.localhost execute \
  erpnext.assets.doctype.asset.depreciation.post_depreciation_entries

# 5. Regression tests
cd sites && python - <<'PY'
# see RELEASE test procedure — load test_depr_posting_guard_v5817
PY
```

**Do not** push, merge, or deploy to Production from this release commit.

## Files changed

| File | Change |
|---|---|
| `erpnext_extensions/__init__.py` | version → 5.8.17 |
| `asset_usage_depreciation/services/depr_posting_guard.py` | signature-adaptive guard |
| `asset_usage_depreciation/tests/test_depr_posting_guard_v5817.py` | new |
| `asset_usage_depreciation/tests/test_disposal_revalued_gross_v5746.py` | catch-up before VAD baseline |
| `RELEASE_5_8_17.md` | this document |
