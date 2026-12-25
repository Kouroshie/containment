"""The whole project as one Excel workbook, and back again.

A YAML project file is the better record: it diffs, it reviews, and it goes in
version control. It is also the thing that stops a team adopting a tool,
because the people who hold the reservoir data work in spreadsheets.

This module writes every input a run needs into one workbook, one sheet per
part of the project, and reads that workbook back into the same dictionary
:class:`containment.config.Project` takes. Nothing is lost in the round trip,
so a team can hand the workbook around, fill it in, and run it without ever
opening a text editor.

Numbers stay in the units the project declares. They are never converted on
the way out or the way in, because a spreadsheet that silently changes units
is worse than no spreadsheet.
"""

from __future__ import annotations

import csv
import io
import os
from typing import Any

from . import sheet_style as look

# Sheets that hold a flat key/value list rather than a table.
_KV_SHEETS = {
    "Project": "project",
    "Units": "units",
    "USDW": ("formation", "usdw"),
    "Offshore": "offshore",
    "Relative permeability": "relative_permeability",
    "Threshold": "threshold",
    "Model": "model",
    "Plume": "plume",
    "Uncertainty": "uncertainty",
}

_ZONE_COLUMNS = ["name", "top_depth", "base_depth", "thickness", "porosity",
                 "permeability", "temperature", "salinity_ppm",
                 "initial_pressure", "rock_compressibility", "dip_degrees",
                 "dip_azimuth", "anisotropy_kv_kh",
                 "confining_top_depth", "confining_base_depth",
                 "threshold_override", "rp_swr", "rp_sgr", "rp_krw0", "rp_krg0",
                 "rp_m", "rp_n"]
# A zone's own relative permeability, as rp_<key> columns on its row.
_RP_KEYS = ("swr", "sgr", "krw0", "krg0", "m", "n")

_WELL_COLUMNS = ["name", "kind", "zone", "latitude", "longitude", "x", "y",
                 "rate", "rate_unit", "start_year", "stop_year",
                 "start_date", "stop_date", "max_bhp", "radius", "schedule",
                 "interval", "open_top_depth", "open_thickness"]
# Units a well may carry of its own: a column only when a well uses one.
_WELL_UNIT_COLUMNS = ["coordinate_unit", "radius_unit"]

# Drop-down choices on the key/value sheets: sheet -> key -> values. They only
# suggest; every spelling the units module knows can still be typed.
_CHOICES = {
    "Units": {"length": ("ft", "m", "km", "mi"), "depth": ("ft", "m"),
              "pressure": ("psi", "MPa", "kPa", "bar"), "temperature": ("F", "C", "K"),
              "permeability": ("mD", "D", "m2"),
              "rate": ("MMT/yr", "t/day", "t/yr", "kg/s"),
              "time": ("yr", "day")},
    "Offshore": {"reference": ("mud_line", "first_permeable")},
    "Threshold": {"method": ("auto", "method1", "method2", "method2b", "mud_column")},
    "Model": {"engine": ("ve", "analytical"),
              "boundary": ("constant_pressure", "infinite", "noflow")},
    "Uncertainty": {"enabled": ("TRUE", "FALSE")},
}
_COLUMN_CHOICES = {
    "Wells": {"kind": ("injector", "extractor")},
    "Faults": {"coordinates": ("latlon", "xy")},
    "Penetrations": {"status": ("active", "shut-in", "plugged", "abandoned", "unknown"),
                     "plug_material": ("cement", "mud", "unknown"),
                     "cased": ("yes", "no"), "records_complete": ("yes", "no"),
                     "mit_passed": ("yes", "no")},
}
# sheet, what it holds, and whether every project needs it (cover page)
_SHEETS = [
    ("Project", "Name, operator, permit, start date and map coordinates", "always"),
    ("Units", "The units every other sheet is written in. Check this sheet first", "always"),
    ("Injection zones", "One row per zone, with its confining zone. Several rows make a "
                        "stacked completion", "always"),
    ("USDW", "The drinking-water interval that the rule protects", "onshore"),
    ("Offshore", "Water depth and reference. Leave it blank for an onshore project",
     "offshore"),
    ("Wells", "Injectors, extractors and their rates or schedules. open_thickness marks a "
              "staged completion", "always"),
    ("Penetrations", "Existing wells to screen for corrective action", "if known"),
    ("Faults", "Sealing or partly sealing faults", "if any"),
    ("Threshold", "How the critical pressure is computed", "check"),
    ("Relative permeability", "How CO2 and brine flow past each other", "check"),
    ("Model", "Engine, boundary, grid and end year", "check"),
    ("Plume", "The saturation that counts as plume", "check"),
    ("Uncertainty", "Tornado and Monte Carlo settings. Off unless you switch it on",
     "optional"),
    ("Input guide", "Why each input is needed, its usual range, what to use when it is "
                    "missing, and the sources", "reference"),
]

