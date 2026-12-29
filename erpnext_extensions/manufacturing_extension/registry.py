# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Features of the manufacturing extension and the site scripts each one replaces.

Every feature is off after install. ``cutover.apply`` turns a feature on and disables the scripts
it replaces in one transaction, so the two never run together. Handlers are listed in run order.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import frappe
from frappe.utils import cint

SETTINGS = "Manufacturing Extension Settings"
APP = "erpnext_extensions.manufacturing_extension"
SERVER, CLIENT = "Server Script", "Client Script"


@dataclass(frozen=True)
class Feature:
	key: str
	label: str
	server_scripts: tuple[str, ...] = ()
	client_scripts: tuple[str, ...] = ()
	handlers: dict[tuple[str, str], tuple[str, ...]] = field(default_factory=dict)

	@property
	def fieldname(self) -> str:
		return f"enable_{self.key}"

	def scripts(self):
		yield from ((SERVER, name) for name in self.server_scripts)
		yield from ((CLIENT, name) for name in self.client_scripts)


FEATURES: tuple[Feature, ...] = (
	Feature(
		"job_card_flow",
		"Job Card material flow and Manufacture checks",
		server_scripts=(
			"Custom 1 - MTM to Job Card Material Sync",
			"Custom 1b - Propagate Allow Alternative Item",
			"Custom 2a - Reconcile Job Card On Submit",
			"Custom 2b - Reconcile Job Card On Cancel",
			"Custom 2c - Guard Cancel Dependencies",
			"Custom 6 - Manufacturing Integrity Validator",
			"Custom 8 - Manufacture Header From Job Card",
			"Custom 9 - Manufacture Posting After Transfers",
			"Custom 10 - Finished Good Batch دستی",
			"Mandatory Manufacturing Reference",
			"manf gaurd / change manf",
			"secondry item job card validator",
			"گردن کردن اعداد صحیح جاب کارد",
			"نرخ صفر برای ردیف ها مجاز نیست",
			"Stock Entry - Restrict Repack to Admins",
			"batch-WO",
		),
		handlers={
			("Stock Entry", "before_validate"): (
				"rules.job_card_flow.link_transfer_rows",
				"rules.job_card_flow.set_transfer_header",
				"rules.job_card_flow.copy_dimensions_from_transfers",
				"rules.job_card_flow.follow_transfer_posting",
				"rules.job_card_flow.batch_product_rejects",
				"rules.job_card_flow.share_cost_by_conversion",
			),
			("Stock Entry", "validate"): (
				"rules.job_card_flow.require_manufacturing_reference",
				"rules.job_card_flow.restrict_repack",
			),
			("Stock Entry", "before_submit"): (
				"rules.job_card_flow.reject_outdated_draft",
				"rules.job_card_flow.validate_integrity",
				"rules.job_card_flow.block_zero_rate",
			),
			("Stock Entry", "on_submit"): ("rules.job_card_flow.update_material_balance",),
			("Stock Entry", "before_cancel"): ("rules.job_card_flow.guard_transfer_cancel",),
			("Stock Entry", "on_cancel"): ("rules.job_card_flow.update_material_balance",),
			("Job Card", "before_validate"): (
				"rules.job_card_flow.copy_alternative_flag",
				"rules.job_card_flow.restore_header_qty",
				"rules.job_card_flow.drop_entered_factors",
			),
			("Job Card", "before_submit"): ("rules.job_card_flow.warn_missing_conversion",),
			("Job Card", "validate"): (
				"rules.job_card_flow.validate_secondary_types",
				"rules.job_card_flow.round_required_qty",
			),
			("Batch", "before_insert"): ("rules.job_card_flow.set_batch_reference_type",),
		},
	),
	Feature(
		"work_order_batch",
		"Work Order batch size and whole-number quantities",
		server_scripts=("Custom 7 - Whole Number Required Qty", "WO Batch Components"),
		client_scripts=("Work Order Batch Size",),
		handlers={
			("Work Order", "before_validate"): ("rules.work_order_batch.round_required_qty",),
			("Work Order", "validate"): ("rules.work_order_batch.apply_batch_components",),
		},
	),
	Feature(
		"item_alternative_rules",
		"Item alternatives limited by finished product",
		server_scripts=(
			"Restrict Item Alternative by Finished Product - Stock Entry",
			"Restrict Item Alternative by Finished Product - Work Order",
		),
		handlers={
			("Stock Entry", "before_validate"): ("rules.item_alternative.validate_stock_entry",),
			("Work Order", "before_validate"): ("rules.item_alternative.validate_work_order",),
		},
	),
	Feature(
		"stock_accounts",
		"Accounts and departments on Stock Entry and Subcontracting Receipt",
		server_scripts=(
			"material_issue_dept_expense_account",
			"material_issue_dept_expense_account - before save",
			"material_issue_dept_expense_account - gain,loss process",
			"material_issue_dept_expense_account-V02",
			"ولیدیت-تولید-دیفرنس تعدیلات سند منیفکچر",
			"حساب ساب رسید ها برابر با واسط و هزینه خدمات",
			"Nightly Header Department Sync",
		),
		client_scripts=(
			"ست کردن دیفرنس اکانت-تولید-منیفکچر(تعدیلات)",
			"fill department base on row 1",
		),
		handlers={
			("Stock Entry", "validate"): (
				"rules.stock_accounts.set_header_department",
				"rules.stock_accounts.set_stock_entry_accounts",
			),
			("Stock Entry", "before_submit"): ("rules.stock_accounts.validate_manufacture_account",),
			("Subcontracting Receipt", "validate"): ("rules.stock_accounts.set_header_department",),
			("Subcontracting Receipt", "before_submit"): ("rules.stock_accounts.set_receipt_accounts",),
			("Purchase Receipt", "validate"): ("rules.stock_accounts.set_header_department",),
			("Delivery Note", "validate"): ("rules.stock_accounts.set_header_department",),
		},
	),
	Feature(
		"job_card_returns",
		"Component returns from Job Cards",
		server_scripts=("Custom 3 - Job Card Healthy Return", "WIP Return Selected"),
		client_scripts=("Job Card Return Components",),
		handlers={
			("Stock Entry", "before_validate"): (
				"returns.components.link_return_rows",
				"returns.header.set_return_header",
			),
			("Stock Entry", "validate"): ("returns.components.check_return_balance",),
			("Stock Entry", "before_submit"): ("returns.components.check_return_balance",),
		},
	),
	Feature(
		"corrective",
		"Corrective Job Cards for semi-finished goods",
		server_scripts=(
			"SFG CJC v1 - API",
			"SFG CJC v1 - Job Before Validate",
			"SFG CJC v1 - Job Before Save",
			"SFG CJC v1 - Job Before Submit",
			"SFG CJC v1 - Job After Submit",
			"SFG CJC v2 - Job Before Cancel",
			"SFG CJC v1 - Stock Before Validate",
			"SFG CJC v2 - Stock Before Save",
			"SFG CJC v2 - Stock Before Submit",
			"SFG CJC v1 - Stock After Submit",
			"SFG CJC v2 - Stock Before Cancel",
			"SFG CJC v1 - Stock After Cancel",
		),
		client_scripts=("Job Card Corrective Operation",),
		handlers={
			("Job Card", "before_validate"): ("corrective.events.job_card_before_validate",),
			("Job Card", "validate"): ("corrective.events.job_card_validate",),
			("Job Card", "before_submit"): ("corrective.events.job_card_before_submit",),
			("Job Card", "on_submit"): ("corrective.events.job_card_on_submit",),
			("Job Card", "before_cancel"): ("corrective.events.job_card_before_cancel",),
			("Stock Entry", "before_validate"): ("corrective.events.stock_entry_before_validate",),
			("Stock Entry", "validate"): ("corrective.events.stock_entry_validate",),
			("Stock Entry", "before_submit"): ("corrective.events.stock_entry_before_submit",),
			("Stock Entry", "on_submit"): ("corrective.events.stock_entry_on_submit",),
			("Stock Entry", "before_cancel"): ("corrective.events.stock_entry_before_cancel",),
			("Stock Entry", "on_cancel"): ("corrective.events.stock_entry_on_cancel",),
		},
	),
	Feature(
		"disassembly",
		"Disassembly Job Cards and their cost allocation",
		server_scripts=(
			"ESPAD DSP 01 API",
			"ESPAD DSP 02 Job Card Before Validate",
			"ESPAD DSP 03 Job Card Before Submit",
			"ESPAD DSP 04 Job Card Before Cancel",
			"ESPAD DSP 05 Stock Entry Before Validate",
			"ESPAD DSP 06 Stock Entry Before Submit",
			"ESPAD DSP 07 Stock Entry After Submit",
			"ESPAD DSP 08 Stock Entry After Cancel",
			"ESPAD DSP 09 Stock Entry Before Cancel",
			"ESPAD DSP 12 Stock Entry Before Save",
			"ESPAD DSP 13 Job Card After Submit",
			"Espad Disassembly Cost Proposal",
			"Espad Disassembly Cost Required Before Submit",
			"Espad Disassembly Cost Submitted Guard",
			"Espad Disassembly Scrap Item Guard",
			"Espad Disassembly Cost Copy To Manufacture",
			"Espad Disassembly Cost Final Manufacture Check",
		),
		client_scripts=(
			"ESPAD DSP Job Card",
			"ESPAD DSP Stock Entry",
			"Espad Disassembly Cost Proposal UI",
		),
		handlers={
			("Job Card", "before_validate"): ("disassembly.events.job_card_before_validate",),
			("Job Card", "validate"): ("disassembly.events.job_card_validate",),
			("Job Card", "before_submit"): ("disassembly.events.job_card_before_submit",),
			("Job Card", "on_submit"): ("disassembly.events.job_card_on_submit",),
			("Job Card", "before_cancel"): ("disassembly.events.job_card_before_cancel",),
			("Job Card", "before_update_after_submit"): (
				"disassembly.events.job_card_before_update_after_submit",
			),
			("Stock Entry", "before_validate"): ("disassembly.events.stock_entry_before_validate",),
			("Stock Entry", "validate"): ("disassembly.events.stock_entry_validate",),
			("Stock Entry", "before_submit"): ("disassembly.events.stock_entry_before_submit",),
			("Stock Entry", "on_submit"): ("disassembly.events.stock_entry_on_submit",),
			("Stock Entry", "before_cancel"): ("disassembly.events.stock_entry_before_cancel",),
			("Stock Entry", "on_cancel"): ("disassembly.events.stock_entry_on_cancel",),
		},
	),
	Feature(
		"job_card_tools",
		"Job Card split, quantity edit, sync and diagnostics",
		server_scripts=("Job Card Split", "job card edit sec item/fg qyt", "ob Card Qty Sync"),
		client_scripts=(
			"Job Card Split Button",
			"job card cahnge sec item/fg qty button",
			"Job Card - Qty Sync Button",
			"Job Card - Submit Diagnostics",
			"دکمه گزارش ردیابی کارت کار",
		),
	),
	Feature(
		"date_change",
		"Posting date change for stock transactions",
		server_scripts=(
			"Custom 15a - Stock Transaction Date Change API",
			"Custom 15b - Stock Transaction Date Change Before Save",
			"Custom 15c - Stock Transaction Date Change Before Delete",
		),
		client_scripts=(
			"Stock Transaction Date Change - Form",
			"Stock Transaction Date Change - List",
			"Stock Entry - Change Posting Date Button",
		),
		handlers={
			("Stock Transaction Date Change", "validate"): ("tools.date_change.validate",),
			("Stock Transaction Date Change", "on_trash"): ("tools.date_change.on_trash",),
		},
	),
	Feature(
		"work_order_tools",
		"Work Order batch change, route tracker and consolidated voucher",
		server_scripts=("WO Batch Change API", "Work Order - داده سند حسابداری تجمیعی"),
		client_scripts=(
			"Work Order - Change Batch Button",
			"Espad OP Route Tracker",
			"Work Order - سند حسابداری تجمیعی",
		),
	),
	Feature(
		"stock_entry_tools",
		"Stock Entry buttons: export, dependencies, item over, issue returns",
		client_scripts=(
			"Stock Entry - Export to Excel",
			"Stock Entry - Cancel Dependencies button",
			"item over on MTFM",
			"get item-rec returne issue",
			"batch- naming",
		),
		handlers={("Batch", "before_insert"): ("tools.batch_naming.set_batch_id",)},
	),
)

