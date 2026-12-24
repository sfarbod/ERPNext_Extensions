# erpnext_extensions 5.8.38 — Preventive Asset Depreciation Schedule integrity monitoring

## 1. Release overview

Version **5.8.38** adds a strictly read-only integrity monitor for Asset
Depreciation Schedules (ADS). It reuses the v5.8.34 classification and
whole-IRR rules to detect future schedule defects early. It never repairs
data.

This implementation was developed and audited locally as "v5.8.35". That
version number, and 5.8.36 and 5.8.37, were used by other upstream releases,
so the monitor ships as **5.8.38**. The code is unchanged from the audited
implementation.

The monitor:

- Inspects submitted Assets and submitted Depreciation Schedules.
- Reports confirmed duplicate rows, posted amount mismatches, fractional IRR
  amounts, pending-amount inconsistencies, invalid Journal Entry references,
  and ambiguous cases that need manual review.
- Stores scan history on monitoring DocTypes only.
- Notifies configured recipients only when findings exist.
- Does not modify Journal Entries, GL Entries, Assets, Depreciation Schedules,
  or Asset Value Adjustments.

This document records development implementation and Development-site
validation. Production has not been installed, scanned, or verified with
this release.

## 2. Implementation summary

The scanner lives in
`erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor`.

It reuses:

- `classify_schedule_rows` and `classify_fractional_rows` from
  `ads_duplicate_rows.py`
- `amounts_match_posted`, `amounts_exact`, `to_depr_amount`, and
  `is_whole_irr_amount`
- the v5.8.34 remaining-depreciable rule
  (`value_after_depreciation - expected_value_after_useful_life`)
- the fully booked 1–2 IRR residual allowance

Journal Entry status and Asset depreciation debits are loaded through the
ORM. The monitor does not call the v5.8.34 correction APIs. The v5.8.34
correction logic and v5.8.33 prevention guards are unchanged.

## 3. Integrity checks

| Category | What is reported | Severity |
|---|---|---|
| Duplicate rows | Confirmed invalid duplicate installments | HIGH |
| Posted amount mismatch | Unique posted schedule amount differs from the submitted Journal Entry depreciation debit, compared at whole-IRR precision | CRITICAL |
| Fractional IRR | Unexpected fractional schedule or accumulated amounts on IRR companies | MEDIUM |
| Pending amount mismatch | Unposted total vs remaining depreciable value, accumulated running total, negative pending amounts, final-life residual, residual outside 1–2 IRR | MEDIUM |
| Invalid JE reference | Missing, draft, cancelled, or non-depreciation Journal Entry | CRITICAL |
| Manual review | Ambiguous duplicate or fractional cases | REVIEW |

A repeated schedule date alone is not treated as a duplicate. When several
rows share one submitted Journal Entry, the row whose amount matches the
posted debit is kept as valid; ambiguous matches go to manual review.

## 4. Safety restrictions

The monitor does not:

- Delete schedule rows
- Update schedule amounts
- Reconcile fractional amounts
- Reschedule depreciation
- Submit, cancel, amend, or repost Journal Entries
- Modify GL Entries or Asset Value Adjustments
- Change submitted Assets
- Trigger depreciation posting or retry operations

Findings are informational. Correction remains a separate, explicitly
authorized workflow.

## 5. Scan history and findings report

Created by migrate:

- **ADS Integrity Monitor Settings** (Single): daily scan, notifications,
  System Manager recipients, authorized role, batch size, additional
  recipients
- **ADS Integrity Scan**: scan ID, timestamps, app/ERPNext/Frappe versions,
  Asset/schedule/row counts, findings by severity, duration, errors, status,
  and the findings table
- **ADS Integrity Finding**: one finding row
- **ADS Integrity Findings** script report with filters for scan date,
  category, severity, Asset, Depreciation Schedule, and status

Scan history is stored separately from accounting transactions.

## 6. Daily scheduled monitoring

`hooks.py` registers one daily job:

```
erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor.run_daily_ads_integrity_scan
```

The job:

- Runs once per day when **Enable Daily Scan** is checked
- Scans submitted schedules in batches (default 50)
- Scans each schedule once per run
- Records per-batch errors without dropping earlier findings
- Logs duration, scanned counts, and errors
- Uses a cache lock with a one-hour TTL to prevent overlapping runs
- Runs as Administrator and remains read-only against business documents

Existing `*/5` cron and hourly jobs are unchanged. Repeated migrations on
Development kept exactly one Scheduled Job Type for this method.

## 7. API access control

All methods require Administrator, System Manager, or the role configured in
**ADS Integrity Monitor Settings → Authorized Role**.

