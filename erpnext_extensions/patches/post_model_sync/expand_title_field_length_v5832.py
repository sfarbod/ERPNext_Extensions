# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Post-model-sync: widen transactional Title columns to VARCHAR(300) (v5.8.32)."""

from __future__ import annotations

import frappe

from erpnext_extensions.title_field_length_v5832 import ensure_title_field_length


def execute() -> None:
	logger = frappe.logger("erpnext_extensions.expand_title_field_length_v5832")
	logger.info("Starting expand_title_field_length_v5832")
	ensure_title_field_length(logger=logger)
	logger.info("Completed expand_title_field_length_v5832")
