// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

// Replace a wrongly picked batch on all stock entries of the Work Order.
(function () {
	"use strict";

	const API = "erpnext_extensions.manufacturing_extension.tools.batch_change";
	const fmt = (v) => frappe.format(v, { fieldtype: "Float" });
	const esc = (v) => frappe.utils.escape_html(String(v == null ? "" : v));

	const call = (action, args) =>
		frappe.call({ method: `${API}.${action}`, type: action === "apply" ? "POST" : "GET", args, freeze: true, freeze_message: __("Checking stock...") }).then((r) => r.message);

	const rowsTable = (rows) => {
		let h = `<table class="table table-bordered table-sm" style="font-size:12px;margin:0">
			<thead><tr><th>Stock Entry</th><th>Warehouse</th><th>Type</th><th style="text-align:right">Qty</th><th>Posting</th></tr></thead><tbody>`;
		rows.forEach((r) => {
			h += `<tr><td><a href="${frappe.utils.get_form_link("Stock Entry", r.voucher_no)}" target="_blank">${esc(r.voucher_no)}</a></td>
				<td>${esc(r.warehouse)}</td><td>${esc(r.type)}</td>
				<td style="text-align:right;color:${r.qty < 0 ? "var(--red-600)" : "var(--green-600)"}">${fmt(r.qty)}</td>
				<td>${esc(r.posting_datetime)}</td></tr>`;
		});
		return h + "</tbody></table>";
	};

	const candTable = (res) => {
		let h = "";
		if (res.old_batch_problems.length) {
			h += `<div class="alert alert-danger" style="font-size:12px">${__("Removing the current batch would make its stock negative:")}<br>${res.old_batch_problems.map(esc).join("<br>")}</div>`;
		}
		h += `<table class="table table-bordered table-sm" style="font-size:12px;margin:0">
			<thead><tr><th></th><th>Batch</th><th>Expiry</th>`;
		res.warehouses.forEach((w) => (h += `<th style="text-align:right">${esc(w)}<br><small>${__("now")}</small></th>`));
		h += `</tr></thead><tbody>`;
		res.candidates.forEach((c) => {
			const mark = c.ok ? `<span style="color:var(--green-600)">✔</span>` : `<span style="color:var(--red-600)" title="${esc(c.problems.join("\n"))}">✘</span>`;
			h += `<tr style="${c.ok ? "" : "opacity:.55"}"><td>${mark}</td><td>${esc(c.batch_no)}${c.ok ? "" : `<br><small style="color:var(--red-600)">${esc(c.problems[0] || "")}</small>`}</td>
				<td>${esc(c.expiry_date)}${c.expired ? ` <small style="color:var(--orange-600)">${__("expired")}</small>` : ""}</td>`;
			c.balances.forEach((b) => (h += `<td style="text-align:right">${fmt(b.qty)}</td>`));
			h += `</tr>`;
		});
		return h + "</tbody></table>";
	};

	const openDialog = async (frm) => {
		const items = (await call("get_items", { work_order: frm.doc.name })) || [];
		if (!items.length) {
			frappe.msgprint(__("No batch-wise stock movements found for this Work Order."));
			return;
		}
		let candidates = null;

		const d = new frappe.ui.Dialog({
			title: __("Change Batch") + " — " + frm.doc.name,
			size: "extra-large",
			fields: [
				{
					fieldname: "item_code", fieldtype: "Select", label: __("Item"), reqd: 1,
					options: [""].concat(items.map((i) => ({ value: i.item_code, label: `${i.item_code}: ${i.item_name || ""}` }))),
					change: () => onItem(),
				},
				{ fieldtype: "Column Break" },
				{ fieldname: "from_batch", fieldtype: "Select", label: __("Current (wrong) batch"), reqd: 1, change: () => onFromBatch() },
				{ fieldtype: "Section Break", label: __("Rows that will change") },
				{ fieldname: "rows_html", fieldtype: "HTML" },
				{ fieldtype: "Section Break", label: __("Batches of this item (✔ = no negative stock)") },
				{ fieldname: "cand_html", fieldtype: "HTML" },
				{ fieldtype: "Section Break" },
				{ fieldname: "to_batch", fieldtype: "Select", label: __("New batch"), reqd: 1 },
				{ fieldtype: "Column Break" },
				{ fieldname: "reason", fieldtype: "Small Text", label: __("Reason"), reqd: 1 },
			],
			primary_action_label: __("Change Batch"),
			primary_action: (v) => apply(v),
		});

		const itemOf = () => items.find((i) => i.item_code === d.get_value("item_code"));

		const reset = () => {
			candidates = null;
			d.fields_dict.rows_html.$wrapper.html("");
			d.fields_dict.cand_html.$wrapper.html("");
			d.set_df_property("to_batch", "options", [""]);
			d.set_value("to_batch", "");
		};

		function onItem() {
			reset();
			const it = itemOf();
			const opts = it ? it.batches.map((b) => b.batch_no) : [];
			d.set_df_property("from_batch", "options", [""].concat(opts));
			d.set_value("from_batch", opts.length === 1 ? opts[0] : "");
		}

		async function onFromBatch() {
			reset();
			const it = itemOf();
			const fb = d.get_value("from_batch");
			if (!it || !fb) return;
			const b = it.batches.find((x) => x.batch_no === fb);
			d.fields_dict.rows_html.$wrapper.html(rowsTable(b ? b.rows : []));
			d.fields_dict.cand_html.$wrapper.html(`<div class="text-muted">${__("Checking stock...")}</div>`);
			const res = await call("get_candidates", { work_order: frm.doc.name, item_code: it.item_code, from_batch: fb });
			if (d.get_value("from_batch") !== fb) return; // user changed selection meanwhile
			candidates = res;
			d.fields_dict.cand_html.$wrapper.html(candTable(res));
			const ok = res.old_batch_problems.length ? [] : res.candidates.filter((c) => c.ok);
			d.set_df_property(
				"to_batch", "options",
				[""].concat(ok.map((c) => ({ value: c.batch_no, label: `${c.batch_no}${c.expiry_date ? "  (exp " + c.expiry_date + ")" : ""}` })))
			);
			if (!ok.length) frappe.show_alert({ message: __("No batch can replace this one without negative stock"), indicator: "red" });
		}

		function apply(v) {
			if (!candidates) return;
			const c = candidates.candidates.find((x) => x.batch_no === v.to_batch);
			const warn = c && c.expired ? `<br><b style="color:var(--orange-600)">${__("Warning: this batch was already expired at the posting date.")}</b>` : "";
			frappe.confirm(
				__("Change batch of {0} from <b>{1}</b> to <b>{2}</b> on all stock entries of this Work Order?", [esc(v.item_code), esc(v.from_batch), esc(v.to_batch)]) +
					warn + "<br><br>" + __("Stock valuation will be reposted in the background."),
				async () => {
					const r = await call("apply", {
						work_order: frm.doc.name, item_code: v.item_code,
						from_batch: v.from_batch, to_batch: v.to_batch, reason: v.reason,
					});
					if (!r || !r.ok) {
						frappe.msgprint({ title: __("Not changed"), indicator: "red", message: ((r && r.errors) || []).map(esc).join("<br>") });
						return;
					}
					d.hide();
					frappe.msgprint({
						title: __("Batch changed"), indicator: "green",
						message: `${esc(r.from_batch)} → <b>${esc(r.to_batch)}</b><br>
							${__("Stock Entries")}: ${r.stock_entries.map(esc).join(", ")}<br>
							${__("Ledger rows")}: ${r.ledger_rows}, ${__("Stock Entry rows")}: ${r.stock_entry_rows}<br>
							${__("Repost Item Valuation")}: ${r.reposts.map(esc).join(", ")}`,
					});
					frm.reload_doc();
				}
			);
		}

		d.show();
	};

	frappe.ui.form.on("Work Order", {
		refresh(frm) {
			if (!(frappe.boot.manufacturing_extension || {}).work_order_tools) return;
			if (frm.doc.docstatus !== 1) return;
			if (!frappe.user.has_role(["Stock Manager", "System Manager"])) return;
			frm.add_custom_button(__("Change Batch") + " / تغییر بچ", () => openDialog(frm), __("Tools"));
		},
	});
})();

