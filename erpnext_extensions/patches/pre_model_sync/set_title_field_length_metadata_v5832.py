# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Pre-model-sync: length=300 metadata for transactional Title fields (v5.8.32)."""

from __future__ import annotations

import frappe

from erpnext_extensions.title_field_length_v5832 import ensure_title_property_setters


def execute() -> None:
	logger = frappe.logger("erpnext_extensions.set_title_field_length_metadata_v5832")
	logger.info("Starting set_title_field_length_metadata_v5832")
	results = ensure_title_property_setters(logger)
	logger.info("Completed set_title_field_length_metadata_v5832: %s rows", len(results))
