# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

"""Keep fully booked depreciation schedules from restarting at row 0.

ERPNext ≤16.53 ``DepreciationScheduleController.clear`` keeps every row that
already has a Journal Entry, but leaves ``first_non_depreciated_row_idx`` at 0
when no unposted row is found. ``create`` then appends a second set of rows
for the same schedule dates.

ERPNext ≥16.54 already sets the index to ``len(rows)`` in that case. This
guard is therefore a no-op on current Core and a compatibility fix on
allow-listed 16.51–16.53.
"""

from __future__ import annotations

_PATCHED = False
_ORIGINAL_CLEAR = None


def _guarded_clear(self):
	_ORIGINAL_CLEAR(self)
	rows = list(self.get("depreciation_schedule") or [])
	if rows and all(getattr(row, "journal_entry", None) for row in rows):
		self.first_non_depreciated_row_idx = len(rows)
		if getattr(self, "booked_rows_after_gap", None) is None:
			self.booked_rows_after_gap = []


_guarded_clear._is_ads_fully_booked_guard = True  # type: ignore[attr-defined]


def install_fully_booked_schedule_guard() -> None:
	"""Monkey-patch Core ``clear`` so fully booked reschedules stay idempotent."""
	global _PATCHED, _ORIGINAL_CLEAR
	from erpnext.assets.doctype.asset_depreciation_schedule.deppreciation_schedule_controller import (
		DepreciationScheduleController,
	)

	current = DepreciationScheduleController.clear
	if current is _guarded_clear or getattr(current, "_is_ads_fully_booked_guard", False):
		_PATCHED = True
		return

	_ORIGINAL_CLEAR = current
	DepreciationScheduleController.clear = _guarded_clear
	_PATCHED = True
