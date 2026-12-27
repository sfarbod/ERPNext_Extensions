# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""5.9.0 started the batch number after the highest one in use, which an import can have set far too high.

Without its row the counter starts again from the number of batches, and skips numbers already taken.
"""

import frappe

from erpnext_extensions.manufacturing_extension.tools.batch_naming import SERIES


def execute():
	frappe.db.sql("delete from `tabSeries` where name = %s", (SERIES,))
