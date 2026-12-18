// Copyright (c) 2026, Farbod Siyahpoosh and contributors
// For license information, please see license.txt

frappe.query_reports["PM Balance Report"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			options: "Company",
			default: frappe.defaults.get_user_default("Company"),
		},
		{
			fieldname: "employee",
			label: __("Employee"),
			fieldtype: "Link",
			options: "Employee",
		},
	],
	onload(report) {
		report.page.add_inner_message(
			__(
				"Story: Requested→Paid/Unpaid → Settled (PM JE only) / Pending / Draft / Active Reservation / Available → Opening GL / Turnover / Closing Party GL → Reconciliation Difference (GL − Available − Pending; non-zero means external party GL or unlinked PE) → Limit = Max − Available (utilization is Available for Settlement)."
			)
		);
	},
};
