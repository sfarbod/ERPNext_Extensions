// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

frappe.ui.form.on("Stock Entry", {
	refresh(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).date_change || frm.doc.docstatus !== 1) return;
		if (!frappe.user.has_role(["Stock Manager", "System Manager"])) return;
		frm.add_custom_button(
			__("Change Posting Date"),
			() =>
				frappe.new_doc("Stock Transaction Date Change", {
					voucher_type: "Stock Entry",
					voucher_no: frm.doc.name,
				}),
			__("Actions")
		);
	},
});
