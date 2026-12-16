# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Framework-light helpers for same-day Leave Application capacity (v5.8.23+).

Business categories for this policy:
- Hourly leave (``custom_is_hourly``)
- Full-day leave (everything else; half-day is treated as full-day occupancy)

Active applications are Open/Approved with ``docstatus < 2``. Cancelled and
Rejected applications never consume capacity.

Time values from MariaDB / Frappe Time fields often arrive as
``datetime.timedelta`` (seconds since midnight), while ``frappe.utils.get_time``
returns ``datetime.time``. All overlap comparisons normalize through
``as_time`` first (v5.8.24).
"""

from __future__ import annotations

import datetime
from typing import Any


def is_hourly_application(row: dict[str, Any] | Any) -> bool:
	"""True when the leave application is hourly."""
	if isinstance(row, dict):
		return int(row.get("custom_is_hourly") or 0) == 1
	return int(getattr(row, "custom_is_hourly", 0) or 0) == 1


def as_time(value: Any) -> datetime.time | None:
	"""Normalize Time-like values to ``datetime.time`` for safe comparison.

	Accepts ``datetime.time``, ``datetime.datetime``, ``datetime.timedelta``
	(Frappe/MariaDB Time column), and common string forms (``HH:MM[:SS]``).
	Returns ``None`` for missing/blank/unparseable input.
	"""
	if value is None or value == "":
		return None

	if isinstance(value, datetime.datetime):
		return value.time()

	if isinstance(value, datetime.time):
		return value

	if isinstance(value, datetime.timedelta):
		# Time columns are stored as duration-from-midnight; clamp to one day
		# so multi-day timedeltas never invent a date boundary.
		total_seconds = int(value.total_seconds()) % 86400
		if total_seconds < 0:
			total_seconds += 86400
		hours, rem = divmod(total_seconds, 3600)
		minutes, seconds = divmod(rem, 60)
		return datetime.time(hours, minutes, seconds)

	if isinstance(value, str):
		text = value.strip()
		if not text:
			return None
		# ISO time first (HH:MM[:SS[.ffffff]])
		try:
			return datetime.time.fromisoformat(text)
		except ValueError:
			pass
		# HH:MM:SS or HH:MM
		parts = text.split(":")
		try:
			if len(parts) == 2:
				return datetime.time(int(parts[0]), int(parts[1]))
			if len(parts) >= 3:
				sec = float(parts[2])
				return datetime.time(int(parts[0]), int(parts[1]), int(sec))
		except (TypeError, ValueError):
			return None
		return None

	return None


def time_intervals_overlap(
	a_start: Any,
	a_end: Any,
	b_start: Any,
	b_end: Any,
) -> bool:
	"""Half-open style overlap: touching endpoints do not overlap.

	All arguments are normalized via ``as_time``. Returns ``False`` when any
	bound is missing or invalid (caller decides whether missing times skip
	overlap checks).
	"""
	a_s = as_time(a_start)
	a_e = as_time(a_end)
	b_s = as_time(b_start)
	b_e = as_time(b_end)
	if a_s is None or a_e is None or b_s is None or b_e is None:
		return False
	return a_s < a_e and b_s < b_e and a_s < b_e and b_s < a_e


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
	new_from_time: Any = None,
	new_to_time: Any = None,
) -> None:
	"""Raise ``ValueError`` with a stable message code when capacity/time fails.

	Message codes (prefix before ``:``) are used by the Leave Application
	controller to build translated user errors.
	"""
	if daily_capacity_hours <= 0:
		raise ValueError("invalid_daily_capacity: daily working hours must be positive")

	if has_full_day_application(existing):
		raise ValueError("full_day_blocks_hourly: a full-day leave already exists on this date")

	new_from = as_time(new_from_time)
	new_to = as_time(new_to_time)
	if new_from is not None and new_to is not None:
		for app in existing:
			if not is_hourly_application(app):
				continue
			other_from = as_time(app.get("custom_from_time"))
			other_to = as_time(app.get("custom_to_time"))
			if other_from is None or other_to is None:
				continue
			if time_intervals_overlap(new_from, new_to, other_from, other_to):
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
