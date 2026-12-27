// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

// View > Cancel Dependencies, and a draft Repack that frees the batches blocking the cancel.
frappe.ui.form.on('Stock Entry', {
	refresh(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).stock_entry_tools || frm.doc.docstatus !== 1) return;
		const REPORT = 'Stock Entry Cancel Dependencies';
		if (!(REPORT in (frappe.boot.allowed_reports || {}))) return;
		const esc = (v) => frappe.utils.escape_html(v == null ? '' : String(v));
		const num = (v) => (v == null || v === '') ? '' : format_number(v, null, 3);
		const link = (vt, vn) => (vt && vn) ? frappe.utils.get_form_link(vt, vn, true) : esc(vn);
		const run_report = (cb) => frappe.call({
			method: 'frappe.desk.query_report.run',
			args: { report_name: REPORT, filters: { stock_entry: frm.doc.name }, ignore_prepared_report: true },
			freeze: true, freeze_message: __('Checking which documents depend on this entry...'),
			callback: (r) => cb(((r.message || {}).result || []).filter(x => x && !Array.isArray(x) && x.type)),
		});
		const open_report = () => frappe.set_route('query-report', REPORT, { stock_entry: frm.doc.name });

		// ---------------- button 1: show dependencies ----------------
		frm.add_custom_button(__('Cancel Dependencies'), () => run_report((rows) => {
			const summaries = rows.filter(x => String(x.type).startsWith('SUMMARY') || x.type === 'DIRECT LINK' || x.type === 'CUSTOM RULE');
			const deps = rows.filter(x => x.type === 'later document' && String(x.status || '').startsWith('NEGATIVE'));
			const blocked = summaries.filter(x => String(x.status || '').startsWith('BLOCKED')).length;
			let html = '<table class="table table-bordered table-sm" style="font-size:12px"><thead><tr>' +
				`<th>${__('Check')}</th><th>${__('Item')}</th><th>${__('Batch / Document')}</th><th class="text-right">${__('Balance if cancelled')}</th><th>${__('Result')}</th></tr></thead><tbody>`;
			summaries.forEach(row => {
				const status = String(row.status || '');
				const cls = status.startsWith('BLOCKED') ? 'text-danger' : (status.startsWith('OK') ? 'text-success' : 'text-warning');
				html += `<tr><td>${esc(row.type)}</td><td>${esc(row.item)}</td><td>${row.batch ? esc(row.batch) : link(row.voucher_type, row.voucher)}</td>` +
					`<td class="text-right">${num(row.balance_if_cancelled)}</td><td class="${cls}">${esc(status)}</td></tr>`;
			});
			html += '</tbody></table>';
			if (deps.length) {
				html += `<p><b>${__('Documents that consumed this stock and would go negative')}</b></p>` +
					'<table class="table table-bordered table-sm" style="font-size:12px"><thead><tr>' +
					`<th>${__('Posting')}</th><th>${__('Document')}</th><th>${__('Batch')}</th><th class="text-right">${__('Qty')}</th><th class="text-right">${__('Balance if cancelled')}</th></tr></thead><tbody>`;
				deps.forEach(row => {
					html += `<tr><td>${esc(frappe.datetime.str_to_user(row.posting))}</td><td>${link(row.voucher_type, row.voucher)}</td>` +
						`<td>${esc(row.batch)}</td><td class="text-right">${num(row.qty)}</td><td class="text-right">${num(row.balance_if_cancelled)}</td></tr>`;
				});
				html += '</tbody></table>';
			}
			html += `<p><a href="/desk/query-report/${encodeURIComponent(REPORT)}?stock_entry=${encodeURIComponent(frm.doc.name)}" target="_blank">${__('Open the full report')}</a></p>`;
			frappe.msgprint({
				title: blocked ? __('Cancel is blocked ({0})', [blocked]) : __('This entry can be cancelled'),
				indicator: blocked ? 'red' : 'green', message: html, wide: true,
				primary_action: { label: __('Open full report'), action: open_report },
			});
		}), __('View'));

		// ---------------- button 2: create the unblocking Repack ----------------
		if (!frappe.user.has_role('System Manager')) return; // the only role that may repack
		frm.add_custom_button(__('Repack to Unblock Cancel'), () => run_report((rows) => {
			const blocked = rows.filter(x => x.type === 'SUMMARY (batch)' && String(x.status || '').startsWith('BLOCKED'));
			const other = rows.filter(x => (x.type === 'DIRECT LINK' || x.type === 'CUSTOM RULE' || x.type === 'SUMMARY (item level)') && String(x.status || '').startsWith('BLOCKED'));
			if (!blocked.length) {
				frappe.msgprint({ indicator: other.length ? 'orange' : 'green',
					message: __('No batch shortage blocks cancelling this entry - no repack is needed.') +
						(other.length ? '<br><b>' + __('But other blockers exist:') + '</b><br>' + other.map(x => `${link(x.voucher_type, x.voucher)} - ${esc(x.status)}`).join('<br>') : '') });
				return;
			}
			Promise.all(blocked.map(b => new Promise(res => frappe.call({
				method: 'erpnext.stock.doctype.batch.batch.get_batch_qty',
				args: { item_code: b.item, warehouse: b.warehouse },
				callback: (x) => res((x.message || []).filter(c => c.batch_no && c.batch_no !== b.batch && c.qty > 0).sort((a, c) => c.qty - a.qty)),
			})))).then(cands => {
				const fields = [{
					fieldtype: 'Link', fieldname: 'department', label: __('Department (for the repack rows)'), options: 'Department', reqd: 1,
					default: ((frm.doc.items || [])[0] || {}).department,
				}, {
					fieldtype: 'Datetime', fieldname: 'posting', label: __('Posting Date/Time'), reqd: 1,
					default: moment(frm.doc.posting_date + ' ' + frm.doc.posting_time).subtract(1, 'minutes').format('YYYY-MM-DD HH:mm:ss'),
					description: __('Default: one minute before this entry, so the batch history stays clean (triggers a repost). Set it to now to avoid any repost.'),
				}];
				if (other.length) fields.push({ fieldtype: 'HTML', options: '<div class="alert alert-warning" style="font-size:12px">' +
					__('A repack alone will not be enough - these also block the cancel:') + '<br>' + other.map(x => `${link(x.voucher_type, x.voucher)} - ${esc(x.status)}`).join('<br>') + '</div>' });
				blocked.forEach((b, i) => {
					fields.push({ fieldtype: 'Section Break', label: __('Blocked batch {0}', [i + 1]) });
					fields.push({ fieldtype: 'HTML', options: `<div style="font-size:12px"><b>${esc(b.batch)}</b><br>${esc(b.item)} &middot; ${esc(b.warehouse)}<br>` +
						`${__('Shortfall if cancelled')}: <b class="text-danger">${num(-b.balance_if_cancelled)}</b></div>` });
					fields.push({ fieldtype: 'Float', fieldname: 'qty_' + i, label: __('Qty to move into this batch'), reqd: 1, default: -b.balance_if_cancelled });
					fields.push({ fieldtype: 'Link', fieldname: 'src_' + i, label: __('Take from batch'), options: 'Batch', reqd: 1,
						default: (cands[i][0] || {}).batch_no, get_query: () => ({ filters: { item: b.item } }),
						description: cands[i].length ? __('Available here: ') + cands[i].slice(0, 4).map(c => `${esc(c.batch_no)} (${format_number(c.qty, null, 1)})`).join(' | ')
                                                     : __('No other batch of this item has stock in this warehouse - add stock first') });
				});
				const dlg = new frappe.ui.Dialog({
					title: __('Create Repack to free the blocked batch(es)'), fields, size: 'large',
					primary_action_label: __('Create Repack (draft)'),
					primary_action(v) {
						const items = [];
						blocked.forEach((b, i) => {
							const qty = v['qty_' + i], src = v['src_' + i];
							if (!qty || qty <= 0 || !src) frappe.throw(__('Blocked batch {0}: pick a source batch and a positive qty', [i + 1]));
							if (src === b.batch) frappe.throw(__('Source batch must differ from the blocked batch'));
							items.push({ item_code: b.item, warehouse: b.warehouse, from_batch: src, to_batch: b.batch, qty });
						});
						frappe.call({
							method: 'erpnext_extensions.manufacturing_extension.tools.stock_entry_repack.create_repack',
							type: 'POST', freeze: true,
							args: { stock_entry: frm.doc.name, posting_datetime: v.posting, department: v.department, rows: JSON.stringify(items) },
							callback(res) {
								dlg.hide();
								const n = res.message;
								frappe.msgprint({ indicator: 'blue', message: __('Repack {0} created as a draft. Review and submit it, then cancel {1}.',
									[link('Stock Entry', n), esc(frm.doc.name)]) });
								frappe.set_route('Form', 'Stock Entry', n);
							},
						});
					},
				});
				dlg.show();
			});
		}), __('View'));
	},
});

