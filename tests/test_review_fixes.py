"""Errors found in the December 2026 code review, one or more tests for each."""

from __future__ import annotations

import json
import os

import numpy as np
import pytest

from containment import corrective, delineate, pisc, threshold, workflow
from containment import units as U
from containment.analytical.pressure import AquiferModel, Boundary, constant_rate_well
from containment.config import Project
from containment.numerical import Grid, GridProperties, VESolver, VEWell

YR = U.YEAR
TOP, BASE = 1800.0, 1900.0                  # confining zone, m


def _model(boundary, k=1e-13):
    return AquiferModel(permeability=k, thickness=50.0, porosity=0.2,
                        total_compressibility=1e-9, mu_brine=5e-4, mu_co2=5e-5,
                        rho_co2=700.0, initial_pressure=1e7, boundary=boundary)


def _box(side="noflow", half=2500.0, **kw):
    return Boundary(kind="rectangle", xmin=-half, xmax=half, ymin=-half, ymax=half,
                    sides=(side,) * 4, **kw)


# ==========================================================================
# contours that reach the edge of the grid
# ==========================================================================
def test_a_front_that_reaches_the_grid_edge_is_closed_along_it():
    x = np.arange(5.0)
    assert delineate.field_to_polygons(x, x, np.tile(x, (5, 1)), 1.5).area == pytest.approx(10.0)
    res = delineate.delineate(x, x, dp_field=np.tile(x, (5, 1)), threshold_pressure=1.5)
    assert any("edge of the model domain" in w for w in res.warnings)


def test_a_hole_beside_the_edge_stays_a_hole():
    x = np.linspace(0.0, 10.0, 101)
    X, Y = np.meshgrid(x, x)
    z = np.where(np.hypot(X - 5, Y - 5) < 2, 0.0, 1.0)
    assert delineate.field_to_polygons(x, x, z, 0.5).area == pytest.approx(
        100.0 - np.pi * 4, rel=0.01)


def test_a_field_exactly_at_the_level_is_included():
    x = np.arange(5.0)
    z = np.zeros((5, 5))
    z[1:4, 1:4] = 0.9
    assert delineate.field_to_polygons(x, x, z, 0.9).area == pytest.approx(4.0)


def test_the_analytical_grid_stays_inside_a_closed_reservoir():
    m = _model(_box())
    wells = [constant_rate_well("I", 0.0, 0.0, 7.0, 0.0, 10 * YR)]
    res = delineate.delineate_analytical(m, wells, 2e5, np.array([5.0, 10.0]) * YR, n=61)
    assert res.pressure_front.area == pytest.approx(5000.0 ** 2, rel=1e-6)
    assert any("bounded reservoir" in w for w in res.warnings)


# ==========================================================================
# pressure in a bounded reservoir at late time
# ==========================================================================
def test_a_closed_reservoir_keeps_its_volume_balance_pressure():
    m = _model(_box())
    wells = [constant_rate_well("I", 0.0, 0.0, 7.0, 0.0, 10 * YR)]
    dp = 7.0 * 10 * YR / 700.0 / (0.2 * 1e-9 * 50.0 * 5000.0 ** 2)
    for t in (20, 100):
        assert m.delta_p([0.1, -2400.0], [0.0, 2400.0], t * YR, wells) == pytest.approx(
            dp, rel=1e-6)


def test_the_image_cap_does_not_cost_pressure():
    m = _model(_box(order=100))
    wells = [constant_rate_well("I", 0.0, 0.0, 7.0, 0.0, 10 * YR)]
    late = [m.delta_p(2400.0, 2400.0, t * YR, wells)[0] for t in (30, 86, 100)]
    assert late == pytest.approx([late[0]] * 3, rel=1e-6)


@pytest.mark.parametrize("sides", [
    ("noflow",) * 4, ("constant_pressure",) * 4,
    ("noflow", "constant_pressure", "constant_pressure", "noflow")])
