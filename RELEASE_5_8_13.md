# erpnext_extensions 5.8.13 — ERPNext 16.62 / Frappe 16.63 allow-list

## Summary

Extends the Iran accounting upgrade-guard allow-lists so Desk bootstrap and
`bench migrate` work on **ERPNext 16.62.0** / **Frappe 16.63.1**. Also removes
an undocumented MariaDB UDF dependency from site Report `test1`.

## Root cause

RIV rate, UVR regional, and GL `make_entry` guards fail closed when the installed
major.minor is absent from `_SUPPORTED_ERPNEXT_MINOR` / `_SUPPORTED_FRAPPE_MINOR`.
After the bench upgraded past 16.60, `before_request` / migrate `post_schema_updates`
raised `RuntimeError` and blocked the site.

## Verification

On live ERPNext 16.62.0 / Frappe 16.63.1:

- `assert_erpnext_riv_rate_patch_supported()` — fingerprints match existing allow-list
- `assert_erpnext_uvr_regional_patch_supported()` — fingerprints match
- `assert_make_entry_patch_supported(gl.make_entry)` — signature + fingerprint match
- `bootstrap.apply()` succeeds after allow-list expansion

No Core monkey-patch behavior was changed for RIV/UVR/GL — only version allow-lists.

## Report `test1` / `jalali_date`

Site Query Report `test1` (module `erpnext_extensions`, `is_standard=No`) called
MariaDB UDF `jalali_date(...)`. That UDF is **not** created by Frappe, ERPNext,
persian_calendar, or erpnext_extensions (no routine in `information_schema`).

Resolution: patch `patches/v5_8_13/rewrite_test1_drop_jalali_udf` rewrites the
query to return Gregorian `creation` / `modified` datetimes. Jalali display stays
in Desk / persian_calendar UI. No MariaDB UDF is installed.

Regression: `tests/test_report_test1_no_jalali_udf.py`.

## Job Card component return — explicit non-enable on 16.62

`stock_extensions/job_card_component_return` remains **not** allow-listed for
ERPNext 16.62.

| | 16.60 (`9c50bb7b…`) | 16.62 (`bd7ba317…`) |
|---|---|---|
| Draft Job Card early-return | No | **Yes** — return allowed when linked JC `docstatus == 0` |
| Throw message | Completed/Closed only | Draft JC **or** Completed/Closed |

Allow-listing the new fingerprint alone would install the EE wrap, which re-applies
evidence-based eligibility on attempted JC returns and can block Core-legal draft-JC
returns that lack EE evidence. That is a semantic manufacturing change, not a
harmless body rewrite. Bypass stays **fail-closed** until the wrap is redesigned
for 16.62 Core semantics. Version-only allow-listing is rejected.

## Files

- `iran_accounting/domain/riv_rate_guard.py` — add ERPNext 16.61–16.62, Frappe 16.61–16.63
- `iran_accounting/domain/uvr_regional_guard.py` — same
- Guard unit tests updated to assert the new minors
- `stock_extensions/job_card_component_return/patch.py` — document 16.62 digest / decision
- `patches/v5_8_13/rewrite_test1_drop_jalali_udf.py` — drop `jalali_date` UDF from `test1`
- `tests/test_report_test1_no_jalali_udf.py`

Frappe/ERPNext core are untouched.
Unrelated `desk_timeline_lazy/` remains out of scope for this release.
