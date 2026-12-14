# Copyright (c) 2026, ERPNext Extensions contributors
from __future__ import annotations

from erpnext_extensions.iran_accounting.party_account_migration import (
	API_VERSION,
	CONFIRM_EXECUTE,
	CONFIRM_ROLLBACK,
	DEFAULT_COMPANY,
	DEFAULT_EXCEL_PATH,
	MAX_VOUCHERS_PER_RAL,
)

RUN_DOCTYPE = "Party Account Migration Run"
LOG_DOCTYPE = "Party Account Migration Log"

STATUS_DRAFT = "Draft"
STATUS_DRY_RUN = "Dry Run"
STATUS_QUEUED = "Queued"
STATUS_RUNNING = "Running"
STATUS_COMPLETED = "Completed"
STATUS_FAILED = "Failed"
STATUS_PARTIAL = "Partially Completed"
STATUS_ROLLED_BACK = "Rolled Back"

ITEM_PENDING = "Pending"
ITEM_SKIPPED = "Skipped"
ITEM_ALREADY = "Already Migrated"
ITEM_UPDATED = "Source Updated"
ITEM_REPOSTED = "Reposted"
ITEM_VERIFIED = "Verified"
ITEM_FAILED = "Failed"
ITEM_INVALID = "Invalid"

__all__ = [
	"API_VERSION",
	"CONFIRM_EXECUTE",
	"CONFIRM_ROLLBACK",
	"DEFAULT_COMPANY",
	"DEFAULT_EXCEL_PATH",
	"MAX_VOUCHERS_PER_RAL",
	"RUN_DOCTYPE",
	"LOG_DOCTYPE",
	"STATUS_DRAFT",
	"STATUS_DRY_RUN",
	"STATUS_QUEUED",
	"STATUS_RUNNING",
	"STATUS_COMPLETED",
	"STATUS_FAILED",
	"STATUS_PARTIAL",
	"STATUS_ROLLED_BACK",
	"ITEM_PENDING",
	"ITEM_SKIPPED",
	"ITEM_ALREADY",
	"ITEM_UPDATED",
	"ITEM_REPOSTED",
	"ITEM_VERIFIED",
	"ITEM_FAILED",
	"ITEM_INVALID",
]
