# erpnext_extensions 5.8.23

## HRM — Multiple hourly Leave Applications per calendar day

### Environment

- Site: `development.localhost`
- Branch: `develop`
- Prior version: **5.8.22** → **5.8.23**
- Frappe 16 / ERPNext 16 / HRMS 16
- Scope: Development only (no Production deploy in this release)

---

## Root cause

Stock HRMS `LeaveApplication.validate_leave_overlap` rejects any second Leave
Application whose date range overlaps an existing Open/Approved application
for the same employee. That blocked legitimate multiple **hourly** absences
on one working day even when capacity remained.

---

## Implementation summary

Override in `LeaveApplicationWithHourlyLeave.validate_leave_overlap`
(`erpnext_extensions`, no HRMS core edits):

| Existing active | New | Result |
|---|---|---|
| Hourly | Hourly | ALLOW if capacity remains and times do not overlap |
| Hourly | Full-Day | REJECT |
| Full-Day | Hourly | REJECT |
| Full-Day | Full-Day | REJECT |
| None | Hourly / Full-Day | ALLOW |

Active = `docstatus < 2` and `status in (Open, Approved)`. Cancelled and
Rejected applications are excluded from capacity, overlap, and conflict
checks. Capacity uses `Employee.custom_daily_working_hours` (default 8.75),
not a hardcoded 8. Multi-day applications are validated date-by-date.
Concurrent saves serialize on `Employee` via `SELECT … FOR UPDATE`.

Half-day leave is explicitly rejected by product policy.

Unrelated HRMS validations (balance, allocation, attendance for full-day,
payroll) are unchanged. Hourly mode still skips attendance update / block.

---

## Files changed

| Path | Change |
|---|---|
| `erpnext_extensions/extentionhrms/leave_day_capacity.py` | New pure helpers (time overlap, capacity, full-day conflict) |
| `erpnext_extensions/extentionhrms/leave_application_override.py` | Capacity-aware `validate_leave_overlap`; half-day reject |
| `erpnext_extensions/extentionhrms/tests/test_leave_day_capacity.py` | Unit tests for helpers + concurrent lock simulation |
| `erpnext_extensions/extentionhrms/tests/test_leave_application_overlap_v5823.py` | Controller matrix regression tests |
| `erpnext_extensions/extentionhrms/README.md` | Remove one-LA-per-day limitation; document v5.8.23 policy |
| `erpnext_extensions/__init__.py` | Version **5.8.23** |
| `RELEASE_5_8_23.md` | This document |

---

## Validation logic (detail)

1. Lock Employee (`frappe.db.get_value(..., for_update=True)`).
2. For each calendar date in `[from_date, to_date]` via `daterange`:
   - Load active LAs covering that date (exclude self, Cancelled, Rejected).
   - **Hourly new:** reject if any full-day exists; reject overlapping
     `[from_time, to_time)` intervals; reject if
     `sum(existing hourly hours) + new hours > daily capacity`.
   - **Full-day new:** reject if any active LA exists on that date.
3. Errors raised as HRMS `OverlapError` with translated messages.

---

## Attendance and payroll impact

| Area | Assessment |
|---|---|
| Hourly Leave Application → Attendance | Unchanged: hourly still does not mark On Leave / block Present |
| Leave Ledger / balance | Compatible: each LA books its own fractional `total_leave_days` |
| ESPAD attendance calculation engine (site Server Script) | Already loads all approved LAs for a date and sums hours into `leave_refs` — multi-hourly aware |
| ESPAD nightly resolver (site Server Script) | Still picks **one** leave per category (first wins) for resolution linkage; hour aggregation remains in the calculation engine. Track as residual site-script risk if linkage must list every LA |
| Payroll / Salary Slip leave rollups | Sum approved days/hours; remain correct when capacity rules hold |

No HRMS core or Production changes in this release.

---

## Tests

```bash
# Pure helpers (no site)
pytest erpnext_extensions/extentionhrms/tests/test_leave_day_capacity.py -q
pytest erpnext_extensions/extentionhrms/tests/test_hourly_leave_calc.py -q

# Controller matrix (Frappe site)
bench --site development.localhost run-tests \
  --app erpnext_extensions \
  --module erpnext_extensions.extentionhrms.tests.test_leave_application_overlap_v5823
```

Covered scenarios include: two/multiple hourly within capacity; capacity
exceeded; overlapping times; hourly↔full-day and full-day↔full-day rejects;
cancelled/rejected exclusion contract; multi-day per-date validation;
half-day reject; concurrent lock simulation.

---

## Remaining limitations / risks

1. ESPAD nightly resolver first-wins linkage is site-script scope, not fixed
   in this app release.
2. Half-day is unsupported (explicit reject); do not re-enable without a
   capacity policy.
3. Concurrent safety depends on MariaDB row lock on Employee within the same
   DB transaction as save/submit — standard Frappe request lifecycle.
4. Unrelated untracked `desk_timeline_lazy/` work is intentionally excluded
   from this commit.
