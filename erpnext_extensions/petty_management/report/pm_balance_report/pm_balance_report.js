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
				"PM-only totals: Requested → Paid/PM Funded/Unpaid → Settled (submitted PM settlement JE only) / Pending / Draft / Active Unposted Reservation / Available. GL columns are Employee Party accounting. Reconciliation Difference = Closing Party GL − Available − Pending; a non-zero value means historical manual Journal Entries or unlinked Payment Entries outside Petty Management, awaiting Finance determination. Limit utilization is Available for Settlement (Max − Available). Historical manual entries are not included in PM Funded or PM Settled and are not auto-corrected. Use PM Historical Manual Exception Report to review those vouchers."
			)
		);
	},
};
