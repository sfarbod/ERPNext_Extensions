# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Unit tests for same-day leave capacity helpers (v5.8.23).

Runs under plain pytest (no Frappe required for pure helpers).
"""

from __future__ import annotations

import datetime
import threading

import pytest

from erpnext_extensions.extentionhrms.leave_day_capacity import (
	has_full_day_application,
	sum_hourly_hours,
	time_intervals_overlap,
	validate_full_day_against_existing,
	validate_hourly_capacity,
)


def t(hour, minute=0):
	return datetime.time(hour, minute)


def hourly(name, hours, fr, to):
	return {
		"name": name,
		"custom_is_hourly": 1,
		"custom_leave_hours": hours,
		"custom_from_time": fr,
		"custom_to_time": to,
	}


def full_day(name):
	return {"name": name, "custom_is_hourly": 0, "custom_leave_hours": 0}


class TestTimeOverlap:
	def test_overlap(self):
		assert time_intervals_overlap(t(9), t(11), t(10), t(12))

	def test_touching_endpoints_do_not_overlap(self):
		assert not time_intervals_overlap(t(9), t(11), t(11), t(13))

	def test_disjoint(self):
		assert not time_intervals_overlap(t(9), t(10), t(11), t(12))


class TestCapacityHelpers:
	def test_sum_hourly_ignores_full_day(self):
		apps = [hourly("H1", 2, t(9), t(11)), full_day("F1")]
		assert sum_hourly_hours(apps) == 2.0
		assert has_full_day_application(apps)

	def test_two_hourly_within_capacity(self):
		existing = [hourly("H1", 2, t(8), t(10))]
		validate_hourly_capacity(
			existing=existing,
			new_hours=3,
			daily_capacity_hours=8,
			new_from_time=t(10),
			new_to_time=t(13),
		)

	def test_multiple_hourly_within_capacity(self):
		existing = [
			hourly("H1", 2, t(8), t(10)),
			hourly("H2", 3, t(10), t(13)),
		]
		validate_hourly_capacity(
			existing=existing,
			new_hours=2,
			daily_capacity_hours=8,
			new_from_time=t(13),
			new_to_time=t(15),
		)

	def test_capacity_exceeded(self):
		existing = [
			hourly("H1", 2, t(8), t(10)),
			hourly("H2", 3, t(10), t(13)),
			hourly("H3", 2, t(13), t(15)),
		]
		with pytest.raises(ValueError, match="hourly_capacity_exceeded"):
			validate_hourly_capacity(
				existing=existing,
				new_hours=2,
				daily_capacity_hours=8,
				new_from_time=t(15),
				new_to_time=t(17),
			)

	def test_overlapping_hourly_times_rejected(self):
		existing = [hourly("H1", 2, t(9), t(11))]
		with pytest.raises(ValueError, match="hourly_time_overlap"):
			validate_hourly_capacity(
				existing=existing,
				new_hours=1,
				daily_capacity_hours=8,
				new_from_time=t(10),
				new_to_time=t(11),
			)

	def test_hourly_blocked_by_full_day(self):
		with pytest.raises(ValueError, match="full_day_blocks_hourly"):
			validate_hourly_capacity(
				existing=[full_day("F1")],
				new_hours=1,
				daily_capacity_hours=8,
				new_from_time=t(9),
				new_to_time=t(10),
			)

	def test_full_day_blocked_by_hourly(self):
		with pytest.raises(ValueError, match="full_day_conflict"):
			validate_full_day_against_existing([hourly("H1", 2, t(9), t(11))])

	def test_full_day_blocked_by_full_day(self):
		with pytest.raises(ValueError, match="full_day_conflict"):
			validate_full_day_against_existing([full_day("F1")])

	def test_empty_existing_allows_full_day(self):
		validate_full_day_against_existing([])

	def test_cancelled_rejected_not_in_existing_list(self):
		# Callers must filter Cancelled/Rejected before passing existing.
		validate_hourly_capacity(
			existing=[],
			new_hours=8,
			daily_capacity_hours=8,
			new_from_time=t(8),
			new_to_time=t(16),
		)


class TestConcurrentCapacitySimulation:
	def test_only_one_winner_under_lock(self):
		"""Simulate two concurrent hourly requests that together exceed capacity."""
		lock = threading.Lock()
		accepted = []
		barrier = threading.Barrier(2)

		def worker(label, hours):
			barrier.wait(timeout=5)
			with lock:
				used = sum(h for _, h in accepted)
				if used + hours <= 8:
					accepted.append((label, hours))

		t1 = threading.Thread(target=worker, args=("a", 5))
		t2 = threading.Thread(target=worker, args=("b", 5))
		t1.start()
		t2.start()
		t1.join()
		t2.join()
		assert len(accepted) == 1
		assert sum(h for _, h in accepted) <= 8
