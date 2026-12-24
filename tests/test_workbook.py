"""The Excel workbook: every input in one file, and back again.

A YAML project file is the better record. The workbook is the one a team will
actually fill in, because the people holding the reservoir data work in
spreadsheets. It is only worth having if nothing is lost in the round trip,
which is what these tests are for.
"""

from __future__ import annotations

import os

import pytest

from containment.config import Project
from containment.io import workbook

pytest.importorskip("openpyxl")

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SHOWCASE = os.path.join(REPO, "examples", "showcase_full.yaml")


@pytest.fixture
def book(tmp_path):
    os.chdir(REPO)                       # the penetrations path is repo-relative
    project = Project.from_yaml(SHOWCASE)
    path = str(tmp_path / "inputs.xlsx")
    workbook.to_excel(project, path)
    return project, path


def test_every_sheet_is_written(book):
    from openpyxl import load_workbook

    _, path = book
    names = load_workbook(path).sheetnames
    for sheet in ("Read me", "Project", "Units", "Injection zones", "USDW",
                  "Relative permeability", "Threshold", "Model", "Plume",
                  "Wells", "Faults", "Penetrations", "Uncertainty"):
        assert sheet in names, sheet


def test_the_round_trip_preserves_the_project(book):
    original, path = book
    back = Project.from_dict(workbook.from_excel(path))

    assert back.name == original.name
    assert back.start_date == original.start_date
    assert [z.name for z in back.zones] == [z.name for z in original.zones]
    assert len(back.wells) == len(original.wells)
    assert back.total_injected_mass() == pytest.approx(
        original.total_injected_mass(), rel=1e-9)
    assert len(back.faults) == len(original.faults)
    assert back.end_time == pytest.approx(original.end_time)
    assert back.plume_cutoff == original.plume_cutoff
    assert back.uncertainty.get("realisations") == \
        original.uncertainty.get("realisations")


def test_zone_properties_survive_in_si(book):
    original, path = book
    back = Project.from_dict(workbook.from_excel(path))
    for a, b in zip(original.zones, back.zones, strict=True):
        assert b.top_depth == pytest.approx(a.top_depth)
        assert b.thickness == pytest.approx(a.thickness)
        assert b.permeability == pytest.approx(a.permeability)
        assert b.initial_pressure == pytest.approx(a.initial_pressure)
        assert b.porosity == pytest.approx(a.porosity)
    # each zone keeps its own confining interval
    assert back.seals[0].top_depth != back.seals[1].top_depth


def test_the_penetration_list_travels_inside_the_workbook(book):
    from containment import corrective, workflow

    original, path = book
    back = Project.from_dict(workbook.from_excel(path))

    a = corrective.load_wells_csv(original.penetrations_csv,
                                  unit=original.penetrations_unit,
                                  crs=workflow.project_crs(original))
    b = corrective.load_wells_csv(back.penetrations_csv,
                                  unit=back.penetrations_unit,
                                  crs=workflow.project_crs(back))
    assert [w.name for w in a] == [w.name for w in b]
    assert a[0].total_depth == pytest.approx(b[0].total_depth)


def test_a_stepped_schedule_survives(book):
    original, path = book
    back = Project.from_dict(workbook.from_excel(path))
    stepped = [w for w in original.wells if len(w.schedule) > 2]
    assert stepped, "the showcase should carry a stepped well"
    same = [w for w in back.wells if w.name == stepped[0].name][0]
    assert len(same.schedule) == len(stepped[0].schedule)
    assert same.total_mass() == pytest.approx(stepped[0].total_mass(), rel=1e-9)


def test_a_single_zone_project_round_trips_as_one_zone(tmp_path):
    d = {
        "project": {"name": "one zone"},
        "units": {"length": "ft", "depth": "ft", "pressure": "psi",
                  "temperature": "F", "permeability": "mD", "rate": "MMT/yr",
                  "time": "yr", "compressibility": "1/psi"},
        "formation": {
            "injection_zone": {"top_depth": 6000, "thickness": 250,
                               "porosity": 0.18, "permeability": 150,
                               "temperature": 150, "salinity_ppm": 90000,
                               "initial_pressure": 2600},
            "confining_zone": {"top_depth": 5700, "base_depth": 6000},
            "usdw": {"base_depth": 1200, "initial_pressure": 520,
                     "temperature": 80, "salinity_ppm": 800}},
        "wells": [{"name": "INJ-1", "x": 0, "y": 0, "rate": 0.5,
                   "start_year": 0, "stop_year": 10}],
    }
    path = str(tmp_path / "one.xlsx")
    workbook.to_excel(Project.from_dict(d), path)
    back = Project.from_dict(workbook.from_excel(path))
    assert not back.is_stacked
    assert back.injection_zone.top_depth == pytest.approx(
        Project.from_dict(d).injection_zone.top_depth)
    assert back.confining_zone.top_depth == pytest.approx(
        Project.from_dict(d).confining_zone.top_depth)


def test_load_sniffs_the_format(book):
    _, path = book
    assert Project.load(path).name == Project.load(SHOWCASE).name


