# Copyright (c) 2026, ERPNext Extensions contributors
"""Clear remaining Finance Book ``مالی`` refs on Asset Category AFB + Asset Capitalization.

Companion to ``asset_usage_period_finance_book_cleanup`` (AUP replan logs already cleared).
"""

from __future__ import annotations

API_VERSION = "final-fb-cleanup-v1.0"
CONFIRM_EXECUTE = "EXECUTE_FINAL_FINANCE_BOOK_CLEANUP"
CONFIRM_RESTORE = "RESTORE_FINAL_FINANCE_BOOK"
DEFAULT_COMPANY = "اسپاد فارمد دارو"
DEFAULT_SOURCE_FINANCE_BOOK = "مالی"