BY_KEY = {feature.key: feature for feature in FEATURES}

# Scripts with no replacement here: standard ERPNext covers them, or they are finished one-off fixes.
# ``cutover.retire`` disables them; the second group should be tried on a test site first.
RETIRED_NOW = {
	SERVER: (
		"Validate Additional Finished Good Item",
		"Job Card - Scoped Sequence Bypass",
		"Espad Receipt Move Stage Pilot v1",
	),
	CLIENT: (
		"job card final script for real QTY and real ITEM",
		"Espad Receipt Move Stage Pilot v2",
		"Batch Name Work Order",
	),
}
RETIRED_AFTER_TEST = {
	SERVER: (
		"Custom 5 - Remaining Batch Allocation",
		"Custom 8b - Persist FG Qty On Save",
		"Custom 8b - Persist FG Qty On Submit",
		"Custom 12 - WO Process Loss On Submit",
		"Custom 12 - WO Process Loss On Cancel",
		"Custom 12b - Job Card Cancel Guard",
		"Custom 12c - WO Process Loss After Stock Entry Submit",
		"Custom 12c - WO Process Loss After Stock Entry Cancel",
		"Custom 14 - Restore Missing Job Card Scrap",
		"Exclude Non-Stock Items from Work Order",
		"ESPAD - Controlled Disassembly General v02",
		"get_next_batch_counter",
	),
	CLIENT: ("round qty on dispack", "sort batch dropdown by expiry (FEFO)"),
}

