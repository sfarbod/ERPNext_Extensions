// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

frappe.query_reports["ADS Integrity Findings"] = {
	filters: [
		{ fieldname: "scan_date", label: __("Scan Date"), fieldtype: "Date" },
		{
			fieldname: "category",
			label: __("Category"),
			fieldtype: "Select",
			options: "\nDuplicate rows\nPosted amount mismatch\nFractional IRR\nPending amount mismatch\nInvalid JE reference\nManual review",
		},
		{
			fieldname: "severity",
			label: __("Severity"),
			fieldtype: "Select",
			options: "\nCRITICAL\nHIGH\nMEDIUM\nREVIEW",
		},
		{ fieldname: "asset", label: __("Asset"), fieldtype: "Link", options: "Asset" },
		{
			fieldname: "depreciation_schedule",
			label: __("Depreciation Schedule"),
			fieldtype: "Link",
			options: "Asset Depreciation Schedule",
		},
		{ fieldname: "status", label: __("Status"), fieldtype: "Data" },
	],
};