YOUR_VALUE = "your value"
EXAMPLE_VALUE = "example value"
_ROWS_TO_FILL = 40                  # blank, shaded rows offered under each table

# The Offshore sheet lists its keys even when blank, so a user can find them.
# Listed on the Uncertainty sheet even when the project leaves it out, so a
# user can switch it on. Off by default: it runs the model many times.
UNCERTAINTY_DEFAULTS = {"enabled": False, "realisations": 120, "spread": 0.5,
                        "seed": 42}

OFFSHORE_KEYS = ["water_depth", "reference", "first_permeable_base",
                 "seafloor_temperature", "salinity_ppm"]
OFFSHORE_NOTE = ("Leave every value blank for an onshore project. Offshore (Texas "
                 "state waters, no USDW): water_depth is sea level to the mud line; "
                 "reference is mud_line (default) or first_permeable, which needs "
                 "first_permeable_base. Depths are from sea level. The USDW sheet is "
                 "then ignored [16 TAC 4.101, 5.206(b)(2)].")


def _require_openpyxl():
    try:
        import openpyxl  # noqa: F401
    except ImportError as exc:      # pragma: no cover - environment dependent
        raise ImportError(
            "reading and writing project workbooks needs openpyxl: "
            "pip install openpyxl, or install containment[full]") from exc


def _flatten(d: dict, prefix: str = "") -> list[tuple[str, Any]]:
    """A nested dict as dotted key/value rows, so one sheet can hold it."""
    rows: list[tuple[str, Any]] = []
    for k, v in (d or {}).items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            rows.extend(_flatten(v, f"{key}."))
        elif isinstance(v, (list, tuple)):
            rows.append((key, ", ".join(str(x) for x in v)))
        else:
            rows.append((key, v))
    return rows


def _unflatten(rows) -> dict:
    """The inverse of :func:`_flatten`."""
    out: dict = {}
    for key, value in rows:
        if key is None or str(key).strip() == "":
            continue
        cur = out
        parts = str(key).split(".")
        for part in parts[:-1]:
            cur = cur.setdefault(part, {})
        cur[parts[-1]] = value
    return out


# key on a key/value sheet -> entry in containment.inputs_guide
_GUIDE_KEYS = {
    "USDW": {"base_depth": "usdw_base", "initial_pressure": "usdw_p",
             "temperature": "usdw_t", "salinity_ppm": "usdw_s"},
    "Offshore": {"water_depth": "water_depth", "seafloor_temperature": "off_t"},
    "Relative permeability": {"swr": "swr", "sgr": "sgr", "krg0": "krg0", "krw0": "krw0",
                              "m": "corey_w", "n": "corey_g"},
    "Threshold": {"method": "method", "override": "threshold", "mud_weight_ppg": "ppg",
                  "gel_strength": "gel"},
    "Model": {"engine": "engine", "end_year": "end_year", "grid.cell_size": "cell"},
    "Plume": {"cutoff": "cutoff"},
}
# column on a table sheet -> entry in containment.inputs_guide
_COLUMN_GUIDE = {
    "Injection zones": {"top_depth": "iz_top", "thickness": "iz_h", "porosity": "iz_phi",
                        "permeability": "iz_k", "temperature": "iz_t",
                        "salinity_ppm": "iz_s", "initial_pressure": "iz_p",
                        "rock_compressibility": "iz_cr", "dip_degrees": "iz_dip",
                        "dip_azimuth": "iz_az", "anisotropy_kv_kh": "iz_kvkh",
                        "confining_top_depth": "cz", "confining_base_depth": "cz",
                        "threshold_override": "threshold", "rp_swr": "swr",
                        "rp_sgr": "sgr", "rp_krw0": "krw0", "rp_krg0": "krg0",
                        "rp_m": "corey_w", "rp_n": "corey_g"},
    "Wells": {"rate": "rate", "max_bhp": "max_bhp", "radius": "radius",
              "open_thickness": "open_h"},
}


