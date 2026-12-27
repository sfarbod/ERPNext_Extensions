# Copyright (c) 2026, ERPNext Extensions contributors
# License: MIT
"""Excel copy of the Stock Entry print.

The browser lays the print out and describes each cell (position, text, font, border, size); this
module writes that description to a workbook. Only a browser can lay out the print, and no JavaScript
Excel library has to be loaded for it.
"""

from __future__ import annotations

import base64
import binascii
from io import BytesIO

import frappe
from frappe import _
from frappe.utils import cint, cstr, flt

from erpnext_extensions.manufacturing_extension.registry import require, setting

A4 = 9
MAX_CELLS = 200_000
MAX_IMAGE_BYTES = 5 * 1024 * 1024
EMU_PER_PX = 9525


def check_entry(name: str) -> None:
	require("stock_entry_tools")
	frappe.has_permission("Stock Entry", "read", doc=name, throw=True)
	frappe.has_permission("Stock Entry", "print", doc=name, throw=True)


@frappe.whitelist()
def get_print(name: str) -> dict:
	"""The print as the Print view shows it, in the format chosen in the settings."""
	from frappe.www.printview import get_html_and_style

	check_entry(name)
	return get_html_and_style(
		"Stock Entry",
		name,
		print_format=setting("stock_entry_export_print_format") or None,
		no_letterhead=False,
	)


@frappe.whitelist(methods=["POST"])
def download(name: str, sheets: str | list) -> None:
	check_entry(name)
	sheets = frappe.parse_json(sheets)
	if not isinstance(sheets, list) or not sheets:
		frappe.throw(_("The print format has no content to export."))
	if sum(len(sheet.get("cells") or []) for sheet in sheets) > MAX_CELLS:
		frappe.throw(_("The print is too large to export."))

	frappe.response["filename"] = f"{name}.xlsx"
	frappe.response["filecontent"] = build_workbook(sheets)
	frappe.response["type"] = "binary"


def build_workbook(sheets: list[dict]) -> bytes:
	from openpyxl import Workbook

	workbook = Workbook()
	workbook.remove(workbook.active)
	for sheet in sheets:
		add_sheet(workbook, sheet)
	output = BytesIO()
	workbook.save(output)
	return output.getvalue()


def add_sheet(workbook, sheet: dict) -> None:
	from openpyxl.utils import get_column_letter

	worksheet = workbook.create_sheet(cstr(sheet.get("name"))[:31] or None)
	set_page(worksheet, sheet)
	for index, width in enumerate(sheet.get("widths") or [], start=1):
		worksheet.column_dimensions[get_column_letter(index)].width = flt(width)
	for index, height in enumerate(sheet.get("heights") or [], start=1):
		if height:
			worksheet.row_dimensions[index].height = flt(height)
	for cell in sheet.get("cells") or []:
		write_cell(worksheet, cell)
	for image in sheet.get("images") or []:
		add_image(worksheet, image)


def set_page(worksheet, sheet) -> None:
	from openpyxl.worksheet.properties import PageSetupProperties

	worksheet.sheet_view.rightToLeft = True
	worksheet.sheet_view.showGridLines = False
	worksheet.page_setup.paperSize = A4
	worksheet.page_setup.orientation = "landscape"
	worksheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
	worksheet.page_setup.fitToWidth = 1
	worksheet.page_setup.fitToHeight = 0
	worksheet.print_options.horizontalCentered = True
	for side, inches in {
		"left": 0.2,
		"right": 0.2,
		"top": 0.2,
		"bottom": 0.28,
		"header": 0.1,
		"footer": 0.1,
	}.items():
		setattr(worksheet.page_margins, side, inches)
	worksheet.oddFooter.center.text = "صفحه &P از &N"
	worksheet.oddFooter.center.font = "Tahoma"
	worksheet.oddFooter.center.size = 7
	if title_rows := sheet.get("title_rows"):
		worksheet.print_title_rows = f"{cint(title_rows[0])}:{cint(title_rows[1])}"


