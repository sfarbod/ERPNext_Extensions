# Copyright (c) 2026, ERPNext Extensions contributors
"""Transaction-scoped reads for values a Repost Item Valuation never changes.

One RIV walks the same Stock Entries and Items thousands of times and used to
query ``Stock Entry.purpose`` and ``Item.custom_main_item_code`` on every step.

Usage::

	frappe.db.get_value("Stock Entry", name, "purpose", **riv_read_cache())

The storage is Frappe's own ``frappe.db.value_cache``, which is cleared on every
commit and rollback and whenever a document of that DocType is saved. Outside a
repost nothing is cached, so submit / cancel / draft paths keep reading the row.

Do **not** use it for anything a repost writes (rates, amounts, SLE / SABE values).
"""

from __future__ import annotations

import frappe


def riv_read_cache() -> dict[str, bool]:
	"""``{"cache": True}`` while ERPNext ``repost()`` is running, else ``{}``."""
	try:
		through_riv = frappe.flags.get("through_repost_item_valuation")
	except Exception:
		return {}
	return {"cache": True} if through_riv is True else {}
