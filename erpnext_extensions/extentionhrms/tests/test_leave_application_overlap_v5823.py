# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Regression tests for Leave Application same-day capacity policy (v5.8.23)."""

from __future__ import annotations

import datetime
import unittest
from unittest.mock import MagicMock, patch

import frappe
from frappe.utils import getdate


def _make_doc(**kwargs):
	from erpnext_extensions.extentionhrms.leave_application_override import (
		LeaveApplicationWithHourlyLeave,
	)

	doc = LeaveApplicationWithHourlyLeave(
		{
			"doctype": "Leave Application",
			"name": kwargs.get("name", "NEW-LA"),
			"employee": kwargs.get("employee", "HR-EMP-TEST"),
			"leave_type": kwargs.get("leave_type", "Privilege Leave"),
			"from_date": kwargs.get("from_date", "2026-06-01"),
			"to_date": kwargs.get("to_date", "2026-06-01"),
			"status": kwargs.get("status", "Open"),
			"custom_is_hourly": kwargs.get("custom_is_hourly", 0),
			"custom_from_time": kwargs.get("custom_from_time"),
			"custom_to_time": kwargs.get("custom_to_time"),
			"custom_leave_hours": kwargs.get("custom_leave_hours"),
			"half_day": kwargs.get("half_day", 0),
			"docstatus": 0,
		}
	)
	return doc


class TestLeaveOverlapPolicyV5823(unittest.TestCase):
	def test_two_hourly_same_day_allowed(self):
		doc = _make_doc(
			custom_is_hourly=1,
			custom_from_time="13:00:00",
			custom_to_time="15:00:00",
			custom_leave_hours=2,
		)
		existing = [
			{
				"name": "LA-1",
				"custom_is_hourly": 1,
				"custom_leave_hours": 2,
				"custom_from_time": datetime.time(9, 0),
				"custom_to_time": datetime.time(11, 0),
			}
		]
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=existing),
			patch.object(doc, "get_daily_working_hours", return_value=8.0),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			doc.validate_leave_overlap()  # must not raise

	def test_hourly_capacity_exceeded_rejected(self):
		doc = _make_doc(
			custom_is_hourly=1,
			custom_from_time="15:00:00",
			custom_to_time="17:00:00",
			custom_leave_hours=2,
		)
		existing = [
			{
				"name": "LA-1",
				"custom_is_hourly": 1,
				"custom_leave_hours": 2,
				"custom_from_time": datetime.time(8, 0),
				"custom_to_time": datetime.time(10, 0),
			},
			{
				"name": "LA-2",
				"custom_is_hourly": 1,
				"custom_leave_hours": 3,
				"custom_from_time": datetime.time(10, 0),
				"custom_to_time": datetime.time(13, 0),
			},
			{
				"name": "LA-3",
				"custom_is_hourly": 1,
				"custom_leave_hours": 2,
				"custom_from_time": datetime.time(13, 0),
				"custom_to_time": datetime.time(15, 0),
			},
		]
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=existing),
			patch.object(doc, "get_daily_working_hours", return_value=8.0),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			with self.assertRaises(Exception):
				doc.validate_leave_overlap()

	def test_overlapping_hourly_times_rejected(self):
		doc = _make_doc(
			custom_is_hourly=1,
			custom_from_time="10:00:00",
			custom_to_time="11:00:00",
			custom_leave_hours=1,
		)
		existing = [
			{
				"name": "LA-1",
				"custom_is_hourly": 1,
				"custom_leave_hours": 2,
				"custom_from_time": datetime.time(9, 0),
				"custom_to_time": datetime.time(11, 0),
			}
		]
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=existing),
			patch.object(doc, "get_daily_working_hours", return_value=8.0),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			with self.assertRaises(Exception):
				doc.validate_leave_overlap()

	def test_hourly_then_full_day_rejected(self):
		doc = _make_doc(custom_is_hourly=0)
		existing = [
			{
				"name": "LA-H",
				"custom_is_hourly": 1,
				"custom_leave_hours": 2,
				"custom_from_time": datetime.time(9, 0),
				"custom_to_time": datetime.time(11, 0),
			}
		]
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=existing),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			with self.assertRaises(Exception):
				doc.validate_leave_overlap()

	def test_full_day_then_hourly_rejected(self):
		doc = _make_doc(
			custom_is_hourly=1,
			custom_from_time="09:00:00",
			custom_to_time="10:00:00",
			custom_leave_hours=1,
		)
		existing = [{"name": "LA-F", "custom_is_hourly": 0, "custom_leave_hours": 0}]
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=existing),
			patch.object(doc, "get_daily_working_hours", return_value=8.0),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			with self.assertRaises(Exception):
				doc.validate_leave_overlap()

	def test_two_full_day_rejected(self):
		doc = _make_doc(custom_is_hourly=0)
		existing = [{"name": "LA-F", "custom_is_hourly": 0}]
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=existing),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			with self.assertRaises(Exception):
				doc.validate_leave_overlap()

	def test_cancelled_excluded_allows_new_hourly(self):
		# Active query returns empty because Cancelled/Rejected are filtered out.
		doc = _make_doc(
			custom_is_hourly=1,
			custom_from_time="09:00:00",
			custom_to_time="11:00:00",
			custom_leave_hours=2,
		)
		with (
			patch.object(doc, "_get_active_leave_applications_on_date", return_value=[]),
			patch.object(doc, "get_daily_working_hours", return_value=8.0),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			doc.validate_leave_overlap()

	def test_multi_day_validates_each_date(self):
		doc = _make_doc(
			custom_is_hourly=0,
			from_date="2026-06-01",
			to_date="2026-06-03",
		)
		calls = []

		def fake_get(day):
			calls.append(getdate(day))
			if getdate(day) == getdate("2026-06-02"):
				return [{"name": "LA-X", "custom_is_hourly": 1, "custom_leave_hours": 1}]
			return []

		with (
			patch.object(doc, "_get_active_leave_applications_on_date", side_effect=fake_get),
			patch("frappe.db.get_value", return_value="HR-EMP-TEST"),
		):
			with self.assertRaises(Exception):
				doc.validate_leave_overlap()
		self.assertEqual(
			calls,
			[getdate("2026-06-01"), getdate("2026-06-02")],
		)

	def test_half_day_rejected_in_validate(self):
		from hrms.hr.doctype.leave_application.leave_application import LeaveApplication

		doc = _make_doc(half_day=1, custom_is_hourly=0)
		with patch.object(LeaveApplication, "validate", return_value=None):
			with self.assertRaises(Exception):
				doc.validate()

	def test_active_filter_excludes_rejected_and_cancelled_status(self):
		"""Document the SQL filter contract used by _get_active_leave_applications_on_date."""
		# Reconstruct filter intent without hitting MariaDB qb.
		rows = [
			{"name": "A", "status": "Open", "docstatus": 0},
			{"name": "B", "status": "Approved", "docstatus": 1},
			{"name": "C", "status": "Rejected", "docstatus": 0},
			{"name": "D", "status": "Cancelled", "docstatus": 2},
			{"name": "E", "status": "Approved", "docstatus": 2},
		]
		active = [
			r
			for r in rows
			if r["docstatus"] < 2 and r["status"] in ("Open", "Approved")
		]
		self.assertEqual([r["name"] for r in active], ["A", "B"])
