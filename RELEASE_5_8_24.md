# erpnext_extensions 5.8.24

## HRM — Fix hourly leave time comparison TypeError

### Environment

- Site: `development.localhost`
- Branch: `develop`
- Prior version: **5.8.23** → **5.8.24**
- Frappe 16 / ERPNext 16 / HRMS 16
- Scope: Development only

---

## Why the site may still show 5.8.21 / older

`erpnext_extensions/__init__.py` is the package version source of truth after
this commit (**5.8.24**). Desk / `Installed Application.app_version` only
updates on migrate / app sync and can lag the git checkout (Dev was observed
with Installed Application at **5.8.20** while the package already carried
**5.8.23**). Re-run `bench --site <site> migrate` (or restart workers after
pull) so the installed version matches.

---

## Root cause

`LeaveApplicationWithHourlyLeave.validate_leave_overlap` loads existing
hourly rows via `frappe.qb`. MariaDB **Time** columns are returned as
`datetime.timedelta` (seconds since midnight). The new application’s
`custom_from_time` / `custom_to_time` are normalized with
`frappe.utils.get_time()` to `datetime.time`.

`time_intervals_overlap()` compared those values directly:

```text
TypeError: '<' not supported between instances of
'datetime.time' and 'datetime.timedelta'
```

Partial conversion of `datetime.datetime` only (v5.8.23) did not cover
timedelta.

---

## Fix

- Added `as_time()` in `leave_day_capacity.py` to normalize
  `time` / `datetime` / `timedelta` / string / empty → `datetime.time | None`.
- `time_intervals_overlap()` and `validate_hourly_capacity()` always compare
  through `as_time`.
- Timedelta uses seconds-since-midnight modulo 86400 (no date / timezone
  coupling).
- Invalid or missing bounds skip overlap (return False / continue) rather
  than raising TypeError.

**5.8.23 business rules are unchanged** (multi-hourly capacity, mutual
exclusion with full-day, Cancelled/Rejected exclusion, per-date multi-day
checks, Employee `FOR UPDATE`).

---

## Files changed

| Path | Change |
|---|---|
| `erpnext_extensions/extentionhrms/leave_day_capacity.py` | `as_time` + safe overlap |
| `erpnext_extensions/extentionhrms/tests/test_leave_day_capacity.py` | timedelta / mixed-type regression tests |
| `erpnext_extensions/__init__.py` | Version **5.8.24** |
| `RELEASE_5_8_24.md` | This document |

No HRMS core changes. No migration schema required (logic-only).

---

## Tests

```bash
pytest erpnext_extensions/extentionhrms/tests/test_leave_day_capacity.py \
       erpnext_extensions/extentionhrms/tests/test_hourly_leave_calc.py -q

bench --site development.localhost run-tests --app erpnext_extensions \
  --module erpnext_extensions.extentionhrms.tests.test_leave_application_overlap_v5823
```

---

## Install / migrate

1. Deploy / pull `erpnext_extensions` **5.8.24**.
2. `bench --site <site> migrate` (refreshes Installed Application version;
   no new DocTypes/fields).
3. Restart gunicorn / workers if needed so the override module reloads.
