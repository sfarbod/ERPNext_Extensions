# Copyright (c) 2026, ERPNext Extensions contributors
"""Clear Finance Book on Asset Usage Replan Log (AUP child audit rows).

Asset Usage Period itself has no finance_book field. The Link that blocks
Finance Book deletion lives on child DocType ``Asset Usage Replan Log``
(read-only audit stamp written at replan time).

Clearing that stamp does not change depreciation math, ADS amounts, or GL.
"""

from __future__ import annotations

API_VERSION = "aup-fb-cleanup-v1.0"
CONFIRM_EXECUTE = "EXECUTE_AUP_FINANCE_BOOK_CLEANUP"
DEFAULT_COMPANY = "اسپاد فارمد دارو"
DEFAULT_SOURCE_FINANCE_BOOK = "مالی"
