# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Switch features between the site scripts and this app, and back.

``preview`` changes nothing. ``apply`` turns features on and disables the scripts they replace.
``rollback`` turns them off and re-enables exactly the scripts ``apply`` disabled.
"""

from __future__ import annotations

import json

import frappe
from frappe import _

from erpnext_extensions.manufacturing_extension import custom_fields
from erpnext_extensions.manufacturing_extension.registry import (
	BY_KEY,
	CLIENT,
	FEATURES,
	RETIRED_AFTER_TEST,
	RETIRED_NOW,
	SERVER,
	SETTINGS,
	is_enabled,
)

RETIRE_KEYS = {"retired_now": RETIRED_NOW, "retired_after_test": RETIRED_AFTER_TEST}


def _live(doctype: str, name: str) -> bool:
	if doctype == SERVER:
		return frappe.db.get_value(SERVER, name, "disabled") == 0
	return frappe.db.get_value(CLIENT, name, "enabled") == 1


def _set_live(doctype: str, name: str, live: bool) -> None:
	doc = frappe.get_doc(doctype, name)
	doc.set(*(("disabled", int(not live)) if doctype == SERVER else ("enabled", int(live))))
	doc.save()


def live_scripts(feature) -> list[tuple[str, str]]:
	return [(doctype, name) for doctype, name in feature.scripts() if _live(doctype, name)]


def _only_system_manager() -> None:
	frappe.only_for("System Manager")


def _keys(features) -> list[str]:
	keys = frappe.parse_json(features) if isinstance(features, str) else features
	unknown = [key for key in keys or [] if key not in BY_KEY]
	if not keys or unknown:
		frappe.throw(_("Unknown or missing features: {0}").format(", ".join(unknown) or "-"))
	return list(dict.fromkeys(keys))


@frappe.whitelist()
def preview() -> dict:
	_only_system_manager()
	return {
		"features": [
			{
				"key": feature.key,
				"label": _(feature.label),
				"enabled": is_enabled(feature.key),
				"live_scripts": live_scripts(feature),
			}
			for feature in FEATURES
		],
		"retire": {
			key: [
				(doctype, name) for doctype, names in groups.items() for name in names if _live(doctype, name)
			]
			for key, groups in RETIRE_KEYS.items()
		},
	}


@frappe.whitelist(methods=["POST"])
def apply(features: str | list) -> dict:
	_only_system_manager()
	settings = frappe.get_doc(SETTINGS, for_update=True)
	log = json.loads(settings.cutover_log or "{}")
	for key in _keys(features):
		disabled = live_scripts(BY_KEY[key])
		for doctype, name in disabled:
			_set_live(doctype, name, False)
		known = [tuple(row) for row in log.get(key, [])]
		log[key] = known + [row for row in disabled if row not in known]
		custom_fields.ensure(key)
		settings.set(BY_KEY[key].fieldname, 1)
	settings.cutover_log = json.dumps(log, ensure_ascii=False, indent=1)
	settings.save()
	return preview()


@frappe.whitelist(methods=["POST"])
def rollback(features: str | list) -> dict:
	_only_system_manager()
	settings = frappe.get_doc(SETTINGS, for_update=True)
	log = json.loads(settings.cutover_log or "{}")
	for key in _keys(features):
		settings.set(BY_KEY[key].fieldname, 0)
		for doctype, name in log.pop(key, []):
			if frappe.db.exists(doctype, name):
				_set_live(doctype, name, True)
	settings.cutover_log = json.dumps(log, ensure_ascii=False, indent=1)
	settings.save()
	return preview()


@frappe.whitelist(methods=["POST"])
def retire(group: str) -> dict:
	"""Disable scripts that standard ERPNext covers. ``restore_retired`` reverses it."""
	_only_system_manager()
	if group not in RETIRE_KEYS:
		frappe.throw(_("Unknown group {0}").format(group))
	settings = frappe.get_doc(SETTINGS, for_update=True)
	log = json.loads(settings.cutover_log or "{}")
	done = [tuple(row) for row in log.get(group, [])]
	for doctype, names in RETIRE_KEYS[group].items():
		for name in names:
			if _live(doctype, name):
				_set_live(doctype, name, False)
				done.append((doctype, name))
	log[group] = done
	settings.cutover_log = json.dumps(log, ensure_ascii=False, indent=1)
	settings.save()
	return preview()


@frappe.whitelist(methods=["POST"])
def restore_retired(group: str) -> dict:
	_only_system_manager()
	if group not in RETIRE_KEYS:
		frappe.throw(_("Unknown group {0}").format(group))
	settings = frappe.get_doc(SETTINGS, for_update=True)
	log = json.loads(settings.cutover_log or "{}")
	for doctype, name in log.pop(group, []):
		if frappe.db.exists(doctype, name):
			_set_live(doctype, name, True)
	settings.cutover_log = json.dumps(log, ensure_ascii=False, indent=1)
	settings.save()
	return preview()
