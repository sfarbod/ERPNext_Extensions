# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

from . import (
	API_VERSION,
	CONFIRM_CONFIG_ONLY,
	CONFIRM_EXECUTE,
	DEFAULT_COMPANY,
	DEFAULT_SOURCE_FINANCE_BOOK,
	MAX_VOUCHERS_PER_RAL,
)

STATUS_DRAFT = "Draft"
STATUS_PLANNED = "Planned"
STATUS_RUNNING = "Running"
STATUS_COMPLETED = "Completed"
STATUS_FAILED = "Failed"
STATUS_PARTIAL = "Partial"
STATUS_VERIFIED = "Verified"

LOG_PENDING = "Pending"
LOG_SUCCESS = "Success"
LOG_FAILED = "Failed"
LOG_SKIPPED = "Skipped"

PHASE_CONFIG = "config"
PHASE_VOUCHER = "voucher"
PHASE_RAL = "ral"

ACTION_CLEAR_AFB = "clear_asset_finance_book"
ACTION_CLEAR_ADS = "clear_asset_depreciation_schedule"
ACTION_CLEAR_AVA = "clear_asset_value_adjustment"
ACTION_CLEAR_JE = "clear_journal_entry_finance_book"
ACTION_RAL = "repost_accounting_ledger"

DOC_TYPES_SUPPORTED = (
	"Journal Entry",
	"Asset Finance Book",
	"Asset Depreciation Schedule",
	"Asset Value Adjustment",
)

__all__ = [
	"API_VERSION",
	"CONFIRM_CONFIG_ONLY",
	"CONFIRM_EXECUTE",
	"DEFAULT_COMPANY",
	"DEFAULT_SOURCE_FINANCE_BOOK",
	"MAX_VOUCHERS_PER_RAL",
	"STATUS_DRAFT",
	"STATUS_PLANNED",
	"STATUS_RUNNING",
	"STATUS_COMPLETED",
	"STATUS_FAILED",
	"STATUS_PARTIAL",
	"STATUS_VERIFIED",
	"LOG_PENDING",
	"LOG_SUCCESS",
	"LOG_FAILED",
	"LOG_SKIPPED",
	"PHASE_CONFIG",
	"PHASE_VOUCHER",
	"PHASE_RAL",
	"ACTION_CLEAR_AFB",
	"ACTION_CLEAR_ADS",
	"ACTION_CLEAR_AVA",
	"ACTION_CLEAR_JE",
	"ACTION_RAL",
	"DOC_TYPES_SUPPORTED",
]