// Apply Item Over on a draft Material Transfer for Manufacture. It runs once per document.
(() => {
	const LABEL = __("اعمال اور");
	const run_count = (frm) => cint(frm.doc.custom_script_run_count);

	const warn = (message) => frappe.msgprint({ title: __("هشدار"), message, indicator: "orange" });

	const applies_to = (frm) =>
		(frappe.boot.manufacturing_extension || {}).stock_entry_tools &&
		frm.doc.docstatus === 0 &&
		frm.doc.purpose === "Material Transfer for Manufacture" &&
		!frm.doc.is_return;

	frappe.ui.form.on("Stock Entry", {
		refresh(frm) {
			frm.remove_custom_button(LABEL);
			if (!(frappe.boot.manufacturing_extension || {}).stock_entry_tools) return;
			// A copied or amended entry keeps the count: its quantities already include the item over.
			if (frm.is_new()) return;
			if (!applies_to(frm)) return;

			const count = run_count(frm);
			const label = count ? `${LABEL} (${count} - انجام شده)` : LABEL;
			frm.add_custom_button(label, () => {
				if (run_count(frm)) warn(__("محاسبات اور قبلاً برای این سند انجام شده است."));
				else apply_item_over(frm);
			}).addClass("btn-primary");
		},
		purpose: (frm) => refresh_button(frm),
		is_return: (frm) => refresh_button(frm),
	});

	function refresh_button(frm) {
		if ((frappe.boot.manufacturing_extension || {}).stock_entry_tools) frm.trigger("refresh");
	}

	async function apply_item_over(frm) {
		if (frm.__applying_item_over) return;
		if (!applies_to(frm)) {
			warn(__("برای سند برگشت، محاسبه اور قابل اجرا نیست."));
			return;
		}
		const rows = (frm.doc.items || []).filter((row) => row.item_code);
		if (!rows.length) {
			frappe.msgprint(__("هیچ آیتمی برای محاسبه اور وجود ندارد."));
			return;
		}

		frm.__applying_item_over = true;
		try {
			if (frm.doc.job_card) {
				const { message } = await frappe.db.get_value("Job Card", frm.doc.job_card, "is_corrective_job_card");
				if (message && cint(message.is_corrective_job_card)) {
					frappe.msgprint(__("اور برای کورکتیو و دیسپک اعمال نمی‌شود؛ مقدار واقعی مواد را در کارت تعیین کنید."));
					return;
				}
			}
			frappe.show_alert({ message: __("در حال محاسبه اور..."), indicator: "blue" }, 5);
			const items = await get_by_name("Item", rows.map((row) => row.item_code), [
				"custom_item_over_type",
				"custom_item_over",
			]);
			const uoms = await get_by_name("UOM", rows.map(uom_of), ["must_be_whole_number"]);

			let changed = 0;
			for (const row of rows) {
				let qty = get_over_qty(flt(row.qty), items[row.item_code] || {});
				if (cint((uoms[uom_of(row)] || {}).must_be_whole_number)) qty = round_up(qty);
				if (Math.abs(qty - flt(row.qty)) <= 0.001) continue;
				await frappe.model.set_value(row.doctype, row.name, "qty", qty);
				changed++;
			}

			await frm.set_value("custom_script_run_count", run_count(frm) + 1);
			frm.refresh_field("items");
			frm.dirty();
			frappe.msgprint({
				title: __("محاسبه اور"),
				message: __("محاسبات اور با موفقیت انجام شد.<br><b>{0}</b> ردیف تغییر کرد.", [changed]),
				indicator: "green",
			});
		} catch (error) {
			console.error(error);
			frappe.msgprint({
				title: __("خطا در محاسبه اور"),
				message: frappe.utils.escape_html((error && error.message) || __("خطای نامشخص در محاسبه اور رخ داد.")),
				indicator: "red",
			});
		} finally {
			frm.__applying_item_over = false;
		}
	}

	// qty is entered in the row's own UOM, so that unit decides the rounding
	const uom_of = (row) => row.uom || row.stock_uom;

	async function get_by_name(doctype, values, fields) {
		const names = [...new Set(values.filter(Boolean))];
		if (!names.length) return {};
		const rows = await frappe.db.get_list(doctype, {
			filters: { name: ["in", names] },
			fields: ["name", ...fields],
			limit: names.length,
		});
		return Object.fromEntries(rows.map((row) => [row.name, row]));
	}

	// Without the rounding, 100 + 10% is 110.00000000000001 and would be raised to 111.
	const round_up = (value) => Math.ceil(flt(value, 6));

	function get_over_qty(qty, { custom_item_over_type: type, custom_item_over }) {
		const over = flt(custom_item_over);
		if (!type || over <= 0) return qty;
		if (type === "Percent") return qty + (qty * over) / 100;
		if (type === "Qty") return qty + over;
		if (type === "Pack Size") return round_up(qty / over) * over;
		return qty;
	}
})();

