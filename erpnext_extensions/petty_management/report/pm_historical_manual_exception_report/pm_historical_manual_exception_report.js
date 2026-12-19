// Copyright (c) 2026, Farbod Siyahpoosh and contributors
// For license information, please see license.txt

frappe.query_reports["PM Historical Manual Exception Report"] = {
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
		{
			fieldname: "holder",
			label: __("PM Holder"),
			fieldtype: "Link",
			options: "PM Holder",
		},
		{
			fieldname: "view",
			label: __("View"),
			fieldtype: "Select",
			options: ["Exception Documents", "Reconciliation Summary", "Combined"].join("\n"),
			default: "Exception Documents",
		},
		{
			fieldname: "voucher_type",
			label: __("Voucher Type"),
			fieldtype: "Select",
			options: ["", "Payment Entry", "Journal Entry"].join("\n"),
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
		},
		{
			fieldname: "include_confirmed_pm",
			label: __("Include Confirmed PM Vouchers"),
			fieldtype: "Check",
			default: 0,
		},
		{
			fieldname: "include_cancelled",
			label: __("Include Cancelled GL"),
			fieldtype: "Check",
			default: 0,
		},
	],
	onload(report) {
		report.page.add_inner_message(
			__(
				"Detection and reporting only. Historical manual Payment Entries and Journal Entries outside Petty Management are listed for Finance review. They are not counted as PM funding or PM settlement, are not auto-linked, and are not auto-corrected. Confirmed invoice relationships require an explicit voucher reference. Amount, date, or remarks matches are Suspected only and are not proof."
			)
		);
	},
};
