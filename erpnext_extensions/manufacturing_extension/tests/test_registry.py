# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Registry, dispatcher and cutover."""

from __future__ import annotations

import json
import unittest
from collections import Counter
from unittest.mock import patch

import frappe

from erpnext_extensions.manufacturing_extension import cutover, events, registry


class TestRegistry(unittest.TestCase):
	def test_every_handler_exists(self):
		for feature in registry.FEATURES:
			for paths in feature.handlers.values():
				for path in paths:
					with self.subTest(path):
						self.assertTrue(callable(frappe.get_attr(f"{registry.APP}.{path}")))

	def test_every_script_has_one_owner(self):
		scripts = [script for feature in registry.FEATURES for script in feature.scripts()]
		for groups in (registry.RETIRED_NOW, registry.RETIRED_AFTER_TEST):
			scripts += [(doctype, name) for doctype, names in groups.items() for name in names]
		scripts += [(registry.SERVER, name) for name in registry.KEPT_ON_SITE]
		self.assertEqual([script for script, count in Counter(scripts).items() if count > 1], [])

	def test_every_feature_has_a_switch(self):
		path = frappe.get_app_path(
			"erpnext_extensions",
			"manufacturing_extension/doctype/manufacturing_extension_settings",
			"manufacturing_extension_settings.json",
		)
		with open(path) as file:
			fieldnames = {field["fieldname"] for field in json.load(file)["fields"]}
		self.assertLessEqual({feature.fieldname for feature in registry.FEATURES}, fieldnames)

	def test_dispatcher_is_added_after_existing_handlers(self):
		hooks = {"Stock Entry": {"validate": "a.b", "on_submit": ["c.d"]}}
		registry.add_doc_events(hooks)
		run = f"{registry.APP}.events.run"
		self.assertEqual(hooks["Stock Entry"]["validate"], ["a.b", run])
		self.assertEqual(hooks["Stock Entry"]["on_submit"], ["c.d", run])
		self.assertEqual(hooks["Batch"]["before_insert"], [run])


class TestDispatcher(unittest.TestCase):
	def run_event(self, enabled, method="validate", **values):
		called = []
		with (
			patch.object(events, "is_enabled", lambda key: key in enabled),
			patch.object(frappe, "get_attr", lambda path: lambda doc: called.append(path.split(".", 2)[2])),
		):
			events.run(frappe._dict(doctype="Stock Entry", **values), method)
		return called

	def test_only_enabled_features_run(self):
		self.assertEqual(self.run_event(set()), [])
		self.assertEqual(
			self.run_event({"stock_accounts"}),
			["rules.stock_accounts.set_header_department", "rules.stock_accounts.set_stock_entry_accounts"],
		)

	def test_draft_preparation_skips_submitted_updates(self):
		every = {feature.key for feature in registry.FEATURES}
		self.assertTrue(self.run_event(every, "before_validate"))
		self.assertEqual(self.run_event(every, "before_validate", _action="update_after_submit"), [])


class FakeSettings(frappe._dict):
	def set(self, name, value):
		self[name] = value

	def save(self):
		pass


class TestCutover(unittest.TestCase):
	def setUp(self):
		feature = registry.BY_KEY["work_order_batch"]
		self.live = {script: True for script in feature.scripts()}
		self.off = (registry.SERVER, "WO Batch Components")
		self.live[self.off] = False  # disabled by someone before the cutover
		self.settings = FakeSettings()
		for target, name, value in (
			(cutover, "_live", lambda doctype, name: self.live.get((doctype, name), False)),
			(cutover, "_set_live", lambda dt, name, live: self.live.__setitem__((dt, name), live)),
			(cutover, "_only_system_manager", lambda: None),
			(cutover, "preview", dict),
			(cutover.custom_fields, "ensure", lambda key: None),
			(frappe, "get_doc", lambda *a, **k: self.settings),
		):
			patcher = patch.object(target, name, value)
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = patch.object(frappe.db, "exists", lambda *a: True) if getattr(frappe, "db", None) else None
		if patcher:
			patcher.start()
			self.addCleanup(patcher.stop)

	def test_rollback_restores_only_what_apply_disabled(self):
		before = dict(self.live)
		cutover.apply(["work_order_batch"])
		self.assertFalse(any(self.live.values()))
		self.assertEqual(self.settings.enable_work_order_batch, 1)

		cutover.apply(["work_order_batch"])  # a second run must not lose the log
		cutover.rollback(["work_order_batch"])
		self.assertEqual(self.live, before)
		self.assertEqual(self.settings.enable_work_order_batch, 0)

	def test_unknown_feature_is_refused(self):
		with self.assertRaises(frappe.ValidationError):
			cutover.apply(["nope"])


if __name__ == "__main__":
	unittest.main()