def _guide_cells(gkey: str | None, depth_ft: float | None = None) -> list[str]:
    from .. import inputs_guide as ig

    info = ig.INPUTS.get(gkey or "")
    if not info:
        return []
    rng = ig.range_text(gkey, depth_ft)
    if gkey in ig.OPTIONS:          # a choice: list every option and what it does
        return ["options: " + ", ".join(ig.OPTIONS[gkey]),
                info.why + "\n\n" + ig.options_text(gkey)]
    return [rng.replace("typical ", "") + (" (field units)" if rng else ""), info.why]


def _kv_sheet(wb, title: str, data: dict, note: str = "",
              depths: dict | None = None, value_label: str = EXAMPLE_VALUE) -> None:
    """Key, the shipped value, an empty yellow 'your value' column, then help.

    The reader takes 'your value' where it is filled and the value beside it
    where it is blank, so a user fills in only what their project changes.
    """
    from .. import inputs_guide as ig

    ws = wb.create_sheet(title)
    guide = _GUIDE_KEYS.get(title, {})
    ws.append(["key", value_label, YOUR_VALUE, "typical range", "why Containment uses it"]
              if guide else ["key", value_label, YOUR_VALUE])
    ncols = 5 if guide else 3
    for letter, width in zip("ABCDE", (25, 34, 24, 34, 86), strict=True):
        ws.column_dimensions[letter].width = width
    for key, value in _flatten(data):
        ws.append([key, value, None,
                   *_guide_cells(guide.get(key), (depths or {}).get(key))])
        r = ws.max_row
        for c in range(1, ncols + 1):
            cell = ws.cell(r, c)
            cell.border = look.box()
            cell.font = look.font()
            cell.alignment = look.align("left", indent=1)
            if r % 2:
                cell.fill = look.fill(look.BAND)
        ws.cell(r, 1).font = look.font(bold=True, color=look.NAVY)
        ws.cell(r, 2).font = look.font(italic=True, color=look.GREY)
        look.your_cell(ws.cell(r, 3))
        options = _CHOICES.get(title, {}).get(key)
        if options:
            look.choices(ws, f"C{r}", options, prompt="Common values are in the list.")
        if guide.get(key) in ig.OPTIONS:
            ws.cell(r, 5).alignment = look.align("left", "top", indent=1)
    look.header(ws, ncols)
    ws.cell(1, 3).font = look.font(bold=True, color=look.NAVY)
    ws.cell(1, 3).fill = look.fill("FFD966")
    look.fit_rows(ws, 2, ws.max_row)
    if note:
        ws.append([])
        ws.append(["note", note])
        r = ws.max_row
        ws.merge_cells(start_row=r, start_column=2, end_row=r, end_column=ncols)
        ws.cell(r, 1).font = look.font(bold=True, color=look.TEAL)
        ws.cell(r, 1).alignment = look.align("left", "top", indent=1)
        ws.cell(r, 2).font = look.font(color=look.NAVY)
        ws.cell(r, 2).fill = look.fill(look.PALE)
        ws.cell(r, 2).alignment = look.align("left", "top", indent=1)
        ws.row_dimensions[r].height = 13.2 * look.lines(note, 150 if guide else 55) + 12
    ws.freeze_panes = "B2"
    look.page(ws, repeat="1:1")


