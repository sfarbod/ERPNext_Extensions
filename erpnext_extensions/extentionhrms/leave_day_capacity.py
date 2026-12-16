# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Framework-light helpers for same-day Leave Application capacity (v5.8.23).

Business categories for this policy:
- Hourly leave (``custom_is_hourly``)
- Full-day leave (everything else; half-day is treated as full-day occupancy)

Active applications are Open/Approved with ``docstatus < 2``. Cancelled and
Rejected applications never consume capacity.
"""

from __future__ import annotations

import datetime
from typing import Any


def is_hourly_application(row: dict[str, Any] | Any) -> bool:
	"""True when the leave application is hourly."""
	if isinstance(row, dict):
		return int(row.get("custom_is_hourly") or 0) == 1
	return int(getattr(row, "custom_is_hourly", 0) or 0) == 1


def time_intervals_overlap(
	a_start: datetime.time,
	a_end: datetime.time,
	b_start: datetime.time,
	b_end: datetime.time,
) -> bool:
	"""Half-open style overlap: touching endpoints do not overlap."""
	return a_start < b_end and b_start < a_end


def sum_hourly_hours(applications: list[dict[str, Any]]) -> float:
	"""Sum ``custom_leave_hours`` for hourly applications only."""
	total = 0.0
	for app in applications:
		if not is_hourly_application(app):
			continue
		total += float(app.get("custom_leave_hours") or 0)
	return round(total, 2)


def has_full_day_application(applications: list[dict[str, Any]]) -> bool:
	return any(not is_hourly_application(app) for app in applications)


def validate_hourly_capacity(
	*,
	existing: list[dict[str, Any]],
	new_hours: float,
	daily_capacity_hours: float,
	new_from_time: datetime.time | None = None,
	new_to_time: datetime.time | None = None,
) -> None:
	"""Raise ``ValueError`` with a stable message code when capacity/time fails.

	Message codes (prefix before ``:``) are used by the Leave Application
	controller to build translated user errors.
	"""
	if daily_capacity_hours <= 0:
		raise ValueError("invalid_daily_capacity: daily working hours must be positive")

	if has_full_day_application(existing):
		raise ValueError("full_day_blocks_hourly: a full-day leave already exists on this date")

	if new_from_time is not None and new_to_time is not None:
		for app in existing:
			if not is_hourly_application(app):
				continue
			other_from = app.get("custom_from_time")
			other_to = app.get("custom_to_time")
			if not other_from or not other_to:
				continue
			if isinstance(other_from, datetime.datetime):
				other_from = other_from.time()
			if isinstance(other_to, datetime.datetime):
				other_to = other_to.time()
			if time_intervals_overlap(new_from_time, new_to_time, other_from, other_to):
				raise ValueError(
					f"hourly_time_overlap: overlaps existing hourly leave {app.get('name')}"
				)

	used = sum_hourly_hours(existing)
	projected = round(used + float(new_hours or 0), 2)
	capacity = round(float(daily_capacity_hours), 2)
	if projected > capacity:
		raise ValueError(
			"hourly_capacity_exceeded: "
			f"used={used} new={round(float(new_hours or 0), 2)} capacity={capacity}"
		)


def validate_full_day_against_existing(existing: list[dict[str, Any]]) -> None:
	"""Full-day leave cannot coexist with any other active leave on the date."""
	if existing:
		names = ", ".join(str(a.get("name") or "?") for a in existing)
		raise ValueError(f"full_day_conflict: existing active leave(s) on this date: {names}")
