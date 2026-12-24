"""The look shared by the Excel files Containment writes.

Only looks live here. The reader finds sheets by name, headers by their text
and position, and keys by column A, so nothing below may move a cell.
"""

from __future__ import annotations

import math

NAVY, TEAL, BLUE = "0F3D57", "1F6F8B", "2A78D6"      # the app's own colours
PALE, BAND, LINE = "E8F1F5", "F7F9FA", "C9D6DC"
FILL_IN = "FFF2CC"                 # pale yellow: the cells the user fills in
FILL_LINE = "E3CF8F"
GREY = "6B7780"
FONT = "Arial"


def font(**kw):
    from openpyxl.styles import Font

    kw.setdefault("name", FONT)
    kw.setdefault("size", 10)
    return Font(**kw)


def fill(colour: str):
    from openpyxl.styles import PatternFill

    return PatternFill("solid", fgColor=colour)


def box(colour: str = LINE):
    from openpyxl.styles import Border, Side

    s = Side(style="thin", color=colour)
    return Border(left=s, right=s, top=s, bottom=s)


def align(horizontal=None, vertical="center", wrap=True, indent=0):
    from openpyxl.styles import Alignment

    return Alignment(horizontal=horizontal, vertical=vertical, wrap_text=wrap, indent=indent)


def lines(text, width: float) -> int:
    """Lines ``text`` needs in a column ``width`` characters wide."""
    if text is None:
        return 1
    return sum(max(1, math.ceil(len(part) * 1.0 / max(width - 1, 1)))
               for part in str(text).split("\n"))


def fit_rows(ws, first: int, last: int, floor: float = 20.0) -> None:
    """Row heights that show wrapped text whole (Excel's limit is 409 points)."""
    for r in range(first, last + 1):
        n = max((lines(c.value, ws.column_dimensions[c.column_letter].width or 9)
                 for c in ws[r]), default=1)
        ws.row_dimensions[r].height = min(409.0, max(floor, 13.2 * n + 7))


def header(ws, ncols: int, row: int = 1, height: float = 30.0) -> None:
    for c in range(1, ncols + 1):
        cell = ws.cell(row, c)
        cell.font = font(bold=True, color="FFFFFF")
        cell.fill = fill(TEAL)
        cell.alignment = align("center" if c > 1 else "left", indent=0 if c > 1 else 1)
        cell.border = box("FFFFFF")
    ws.row_dimensions[row].height = height


def your_cell(cell) -> None:
    """A cell the user fills in."""
    cell.fill, cell.border = fill(FILL_IN), box(FILL_LINE)
    cell.font = font(bold=True, color=NAVY)


def page(ws, tab: str = TEAL, landscape: bool = True, repeat: str | None = None) -> None:
    """Tab colour, no grid lines, and a page set-up that prints one page wide."""
    ws.sheet_properties.tabColor = tab
    ws.sheet_view.showGridLines = False
    ws.page_setup.orientation = "landscape" if landscape else "portrait"
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.oddFooter.center.text = "Containment   |   &A   |   page &P of &N"
    if repeat:
        ws.print_title_rows = repeat


def choices(ws, cells: str, options, *, strict: bool = False, prompt: str = "") -> None:
    """A drop-down list. Not strict: another value can still be typed."""
    from openpyxl.worksheet.datavalidation import DataValidation

    dv = DataValidation(type="list", formula1='"' + ",".join(options) + '"',
                        allow_blank=True, showErrorMessage=strict)
    if prompt:
        dv.promptTitle, dv.prompt, dv.showInputMessage = "Choose or type", prompt[:250], True
    ws.add_data_validation(dv)
    dv.add(cells)