def _number(text):
    """A CSV number as a number, but only if it is written back the same way.

    Excel flags digits stored as text on every cell; "007" or "28.80" stay text
    so the well list reads back exactly as it was.
    """
    for kind in (int, float):
        try:
            value = kind(text)
        except (TypeError, ValueError):
            continue
        if str(value) == text:
            return value
    return text


def _table_sheet(wb, title: str, rows: list[dict], columns: list[str],
                 banner: str = "") -> None:
    """One row per item. ``banner`` is a line above the header (Penetrations)."""
    from openpyxl.comments import Comment
    from openpyxl.utils import get_column_letter

    from .. import inputs_guide as ig

    ws = wb.create_sheet(title)
    top = 2 if banner else 1
    if banner:
        ws.append([banner])
    ws.append(columns)
    for row in rows:
        ws.append([row.get(c) for c in columns])
    look.header(ws, len(columns), row=top, height=36)
    last = top + len(rows) + _ROWS_TO_FILL
    for i, col in enumerate(columns, start=1):
        longest = max((len(str(row.get(col))) for row in rows if row.get(col) is not None),
                      default=0)
        ws.column_dimensions[get_column_letter(i)].width = min(
            44, max(13, longest + 4, len(col) + 4))
        options = _COLUMN_CHOICES.get(title, {}).get(col)
        if options:
            letter = get_column_letter(i)
            look.choices(ws, f"{letter}{top + 1}:{letter}{last}", options)
    # A table is filled in place, one row per item: shade every cell a user
    # may edit, plus blank rows below for the rows they add.
    for r in range(top + 1, last + 1):
        ws.row_dimensions[r].height = 18
        for c in range(1, len(columns) + 1):
            cell = ws.cell(r, c)
            look.your_cell(cell)
            cell.font = look.font(bold=c == 1, color=look.NAVY)
            cell.alignment = look.align("left" if c == 1 else None, wrap=False)
    if banner:
        ws["A1"].font = look.font(italic=True, color=look.TEAL)
        ws["A1"].alignment = look.align("left", wrap=False)
        ws.row_dimensions[1].height = 20
    ws.freeze_panes = f"B{top + 1}"
    look.page(ws, repeat=f"{top}:{top}")
    # hover notes on the headers: range and reason, as in the browser form
    for i, col in enumerate(columns, start=1):
        gkey = _COLUMN_GUIDE.get(title, {}).get(col)
        info = ig.INPUTS.get(gkey or "")
        if info:
            rng = ig.range_text(gkey)
            text = ((rng[0].upper() + rng[1:] + ".\n") if rng else "") + "Why: " + info.why
            c = Comment(text, "Containment")
            c.width, c.height = 320, 160
            ws.cell(row=top, column=i).comment = c


def _input_guide_sheet(wb) -> None:
    """Every input with what it is, why it is used, its range and sources."""
    from .. import inputs_guide as ig

    ws = wb.create_sheet("Input guide")
    cols = ["input", "where in this workbook / project file", "unit", "what it is",
            "why Containment uses it", "typical range", "plausible range",
            "15 Texas Class VI applications", "if the application does not give it",
            "Containment's value if left blank", "sources"]
    ws.append(cols)
    for info in ig.INPUTS.values():
        pl = (f"{ig._fmt(info.plausible[0])} to {ig._fmt(info.plausible[1])}"
              if info.plausible else "")
        why = info.why + ("\n\nOptions:\n" + ig.options_text(info.key)
                          if info.key in ig.OPTIONS else "")
        ws.append([info.label, info.path, info.unit, info.what, why,
                   ig.range_text(info.key).replace("typical ", ""), pl, info.seen,
                   info.if_missing, ig.BLANK.get(info.key, "required"),
                   "\n".join(info.sources)])
    look.header(ws, len(cols))
    for letter, width in zip("ABCDEFGHIJK", (28, 34, 11, 40, 60, 30, 18, 30, 60, 40, 90),
                             strict=True):
        ws.column_dimensions[letter].width = width
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = look.align("left", "top")
            c.font = look.font(bold=c.column == 1, color=look.NAVY if c.column == 1 else None)
            c.border = look.box()
            if c.row % 2:
                c.fill = look.fill(look.BAND)
    look.fit_rows(ws, 2, ws.max_row)
    ws.freeze_panes = "B2"
    look.page(ws, tab=look.GREY, repeat="1:1")


