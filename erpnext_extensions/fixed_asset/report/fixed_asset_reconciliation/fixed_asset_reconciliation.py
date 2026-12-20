# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT

from erpnext_extensions.fixed_asset.services.reconciliation_actions import run_reconciliation


def execute(filters=None):
	result = run_reconciliation(filters)
	return result["columns"], result["data"], result["message"], result["chart"], result["report_summary"]