def write_cell(worksheet, data: dict) -> None:
	"""``data`` covers rows r..r2 and columns c..c2; every covered cell gets its part of the border."""
	from openpyxl.styles import Alignment, PatternFill

	first_row, last_row = cint(data["r"]), cint(data["r2"])
	first_col, last_col = cint(data["c"]), cint(data["c2"])
	cell = worksheet.cell(first_row, first_col)
	set_value(cell, data)
	font = get_font(data.get("font"))
	fill = PatternFill("solid", fgColor=data["fill"]) if data.get("fill") else None
	borders = data.get("border") or {}

	for row in range(first_row, last_row + 1):
		for col in range(first_col, last_col + 1):
			part = worksheet.cell(row, col)
			part.font = font
			if fill:
				part.fill = fill
			sides = {
				"top": row == first_row,
				"bottom": row == last_row,
				# right to left: the first column is the right one
				"right": col == first_col,
				"left": col == last_col,
			}
			part.border = get_border({side: borders.get(side) for side, edge in sides.items() if edge})

	cell.alignment = Alignment(
		horizontal=data.get("h_align"), vertical=data.get("v_align"), wrap_text=True, readingOrder=2
	)
	if last_row > first_row or last_col > first_col:
		merge(worksheet, first_row, first_col, last_row, last_col)


def merge(worksheet, first_row, first_col, last_row, last_col) -> None:
	"""Merge without openpyxl's border clean-up, which would drop the borders set on covered cells."""
	from openpyxl.utils import get_column_letter

	worksheet.merged_cells.add(
		f"{get_column_letter(first_col)}{first_row}:{get_column_letter(last_col)}{last_row}"
	)


def set_value(cell, data) -> None:
	from frappe.utils.xlsxutils import ILLEGAL_CHARACTERS_RE

	if data.get("number") is not None:
		cell.value = flt(data["number"])
		cell.number_format = cstr(data.get("num_format")) or "General"
		return
	if data.get("rich"):
		cell.value = get_rich_text(data["rich"], ILLEGAL_CHARACTERS_RE)
		return
	text = ILLEGAL_CHARACTERS_RE.sub("", cstr(data.get("text")))
	if text:
		cell.value = text
		# text that starts with "=" is text, not a formula
		cell.data_type = "s"


def get_rich_text(parts, illegal):
	from openpyxl.cell.rich_text import CellRichText, TextBlock
	from openpyxl.cell.text import InlineFont

	blocks = []
	for part in parts:
		font = part.get("font") or {}
		blocks.append(
			TextBlock(
				InlineFont(
					rFont=font.get("name") or "Tahoma",
					sz=flt(font.get("size")) or 8,
					b=bool(font.get("bold")),
					color=font.get("color"),
				),
				illegal.sub("", cstr(part.get("text"))),
			)
		)
	return CellRichText(blocks)


def get_font(font):
	from openpyxl.styles import Font

	font = font or {}
	return Font(
		name=font.get("name") or "Tahoma",
		size=flt(font.get("size")) or 8,
		bold=bool(font.get("bold")),
		color=font.get("color"),
	)


def get_border(sides):
	from openpyxl.styles import Border, Side

	return Border(
		**{name: Side(style=side["style"], color=side["color"]) for name, side in sides.items() if side}
	)


def add_image(worksheet, data) -> None:
	from openpyxl.drawing.image import Image
	from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
	from openpyxl.drawing.xdr import XDRPositiveSize2D

	try:
		content = base64.b64decode(cstr(data.get("base64")), validate=True)
		if len(content) > MAX_IMAGE_BYTES:
			return
		image = Image(BytesIO(content))
	except (binascii.Error, OSError, ValueError):
		return  # a print without its logo is still useful

	image.anchor = OneCellAnchor(
		_from=AnchorMarker(
			col=cint(data["col"]) - 1,
			colOff=to_emu(data.get("col_offset")),
			row=cint(data["row"]) - 1,
			rowOff=to_emu(data.get("row_offset")),
		),
		ext=XDRPositiveSize2D(to_emu(data["width"]), to_emu(data["height"])),
	)
	worksheet.add_image(image)


def to_emu(pixels) -> int:
	return max(0, int(flt(pixels) * EMU_PER_PX))
