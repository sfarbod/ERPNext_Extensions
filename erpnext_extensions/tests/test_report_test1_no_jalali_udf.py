# Copyright (c) 2026, ERPNext Extensions contributors
"""Regression: Report test1 must not depend on MariaDB UDF jalali_date."""

from __future__ import annotations

import frappe
from frappe.desk.query_report import run
from frappe.tests.utils import FrappeTestCase

from erpnext_extensions.patches.v5_8_13.rewrite_test1_drop_jalali_udf import (
	_NEW_QUERY,
	execute as rewrite_test1,
)


class TestReportTest1NoJalaliUdf(FrappeTestCase):
	def setUp(self):
		if not frappe.db.exists("Report", "test1"):
			self.skipTest("Report test1 not present on this site")

	def test_patch_removes_jalali_date_udf(self):
		# Force a broken query then run patch
		frappe.db.set_value(
			"Report",
			"test1",
			"query",
			"SELECT jalali_date(mr.creation) AS x FROM `tabMaterial Request` mr LIMIT 1",
			update_modified=False,
		)
		rewrite_test1()
		query = frappe.db.get_value("Report", "test1", "query") or ""
		self.assertNotIn("jalali_date", query)
		self.assertIn("mr.creation", query)
		self.assertIn("mr.modified", query)

	def test_test1_executes_without_udf(self):
		rewrite_test1()
		query = frappe.db.get_value("Report", "test1", "query") or ""
		self.assertNotIn("jalali_date", query)
		out = run("test1", filters={}, ignore_prepared_report=True, are_default_filters=False)
		self.assertIsInstance(out.get("result"), list)

	def test_new_query_constant_is_gregorian_storage(self):
		self.assertNotIn("jalali_date", _NEW_QUERY)
		self.assertIn("mr.creation", _NEW_QUERY)