def _cover_sheet(wb, template: bool) -> None:
    """The Read me sheet: what to do, what the colours mean, where things are."""
    ws = wb["Read me"]
    for letter, width in zip("ABCDE", (3, 26, 70, 15, 3), strict=True):
        ws.column_dimensions[letter].width = width

    def put(r, col, text, *, bg=None, height=None, wrap=True, **fnt):
        c = ws.cell(r, col, text)
        c.font = look.font(**fnt)
        c.alignment = look.align("left", wrap=wrap, indent=1)
        if bg:
            c.fill = look.fill(bg)
        if height:
            ws.row_dimensions[r].height = height
        return c

    def band(r, colour, height):
        for col in range(1, 6):
            ws.cell(r, col).fill = look.fill(colour)
        ws.row_dimensions[r].height = height

    band(1, look.NAVY, 40)
    band(2, look.NAVY, 24)
    put(1, 2, "Containment project workbook", size=20, bold=True, color="FFFFFF",
        bg=look.NAVY, wrap=False)
    put(2, 2, "Class VI Area of Review, corrective action and post-injection site care",
        size=11, color="D6E6EE", bg=look.NAVY, wrap=False)
    band(3, look.BLUE, 5)

    def heading(r, text):
        put(r, 2, text, size=13, bold=True, color=look.TEAL, height=26, wrap=False)

    r = 5
    heading(r, "How to use it")
    steps = [
        ("1   Check the units", "Open the Units sheet first. Nothing is converted, so a change "
                                "there changes the meaning of every number in this file."),
        ("2   Fill in the yellow cells", "On a list sheet, type your number under 'your value'. "
                                         "A blank cell uses the value beside it."),
        ("3   Replace the table rows", "On Injection zones, Wells, Faults and Penetrations, "
                                       "write over the rows shown and add yours below them. "
                                       "Delete the rows you do not need."),
        ("4   Save and upload", "In Containment, open the Start page, choose 'Open a project "
                                "file' and pick this file. Or run: containment run "
                                "project.xlsx"),
    ]
    for a, b in steps:
        r += 1
        put(r, 2, a, bold=True, color=look.NAVY, bg=look.PALE)
        put(r, 3, b)
        ws.merge_cells(start_row=r, start_column=3, end_row=r, end_column=4)
        ws.row_dimensions[r].height = 13.2 * look.lines(b, 84) + 10
        for col in (2, 3, 4):
            ws.cell(r, col).border = look.box()

    r += 2
    heading(r, "What the colors mean")
    r += 1
    look.your_cell(put(r, 2, "yellow"))
    put(r, 3, "You fill this in.", height=20)
    r += 1
    put(r, 2, "grey italic", italic=True, color=look.GREY, height=20)
    put(r, 3, "An example value. It is used where 'your value' is blank, and the run tells you "
              "on which sheets." if template else
              "The value in this project. It is used where 'your value' is blank.", height=32)
    r += 1
    put(r, 2, "white on teal", bold=True, color="FFFFFF", bg=look.TEAL)
    put(r, 3, "Headings. Do not rename or move them, or the sheets: Containment finds your "
              "numbers by these names.", height=32)

    r += 2
    heading(r, "What is on each sheet (click a name to open it)")
    r += 1
    for col, text in ((2, "sheet"), (3, "what it holds"), (4, "fill in")):
        c = put(r, col, text, bold=True, color="FFFFFF", bg=look.TEAL, height=22)
        c.border = look.box("FFFFFF")
    for name, what, when in _SHEETS:
        r += 1
        a = put(r, 2, name, bold=True, color=look.BLUE, underline="single")
        a.hyperlink = f"#'{name}'!A1"
        put(r, 3, what)
        put(r, 4, when, color=look.TEAL, bold=when == "always")
        ws.row_dimensions[r].height = 13.2 * look.lines(what, 68) + 8
        for col in (2, 3, 4):
            ws.cell(r, col).border = look.box()
            if r % 2:
                ws.cell(r, col).fill = look.fill(look.BAND)
    look.page(ws, tab=look.NAVY, landscape=False)