def test_the_late_time_series_matches_a_very_large_image_lattice(sides):
    wells = [constant_rate_well("I", 300.0, -700.0, 7.0, 0.0, 10 * YR)]
    got, want = (_model(Boundary(kind="rectangle", xmin=-2500, xmax=2500, ymin=-2500,
                                 ymax=2500, sides=sides, order=o, max_images=20_000))
                 for o in (4, 40))
    for t in (0.5, 3, 10, 15):
        x, y = [300.1, -2400.0, 1000.0], [-700.0, 2400.0, 0.0]
        assert got.delta_p(x, y, t * YR, wells) == pytest.approx(
            want.delta_p(x, y, t * YR, wells), rel=1e-6, abs=1.0)


# ==========================================================================
# pressure and transport over the same time step
# ==========================================================================
def test_a_shortened_step_does_not_overstate_the_pressure():
    g = Grid(nx=2, ny=2, dx=100.0, dy=100.0)
    s = VESolver(GridProperties(g, permeability=1e-13, porosity=0.2, thickness=10.0),
                 rho_co2=700.0, mu_co2=5e-5, rho_brine=1100.0, mu_brine=5e-4,
                 total_compressibility=1e-9, reference_pressure=1e7, boundary="noflow")
    wells = [VEWell(f"I{i}", x=50.0 + 100 * (i % 2), y=50.0 + 100 * (i // 2),
                    schedule=[(0.0, 0.7)]) for i in range(4)]
    r = s.run(wells, end_time=U.DAY, output_times=np.array([0.0, U.DAY]), cfl=0.0015)
    assert r.steps > 1
    # 0.001 m3/s per cell for one day into phi c_t V = 0.2 * 1e-9 * 1e5 m3/Pa
    assert r.dp[-1] == pytest.approx(0.001 * U.DAY / (0.2 * 1e-9 * 1e5), rel=0.01)


# ==========================================================================
# the well decision tree
# ==========================================================================
def _well(**kw):
    base = dict(name="W", x=0.0, y=0.0, total_depth=2100.0, status="plugged",
                year_abandoned=1980, plug_depths=(1850.0,), plug_material="cement",
                cased=True, records_complete=True)
    base.update(kw)
    return corrective.ArtificialPenetration(**base)


def _action(**kw):
    return corrective.evaluate_well(_well(**kw), TOP, BASE).action


@pytest.mark.parametrize("status", ["active", "shut-in", "producing", "plugged"])
def test_a_failed_mit_needs_corrective_action_whatever_the_status(status):
    assert _action(status=status, mit_passed=False) == "corrective action"


def test_an_open_hole_is_not_an_active_well():
    for status in ("open hole", "Open-Hole"):
        assert _action(status=status, plug_depths=()) == "corrective action"
    assert _action(status="open hole", records_complete=None) == "field testing"
    # "open (not plugged)" means drilled and not plugged, not an open hole
    assert _action(status="open (not plugged)", plug_depths=()) == "monitor"


def test_an_open_hole_with_a_plug_still_needs_a_test():
    assert _action(status="open hole", cased=None) == "field testing"
    assert _action(status="abandoned (open hole)", cased=None) == "field testing"


def test_unusable_plug_depths_are_not_credited():
    assert _action(plug_depths=(float("nan"),), plug_bases=(2000.0,)) == "field testing"
    assert _action(plug_depths=(1850.0,), plug_bases=(1820.0,)) == "field testing"
    assert _action(plug_depths=(1850.0,), plug_bases=(1850.0,)) == "field testing"


def test_older_positional_calls_keep_their_meaning():
    w = corrective.ArtificialPenetration("W", 0.0, 0.0, "", "oil", "active", 2100.0, 1970,
                                         None, (), "unknown", True, True, False)
    assert w.mit_passed is False and w.plug_bases == ()


def test_a_well_on_the_edge_of_the_aor_is_screened():
    from shapely.geometry import box

    plan = corrective.screen([_well(x=0.0, y=1.0, status="active", mit_passed=False)],
                             box(0, 0, 2, 2), TOP, BASE)
    assert [w.action for w in plan.inside] == ["corrective action"]


def test_plug_depths_are_tops():
    assert _action(plug_depths=(1850.0,)) == "no action"
    assert _action(plug_depths=(BASE,)) == "corrective action"          # starts below it
    assert _action(plug_depths=(1780.0,)) == "field testing"            # base unknown
    assert _action(plug_depths=(150.0,)) == "corrective action"         # far above
    assert _action(plug_depths=(1780.0,), plug_bases=(1920.0,)) == "no action"
    assert _action(plug_depths=(1780.0,), plug_bases=(1795.0,)) == "corrective action"


@pytest.mark.parametrize("material, ok", [
    ("cement", True), ("Class H", True), ("Class H cement (no mud)", True),
    ("CO2-resistant cement", True), ("bentonite", False), ("wood", False), ("sand", False),
    ("cement-free bentonite", False), ("no Class H cement", False), ("uncemented", False),
    ("not cemented", False), ("cement not placed", False), ("cement, no mud", True), ("cement and mud", False), ("CIBP", False), ("no cement", False), ("", False)])
def test_only_cement_is_credited(material, ok):
    assert _action(plug_material=material) == ("no action" if ok else "corrective action")


def test_plug_bases_are_read_from_a_well_list(tmp_path):
    f = tmp_path / "w.csv"
    f.write_text("name,x,y,plug_depths,plug_bases\nA,0,0,500;5800,600;6100\n")
    assert corrective.load_wells_csv(str(f), unit="ft")[0].plug_bases == pytest.approx(
        (U.length(600, "ft"), U.length(6100, "ft")))


# ==========================================================================
# stacked zones: every seal, and the earliest arrival
# ==========================================================================
def _zone(name, top, base, radius, arrives):
    from shapely.geometry import Point

    x = np.linspace(-3000.0, 3000.0, 61)
    fields = np.zeros((3, 61, 61))
    if arrives is not None:
        fields[arrives:] = 1.0
    return dict(name=name, seal_top=top, seal_base=base, aor=Point(0, 0).buffer(radius),
                x=x, y=x, times=np.array([0.0, 2.0, 10.0]) * YR, plume_fields=fields,
                plume_level=0.5, dp_fields=np.zeros((3, 61, 61)), threshold_pressure=1.0)


def test_a_well_is_judged_against_every_seal_it_must_isolate():
    shallow = _zone("Upper", 900.0, 1000.0, 2500.0, None)
    deep = _zone("Lower", 1900.0, 2000.0, 1000.0, 1)
    wells = [_well(name="both", x=500.0, total_depth=2200.0, plug_depths=(950.0,)),
             _well(name="upper only", x=2000.0, total_depth=2200.0, plug_depths=(950.0,)),
             _well(name="shallow", x=500.0, total_depth=1500.0, plug_depths=(950.0,))]
    plan = corrective.screen_zones(wells, shallow["aor"], [shallow, deep])
    both, upper, short = plan.wells
    assert both.action == "corrective action" and "Lower" in both.action_reason
    assert both.arrival_year_plume == pytest.approx(2.0)
    assert plan.phases()["phase 1: arrival 0-5 yr"] == ["both"]
    assert upper.action == "no action" and not np.isfinite(upper.arrival_year_plume)
    assert short.action == "no action" and short.penetrates_confining_zone is True


def test_a_stacked_run_screens_the_deeper_seal():
    here = os.path.dirname(__file__)
    p = Project.load(os.path.join(here, "..", "examples", "stacked_zones.yaml"))
    p.engine, p.penetrations_csv = "analytical", None
    inj = next(w for w in p.wells if w.kind == "injector")
    zones = sorted(zip(p.zones, p.seals, strict=True), key=lambda z: z[0].top_depth)
    seal = zones[0][1]
    top = seal.top_depth if np.isfinite(seal.top_depth) else zones[0][0].top_depth - 30.48
    w = _well(x=inj.x + 50.0, y=inj.y, total_depth=zones[-1][0].top_depth + 100.0,
              plug_depths=(top + 1.0,))
    res = workflow.run(p, penetrations=[w], run_uncertainty=False)
    assert res.corrective.wells[0].action == "corrective action"
    # an uploaded list goes through the same function and gets the same answer
    again = workflow.screen_wells(p, res, [_well(
        x=w.x, y=w.y, total_depth=w.total_depth, plug_depths=w.plug_depths)])
    assert again.wells[0].action_reason == w.action_reason


# ==========================================================================
# map files keep the project's coordinate offsets
# ==========================================================================
def test_the_cli_exports_land_on_the_site(tmp_path):
    pytest.importorskip("pyproj")
    yaml = pytest.importorskip("yaml")
    from containment import cli

    here = os.path.dirname(__file__)
    with open(os.path.join(here, "..", "examples", "epa_hypothetical_site.yaml"),
              encoding="utf-8") as fh:
        d = yaml.safe_load(fh)
    d["project"]["crs"] = {"epsg": 32614, "x_offset": 500000.0, "y_offset": 3500000.0}
    d["model"] = {"engine": "analytical", "boundary": "infinite", "end_year": 30}
    d.pop("penetrations", None)
    f = tmp_path / "site.yaml"
    f.write_text(yaml.safe_dump(d))
    assert cli.main(["run", str(f), "-o", str(tmp_path / "out"), "--no-report"]) == 0
    fc = json.loads((tmp_path / "out" / "site_aor.geojson").read_text(encoding="utf-8"))
    ring = np.array(fc["features"][0]["geometry"]["coordinates"][0], float)
    # zone 14's central meridian is at easting 500,000 m
    assert abs(ring[:, 0].mean() + 99.0) < 0.5 and abs(ring[:, 1].mean() - 31.63) < 0.5


# ==========================================================================
# a plume that slides without changing its area
# ==========================================================================
def _sliding(step_cells, value=0.1, from_start=False):
    y = np.arange(0.0, 3000.0, 100.0)
    t = np.array([0.0, 10, 20, 30, 40]) * YR
    f = np.zeros((5, y.size, 1))
    for i, start in enumerate([0 if from_start else None, 0, *(step_cells * k for k in (1, 2, 3))]):
        if start is not None:
            f[i, start:start + 2, 0] = value
    return pisc.analyse(t, plume_fields=f, plume_level=0.05, dp_fields=np.zeros_like(f),
                        threshold_pressure=1.0, cell_area=1e4, injection_end=10 * YR,
                        x=np.array([0.0]), y=y, origins=[(0.0, 0.0)])


def test_a_plume_that_slides_updip_is_not_stable():
    assert np.isnan(_sliding(2).stabilisation_year())
    assert np.isnan(_sliding(2, value=0.05).stabilisation_year())       # exactly at the cutoff
    assert np.isnan(_sliding(2, from_start=True).stabilisation_year())  # area never changes


def test_a_plume_that_stays_put_is_stable():
    assert _sliding(0).stabilisation_year() == pytest.approx(20.0)


def test_long_thin_cells_do_not_hide_migration():
    x, y = np.arange(0.0, 600.0, 10.0), np.arange(-500.0, 600.0, 100.0)
    f = np.zeros((5, y.size, x.size))
    for i in range(5):
        f[i, 5, 10 + 8 * i:12 + 8 * i] = 0.1
    r = pisc.analyse(np.arange(5.0) * YR, plume_fields=f, plume_level=0.05,
                     dp_fields=np.zeros_like(f), threshold_pressure=1.0, cell_area=1e3,
                     injection_end=0.0, x=x, y=y, origins=[(0.0, 0.0)])
    assert np.isnan(r.stabilisation_year())


def test_a_single_cell_jump_is_not_migration():
    y = np.arange(0.0, 3000.0, 100.0)
    f = np.zeros((5, y.size, 1))
    for i, n in enumerate((0, 20, 20, 20, 20)):
        f[i, :n, 0] = 0.1
    f[4, 0, 0], f[4, 20, 0] = 0.0, 0.1            # same area, edge one cell further
    r = pisc.analyse(np.array([0.0, 10, 20, 30, 40]) * YR, plume_fields=f, plume_level=0.05,
                     dp_fields=np.zeros_like(f), threshold_pressure=1.0, cell_area=1e4,
                     injection_end=10 * YR, x=np.array([0.0]), y=y, origins=[(0.0, 0.0)])
    assert r.stabilisation_year() == pytest.approx(20.0)


# ==========================================================================
# the PISC checklist claims only what was shown
# ==========================================================================
def test_the_checklist_needs_evidence_for_the_quality_items():
    r = _sliding(0)
    items = ("i", "ii", "iii", "v")

    def state(**kw):
        rows = {x["citation"]: x for x in pisc.alternative_timeframe_checklist(r, **kw)}
        return [rows[f"40 CFR 146.93(c)(2)({k})"]["satisfied_by_model"] for k in items]

    assert state() == [False] * 4
    assert state(qa_plan=True, test_protocols_confirmed=True, model_tailored_to_site=True,
                 conservative_values_disclosed=True) == [True] * 4


def test_the_checklist_never_prints_nan_or_calls_buildup_pre_injection():
    z = np.zeros(3)
    r = pisc.PISCResult(times_years=np.array([0.0, 30.0, 50.0]), plume_area_m2=z + 1,
                        pressure_area_m2=z, max_dp=np.array([0.0, 2e6, 5e5]),
                        mean_dp_in_plume=z, injection_end_year=30.0, threshold_pressure=1e6)
    note = pisc.alternative_timeframe_checklist(r)[1]["evidence"]
    assert "nan" not in note and "pre-injection" not in note and "peak" in note


# ==========================================================================
# the mud column on its own
# ==========================================================================
def test_a_mud_column_below_formation_pressure_is_not_applicable():
    assert threshold.method_mud_column(25e6, 2000.0).applicable is False
    assert threshold.method_mud_column(20e6, 2000.0).applicable is True


def test_the_mud_column_warning_reaches_the_run_and_the_report(monkeypatch):
    from containment import report

    real = threshold.compare_methods

    def only_mud(**kw):
        out = real(**kw)
        for r in out:
            r.applicable = r.method.startswith("Method 3")
        return out

    monkeypatch.setattr(threshold, "compare_methods", only_mud)
    here = os.path.dirname(__file__)
    p = Project.load(os.path.join(here, "..", "examples", "stacked_zones.yaml"))
    p.engine, p.penetrations_csv = "analytical", None
    res = workflow.run(p, run_uncertainty=False)
    assert any("mud column alone" in w for w in res.warnings)
    assert "mud column alone" in report.build_html(res)


def test_plug_bases_survive_the_excel_templates(tmp_path):
    from containment.io import templates

    if not hasattr(templates, "penetrations_xlsx_to_csv"):
        pytest.skip("no Excel well list")
    openpyxl = pytest.importorskip("openpyxl")
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Penetrations"
    for row in (["name", "x", "y", "plug_depths", "plug_bases"], ["A", 0, 0, "1780", "1920"]):
        ws.append(row)
    x, c = tmp_path / "w.xlsx", tmp_path / "w.csv"
    wb.save(x)
    templates.penetrations_xlsx_to_csv(str(x), str(c))
    assert corrective.load_wells_csv(str(c), unit="m")[0].plug_bases == (1920.0,)


def test_resting_on_the_mud_column_alone_is_flagged():
    res = threshold.compare_methods(p_usdw=2.942e6, p_inj=20.8e6, depth_usdw=300.0,
                                    depth_inj=2000.0, temperature_inj=343.15,
                                    temperature_usdw=293.15, salinity_inj=0.05)
    best = threshold.recommended(res)
    assert best.method.startswith("Method 3")
    assert any("mud column alone" in w for w in best.warnings)
    assert not any("mud column alone" in w for r in res for w in r.warnings)