// Production route of the Work Order: stages, returns and rework, read from its Job Cards. Display only.
(function () {
	const OPR = {};

	// ---------- helpers ----------
	const num = (v) => { const n = Math.round((+v || 0) * 1000) / 1000; return n.toLocaleString('fa-IR'); };
	const toDate = (s) => { if (!s) return null; const d = new Date(String(s).replace(' ', 'T')); return isNaN(d) ? null : d; };
	const jd = (s) => { const d = toDate(s); if (!d) return ''; try { return new Intl.DateTimeFormat('fa-IR-u-ca-persian', { year: 'numeric', month: '2-digit', day: '2-digit' }).format(d); } catch (e) { return String(s).slice(0, 10); } };
	const esc = (s) => frappe.utils.escape_html(String(s == null ? '' : s));
	const tkey = (j) => j.actual_start_date || j.creation || '';
	const sum = (a, f) => a.reduce((t, x) => t + (+x[f] || 0), 0);
	const minS = (a) => a.filter(Boolean).sort()[0] || '';
	const maxS = (a) => a.filter(Boolean).sort().slice(-1)[0] || '';
	const days = (a, b) => { const x = toDate(a), y = toDate(b); return x && y ? Math.abs(x - y) / 864e5 : 0; };
	const isDisassembly = (j) => /dispack|disassembl|دیس ?پک|بازکردن/i.test(`${j.operation || ''} ${j.remarks || ''}`);
	const jcDone = (j) => j.docstatus === 1; // a submitted Job Card is finished (legacy ones may still say Work In Progress)
	const fullName = (u) => frappe.user.full_name(u);
	const ST_FA = { 'Open': 'باز', 'Work In Progress': 'در حال انجام', 'Material Transferred': 'مواد منتقل شده', 'On Hold': 'متوقف موقت', 'Submitted': 'ثبت شده', 'Completed': 'تکمیل', 'Cancelled': 'لغو' };

	// ---------- model ----------
	OPR.build = function (wo, jcs) {
		// Stages = Work Order operations in table order. Same-name operations (e.g. several «فرمولاسیون»
		// rows) merge into one parallel stage. Legacy routes list preparation steps last: a stage whose
		// first Job Card predates the first stage's Job Card is moved to the front.
		const ops = (wo.operations || []).slice().sort((a, b) => a.idx - b.idx);
		const live = jcs.filter((j) => j.docstatus !== 2);
		const stages = [], byOpId = {}, byOpName = {}, mainByName = {};
		ops.forEach((o) => {
			let s = byOpName[o.operation];
			if (!s) { s = { op: o, ops: [], name: o.operation, jcs: [], seq: +o.sequence_id || 0, idx: o.idx }; stages.push(s); byOpName[o.operation] = s; }
			s.ops.push(o); byOpId[o.name] = s;
		});
		const corr = [], extra = [];
		live.forEach((j) => {
			if (j.is_corrective_job_card) { corr.push(j); return; }
			const s = byOpId[j.operation_id] || byOpName[j.operation];
			if (s) { s.jcs.push(j); mainByName[j.name] = s; } else extra.push(j);
		});
		stages.forEach((s) => { s.first = minS(s.jcs.map((j) => j.creation)) || '9999'; });
		const head = stages.reduce((m, s) => (!m || s.idx < m.idx ? s : m), null);
		stages.forEach((s) => {
			const early = head && s !== head && (s.first < head.first || (s.ops.length > 1 && s.first.slice(0, 19) <= head.first.slice(0, 19)));
			s.pre = early ? 0 : 1;
		});
		stages.sort((a, b) => (a.seq - b.seq) || (a.pre - b.pre) || (a.idx - b.idx));
		stages.forEach((s, i) => {
			s.i = i; s.num = i + 1; s.parallel = s.ops.length;
			const a = s.jcs;
			s.qin = sum(a, 'for_quantity'); s.good = sum(a, 'total_completed_qty'); s.loss = sum(a, 'process_loss_qty');
			s.start = minS(a.map((j) => j.actual_start_date)); s.end = maxS(a.map((j) => j.actual_end_date));
			s.status = !a.length ? 'pending' : a.every(jcDone) ? 'done' : 'active';
			const open = a.find((j) => !jcDone(j));
			s.sub = open ? (open.docstatus === 0 ? `${ST_FA[open.status] || open.status || 'پیش‌نویس'} (ثبت نشده)` : (ST_FA[open.status] || open.status || '')) : '';
			s.remaining = s.parallel > 1 ? 0 : Math.max(0, sum(a.filter((j) => !jcDone(j)), 'for_quantity') - sum(a.filter((j) => !jcDone(j)), 'total_completed_qty'));
		});

		// corrective Job Cards -> return / redo events
		const target = (c) => byOpName[c.for_operation] || mainByName[c.for_job_card] || null;
		corr.sort((a, b) => (tkey(a) < tkey(b) ? -1 : 1));
		const events = []; let cur = null;
		corr.forEach((c) => {
			const t = target(c);
			if (!t) { extra.push(c); return; }
			c._t = t;
			if (isDisassembly(c)) {
				if (cur && cur.kind === 'return' && cur.from === t && days(tkey(c), cur.start) <= 2) cur.items.push(c);
				else { cur = { kind: 'return', from: t, start: tkey(c), items: [c] }; events.push(cur); }
			} else if (cur && cur.kind === 'return') {
				cur.items.push(c);
			} else {
				let ev = events.find((e) => e.kind === 'redo' && e.from === t);
				if (!ev) { ev = { kind: 'redo', from: t, start: tkey(c), items: [] }; events.push(ev); }
				ev.items.push(c);
			}
		});
		events.forEach((e, k) => {
			e.k = k + 1;
			e.to = e.items.reduce((m, c) => (c._t.i < m.i ? c._t : m), e.from);
			e.open = e.items.some((c) => !jcDone(c));
			e.rejoin = stages[e.from.i + 1] || null;
			e.first = e.items[0];
			e.by = fullName(e.first.owner);
			e.reason = (e.items.map((c) => c.remarks).find((r) => r && !/^([A-Z]+-DSP|Disassembly of )/.test(r)) || '');
			e.qty = +e.first.for_quantity || 0;
			const nodes = [];
			e.items.forEach((c) => {
				let n = nodes.find((x) => x.name === c.operation);
				if (!n) { n = { name: c.operation, jcs: [] }; nodes.push(n); }
				n.jcs.push(c);
			});
			nodes.forEach((n) => {
				n.qin = sum(n.jcs, 'for_quantity'); n.good = sum(n.jcs, 'total_completed_qty'); n.loss = sum(n.jcs, 'process_loss_qty');
				n.start = minS(n.jcs.map((j) => j.actual_start_date)); n.end = maxS(n.jcs.map((j) => j.actual_end_date));
				n.done = n.jcs.every(jcDone); n.target = n.jcs[0]._t;
				n.draft = n.jcs.some((j) => j.docstatus === 0);
			});
			e.nodes = nodes;
		});

		// where are we / what next
		const openEv = events.filter((e) => e.open).slice(-1)[0];
		const firstNotDone = stages.find((s) => s.status !== 'done');
		let now, next, nowKind;
		if (openEv) {
			const n = openEv.nodes.find((x) => !x.done);
			nowKind = 'rework';
			now = `در بازکاری — ${n.name}`;
			const after = openEv.nodes[openEv.nodes.indexOf(n) + 1];
			next = after ? `بعد: ${after.name}` : (openEv.rejoin ? `بعد: بازگشت به مرحله ${num(openEv.rejoin.num)} — ${openEv.rejoin.name}` : 'بعد: تکمیل Work Order');
		} else if (firstNotDone) {
			nowKind = firstNotDone.status === 'active' ? 'active' : 'pending';
			now = `مرحله ${num(firstNotDone.num)} از ${num(stages.length)} — ${firstNotDone.name}`;
			next = firstNotDone.status === 'active'
				? `تکمیل ${firstNotDone.name}${firstNotDone.remaining ? ` — ${num(firstNotDone.remaining)} عدد باقی‌مانده` : ''}`
				: `شروع ${firstNotDone.name}`;
		} else if (stages.length) {
			nowKind = 'done';
			now = wo.status === 'Completed' ? 'تکمیل شده' : 'همه مراحل تمام شده';
			next = wo.status === 'Completed' || wo.status === 'Closed' ? '—'
				: `تولید شده ${num(wo.produced_qty)} از ${num(wo.qty)} — ثبت نهایی / بستن Work Order`;
		} else { nowKind = 'pending'; now = 'مسیر عملیاتی ندارد'; next = '—'; }
		const doneCount = stages.filter((s) => s.status === 'done').length;
		const reworkCards = corr.filter((c) => c._t).length;
		return { wo, stages, events, extra, now, next, nowKind, openEv, current: openEv ? null : firstNotDone, doneCount, reworkCards };
	};

	// ---------- view ----------
	const CSS = `
.opr{direction:rtl;font-family:inherit;color:var(--text-color);display:flex;flex-direction:column;gap:12px;padding:4px 0 8px}
.opr-sum{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
@media(max-width:900px){.opr-sum{grid-template-columns:repeat(2,minmax(0,1fr))}}
.opr-card{background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:10px 12px;display:flex;flex-direction:column;gap:2px;min-width:0}
.opr-card .k{font-size:11px;color:var(--text-muted)}.opr-card .v{font-size:14px;font-weight:700}.opr-card .s{font-size:11px;color:var(--text-muted)}
.opr-card.ret{background:#FFF6EC;border-color:#F5C58F}.opr-card.ret .k,.opr-card.ret .s{color:#8A4B0B}.opr-card.ret .v{color:#A34F06}
.opr-c-blue{color:#1A5FB4}.opr-c-green{color:#1E7A4C}.opr-c-orange{color:#A34F06}
.opr-scroll{overflow-x:auto;padding-bottom:4px}
.opr-legend{display:flex;gap:14px;flex-wrap:wrap;font-size:11px;color:var(--text-muted)}
.opr-legend span{display:inline-flex;align-items:center;gap:6px}
.opr-grid{display:grid;align-items:start}
.opr-arc{position:relative;height:50px}
.opr-arc svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.opr-chip{position:absolute;top:0;left:50%;transform:translateX(-50%);white-space:nowrap;min-height:26px;padding:0 10px;border-radius:999px;border:1px solid #F5C58F;background:#FFF6EC;color:#8A4B0B;font-size:11px;font-weight:600;cursor:pointer}
.opr-chip.redo{background:#F3F0FF;border-color:#C9BDF5;color:#4B3A9A}
.opr-stage{display:flex;flex-direction:column;align-items:center;text-align:center;gap:1px;padding:8px 4px 10px;border:0;border-radius:10px;background:transparent;cursor:pointer;color:inherit;font:inherit;min-width:0}
.opr-stage:hover{background:var(--subtle-fg,rgba(0,0,0,.04))}.opr-stage.sel{background:var(--subtle-accent,#F1F5FB);outline:2px solid #9DBDE8}
.opr-row{display:flex;align-items:center;width:100%}.opr-line{flex:1;height:3px}
.opr-dot{width:32px;height:32px;border-radius:50%;display:flex;align-items:center;justify-content:center;flex:none;font-weight:700;font-size:13px}
.opr-dot.done{background:#1E7A4C;color:#fff}.opr-dot.active{background:#1A5FB4;color:#fff;box-shadow:0 0 0 5px #CFE0F7}
.opr-dot.pending{border:2px solid #9AA0A6;color:var(--text-muted);background:var(--card-bg)}
.opr-stage .n{font-size:11px;color:var(--text-muted);margin-top:8px}.opr-stage .t{font-size:12.5px;font-weight:700;line-height:1.5}
.opr-stage .q,.opr-stage .d{font-size:11px;color:var(--text-muted)}
.opr-badge{margin-top:4px;font-size:10.5px;font-weight:600;padding:1px 8px;border-radius:999px;background:#FFF6EC;color:#8A4B0B;border:1px solid #F5C58F}
.opr-bar{margin-top:4px;width:80%;height:5px;border-radius:999px;background:#E6F0FB;overflow:hidden}.opr-bar i{display:block;height:100%;background:#1A5FB4}
.opr-lane{border:1px dashed #E3A766;background:#FFFBF6;border-radius:10px;padding:10px 12px;display:flex;flex-direction:column;gap:8px}
.opr-lane.redo{border-color:#C9BDF5;background:#FAF8FF}
.opr-lane .h{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:12px;color:#8A4B0B}.opr-lane.redo .h{color:#4B3A9A}
.opr-lane .h b{font-size:13px}
.opr-nodes{display:flex;gap:6px;flex-wrap:wrap;align-items:stretch}
.opr-node{flex:1 1 150px;min-width:0;text-align:right;display:flex;flex-direction:column;gap:1px;padding:8px 10px;border-radius:8px;border:1px solid #F5C58F;background:#FFF6EC;cursor:pointer;color:#171717;font:inherit}
.opr-lane.redo .opr-node{border-color:#C9BDF5;background:#F3F0FF}
.opr-node.open{border-style:dashed;background:#fff}.opr-node.sel{outline:2px solid #C2620C}
.opr-node .tg{font-size:10.5px;color:#8A4B0B}.opr-node .t{font-size:12.5px;font-weight:700}.opr-node .q,.opr-node .d{font-size:11px;color:#3C4043}
.opr-arrow{align-self:center;color:#C2620C;font-size:16px}
.opr-detail{background:var(--card-bg);border:1px solid var(--border-color);border-radius:10px;padding:12px 14px;display:flex;flex-direction:column;gap:8px}
.opr-detail .hd{display:flex;justify-content:space-between;gap:8px;align-items:center;flex-wrap:wrap}
.opr-detail .hd b{font-size:14px}.opr-detail .ks{font-size:11px;color:var(--text-muted)}
.opr-kv{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:8px}
@media(max-width:700px){.opr-kv{grid-template-columns:repeat(2,minmax(0,1fr))}}
.opr-kv div{background:var(--subtle-fg,#F7F8F9);border-radius:8px;padding:6px 10px}.opr-kv span{display:block;font-size:10.5px;color:var(--text-muted)}.opr-kv strong{font-size:13px}
.opr-pill{font-size:11px;font-weight:600;padding:2px 10px;border-radius:999px}
.opr-pill.done{background:#E4F3EA;color:#1E7A4C}.opr-pill.active{background:#E6F0FB;color:#1A5FB4}.opr-pill.pending{background:var(--subtle-fg,#F1F1F1);color:var(--text-muted)}.opr-pill.rw{background:#FFF6EC;color:#8A4B0B}
.opr-jcs{font-size:12px;display:flex;flex-wrap:wrap;gap:6px 12px}
.opr-why{background:#FFF6EC;border:1px solid #F5C58F;border-radius:8px;padding:8px 10px;font-size:12px;color:#5C3507;display:grid;grid-template-columns:auto 1fr;gap:4px 12px}
.opr-why span{color:#8A4B0B}
.opr-tl summary{cursor:pointer;font-size:12px;font-weight:600;color:var(--text-muted)}
.opr-tl ol{list-style:none;margin:8px 0 0;padding:0;display:flex;flex-direction:column;gap:6px}
.opr-tl li{display:flex;gap:8px;font-size:12px;align-items:baseline}
.opr-tl li i{width:9px;height:9px;border-radius:50%;flex:none;display:inline-block}
.opr-tl li .dt{color:var(--text-muted);white-space:nowrap;min-width:72px}
`;
	const DOT_ICON = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12l5 5L20 7"/></svg>';
	const jcLink = (n) => {
		const href = frappe.utils.get_form_link('Job Card', n);
		return `<a href="${esc(href)}" style="direction:ltr;unicode-bidi:embed">${esc(n)}</a>`;
	};

	function arcSvg(e, M) {
		// grid is RTL: column 1 is on the right. span covers stages to..from
		const a = e.to.i, b = e.from.i, k = b - a + 1;
		const xT = 200 - 100 / k, xO = 100 / k; // target (right end), origin (left end)
		const col = e.kind === 'redo' ? '#6A55C8' : '#C2620C';
		const d = k === 1 ? 'M70 48 C30 0, 170 0, 130 44' : `M${xO} 48 C${xO} 4, ${xT} 4, ${xT} 44`;
		const ah = k === 1 ? 'M124 36 L130 46 L136 36' : `M${xT - 6} 36 L${xT} 46 L${xT + 6} 36`;
		const label = e.kind === 'redo'
			? `⟳ تکرار مرحله ${num(e.from.num)} · ${jd(e.start)}`
			: `↩ برگشت ${num(e.k)} · ${jd(e.start)} · ${num(e.qty)} عدد`;
		return `<div class="opr-arc" style="grid-column:${a + 1} / span ${k}">
			<svg viewBox="0 0 200 50" preserveAspectRatio="none" aria-hidden="true"><path d="${d}" fill="none" stroke="${col}" stroke-width="2" stroke-dasharray="6 5" vector-effect="non-scaling-stroke"/><path d="${ah}" fill="none" stroke="${col}" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>
			<button type="button" class="opr-chip ${e.kind === 'redo' ? 'redo' : ''}" data-opr="e${e.k}">${label}</button></div>`;
	}

	function stageHtml(s, M, m, sel) {
		const L = (show, done) => `<div class="opr-line" style="background:${show ? (done ? '#1E7A4C' : '#C4C7CC') : 'transparent'}"></div>`;
		const nextS = m.stages[s.i + 1];
		const badges = [];
		m.events.forEach((e) => {
			if (e.kind === 'return' && e.from === s) badges.push(`منشأ برگشت ${num(e.k)}`);
			if (e.kind === 'return' && e.to === s && e.from !== s) badges.push('دوباره انجام شد');
			if (e.kind === 'redo' && e.from === s) badges.push('تکرار شد');
		});
		const pct = s.qin ? Math.min(100, Math.round(((s.good + s.loss) / s.qin) * 100)) : 0;
		const q = s.status === 'pending' ? '—' : s.parallel > 1 ? `${num(s.jcs.length)} کارت موازی` : `${num(s.qin)} ← ${num(s.good)}${s.loss ? ` (ضایعات ${num(s.loss)})` : ''}`;
		const d = s.status === 'done' ? jd(s.end) : s.start ? `از ${jd(s.start)}` : '';
		return `<button type="button" class="opr-stage ${sel ? 'sel' : ''}" data-opr="s${s.i}" aria-label="مرحله ${s.num}: ${esc(s.name)}">
			<div class="opr-row">${L(s.i > 0, s.status !== 'pending')}<div class="opr-dot ${s.status}">${s.status === 'done' ? DOT_ICON : num(s.num)}</div>${L(s.i < M - 1, nextS && nextS.status !== 'pending')}</div>
			<div class="n">مرحله ${num(s.num)}</div><div class="t">${esc(s.name)}${s.parallel > 1 ? ` ×${num(s.parallel)}` : ''}</div><div class="q">${q}</div><div class="d">${d}${s.sub && s.status !== 'done' ? ` · ${esc(s.sub)}` : ''}</div>
			${badges.map((b) => `<span class="opr-badge">${b}</span>`).join('')}
			${s.status === 'active' ? `<div class="opr-bar"><i style="width:${pct}%"></i></div>` : ''}
		</button>`;
	}

	function laneHtml(e, sel) {
		const head = e.kind === 'redo'
			? `<b>تکرار مرحله ${num(e.from.num)} — ${esc(e.from.name)}</b><span>${e.open ? 'در جریان' : 'تکمیل شده'}</span>`
			: `<b>مسیر بازکاری — برگشت ${num(e.k)}</b><span>از مرحله ${num(e.from.num)} (${esc(e.from.name)}) به مرحله ${num(e.to.num)} (${esc(e.to.name)})${e.rejoin ? ` ← سپس مرحله ${num(e.rejoin.num)}` : ''}</span>`;
		const parts = [];
		e.nodes.forEach((n, i) => {
			const id = `e${e.k}n${i}`;
			parts.push(`<button type="button" class="opr-node ${n.done ? '' : 'open'} ${sel === id ? 'sel' : ''}" data-opr="${id}">
				<span class="tg">${num(i + 1)}/${num(e.nodes.length)}${n.jcs.length > 1 ? ` · ${num(n.jcs.length)} کارت` : ''}${n.draft ? ' · پیش‌نویس' : ''}${n.done ? '' : ' · باز'}</span>
				<span class="t">${esc(n.name)}</span><span class="q">${num(n.qin)} ← ${num(n.good)}${n.loss ? ` (مردود ${num(n.loss)})` : ''}</span><span class="d">${jd(n.end || n.start)}</span></button>`);
			if (i < e.nodes.length - 1) parts.push('<span class="opr-arrow" aria-hidden="true">←</span>');
		});
		if (e.kind === 'return' && e.rejoin) parts.push(`<span class="opr-arrow" aria-hidden="true">←</span><button type="button" class="opr-node" style="background:var(--card-bg)" data-opr="s${e.rejoin.i}"><span class="tg">بازگشت به مسیر اصلی</span><span class="t">مرحله ${num(e.rejoin.num)} — ${esc(e.rejoin.name)}</span></button>`);
		return `<div class="opr-lane ${e.kind === 'redo' ? 'redo' : ''}"><div class="h">${head}</div><div class="opr-nodes">${parts.join('')}</div></div>`;
	}

	function detailHtml(m, sel) {
		let title, kicker, pill, pillCls, a, why = '';
		if (sel[0] === 's') {
			const s = m.stages[+sel.slice(1)]; if (!s) return '';
			kicker = `مرحله ${num(s.num)} از ${num(m.stages.length)}`; title = s.parallel > 1 ? `${s.name} ×${num(s.parallel)}` : s.name; a = s.jcs;
			pillCls = s.status; pill = s.status === 'done' ? 'تکمیل شده' : s.status === 'active' ? (s.sub || 'در حال انجام') : 'شروع نشده';
			const kv = s.parallel > 1 ? { 'زیرمرحله موازی': num(s.parallel), 'Job Card': num(s.jcs.length), 'تکمیل شده': num(s.jcs.filter(jcDone).length), 'شروع ← پایان': `${jd(s.start) || '—'} ← ${jd(s.end) || '—'}` } : { 'ورودی': num(s.qin), 'خروجی سالم': num(s.good), 'ضایعات / مردود': num(s.loss), 'شروع ← پایان': `${jd(s.start) || '—'} ← ${jd(s.end) || '—'}` };
			return wrap(kicker, title, pillCls, pill, kv, a, why);
		}
		const mm = sel.match(/^e(\d+)(?:n(\d+))?$/); if (!mm) return '';
		const e = m.events[+mm[1] - 1]; if (!e) return '';
		why = e.kind === 'return' ? `<div class="opr-why"><span>از مرحله</span><b>${num(e.from.num)} — ${esc(e.from.name)}</b><span>به مرحله</span><b>${num(e.to.num)} — ${esc(e.to.name)}</b><span>تاریخ</span><b>${jd(e.start)}</b><span>مقدار</span><b>${num(e.qty)} عدد</b><span>ثبت‌کننده</span><b>${esc(e.by)}</b><span>دلیل</span><b>${e.reason ? esc(e.reason) : 'ثبت نشده'}</b></div>` : '';
		if (mm[2] === undefined) {
			kicker = e.kind === 'return' ? `برگشت ${num(e.k)}` : 'تکرار مرحله'; title = e.kind === 'return' ? `برگشت از ${e.from.name} به ${e.to.name}` : `تکرار ${e.from.name}`;
			pillCls = 'rw'; pill = e.open ? 'در جریان' : 'تکمیل شده'; a = e.items;
			const last = e.nodes[e.nodes.length - 1];
			return wrap(kicker, title, pillCls, pill, { 'ورودی بازکاری': num(e.qty), 'خروجی نهایی': num(last.good), 'مردود در بازکاری': num(e.nodes.reduce((t, n) => t + n.loss, 0)), 'تعداد کارت': num(e.items.length) }, a, why);
		}
		const n = e.nodes[+mm[2]]; if (!n) return '';
		kicker = `${e.kind === 'return' ? `بازکاری · برگشت ${num(e.k)}` : 'تکرار مرحله'} · برای مرحله ${num(n.target.num)}`; title = n.name;
		pillCls = 'rw'; pill = n.done ? 'تکمیل شده' : n.draft ? 'پیش‌نویس' : 'باز';
		return wrap(kicker, title, pillCls, pill, { 'ورودی': num(n.qin), 'خروجی سالم': num(n.good), 'مردود': num(n.loss), 'شروع ← پایان': `${jd(n.start) || '—'} ← ${jd(n.end) || '—'}` }, n.jcs, why);
	}
	function wrap(kicker, title, pillCls, pill, kv, jcs, why) {
		return `<div class="opr-detail"><div class="hd"><div><div class="ks">${esc(kicker)}</div><b>${esc(title)}</b></div><span class="opr-pill ${pillCls}">${esc(pill)}</span></div>
			<div class="opr-kv">${Object.entries(kv).map(([k, v]) => `<div><span>${k}</span><strong>${v}</strong></div>`).join('')}</div>
			${jcs && jcs.length ? `<div class="opr-jcs"><span style="color:var(--text-muted)">Job Card:</span>${jcs.map((j) => `${jcLink(j.name)} <span style="color:var(--text-muted)">(${esc(ST_FA[j.status] || j.status || '')}${j.workstation ? ' · ' + esc(j.workstation) : ''})</span>`).join(' ')}</div>` : ''}
			${why}</div>`;
	}

	function timelineHtml(m) {
		const ev = [];
		m.stages.forEach((s) => { if (s.status === 'done') ev.push({ t: s.end, c: '#1E7A4C', x: `مرحله ${num(s.num)} — ${s.name} تکمیل شد (${num(s.good)} سالم${s.loss ? `، ${num(s.loss)} ضایعات` : ''})` }); else if (s.start) ev.push({ t: s.start, c: '#1A5FB4', x: `مرحله ${num(s.num)} — ${s.name} شروع شد` }); });
		m.events.forEach((e) => {
			ev.push({ t: e.start, c: e.kind === 'redo' ? '#6A55C8' : '#C2620C', x: e.kind === 'redo' ? `تکرار مرحله ${num(e.from.num)} — ${e.from.name}` : `برگشت ${num(e.k)}: از ${e.from.name} به ${e.to.name} (${num(e.qty)} عدد · ${e.by}${e.reason ? ' · ' + e.reason : ''})` });
			e.nodes.forEach((n) => { if (n.done) ev.push({ t: n.end, c: '#E39B4F', x: `بازکاری: ${n.name} تکمیل شد (${num(n.good)} سالم${n.loss ? `، ${num(n.loss)} مردود` : ''})` }); });
		});
		ev.sort((a, b) => (a.t < b.t ? 1 : -1));
		return `<details class="opr-tl"><summary>تاریخچه (${num(ev.length)} رویداد)</summary><ol>${ev.map((e) => `<li><i style="background:${e.c}"></i><span class="dt">${jd(e.t)}</span><span>${esc(e.x)}</span></li>`).join('')}</ol></details>`;
	}

	OPR.html = function (m, sel) {
		const M = m.stages.length;
		if (!M) return '<div class="opr" style="color:var(--text-muted);font-size:12px">این Work Order مسیر عملیاتی (Operations) ندارد.</div>';
		const returns = m.events.filter((e) => e.kind === 'return');
		const lastRet = returns[returns.length - 1];
		const nowCls = m.nowKind === 'rework' ? 'opr-c-orange' : m.nowKind === 'done' ? 'opr-c-green' : 'opr-c-blue';
		const cur = m.current;
		const sum4 = `<div class="opr-sum">
			<div class="opr-card"><span class="k">الان کجاست؟</span><span class="v ${nowCls}">${esc(m.now)}</span><span class="s">${cur && cur.status === 'active' ? `${num(cur.good + cur.loss)} از ${num(cur.qin)} انجام شده` : `Work Order: ${esc(__(m.wo.status))}`}</span></div>
			<div class="opr-card"><span class="k">چه مراحلی تمام شده؟</span><span class="v opr-c-green">${num(m.doneCount)} از ${num(M)} مرحله${m.reworkCards ? ` + ${num(m.reworkCards)} کارت بازکاری` : ''}</span><span class="s">${(() => { const e = maxS(m.stages.map((s) => s.status === 'done' && s.end)); return e ? `آخرین تکمیل: ${jd(e)}` : '&nbsp;'; })()}</span></div>
			<div class="opr-card ${returns.length ? 'ret' : ''}"><span class="k">برگشت خورده؟</span><span class="v">${returns.length ? `بله — ${num(returns.length)} بار` : 'خیر'}</span><span class="s">${lastRet ? `آخرین: از ${esc(lastRet.from.name)} به ${esc(lastRet.to.name)}` : (m.events.length ? `${num(m.events.length)} تکرار مرحله` : '&nbsp;')}</span></div>
			<div class="opr-card"><span class="k">قدم بعدی</span><span class="v">${esc(m.next)}</span><span class="s">&nbsp;</span></div></div>`;
		const cols = `grid-template-columns:repeat(${M},minmax(110px,1fr))`;
		const arcs = m.events.map((e) => `<div class="opr-grid" style="${cols}">${arcSvg(e, M)}</div>`).join('');
		const steps = `<div class="opr-grid" style="${cols}">${m.stages.map((s) => stageHtml(s, M, m, sel === 's' + s.i)).join('')}</div>`;
		const legend = `<div class="opr-legend"><span><i style="width:11px;height:11px;border-radius:50%;background:#1E7A4C;display:inline-block"></i>تکمیل شده</span><span><i style="width:11px;height:11px;border-radius:50%;background:#1A5FB4;display:inline-block"></i>مرحله فعلی</span><span><i style="width:11px;height:11px;border-radius:50%;border:2px solid #9AA0A6;box-sizing:border-box;display:inline-block"></i>مانده</span><span><i style="width:16px;border-top:2px dashed #C2620C;display:inline-block"></i>برگشت / بازکاری</span><span><i style="width:16px;border-top:2px dashed #6A55C8;display:inline-block"></i>تکرار مرحله</span></div>`;
		const lanes = m.events.slice().reverse().map((e) => laneHtml(e, sel)).join('');
		const extra = m.extra.length ? `<div style="font-size:11px;color:var(--text-muted)">کارت‌های خارج از مسیر: ${m.extra.map((j) => `${jcLink(j.name)} (${esc(j.operation)})`).join('، ')}</div>` : '';
		return `<div class="opr">${sum4}${legend}<div class="opr-scroll"><div style="min-width:${M * 110}px">${arcs}${steps}</div></div>${lanes}${extra}<div class="opr-detail-slot">${detailHtml(m, sel)}</div>${timelineHtml(m)}</div>`;
	};

	OPR.defaultSel = (m) => (m.openEv ? `e${m.openEv.k}` : m.current ? `s${m.current.i}` : (m.events.length ? `e${m.events[m.events.length - 1].k}` : `s${Math.max(0, m.stages.length - 1)}`));

	// ---------- Frappe wiring ----------
	OPR.render = function (frm) {
		const dash = frm.dashboard;
		if (!dash) return;
		$(frm.wrapper).find('.opr-section').remove();
		if (frm.is_new() || frm.doc.docstatus !== 1 || !(frm.doc.operations || []).length) return;
		if (!document.getElementById('opr-style')) $('<style id="opr-style">').text(CSS).appendTo('head');
		const token = (frm.__opr_token = Math.random());
		frappe.db.get_list('Job Card', {
			filters: { work_order: frm.doc.name },
			fields: ['name', 'operation', 'operation_id', 'sequence_id', 'status', 'docstatus', 'for_quantity', 'total_completed_qty', 'process_loss_qty',
				'actual_start_date', 'actual_end_date', 'is_corrective_job_card', 'for_job_card', 'for_operation', 'creation', 'owner', 'remarks', 'workstation'],
			limit: 1000, order_by: 'creation asc',
		}).then((jcs) => {
			if (frm.__opr_token !== token || !frm.doc) return;
			const m = OPR.build(frm.doc, jcs || []);
			let sel = OPR.defaultSel(m);
			$(frm.wrapper).find('.opr-section').remove();
			const $sec = dash.add_section(OPR.html(m, sel), __('مسیر تولید (OP)'), 'opr-section');
			const $root = $sec && $sec.length ? $sec : $(frm.wrapper).find('.opr-section');
			$root.on('click', '[data-opr]', function (ev) {
				ev.preventDefault();
				sel = $(this).attr('data-opr');
				$root.find('.opr-stage, .opr-node').removeClass('sel');
				$root.find(`.opr-stage[data-opr="${sel}"], .opr-node[data-opr="${sel}"]`).addClass('sel');
				$root.find('.opr-detail-slot').html(detailHtml(m, sel));
			});
			dash.show();
		}).catch((e) => console.warn('OP route tracker:', e));
	};

	frappe.ui.form.on('Work Order', {
		refresh(frm) {
			if ((frappe.boot.manufacturing_extension || {}).work_order_tools) OPR.render(frm);
		},
	});
})();

// Consolidated accounting voucher: a print format of the site, opened in a new tab.
frappe.ui.form.on("Work Order", {
	refresh(frm) {
		if (!(frappe.boot.manufacturing_extension || {}).work_order_tools) return;
		if (frm.doc.docstatus !== 1 || !frappe.model.can_read("GL Entry")) return;

		frm.add_custom_button(__("سند حسابداری تجمیعی"), () => {
			const params = new URLSearchParams({
				doctype: frm.doctype,
				name: frm.doc.name,
				format: "سند حسابداری تجمیعی دستور تولید",
				no_letterhead: 1,
				_lang: "fa",
			});
			window.open(frappe.urllib.get_full_url("/printview?" + params.toString()), "_blank");
		});
	},
});
