# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""One ``doc_events`` entry per DocType. Runs the handlers of enabled features in registry order."""

from __future__ import annotations

from functools import cache

import frappe

from erpnext_extensions.manufacturing_extension.registry import APP, FEATURES, is_enabled


@cache
def handlers_for(doctype: str, method: str) -> tuple[tuple[str, str], ...]:
	return tuple(
		(feature.key, f"{APP}.{path}")
		for feature in FEATURES
		for path in feature.handlers.get((doctype, method), ())
	)


def run(doc, method=None) -> None:
	# Frappe also calls before_validate when a submitted document is updated. These rules prepare drafts.
	if method == "before_validate" and getattr(doc, "_action", None) == "update_after_submit":
		return
	enabled = {}
	for key, path in handlers_for(doc.doctype, method):
		if key not in enabled:
			enabled[key] = is_enabled(key)
		if enabled[key]:
			frappe.get_attr(path)(doc)
