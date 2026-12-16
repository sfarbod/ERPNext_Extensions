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
	],
	onload(report) {
		report.page.add_inner_message(
			__(
				"Account GL Balance is the petty cash GL filtered by each holder's Employee Party (not the shared account total). Operational funding uses Funded / Opening / Total Available."
			)
		);
	},
};
