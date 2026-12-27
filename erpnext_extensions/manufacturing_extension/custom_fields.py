# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Custom fields each feature needs. Only missing ones are created; existing definitions are kept."""

from __future__ import annotations

import frappe
from frappe.custom.doctype.custom_field.custom_field import create_custom_fields

DISASSEMBLY_CARD = {
	"fieldname": "custom_disassembly_job_card",
	"label": "Disassembly Job Card",
	"fieldtype": "Check",
	"insert_after": "is_corrective_job_card",
}
BALANCE = [
	{
		"fieldname": fieldname,
		"label": label,
		"fieldtype": "Float",
		"precision": "6",
		"insert_after": after,
		"read_only": 1,
		"allow_on_submit": 1,
		"no_copy": 1,
	}
	for fieldname, label, after in (
		("custom_issued_qty", "Issued Qty", "transferred_qty"),
		("custom_returned_qty", "Returned Qty", "custom_issued_qty"),
		("custom_returnable_qty", "Still in WIP", "consumed_qty"),
	)
]
MATERIAL_FLOW = {"Job Card": [DISASSEMBLY_CARD], "Job Card Item": BALANCE}

FIELDS = {
	"job_card_flow": MATERIAL_FLOW,
	"corrective": MATERIAL_FLOW,
	"disassembly": {
		**MATERIAL_FLOW,
		"Job Card Secondary Item": [
			{
				"fieldname": "custom_output_equivalent_factor",
				"label": "Output Equivalent Factor",
				"fieldtype": "Float",
				"precision": "9",
				"insert_after": "stock_uom",
			}
		],
	},
}


def ensure(feature: str) -> None:
	# every handler that loads a Job Card header reads the disassembly flag
	fields = FIELDS.get(feature) or {"Job Card": [DISASSEMBLY_CARD]}
	missing = {}
	for doctype, definitions in fields.items():
		meta = frappe.get_meta(doctype)
		if absent := [df for df in definitions if not meta.has_field(df["fieldname"])]:
			missing[doctype] = absent
	if missing:
		create_custom_fields(missing)
