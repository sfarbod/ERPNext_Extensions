// Copyright (c) 2026, ERPNext Extensions contributors
// License: MIT

// Stock Entry > Export to Excel: an .xlsx with the layout and content of the print.
// The print is laid out in a hidden frame at the printed page width. Position, merge, border, fill, font
// and size of each table cell are sent to the server, which writes the workbook. Sheets are right to
// left, A4 landscape, one page wide; a print section that starts on a new page gets its own sheet.
(() => {
	const METHOD = "erpnext_extensions.manufacturing_extension.tools.stock_entry_export";
	const ROOT_SELECTOR = ".se-print"; // the print's outer element
	const SECTION_SELECTOR = ".se-sheet"; // a part printed on its own pages ("" = none)
	const SECTION_TITLE = (section) => {
		// The band above the item table reads "سند <name> — <section title>"; else the page title.
		const band = section.querySelector(".se-band");
		const first_line = band ? band.innerText.split("\n")[0] : "";
		return (first_line.includes("—") && first_line.split("—").pop()) || section.querySelector(".se-title")?.textContent;
	}; // a section's title, used to name its worksheet
	const FRAME_WIDTH_PX = 1085; // A4 landscape (297mm) minus 5mm + 5mm margins, at 96 dpi
	const PX_TO_PT = 0.75;

	frappe.ui.form.on("Stock Entry", {
		refresh(frm) {
			if (!(frappe.boot.manufacturing_extension || {}).stock_entry_tools) return;
			if (frm.is_new() || !frappe.model.can_print(frm.doctype, frm)) return;
			frm.add_custom_button(__("Export to Excel"), () => export_to_excel(frm));
		},
	});

	async function export_to_excel(frm) {
		if (frm.is_dirty()) {
			frappe.msgprint(__("Please save the document before exporting it to Excel."));
			return;
		}
		frappe.dom.freeze(__("Preparing Excel file..."));
		let frame;
		try {
			frame = await layout_in_frame(await render_print(frm));
			const sheets = await describe_sheets(frame.contentDocument, frm.doc.name);
			save_file(await create_workbook(frm.doc.name, sheets), `${frm.doc.name}.xlsx`);
		} catch (e) {
			console.error(e);
			if (e && e.already_shown) return; // the server's message was already shown by frappe.call
			frappe.msgprint({
				title: __("Export to Excel"),
				indicator: "red",
				message: __("The Excel file could not be created: {0}", [frappe.utils.escape_html(e.message || String(e))]),
			});
		} finally {
			if (frame) frame.remove();
			frappe.dom.unfreeze();
		}
	}

	async function render_print(frm) {
		let r;
		try {
			r = await frappe.call({
				method: `${METHOD}.get_print`,
				type: "GET",
				args: { name: frm.doc.name },
			});
		} catch (e) {
			// e.g. no print permission, or printing cancelled documents is not allowed
			throw Object.assign(new Error(__("The print could not be rendered.")), { already_shown: true });
		}
		if (!r || !r.message || !r.message.html) throw new Error(__("The print format returned no content."));
		return r.message;
	}

	// Lay the print out off-screen at the printed page width, so sizes can be measured.
	function layout_in_frame({ html, style }) {
		return new Promise((resolve, reject) => {
			const frame = document.createElement("iframe");
			frame.setAttribute("aria-hidden", "true");
			frame.setAttribute("sandbox", "allow-same-origin"); // no scripts run in the copy
			frame.style.cssText = `position:fixed;left:-20000px;top:0;width:${FRAME_WIDTH_PX}px;height:1000px;border:0;`;
			frame.srcdoc =
				`<!DOCTYPE html><html><head><meta charset="utf-8"><base href="${location.origin}/">` +
				`<style>${style || ""}</style><style>html,body{margin:0;padding:0;background:#fff}</style>` +
				`</head><body><div class="print-format">${html}</div></body></html>`;
			frame.onload = async () => {
				try {
					const doc = frame.contentDocument;
					if (doc.fonts && doc.fonts.ready) await doc.fonts.ready;
					await Promise.all(
						[...doc.images].map((img) =>
							img.complete ? null : new Promise((done) => (img.onload = img.onerror = done))
						)
					);
					resolve(frame);
				} catch (e) {
					reject(e);
				}
			};
			document.body.appendChild(frame);
		});
	}

	async function create_workbook(name, sheets) {
		const body = new FormData();
		body.append("name", name);
		body.append("sheets", JSON.stringify(sheets));
		const response = await fetch(`/api/method/${METHOD}.download`, {
			method: "POST",
			headers: { "X-Frappe-CSRF-Token": frappe.csrf_token, Accept: "application/json" },
			body,
		});
		if (!response.ok) throw new Error(await get_server_message(response));
		return response.blob();
	}

	async function get_server_message(response) {
		try {
			const messages = JSON.parse((await response.json())._server_messages);
			return messages.map((message) => frappe.utils.html2text(JSON.parse(message).message)).join(" ");
		} catch (e) {
			return `${response.status} ${response.statusText}`;
		}
	}

	async function describe_sheets(doc, docname) {
		const win = doc.defaultView;
		const css = (el) => win.getComputedStyle(el);
		const root = doc.querySelector(ROOT_SELECTOR) || doc.querySelector(".print-format") || doc.body;
		// A print can hold several sections, each starting on a new page with its own
		// header: each becomes a sheet of its own, so its header repeats correctly.
		const sections = [...root.querySelectorAll(SECTION_SELECTOR)];
		if (!sections.length) sections.push(root);

		const used_names = new Set();
		const sheets = [];
		for (const [i, section] of sections.entries()) {
			const title = String(SECTION_TITLE(section) || "").replace(/\s+/g, " ").trim();
			const name = sections.length === 1 ? docname : `${i + 1}-${title || docname}`;
			sheets.push(await describe_sheet(section, unique_sheet_name(name, used_names), css));
		}
		return sheets;
	}

	async function describe_sheet(section, name, css) {
		const section_rect = section.getBoundingClientRect();

		// 1. Collect the rows in print order. A table gives its rows; a cell or block that
		//    holds a table gives that table's rows, and its other content (such as a summary
		//    line) becomes a row of its own spanning the full width.
		const rows = [];
		const collect_table = (table) => {
			for (const tr of table.rows) {
				const cells = [...tr.cells];
				if (cells.some((c) => c.querySelector("table"))) cells.forEach(collect_block);
				else if (cells.length)
					rows.push({ cells, rect: tr.getBoundingClientRect(), table, in_thead: tr.parentElement.tagName === "THEAD" });
			}
		};
		const collect_block = (el) => {
			for (const ch of el.children) {
				if (["STYLE", "SCRIPT"].includes(ch.tagName) || css(ch).display === "none") continue;
				if (ch.tagName === "TABLE") collect_table(ch);
				else if (ch.querySelector("table")) collect_block(ch);
				else if (ch.textContent.trim() || ch.querySelector("img"))
					rows.push({ cells: [ch], rect: ch.getBoundingClientRect(), table: null, in_thead: false });
			}
		};
		collect_block(section);
		if (!rows.length) throw new Error(__("The print format has no content to export."));

		// 2. Column grid: the edges of the row with the most cells (the item table), measured from
		//    the right, because the print is right-to-left and column A is its rightmost column.
		const from_right = (x) => section_rect.right - x;
		const grid_row = rows.reduce((a, b) => (b.cells.length > a.cells.length ? b : a));
		const edges = [0];
		for (const c of grid_row.cells) edges.push(from_right(c.getBoundingClientRect().left));
		edges[edges.length - 1] = Math.max(edges[edges.length - 1], section_rect.width);
		const ncols = edges.length - 1;
		const nearest_edge = (x) => {
			let best = 0;
			edges.forEach((e, i) => {
				if (Math.abs(e - x) < Math.abs(edges[best] - x)) best = i;
			});
			return best;
		};

		const sheet = { name, widths: [], heights: [], cells: [], images: [] };
		sheet.widths = edges.slice(1).map((e, i) => Math.max(1, (e - edges[i] - 5) / 7));

		// 3. Describe the rows.
		let r = 0;
		let last_bottom = null;
		const header_rows = []; // the item table's header rows, repeated on every printed page
		const taken = new Set(); // "row:col" covered by a rowspan from a row above
		const images = [];
		const measure = document.createElement("canvas").getContext("2d");
		for (const { cells, rect: tr_rect, table, in_thead } of rows) {
			if (last_bottom !== null && tr_rect.top - last_bottom > 1.5) {
				r += 1; // gap between tables in the print
				sheet.heights[r - 1] = (tr_rect.top - last_bottom) * PX_TO_PT;
			}
			r += 1;
			last_bottom = tr_rect.bottom;
			if (in_thead && table === grid_row.table) header_rows.push(r);

			let next_col = 1;
			let min_height_pt = 0;
			for (const td of cells) {
				const rect = td.getBoundingClientRect();
				let c1 = nearest_edge(from_right(rect.right)) + 1;
				let c2 = nearest_edge(from_right(rect.left));
				while (taken.has(`${r}:${c1}`)) c1 += 1;
				c1 = Math.max(c1, next_col);
				c2 = Math.min(Math.max(c2, c1), ncols);
				if (c1 > ncols) break;
				next_col = c2 + 1;
				const r2 = r + Math.max(1, td.rowSpan || 1) - 1;
				for (let rr = r + 1; rr <= r2; rr++) for (let cc = c1; cc <= c2; cc++) taken.add(`${rr}:${cc}`);

				const cs = css(td);
				const content = cell_content(td, css);
				const cell = {
					r,
					c: c1,
					r2,
					c2,
					...content.value,
					font: content.font || font_of(cs),
					h_align: h_align(cs),
					v_align: { top: "top", bottom: "bottom" }[cs.verticalAlign] || "center",
					fill: argb(cs.backgroundColor),
					border: borders_of(cs),
				};
				sheet.cells.push(cell);
				// Excel wraps a little earlier than the browser: count wrapped lines with a margin,
				// so the row is tall enough to show all of the text.
				const size_pt = parseFloat(cs.fontSize) * PX_TO_PT;
				const usable_px = Math.max(10, edges[c2] - edges[c1 - 1] - 6);
				measure.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`;
				const wrapped = content.text
					.split("\n")
					.reduce((n, line) => n + Math.max(1, Math.ceil((measure.measureText(line).width * 1.15) / usable_px)), 0);
				min_height_pt = Math.max(min_height_pt, (wrapped * size_pt * 1.3 + 3) / (r2 - r + 1));
				for (const img of td.querySelectorAll("img")) images.push({ img, cell, cell_rect: rect });
			}
			sheet.heights[r - 1] = Math.max(tr_rect.height * PX_TO_PT, min_height_pt);
		}
		if (header_rows.length) sheet.title_rows = [header_rows[0], header_rows[header_rows.length - 1]];

		// 4. Images (the logo), placed where the print places them inside their cell.
		for (const { img, cell, cell_rect } of images) {
			const box = img.getBoundingClientRect();
			const base64 = box.width && box.height ? await image_data(img) : null;
			if (!base64) {
				if (cell.text === "" && img.alt) cell.text = img.alt;
				continue;
			}
			// Keep the picture's own proportions inside the box the print gives it, centred.
			const scale = Math.min(box.width / (img.naturalWidth || box.width), box.height / (img.naturalHeight || box.height));
			const width = (img.naturalWidth || box.width) * scale;
			const height = (img.naturalHeight || box.height) * scale;
			const x = from_right(box.right) - edges[cell.c - 1] + (box.width - width) / 2;
			const y = box.top - cell_rect.top + (box.height - height) / 2;
			const col_widths = edges.slice(cell.c, cell.c2 + 1).map((e, i) => e - edges[cell.c - 1 + i]);
			const row_heights = sheet.heights.slice(cell.r - 1, cell.r2).map((height_pt) => height_pt / PX_TO_PT);
			const [col, col_offset] = position_in(col_widths, x);
			const [row, row_offset] = position_in(row_heights, y);
			sheet.images.push({
				base64,
				col: cell.c + col,
				col_offset,
				row: cell.r + row,
				row_offset,
				width,
				height,
			});
		}
		return sheet;
	}

	// Index of the column or row that holds the offset, and the offset inside it.
	function position_in(sizes, offset) {
		let i = 0;
		while (i < sizes.length - 1 && offset > sizes[i]) offset -= sizes[i++];
		return [i, Math.max(0, offset)];
	}

	// Text of a cell as Excel rich text: bold, size and colour follow the print,
	// <br> and block elements start a new line, and whitespace collapses as in HTML.
	function cell_content(td, css) {
		// <br> always starts a new line; the edge of a block element starts one only if
		// the current line already has text (so stacked blocks leave no blank line).
		const lines = [[]];
		const has_text = (line) => line.some((p) => p.text.trim());
		const walk = (node) => {
			for (const ch of node.childNodes) {
				if (ch.nodeType === 3) {
					// Invisible direction marks (LRM/RLM, embeddings, isolates) are dropped: some item
					// names start with one, and spreadsheet apps can then show the cell as empty.
					let text = ch.nodeValue.replace(/[\u200e\u200f\u202a-\u202e\u2066-\u2069]/g, "").replace(/[\s\u00a0]+/g, " ");
					// As in HTML, spaces also collapse across neighbouring elements.
					const line = lines[lines.length - 1];
					if (text.startsWith(" ") && (!line.length || line[line.length - 1].text.endsWith(" "))) text = text.slice(1);
					if (text) line.push({ text, font: font_of(css(ch.parentElement)) });
				} else if (ch.nodeType === 1) {
					const cs = css(ch);
					if (cs.display === "none" || ch.tagName === "IMG" || ch.tagName === "STYLE") continue;
					if (ch.tagName === "BR") {
						lines.push([]);
						continue;
					}
					const block = !cs.display.startsWith("inline");
					if (block && has_text(lines[lines.length - 1])) lines.push([]);
					walk(ch);
					if (block && has_text(lines[lines.length - 1])) lines.push([]);
				}
			}
		};
		walk(td);

		// Trim each line (as HTML does) and drop empty lines at the start and end.
		const trimmed = lines.map((line) => {
			line = line.filter((p) => p.text);
			while (line.length && !line[0].text.trim()) line.shift();
			while (line.length && !line[line.length - 1].text.trim()) line.pop();
			if (line.length) line[0].text = line[0].text.replace(/^ +/, "");
			if (line.length) line[line.length - 1].text = line[line.length - 1].text.replace(/ +$/, "");
			return line;
		});
		while (trimmed.length && !trimmed[0].length) trimmed.shift();
		while (trimmed.length && !trimmed[trimmed.length - 1].length) trimmed.pop();

		const plain = trimmed.map((l) => l.map((p) => p.text).join("")).join("\n");
		// Quantities and row numbers become real numbers, shown as in the print.
		if ([...td.classList].some((c) => /(^|-)number$/.test(c)) && /^-?[\d,]+(\.\d+)?$/.test(plain)) {
			const decimals = (plain.split(".")[1] || "").length;
			return {
				value: {
					number: Number(plain.replace(/,/g, "")),
					num_format: decimals ? `#,##0.${"0".repeat(decimals)}` : "#,##0",
				},
				text: plain,
			};
		}
		const pieces = trimmed.flatMap((line, i) => (i ? [{ text: "\n" }, ...line] : line));
		const merged = [];
		for (const p of pieces) {
			const prev = merged[merged.length - 1];
			if (prev && p.font && prev.font && JSON.stringify(prev.font) === JSON.stringify(p.font)) prev.text += p.text;
			else merged.push({ ...p });
		}
		const uniform = merged.every((p) => !p.font || JSON.stringify(p.font) === JSON.stringify(merged[0].font));
		if (!merged.length || uniform) {
			const font = merged.find((p) => p.font);
			return { value: { text: plain }, text: plain, font: font ? font.font : null };
		}
		let font = merged[0].font;
		return {
			value: {
				rich: merged.map((p) => {
					font = p.font || font;
					return { text: p.text, font };
				}),
			},
			text: plain,
		};
	}

	function font_of(cs) {
		const family = (cs.fontFamily || "Tahoma").split(",")[0].replace(/["']/g, "").trim();
		const font = {
			name: family || "Tahoma",
			size: Math.round(parseFloat(cs.fontSize) * PX_TO_PT * 2) / 2 || 8,
			bold: (parseInt(cs.fontWeight, 10) || 400) >= 600,
		};
		const color = argb(cs.color);
		if (color && color !== "FF000000") font.color = color;
		return font;
	}

	function h_align(cs) {
		const rtl = cs.direction === "rtl";
		const map = { center: "center", right: "right", left: "left", justify: "justify",
			start: rtl ? "right" : "left", end: rtl ? "left" : "right", "-webkit-center": "center" };
		return map[cs.textAlign] || (rtl ? "right" : "left");
	}

	function borders_of(cs) {
		const side = (name) => {
			const width = parseFloat(cs[`border${name}Width`]);
			const style = cs[`border${name}Style`];
			if (!width || style === "none" || style === "hidden") return null;
			const xl = style === "dashed" ? "dashed" : style === "dotted" ? "dotted" : style === "double" ? "double"
				: width >= 2.5 ? "thick" : width >= 1.5 ? "medium" : "thin";
			return { style: xl, color: argb(cs[`border${name}Color`]) || "FF000000" };
		};
		return { top: side("Top"), bottom: side("Bottom"), left: side("Left"), right: side("Right") };
	}

	// "rgb(r, g, b)" / "rgba(r, g, b, a)" -> "FFRRGGBB"; null when transparent.
	function argb(color) {
		const m = /rgba?\(([^)]+)\)/.exec(color || "");
		if (!m) return null;
		const [red, green, blue, alpha = "1"] = m[1].split(/[ ,/]+/).filter(Boolean);
		if (parseFloat(alpha) === 0) return null;
		const hex = (v) => Math.round(parseFloat(v)).toString(16).padStart(2, "0").toUpperCase();
		return `FF${hex(red)}${hex(green)}${hex(blue)}`;
	}

	async function image_data(img) {
		try {
			const res = await fetch(img.currentSrc || img.src, { credentials: "same-origin" });
			if (!res.ok) return null;
			const blob = await res.blob();
			if (!/^image\/(jpe?g|png|gif)$/i.test(blob.type)) return null;
			return await new Promise((resolve, reject) => {
				const reader = new FileReader();
				reader.onload = () => resolve(String(reader.result).split(",")[1]);
				reader.onerror = reject;
				reader.readAsDataURL(blob);
			});
		} catch (e) {
			return null;
		}
	}

	// Sheet names: at most 31 characters, none of []:*?/\ and unique in the workbook.
	function unique_sheet_name(name, used) {
		const base = String(name || "Sheet").replace(/[\[\]:*?\/\\]/g, "-").trim().slice(0, 31) || "Sheet";
		let candidate = base;
		for (let n = 2; used.has(candidate.toLowerCase()); n++) candidate = `${base.slice(0, 31 - String(n).length - 1)}-${n}`;
		used.add(candidate.toLowerCase());
		return candidate;
	}

	function save_file(blob, filename) {
		const url = URL.createObjectURL(blob);
		const a = document.createElement("a");
		a.href = url;
		a.download = filename;
		document.body.appendChild(a);
		a.click();
		a.remove();
		setTimeout(() => URL.revokeObjectURL(url), 1000);
	}
})();