// Fill a return with what is still returnable from the issue it refers to.
frappe.ui.form.on("Stock Entry", {
	async custom_get_item(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).stock_entry_tools) return;
		if (!frm.doc.custom_is_returned || !frm.doc.custom_reference_no) {
			frappe.msgprint({
				title: __("خطا"),
				indicator: "red",
				message: __("لطفاً ابتدا تیک مربوط به برگشتی را فعال کرده و سند مرجع را انتخاب کنید."),
			});
			return;
		}

		const { message: rows } = await frappe.call({
			method: "erpnext_extensions.manufacturing_extension.tools.stock_entry_returns.get_returnable_rows",
			type: "GET",
			args: {
				reference: frm.doc.custom_reference_no,
				stock_entry: frm.is_new() ? undefined : frm.doc.name,
			},
			freeze: true,
		});
		if (!rows || !rows.length) {
			frappe.msgprint({
				title: __("هشدار"),
				indicator: "orange",
				message: __("مقدار قابل برگشتی از سند مرجع باقی نمانده است."),
			});
			return;
		}

		frm.clear_table("items");
		for (const row of rows) frm.add_child("items", { ...row, s_warehouse: "" });
		frm.refresh_field("items");
		frappe.msgprint({
			title: __("موفقیت"),
			indicator: "green",
			message: __("آیتم‌ها به همراه اطلاعات بچ و فیلدهای فرعی منتقل شدند."),
		});
	},
});
