// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
//
// Component return from a submitted Job Card. ERPNext has its own button on draft cards.

frappe.ui.form.on("Job Card", {
	refresh(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).job_card_returns) return;
		if (frm.doc.docstatus !== 1) return;

		const standing = (frm.doc.items || [])
			.map((row) => ({ row, qty: flt(flt(row.transferred_qty) - flt(row.consumed_qty), 6) }))
			.filter(({ qty }) => qty > 0.000001);
		if (!standing.length) return;

		const escape = frappe.utils.escape_html;
		const lines = standing
			.slice(0, 6)
			.map(({ row, qty }) => `${escape(row.item_code)} — ${format_number(qty)} ${escape(row.stock_uom || "")}`);
		if (standing.length > lines.length) {
			lines.push(__("and {0} more", [standing.length - lines.length]));
		}
		frm.dashboard.clear_headline();
		frm.dashboard.set_headline(
			`<span class="text-warning">${__("Still in WIP")}:</span> ${lines.join(" · ")}`
		);

		frm.add_custom_button(__("Return Components"), () => {
			frappe.call({
				method: "erpnext_extensions.manufacturing_extension.returns.api.make_component_return",
				args: { job_card: frm.doc.name },
				freeze: true,
				freeze_message: __("Collecting what is still standing in WIP…"),
				callback(r) {
					if (!r.message) return;
					const doc = frappe.model.sync(r.message)[0];
					frappe.set_route("Form", doc.doctype, doc.name);
				},
			});
		});
	},
});