# Left running as site scripts on purpose.
KEPT_ON_SITE = ("Stock Entry Cancelled Workflow Sync",)


def add_doc_events(doc_events: dict) -> None:
	"""Append the dispatcher to ``hooks.doc_events`` for every event a feature listens to."""
	for doctype, method in dict.fromkeys(event for feature in FEATURES for event in feature.handlers):
		events = doc_events.setdefault(doctype, {})
		current = events.get(method) or []
		events[method] = [*([current] if isinstance(current, str) else current), f"{APP}.events.run"]


def is_enabled(key: str) -> bool:
	"""False until the settings DocType exists, so code deployed before ``migrate`` stays inert."""
	try:
		return bool(cint(frappe.get_cached_doc(SETTINGS).get(BY_KEY[key].fieldname)))
	except (frappe.DoesNotExistError, ImportError, frappe.db.TableMissingError):
		return False


def require(key: str) -> None:
	if not is_enabled(key):
		frappe.throw(
			frappe._("{0} is not enabled in {1}.").format(
				frappe.bold(frappe._(BY_KEY[key].label)), frappe._(SETTINGS)
			)
		)


def setting(fieldname: str):
	return frappe.get_cached_doc(SETTINGS).get(fieldname)


def enabled_features() -> dict[str, bool]:
	return {feature.key: is_enabled(feature.key) for feature in FEATURES}
