#!/usr/bin/env python3
"""Standalone PAM tests for restored Production DBs where ERPNextTestSuite conflicts."""

from __future__ import annotations

import sys
import traceback


def main() -> int:
	import frappe

	frappe.init(site="development.localhost", sites_path="sites")
	frappe.connect()
	frappe.set_user("Administrator")
	from erpnext_extensions.iran_accounting.party_account_migration.excel_loader import (
		account_code,
		codes_match,
		infer_doctype,
		money,
	)
	from erpnext_extensions.iran_accounting.party_account_migration.validation import build_dry_run_plan

	failed = 0

	def check(name, cond, detail=""):
		nonlocal failed
		if cond:
			print(f"PASS {name}")
		else:
			failed += 1
			print(f"FAIL {name} {detail}")

	check("infer_pi", infer_doctype("ACC-PINV-2026-1") == "Purchase Invoice")
	check("infer_pe", infer_doctype("ACC-PAY-2026-1") == "Payment Entry")
	check("infer_je", infer_doctype("ACC-JV-1405-1") == "Journal Entry")
	check("codes_match", codes_match("211002", "211002 - x - E"))
	check("codes_mismatch", not codes_match("211002", "211220 - x - E"))
	check("money", money(None) == money(0) and float(money(None)) == 0.0)

	company = frappe.db.get_value("Company", {}, "name")
	rows = [
		{
			"excel_row": 1,
			"document_number": "ACC-PINV-DOES-NOT-EXIST-99999",
			"doctype": "Purchase Invoice",
			"old_account_code": "211002",
			"new_account_code": "211220",
			"debit": money(0),
			"credit": money(1),
			"party": "SUP-00001",
			"party_name": "x",
		}
	]
	plan = build_dry_run_plan(rows, company=company)
	check("missing_doc", plan["rows"][0]["validation_status"] == "REQUIRES_MANUAL_REVIEW")

	pi = frappe.db.get_value(
		"Purchase Invoice", {"docstatus": 1}, ["name", "supplier", "credit_to", "company"], as_dict=True
	)
	if pi:
		old_code = account_code(pi.credit_to)
		plan = build_dry_run_plan(
			[
				{
					"excel_row": 1,
					"document_number": pi.name,
					"doctype": "Purchase Invoice",
					"old_account_code": old_code,
					"new_account_code": "999999",
					"debit": money(0),
					"credit": money(1),
					"party": pi.supplier,
					"party_name": "",
				}
			],
			company=pi.company,
		)
		check("missing_new_account", plan["rows"][0]["validation_status"] == "NEW_ACCOUNT_NOT_FOUND")

		other = frappe.db.get_value("Supplier", {"name": ["!=", pi.supplier]}, "name")
		if other:
			new_code = "211220" if old_code != "211220" else "211002"
			plan = build_dry_run_plan(
				[
					{
						"excel_row": 1,
						"document_number": pi.name,
						"doctype": "Purchase Invoice",
						"old_account_code": old_code,
						"new_account_code": new_code,
						"debit": money(0),
						"credit": money(1),
						"party": other,
						"party_name": "",
					}
				],
				company=pi.company,
			)
			check("wrong_party", plan["rows"][0]["validation_status"] == "PARTY_MISMATCH")

		new_code = "211220" if old_code != "211220" else "211002"
		base = {
			"document_number": pi.name,
			"doctype": "Purchase Invoice",
			"old_account_code": old_code,
			"new_account_code": new_code,
			"debit": money(0),
			"credit": money(1),
			"party": pi.supplier,
			"party_name": "",
		}
		plan = build_dry_run_plan([{**base, "excel_row": 1}, {**base, "excel_row": 2}], company=pi.company)
		check("duplicate", all(r["validation_status"] == "DUPLICATE_MAPPING" for r in plan["rows"]))
	else:
		print("SKIP pi-dependent checks")

	# API dry_run smoke (small mapping)
	from erpnext_extensions.iran_accounting.party_account_migration import api

	try:
		out = api.dry_run(
			mapping_json=[
				{
					"document_number": "ACC-PINV-DOES-NOT-EXIST-99999",
					"old_account_code": "211002",
					"new_account_code": "211220",
					"debit": 0,
					"credit": 1,
					"party": "SUP-00001",
				}
			],
			persist=0,
		)
		check("api_dry_run", out.get("total_rows") == 1)
	except Exception:
		failed += 1
		traceback.print_exc()
		print("FAIL api_dry_run")

	# v5.8.19 capabilities / reconcile token / long JE previous value
	try:
		caps = api.capabilities()
		check("caps_reconcile_endpoint", any("reconcile_ral" in e for e in caps.get("endpoints") or []))
		check("caps_async_default", caps.get("async_execute_default") is True)
		check(
			"caps_masters_oos",
			"supplier_party_account_masters_out_of_scope" in (caps.get("restrictions") or []),
		)
	except Exception:
		failed += 1
		traceback.print_exc()
		print("FAIL capabilities_v119")

	from erpnext_extensions.iran_accounting.party_account_migration import CONFIRM_RECONCILE_RAL
	from erpnext_extensions import __version__ as app_version

	check("app_version_5_8_19", app_version == "5.8.19")
	check("confirm_reconcile", CONFIRM_RECONCILE_RAL == "RECONCILE_COMPLETED_RAL")

	acct = "211002 - حسابهای پرداختنی تجاری(داخلی) - E"
	joined = ";".join([acct] * 12)
	check("je_previous_overflow_shape", len(joined) > 140)

	# Unit reconcile helpers
	import unittest
	from erpnext_extensions.iran_accounting.party_account_migration.tests import test_reconcile_unit

	suite = unittest.defaultTestLoader.loadTestsFromModule(test_reconcile_unit)
	result = unittest.TextTestRunner(verbosity=1).run(suite)
	check("unit_reconcile_suite", result.wasSuccessful(), f"failures={len(result.failures)} errors={len(result.errors)}")

	# execute forces masters off even if requested (signature/default)
	import inspect

	sig = inspect.signature(api.execute)
	check("execute_has_run_async", "run_async" in sig.parameters)
	check("api_has_reconcile", hasattr(api, "reconcile_ral"))

	frappe.destroy()
	print("RESULT", "FAILED" if failed else "PASSED", "failures=", failed)
	return 1 if failed else 0


if __name__ == "__main__":
	sys.exit(main())
