# Copyright (c) 2026, ERPNext Extensions contributors
"""Party Account Migration — historical voucher account correction + RAL.

Scope: Purchase Invoice ``credit_to``, Payment Entry ``paid_to``,
Journal Entry Account ``account``, then Repost Accounting Ledger.

Out of scope: Supplier Party Account master defaults.

Design reference:
``sites/development.localhost/private/party_account_migration_analysis/MIGRATION_DESIGN_REPORT.md``
"""

from __future__ import annotations

API_VERSION = "party-account-migration-v1.1"
CONFIRM_EXECUTE = "EXECUTE_PARTY_ACCOUNT_MIGRATION"
CONFIRM_ROLLBACK = "ROLLBACK_PARTY_ACCOUNT_MIGRATION"
CONFIRM_RECONCILE_RAL = "RECONCILE_COMPLETED_RAL"
DEFAULT_COMPANY = "اسپاد فارمد دارو"
DEFAULT_EXCEL_PATH = "private/changeaccount.xlsx"
MAX_VOUCHERS_PER_RAL = 50
