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
				"Account GL Balance is account-level (Company + Petty Cash Account). When Shared Account is checked, that GL value is identical across holders and is not a holder-specific operational balance. Use Funded / Opening / Total Available for holder funding."
			)
		);
	},
};
