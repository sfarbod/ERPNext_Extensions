# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Tell the desk which features are on. Client code stays idle for the others."""

from erpnext_extensions.manufacturing_extension.registry import enabled_features


def extend_bootinfo(bootinfo) -> None:
	bootinfo.manufacturing_extension = enabled_features()
