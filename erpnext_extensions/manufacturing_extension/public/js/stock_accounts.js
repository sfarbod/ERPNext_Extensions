// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
frappe.ui.form.on("Stock Entry Detail", {
	department(frm, cdt, cdn) {
		if (!(frappe.boot.manufacturing_extension || {}).stock_accounts) return;
		const first = locals[cdt][cdn];
		if (first.idx !== 1 || !first.department) return;

		const others = frm.doc.items.filter((row) => row.idx !== 1);
		others.forEach((row) => {
			frappe.model.set_value(row.doctype, row.name, "department", first.department);
		});
		if (others.length) {
			frappe.show_alert({
				message: __("دپارتمان سایر ردیف‌ها نیز بر اساس ردیف اول بروزرسانی شد."),
				indicator: "green",
			});
		}
	},
});