# ==========================================================================
def to_excel(project, path: str, *, penetrations_csv: str | None = None,
             template: bool = False) -> str:
    """Write every input of a project into one workbook.

    ``project`` is a :class:`~containment.config.Project` or the dictionary one
    was built from. Values keep the units the project declared. ``template``
    labels the shipped values 'example value' (a download to fill in) rather
    than 'value in this project' (an export of the user's own run).
    """
    _require_openpyxl()
    from openpyxl import Workbook

    d = project.to_dict() if hasattr(project, "to_dict") else dict(project)
    wb = Workbook()
    wb.remove(wb.active)

    # ---- read me
    wb.create_sheet("Read me")          # written last, by _cover_sheet

    # ---- key/value sheets
    label = EXAMPLE_VALUE if template else "value in this project"
    usdw_base = ((d.get("formation") or {}).get("usdw") or {}).get("base_depth")
    feet = str((d.get("units") or {}).get("depth", "ft")).lower() in ("ft", "feet")
    for title, key in _KV_SHEETS.items():
        if isinstance(key, tuple):
            data = d.get(key[0], {}).get(key[1], {})
        else:
            data = d.get(key, {})
        if title == "Offshore":
            _kv_sheet(wb, title, data or {k: None for k in OFFSHORE_KEYS},
                      note=OFFSHORE_NOTE, value_label=label)
            continue
        if title == "Uncertainty" and not data:
            data = dict(UNCERTAINTY_DEFAULTS)
        depths = ({"initial_pressure": float(usdw_base)}
                  if title == "USDW" and usdw_base is not None and feet else None)
        _kv_sheet(wb, title, data or {}, depths=depths, value_label=label)

    # ---- injection zones, one row each
    formation = d.get("formation", {}) or {}
    zones = list(formation.get("injection_zones") or [])
    if not zones and formation.get("injection_zone"):
        z = dict(formation["injection_zone"])
        z.setdefault("name", "injection zone")
        cz = formation.get("confining_zone") or {}
        z["confining_top_depth"] = cz.get("top_depth")
        z["confining_base_depth"] = cz.get("base_depth")
        zones = [z]
    else:
        flat = []
        for z in zones:
            z = dict(z)
            cz = z.pop("confining_zone", None) or formation.get("confining_zone") or {}
            z["confining_top_depth"] = cz.get("top_depth")
            z["confining_base_depth"] = cz.get("base_depth")
            for k, v in (z.pop("relative_permeability", None) or {}).items():
                if k in _RP_KEYS:
                    z[f"rp_{k}"] = v
            flat.append(z)
        zones = flat
    _table_sheet(wb, "Injection zones", zones, _ZONE_COLUMNS)

    # ---- wells
    wells = []
    for w in d.get("wells", []) or []:
        row = dict(w)
        if isinstance(row.get("schedule"), list):
            row["schedule"] = "; ".join(
                f"{s.get('year', s.get('date', ''))}:{s.get('rate', '')}"
                for s in row["schedule"])
        wells.append(row)
    _table_sheet(wb, "Wells", wells, _WELL_COLUMNS + [
        c for c in _WELL_UNIT_COLUMNS if any(w.get(c) for w in wells)])

    # ---- faults
    faults = []
    for f in d.get("faults", []) or []:
        row = {"name": f.get("name"), "multiplier": f.get("multiplier")}
        pts = f.get("latlon") or f.get("points") or []
        row["points"] = "; ".join(f"{a}, {b}" for a, b in pts)
        row["coordinates"] = "latlon" if f.get("latlon") else "xy"
        faults.append(row)
    _table_sheet(wb, "Faults", faults, ["name", "multiplier", "coordinates",
                                        "points"])

    # ---- penetrations, read out of the CSV the project points at
    pen_cfg = d.get("penetrations", {}) or {}
    csv_path = penetrations_csv or pen_cfg.get("csv")
    pen_rows, pen_cols = [], []
    if csv_path and os.path.exists(csv_path):
        with open(csv_path, newline="", encoding="utf-8-sig") as fh:
            rdr = csv.DictReader(fh)
            pen_cols = list(rdr.fieldnames or [])
            pen_rows = [{k: _number(v) for k, v in r.items()} for r in rdr]
    if pen_rows:
        _table_sheet(wb, "Penetrations", pen_rows, pen_cols,
                     banner=f"coordinate_unit: {pen_cfg.get('coordinate_unit', 'm')} "
                            f"(source: {os.path.basename(csv_path)})")
    else:
        unit = (pen_cfg.get("coordinate_unit")
                or (d.get("units") or {}).get("length") or "m")
        _table_sheet(wb, "Penetrations", [],
                     ["name", "api", "type", "status", "latitude", "longitude",
                      "total_depth", "year_drilled", "year_abandoned", "plug_depths",
                      "plug_bases", "plug_material", "cased", "records_complete",
                      "mit_passed", "notes"],
                     banner=f"coordinate_unit: {unit} (x, y, total_depth and "
                            f"plug_depths; give latitude/longitude or x/y)")

    _input_guide_sheet(wb)
    _cover_sheet(wb, template)
    wb.properties.title = "Containment project workbook"
    wb.properties.creator = "Containment"
    wb.save(path)
    return path


