# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Running number of batch IDs: ``<number>-<item>-<batch no>``.

The form shows the next number while the batch is typed. The number is taken from a counter when the
batch is inserted, so it is not used again after a batch is deleted, nor by two users at once.
"""

from __future__ import annotations

import re

import frappe
from frappe.model.naming import getseries
from frappe.utils import cint

from erpnext_extensions.manufacturing_extension.registry import require

SERIES = "Manufacturing Extension Batch"


def set_batch_id(doc) -> None:
	"""Batch before_insert. Imported IDs, and IDs of another form (typed or made by core), are kept."""
	if frappe.flags.in_import or not (doc.item and doc.get("custom_batch_no") and doc.batch_id):
		return
	suffix = f"-{doc.item}-{doc.custom_batch_no}"
	if not re.fullmatch(r"\d+" + re.escape(suffix), doc.batch_id):
		return

	start_series()
	while True:
		batch_id = f"{cint(getseries(SERIES, 1))}{suffix}"
		if not frappe.db.exists("Batch", batch_id):
			doc.batch_id = batch_id
			return


@frappe.whitelist()
def preview_batch_id(item: str, batch_no: str) -> str:
	"""Likely batch ID for the form. Reserves nothing."""
	require("stock_entry_tools")
	frappe.has_permission("Batch", "create", throw=True)
	return f"{get_last_number() + 1}-{item}-{batch_no}"


def get_last_number() -> int:
	current = frappe.db.sql("select `current` from `tabSeries` where name = %s", (SERIES,))
	return cint(current[0][0]) if current else get_first_number()


def get_first_number() -> int:
	"""Continue after the numbers given so far, which were the number of batches plus one."""
	highest = frappe.db.sql(
		"""select max(cast(substring_index(name, '-', 1) as unsigned)) from `tabBatch`
		where name regexp '^[0-9]+-'
			and name = concat(substring_index(name, '-', 1), '-', item, '-', custom_batch_no)"""
	)[0][0]
	return max(cint(highest), frappe.db.count("Batch"))


def start_series() -> None:
	if not frappe.db.sql("select name from `tabSeries` where name = %s", (SERIES,)):
		# ignore: another user may have started it in the meantime
		frappe.db.sql(
			"insert ignore into `tabSeries` (name, `current`) values (%s, %s)", (SERIES, get_first_number())
		)
