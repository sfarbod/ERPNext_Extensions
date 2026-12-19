# Copyright (c) 2026, Farbod Siyahpoosh and contributors
# For license information, please see license.txt

from erpnext_extensions.petty_management.services.historical_manual_exception_service import (
	get_historical_manual_exception_report_data,
)


def execute(filters=None):
	return get_historical_manual_exception_report_data(filters)