# ==========================================================================
def _write_beside(path: str, text: str) -> str:
    """Write ``text`` to ``path``, or to a numbered name if another file is there.

    Opening a workbook is a read: it must not replace a list the user keeps.
    A file that already holds the same text is used as it is.
    """
    stem, ext = os.path.splitext(path)
    data = text.encode("utf-8")
    k = 1
    while True:
        try:
            with open(path, "xb") as fh:
                fh.write(data)
            return path
        except FileExistsError:
            if os.path.isfile(path):
                with open(path, "rb") as fh:
                    if fh.read() == data:
                        return path
        k += 1
        path = f"{stem}_{k}{ext}"


def from_excel(path: str) -> dict:
    """Read a workbook written by :func:`to_excel` back into a project dict."""
    _require_openpyxl()
    from openpyxl import load_workbook

    wb = load_workbook(path, data_only=True)
    d: dict = {}
    notes: list[str] = []

    def blank(v) -> bool:
        return v is None or str(v).strip() == ""

    def kv(title: str) -> dict:
        if title not in wb.sheetnames:
            return {}
        ws = wb[title]
        header = [str(c).strip().lower() if c is not None else ""
                  for c in next(ws.iter_rows(min_row=1, max_row=1, values_only=True), ())]
        # an older workbook has no 'your value' column: key, value, ...
        yours = header.index(YOUR_VALUE) if YOUR_VALUE in header else None
        examples = len(header) > 1 and header[1] == EXAMPLE_VALUE
        rows, shipped = [], 0
        for raw in ws.iter_rows(min_row=2, values_only=True):
            raw = list(raw) + [None] * 3
            key, value = raw[0], raw[1]
            if key is None or str(key).strip().lower() == "note":
                continue
            if yours is not None and not blank(raw[yours]):
                value = raw[yours]
            elif not blank(value):
                shipped += 1
            rows.append((key, value))
        if examples and shipped:
            notes.append(f"workbook sheet '{title}': {shipped} blank 'your value' "
                         f"cell(s) used the example value beside them")
        return _unflatten(rows)

    def rows_of(title: str, header_row: int = 1) -> list[dict]:
        if title not in wb.sheetnames:
            return []
        ws = wb[title]
        data = list(ws.iter_rows(min_row=header_row, values_only=True))
        if not data:
            return []
        header = [str(c) if c is not None else "" for c in data[0]]
        out = []
        for raw in data[1:]:
            row = {h: v for h, v in zip(header, raw, strict=False)
                   if h and v is not None and str(v).strip() != ""}
            if row:
                out.append(row)
        return out

    for title, key in _KV_SHEETS.items():
        data = kv(title)
        if not data:
            continue
        if isinstance(key, tuple):
            d.setdefault(key[0], {})[key[1]] = data
        else:
            d[key] = data

    # ---- injection zones
    zones = []
    for z in rows_of("Injection zones"):
        z = dict(z)
        top = z.pop("confining_top_depth", None)
        base = z.pop("confining_base_depth", None)
        if top is not None or base is not None:
            z["confining_zone"] = {k: v for k, v in
                                   (("top_depth", top), ("base_depth", base))
                                   if v is not None}
        rp = {k: z.pop(f"rp_{k}") for k in _RP_KEYS if f"rp_{k}" in z}
        if rp:
            z["relative_permeability"] = rp
        zones.append(z)
    if zones:
        d.setdefault("formation", {})
        if len(zones) == 1:
            one = dict(zones[0])
            cz = one.pop("confining_zone", None)
            one.pop("name", None)
            d["formation"]["injection_zone"] = one
            if cz:
                d["formation"]["confining_zone"] = cz
        else:
            d["formation"]["injection_zones"] = zones

    # ---- wells
    wells = []
    for w in rows_of("Wells"):
        w = dict(w)
        sched = w.pop("schedule", None)
        if sched:
            steps = []
            for part in str(sched).split(";"):
                if ":" not in part:
                    continue
                when, rate = part.split(":", 1)
                when, rate = when.strip(), rate.strip()
                key = "date" if "-" in when else "year"
                steps.append({key: (when if key == "date" else float(when)),
                              "rate": float(rate)})
            if steps:
                w["schedule"] = steps
        for date_key in ("start_date", "stop_date"):
            if w.get(date_key) is not None:
                w[date_key] = str(w[date_key])[:10]
        wells.append(w)
    if wells:
        d["wells"] = wells

    # ---- faults
    faults = []
    for f in rows_of("Faults"):
        pts = []
        for pair in str(f.get("points", "")).split(";"):
            bits = [b.strip() for b in pair.split(",") if b.strip()]
            if len(bits) == 2:
                pts.append([float(bits[0]), float(bits[1])])
        if not pts:
            continue
        entry = {"name": f.get("name"), "multiplier": f.get("multiplier", 0.0)}
        entry["latlon" if f.get("coordinates", "latlon") == "latlon"
              else "points"] = pts
        faults.append(entry)
    if faults:
        d["faults"] = faults

    # ---- penetrations: written back out as a CSV beside the workbook
    # A sheet written from a CSV carries a "coordinate_unit: ..." line above
    # its header; an empty one, filled in by hand, starts with the header.
    pen_title = (str(wb["Penetrations"]["A1"].value or "")
                 if "Penetrations" in wb.sheetnames else "")
    pens = rows_of("Penetrations",
                   header_row=2 if "coordinate_unit:" in pen_title else 1)
    if pens:
        out_csv = os.path.splitext(path)[0] + "_penetrations.csv"
        cols: list[str] = []
        for row in pens:
            for k in row:
                if k not in cols:
                    cols.append(k)
        buf = io.StringIO(newline="")
        wr = csv.DictWriter(buf, fieldnames=cols)
        wr.writeheader()
        for row in pens:
            wr.writerow(row)
        out_csv = _write_beside(out_csv, buf.getvalue())
        unit = "m"
        header = wb["Penetrations"]["A1"].value or ""
        if "coordinate_unit:" in str(header):
            unit = str(header).split("coordinate_unit:")[1].split("(")[0].strip()
        d["penetrations"] = {"csv": out_csv, "coordinate_unit": unit}

    if notes:
        d["workbook_notes"] = notes
    return d


__all__ = ["to_excel", "from_excel"]