| Method | Purpose |
|---|---|
| `erpnext_extensions.asset_usage_depreciation.services.ads_integrity_monitor.start_ads_integrity_scan` | Start a scan. Optional `asset` and `depreciation_schedule`. Returns status and summary, not the full finding list. |
| `...ads_integrity_monitor.get_latest_ads_integrity_status` | Latest scan status, versions, counts, duration, and errors. |
| `...ads_integrity_monitor.get_latest_ads_integrity_findings` | Latest findings. Optional filters: `asset`, `depreciation_schedule`, `category`, `severity`. |

The Desk DocTypes and the findings report are restricted to System Manager.

## 8. Notification configuration

Open **ADS Integrity Monitor Settings**:

- Notifications are sent only when findings exist and **Enable
  Notifications** is checked.
- With **Notify System Managers** checked, recipients are enabled System
  Manager users with an email address.
- **Additional Recipients** accepts one email per line.
- No email address is hardcoded.
- A clean scan records a successful scan and sends no email.

## 9. Installation and migration

1. Deploy `erpnext_extensions` 5.8.38 on a non-Production site first.
2. Run `bench --site <site> migrate`.
3. Confirm the installed app version is `5.8.38`.
4. Confirm **ADS Integrity Monitor Settings**, **ADS Integrity Scan**, and
   the **ADS Integrity Findings** report exist.
5. Confirm exactly one daily Scheduled Job Type exists for
   `run_daily_ads_integrity_scan`.
6. Review settings before the first daily run, especially recipients. The
   first scan may email findings.
7. Optionally start a scan through the API.

No patch is required. `after_migrate` seeds default monitor settings.

## 10. Validation (Development site)

Site: `development.localhost`, restored Production backup plus isolated test
fixtures. ERPNext 16.64.0, Frappe 16.67.1.

| Suite | Result |
|---|---|
| `test_ads_integrity_monitor` | 17 tests, OK |
| `test_ads_integrity_v5834` | 16 tests, OK |
| `test_ads_duplicate_rows_v5833` | 14 tests, OK |
| Ruff check / format | Passed |

Read-only tests snapshot Asset, Depreciation Schedule, Journal Entry, and GL
Entry state and assert they are unchanged after scans, including Asset
`1733` and Asset `1207`.

Release audit full scan of the Development dataset (4,238 submitted Assets,
3,349 submitted schedules, 164,341 schedule rows), without persistence:

| Measurement | Result |
|---|---|
| Duration | 4.2 s |
| Database queries | 7,524 |
| Batches | 67; average 0.073 s, p95 0.124 s, max 0.208 s |
| Business tables changed | None (checksums identical) |

The Development dataset differs from the Production baseline (4,019 Assets,
3,119 schedules, 163,464 rows). This is not a Production benchmark.

The audit also verified: permissions for Administrator, System Manager,
configured role, and unauthorized users; API filters; lock release after
success and failure; expired-lock recovery; no email for clean scans or when
notifications are disabled.

## 11. Known limitations (from the release audit)

- **Notification failure handling.** If email sending raises, findings are
  already persisted, but the exception propagates from the scan and is not
  recorded in the scan's errors field.
- **Per-schedule Asset loading.** Each schedule loads its Asset document
  individually (about 2.25 queries per schedule). Acceptable at current
  volume, but not batched.
- **Incomplete schedules labeled as fully booked residual.** Partially
  depreciated assets whose schedules have only posted rows and no future
  installments are reported as "Fully Booked Residual". The pending-amount
  discrepancy is real, but the label is inaccurate. 40 such restored assets,
  including Asset `1733`, appear on Development.
- **Authorized-role document access.** A non-System-Manager authorized role
  passes the API check but scans through permission-aware ORM queries, so it
  needs read access to Assets, Depreciation Schedules, and Journal Entries to
  see complete results.
- **First Production run.** The first daily scan on Production may email
  findings for the same incomplete schedules. Review recipients before the
  first run.
- **Email delivery** depends on the site's outgoing email configuration.
- Monitoring reports defects; the v5.8.33 and v5.8.34 guards remain the
  prevention layer.

## 12. Files

- `erpnext_extensions/__init__.py`
- `erpnext_extensions/hooks.py`
- `erpnext_extensions/asset_usage_depreciation/install.py`
- `erpnext_extensions/asset_usage_depreciation/services/ads_integrity_monitor.py`
- `erpnext_extensions/asset_usage_depreciation/doctype/ads_integrity_monitor_settings/`
- `erpnext_extensions/asset_usage_depreciation/doctype/ads_integrity_scan/`
- `erpnext_extensions/asset_usage_depreciation/doctype/ads_integrity_finding/`
- `erpnext_extensions/asset_usage_depreciation/report/ads_integrity_findings/`
- `erpnext_extensions/asset_usage_depreciation/tests/test_ads_integrity_monitor.py`
- `RELEASE_5_8_38.md`