def test_your_value_column_overrides_the_example(tmp_path):
    from openpyxl import load_workbook

    os.chdir(REPO)
    path = str(tmp_path / "template.xlsx")
    workbook.to_excel(Project.from_yaml(SHOWCASE), path, template=True)
    wb = load_workbook(path)
    ws = wb["USDW"]
    assert [c.value for c in ws[1]][:3] == ["key", "example value", "your value"]
    row = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "base_depth")
    assert row[2].value is None and row[2].fill.fgColor.rgb.endswith("FFF2CC")
    row[2].value = 1400
    wb.save(path)

    d = workbook.from_excel(path)
    assert d["formation"]["usdw"]["base_depth"] == 1400
    # the other USDW cells kept their example values, and the run says so
    assert d["formation"]["usdw"]["salinity_ppm"] == 1200
    p = Project.from_dict(d)
    assert any("sheet 'USDW'" in w and "example value" in w for w in p.warnings)


def test_an_export_of_your_own_project_raises_no_example_notes(book):
    _, path = book
    d = workbook.from_excel(path)
    assert "workbook_notes" not in d


def test_a_workbook_without_the_your_value_column_still_loads(book, tmp_path):
    """Workbooks written before the 'your value' column read as key, value."""
    from openpyxl import load_workbook

    _, path = book
    wb = load_workbook(path)
    for title in ("Project", "Units", "USDW", "Offshore", "Relative permeability",
                  "Threshold", "Model", "Plume", "Uncertainty"):
        wb[title].delete_cols(3)
    old = str(tmp_path / "old.xlsx")
    wb.save(old)
    back = Project.from_dict(workbook.from_excel(old))
    assert back.usdw.base_depth == Project.from_dict(workbook.from_excel(path)).usdw.base_depth


def test_uncertainty_sheet_is_offered_when_the_project_has_none(tmp_path):
    import yaml
    from openpyxl import load_workbook

    os.chdir(REPO)
    d = yaml.safe_load(open(SHOWCASE, encoding="utf-8"))
    d.pop("uncertainty")
    path = str(tmp_path / "no_unc.xlsx")
    workbook.to_excel(d, path, template=True)
    keys = [r[0] for r in load_workbook(path)["Uncertainty"].iter_rows(
        min_row=2, values_only=True)]
    assert {"enabled", "realisations", "spread", "seed"} <= set(keys)
    ws_book = load_workbook(path)
    ws = ws_book["Uncertainty"]
    row = next(r for r in ws.iter_rows(min_row=2) if r[0].value == "enabled")
    row[2].value = "yes"
    ws_book.save(path)
    assert Project.from_dict(workbook.from_excel(path)).uncertainty["enabled"] is True


def test_showcase_runs_its_uncertainty_from_the_project_file():
    p = Project.from_yaml(SHOWCASE)
    assert p.uncertainty["enabled"] is True
    assert p.uncertainty["realisations"] >= 40


def test_the_template_design_does_not_change_what_is_read(tmp_path):
    """Cover page, colours and drop-downs only: the reader still finds everything."""
    from openpyxl import load_workbook

    os.chdir(REPO)
    path = str(tmp_path / "template.xlsx")
    project = Project.from_yaml(SHOWCASE)
    workbook.to_excel(project, path, template=True)
    wb = load_workbook(path)
    # every sheet is listed on the cover, and every link leads to a real sheet
    links = [c.hyperlink.location or c.hyperlink.target
             for row in wb["Read me"].iter_rows() for c in row if c.hyperlink]
    targets = {t.lstrip("#").split("!")[0].strip("'") for t in links}
    assert targets == set(wb.sheetnames) - {"Read me"}
    # headers stay in row 1 (row 2 on Penetrations, under its unit line)
    for title in ("Injection zones", "Wells", "Faults", "Project", "USDW"):
        assert wb[title]["A1"].value in ("name", "key")
    assert str(wb["Penetrations"]["A1"].value).startswith("coordinate_unit:")
    assert wb["Penetrations"]["A2"].value == "name"
    # a cover page is never mistaken for input
    back = Project.from_dict(workbook.from_excel(path))
    assert len(back.wells) == len(project.wells)
    assert back.injection_zone.thickness == project.injection_zone.thickness


def test_every_drop_down_choice_is_one_containment_accepts(tmp_path):
    from openpyxl import load_workbook

    os.chdir(REPO)
    path = str(tmp_path / "template.xlsx")
    workbook.to_excel(Project.from_yaml(SHOWCASE), path, template=True)
    tried = 0
    for title in ("Units", "Model", "Threshold", "Uncertainty"):
        for key, options in workbook._CHOICES[title].items():
            for option in options:
                wb = load_workbook(path)
                row = next((r for r in wb[title].iter_rows(min_row=2)
                            if r[0].value == key), None)
                if row is None:
                    continue
                row[2].value = option
                out = str(tmp_path / "one.xlsx")
                wb.save(out)
                Project.from_dict(workbook.from_excel(out))
                tried += 1
    assert tried >= 25


def test_well_list_numbers_are_numbers_only_when_nothing_is_lost():
    for text, value in (("1953", 1953), ("28.790051", 28.790051), ("-95.75", -95.75)):
        assert workbook._number(text) == value
    for text in ("007", "28.80", "1e3", "nan", "420;5750", "42-000-00001", "", None):
        got = workbook._number(text)
        assert got == text or (text == "nan" and str(got) == "nan")
