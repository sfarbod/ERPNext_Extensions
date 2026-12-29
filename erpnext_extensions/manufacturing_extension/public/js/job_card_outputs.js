// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT
//
// The unit conversion of the Item sets the cost share of a co- or by-product. Only disassembly cards use
// Output Equivalent Factor, so other cards show it only where a row already has one.

(() => {
	const FACTOR = "custom_output_equivalent_factor";

	frappe.ui.form.on("Job Card", {
		refresh(frm) {
			if (!(frappe.boot.manufacturing_extension || {}).job_card_flow) return;
			const grid = frm.fields_dict.secondary_items?.grid;
			if (!grid || !frappe.meta.has_field("Job Card Secondary Item", FACTOR)) return;
			const is_used =
				cint(frm.doc.custom_disassembly_job_card) ||
				(frm.doc.secondary_items || []).some((row) => flt(row[FACTOR]));
			grid.update_docfield_property(FACTOR, "hidden", is_used ? 0 : 1);
		},
	});
})();
