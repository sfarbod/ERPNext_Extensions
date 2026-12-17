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
				"Read left to right: (1) Requested / Paid / Unpaid commitment — (2) Funded, Settled, Pending, Draft Reservation, Available for Settlement — (3) Employee Party GL Outstanding (accounting, not Total Paid − Settled) — (4) Limits. Unpaid is never employee debt. Draft Reservation is shown separately from Pending Settlement."
			)
		);
	},
};
