# Copyright (c) 2026, ERPNext Extensions contributors
"""Cold gthread worker: parallel first requests must not see a half-built runtime."""

from __future__ import annotations

import importlib
import sys
import textwrap
import threading
import time
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from erpnext_extensions.iran_accounting.integration import monkey_patches
from erpnext_extensions.iran_accounting.worker import guard

SLOW_MODULE = "_iran_guard_slow_module"


def _run_threads(target, count=8):
	errors = []

	def _call():
		try:
			target()
		except Exception as exc:
			errors.append(exc)

	threads = [threading.Thread(target=_call, daemon=True) for _ in range(count)]
	for t in threads:
		t.start()
	for t in threads:
		t.join(10)
	return errors, [t for t in threads if t.is_alive()]


class TestRuntimeBootstrapThreads(unittest.TestCase):
	def test_guard_waits_for_module_another_thread_is_importing(self):
		with TemporaryDirectory() as tmp:
			Path(tmp, f"{SLOW_MODULE}.py").write_text(
				textwrap.dedent(
					"""
					import time
					first = 1
					time.sleep(0.5)
					late_symbol = 2
					"""
				)
			)
			sys.path.insert(0, tmp)
			importlib.invalidate_caches()
			try:
				importer = threading.Thread(target=importlib.import_module, args=(SLOW_MODULE,))
				importer.start()
				deadline = time.monotonic() + 5
				while not hasattr(sys.modules.get(SLOW_MODULE), "first") and time.monotonic() < deadline:
					time.sleep(0.01)
				self.assertFalse(hasattr(sys.modules[SLOW_MODULE], "late_symbol"))

				errors, stuck = _run_threads(
					lambda: guard._ensure_module_attrs(SLOW_MODULE, ("first", "late_symbol")), count=4
				)
				importer.join(10)
				self.assertEqual(errors, [])
				self.assertEqual(stuck, [])
			finally:
				sys.path.remove(tmp)
				sys.modules.pop(SLOW_MODULE, None)

	def test_no_thread_returns_before_patches_are_complete(self):
		done = threading.Event()
		early = []

		def _slow_first_patch():
			time.sleep(0.3)
			done.set()

		names = [n for n in vars(monkey_patches) if n.startswith("_patch_")]
		self.assertIn("_patch_stock_controller", names)
		patchers = [
			patch.object(
				monkey_patches,
				n,
				_slow_first_patch if n == "_patch_stock_controller" else (lambda *a, **k: None),
			)
			for n in names
		]
		patchers.append(patch.object(monkey_patches, "_PATCHED", False))
		for p in patchers:
			p.start()
		try:

			def _request():
				monkey_patches.apply_monkey_patches()
				if not done.is_set():
					early.append(threading.current_thread().name)

			errors, stuck = _run_threads(_request)
		finally:
			for p in reversed(patchers):
				p.stop()
		self.assertEqual(errors, [])
		self.assertEqual(stuck, [])
		self.assertEqual(early, [])
