# Copyright (c) 2026, ERPNext Extensions contributors
"""Finance Book Migration — remove named Finance Book from Fixed Asset accounting.

Clears Finance Book attribution on Asset configuration and historical Journal Entry /
Depreciation Entry documents, then regenerates GL via Repost Accounting Ledger.

Architecture mirrors ``party_account_migration`` (dry_run / execute / status / verify,
audit DocTypes, privileged auth, idempotency, batched RAL).

Production mutation requires a separately approved rollout. This module never
auto-runs on install/migrate.
"""

from __future__ import annotations

API_VERSION = "finance-book-migration-v1.0"
CONFIRM_EXECUTE = "EXECUTE_FINANCE_BOOK_MIGRATION"
CONFIRM_CONFIG_ONLY = "EXECUTE_FINANCE_BOOK_CONFIG_ONLY"
DEFAULT_COMPANY = "اسپاد فارمد دارو"
DEFAULT_SOURCE_FINANCE_BOOK = "مالی"
MAX_VOUCHERS_PER_RAL = 50
