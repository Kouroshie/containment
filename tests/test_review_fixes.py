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


# ==========================================================================
# the smaller findings of the same review
# ==========================================================================
def _constant_box(half=2500.0):
    return _model(_box("constant_pressure", half, order=30, max_images=10_000))


def test_a_constant_pressure_edge_is_judged_by_what_it_takes_away():
    wells = [constant_rate_well("I", 0.0, 0.0, 7.0, 0.0, 10 * YR)]
    near = _constant_box().influence_check(wells, 10 * YR, 2e5)
    assert near["verdict"].startswith("ENLARGE")
    # the edge itself stays at zero buildup, which is what hid the problem
    assert _constant_box().delta_p(1500.0, 0.0, 10 * YR, wells) < 1e5
    far = _model(_box("constant_pressure", 60_000.0)).influence_check(wells, 1 * YR, 2e5)
    assert far["verdict"] == "boundary influence negligible"


def test_a_closed_edge_is_still_judged_on_the_edge():
    wells = [constant_rate_well("I", 0.0, 0.0, 7.0, 0.0, 10 * YR)]
    m = _model(_box("noflow"))
    out = m.influence_check(wells, 10 * YR, 2e5)
    edge = float(np.max(m.delta_p(np.full(101, 2500.0), np.linspace(-2500, 2500, 101),
                                  10 * YR, wells)))
    assert out["max_dp_on_faces_psi"]["xmax"] == pytest.approx(U.pressure_out(edge, "psi"))
    assert out["verdict"].startswith("ENLARGE")


@pytest.mark.parametrize("gamma", [0.1, 0.5, 1.0, 1.5, 8.0])
def test_the_sharp_interface_holds_the_injected_volume(gamma):
    from containment.analytical.plume import NordbottenCeliaPlume, PlumeInputs
    from containment.analytical.relperm import BrooksCorey

    inp = PlumeInputs(50.0, 0.2, 1e-13, 700.0, 5e-5, 1050.0, 5e-4,
                      relperm=BrooksCorey(swr=0.3, sgr=0.2))
    pl = NordbottenCeliaPlume(inp, gamma)
    vol = np.pi * 100.0 ** 2 * 50.0 * inp.effective_porosity
    mass = vol * 700.0
    r = np.linspace(0.0, 400.0, 400_001)
    held = np.trapezoid(pl.interface_height(r, vol) * 2 * np.pi * r, r) * inp.effective_porosity
    assert held == pytest.approx(vol, rel=2e-3)
    assert pl.fully_swept_radius(mass) <= pl.radius(mass) + 1e-9
    if gamma <= 1.0:                        # a stable, piston-like front
        assert pl.radius(mass) == pytest.approx(100.0)


@pytest.mark.parametrize("schedule, end", [
    ([(0.0, 7.0), (946_728_000.0, 0.0)], 946_728_000.0),
    ([(1.0, 2.0), (3.0, 0.0), (4.0, 2.0), (6.0, 0.0)], 6.0),
    ([(0.0, 5.0), (2.0, 3.0), (9.0, 0.0), (12.0, 0.0)], 9.0),
    ([(0.0, 0.0)], 0.0),
])
def test_the_end_of_injection_is_the_last_shut_in(schedule, end):
    from containment.analytical.pressure import Well

    assert Well(name="I", x=0.0, y=0.0, schedule=schedule).end_of_injection() == end


def test_method2_with_no_density_contrast_is_not_applicable():
    r = threshold.method2_nicot_uniform(rho_inj=990.0, rho_usdw=1000.0, depth_usdw=200.0,
                                        depth_inj=1200.0, p_inj=11_708_583.5, p_usdw=2e6)
    assert r.delta_p_critical < 0 and r.regime == "hydrostatic"
    assert not r.applicable


def test_coolprop_viscosity_is_never_swapped_silently(monkeypatch):
    from containment import fluids

    monkeypatch.setattr(fluids, "HAVE_COOLPROP", False)
    with pytest.raises(RuntimeError, match="CoolProp"):
        fluids.co2_viscosity(10e6, 313.15, backend="coolprop")
    assert fluids.co2_viscosity(10e6, 313.15) == pytest.approx(4.716e-5, rel=1e-3)


def _small_ve(n=2, cell=10.0, boundary="constant_pressure", thick=10.0, dissolution=0.0):
    from containment.analytical.relperm import BrooksCorey

    grid = Grid(nx=n, ny=n, dx=cell, dy=cell)
    props = GridProperties(grid, thickness=thick, porosity=0.2, permeability=1e-13)
    return grid, VESolver(props, rho_co2=700.0, mu_co2=5e-5, rho_brine=1050.0, mu_brine=5e-4,
                          total_compressibility=1e-9, reference_pressure=1.5e7,
                          relperm=BrooksCorey(swr=0.2, sgr=0.2), boundary=boundary,
                          dissolution_fraction_per_year=dissolution)


def test_an_overfull_cell_loses_no_co2():
    grid, solver = _small_ve()
    w = VEWell("I", float(grid.xc[0]), float(grid.yc[0]), [(0.0, 200.0 * 700.0 / 3600.0)])
    res = solver.run([w], 3600.0, np.array([0.0, 3600.0]))
    held = float((res.h[-1] * grid.areas * 0.2 * 0.8).sum())
    assert held == pytest.approx(200.0, rel=1e-3)
    assert res.mass_balance_error < 1e-6
    assert any("full interval thickness" in s for s in res.warnings)


def test_co2_with_nowhere_to_go_is_reported():
    grid, solver = _small_ve(boundary="noflow", thick=1.0)      # room for 64 m3
    w = VEWell("I", float(grid.xc[0]), float(grid.yc[0]), [(0.0, 200.0 * 700.0 / 3600.0)])
    res = solver.run([w], 3600.0, np.array([0.0, 3600.0]))
    assert res.mass_balance_error == pytest.approx(1 - 64 / 200, abs=0.01)
    assert any("mass-balance error" in s for s in res.warnings)


def test_dissolved_co2_is_not_called_an_error():
    grid, solver = _small_ve(n=6, cell=100.0, dissolution=0.05)
    w = VEWell("I", float(grid.xc[2]), float(grid.yc[2]), [(0.0, 0.05), (YR, 0.0)])
    res = solver.run([w], 5 * YR, np.array([0.0, YR, 5 * YR]))
    assert res.mass_balance_error < 1e-6


def test_a_run_that_stops_early_invents_no_output():
    grid, solver = _small_ve(n=4, cell=100.0, boundary="noflow")
    w = VEWell("I", float(grid.xc[1]), float(grid.yc[1]), [(0.0, 0.05)])
    days = np.arange(4) * U.time(1.0, "day")
    res = solver.run([w], days[-1], days, max_steps=1)
    assert len(res.times) == len(res.dp) == len(res.h) == len(res.bhp["I"]) == 2
    assert res.times[-1] <= days[1] + 1.0
    assert any("stopped at max_steps" in s for s in res.warnings)
    full = solver.run([w], days[-1], days)
    assert np.allclose(full.times, days) and len(full.dp) == 4


@pytest.mark.parametrize("bad", [{0}, {1}, {2}, {0, 2}])
def test_a_failed_realisation_keeps_the_others_aligned(bad):
    from containment.uncertainty import Parameter, monte_carlo

    calls = iter(range(4))

    def evaluate(case):
        i = next(calls)
        if i in bad:
            raise ValueError("no solution")
        return {"area": case["a"], "inside": np.ones((2, 2), bool)}

    mc = monte_carlo(evaluate, [Parameter("a", 1.0, 0.5, 1.5)], n=4,
                     grid_x=np.arange(2.0), grid_y=np.arange(2.0))
    assert mc.failures == len(bad) and len(mc.metrics["area"]) == 4
    assert {i for i in range(4) if np.isnan(mc.metrics["area"][i])} == bad
    s = mc.summary()
    assert s["failures"] == len(bad)
    assert s["area"]["rank_correlations"][0]["spearman_rho"] == pytest.approx(1.0)
    assert np.all(mc.exceedance == 1.0)


def test_cells_that_exactly_meet_p90_are_inside_it():
    from containment.uncertainty import Parameter, monte_carlo

    calls = iter(range(10))

    def evaluate(case):
        m = np.zeros((5, 5), bool)
        m[1:4, 1:4] = next(calls) > 0
        return {"area": 1.0, "inside": m}

    mc = monte_carlo(evaluate, [Parameter("a", 1.0, 0.5, 1.5)], n=10,
                     grid_x=np.arange(5.0), grid_y=np.arange(5.0))
    assert mc.probabilistic_aor(0.9).area >= 4.0


def test_an_ensemble_with_no_result_says_why():
    from containment.uncertainty import Parameter, monte_carlo

    def evaluate(case):
        raise ValueError("porosity out of range")

    with pytest.raises(RuntimeError, match="porosity out of range"):
        monte_carlo(evaluate, [Parameter("a", 1.0, 0.5, 1.5)], n=3)


def test_a_zipped_shapefile_leaves_its_neighbours_alone(tmp_path):
    pytest.importorskip("shapefile")
    import zipfile

    from shapely.geometry import box

    from containment.io import exporters

    res = delineate.AoRResult(aor=box(0, 0, 10, 10), plume=box(0, 0, 5, 5),
                              pressure_front=box(0, 0, 10, 10), threshold_pressure=1e5)
    exts = (".shp", ".shx", ".dbf", ".prj")
    for e in exts:
        (tmp_path / f"survey{e}").write_text("mine")
    out = exporters.to_shapefile(res, str(tmp_path / "survey.zip"))
    assert all((tmp_path / f"survey{e}").read_text() == "mine" for e in exts)
    with zipfile.ZipFile(out) as z:         # no CRS: the neighbour's .prj stays out
        assert sorted(z.namelist()) == ["survey.dbf", "survey.shp", "survey.shx"]


def _book_with_wells(tmp_path, name="site.xlsx", n=3):
    from containment.io import workbook

    src = tmp_path / "source.csv"
    src.write_text("name,x,y,total_depth\n" + "".join(f"P{i},{i},0,7000\n" for i in range(n)))
    d = {"project": {"name": "T"}, "penetrations": {"csv": str(src), "coordinate_unit": "ft"}}
    return workbook.to_excel(d, str(tmp_path / name))


def test_opening_a_workbook_never_replaces_a_well_list(tmp_path):
    from containment.io import workbook

    book = _book_with_wells(tmp_path)
    mine = tmp_path / "site_penetrations.csv"
    mine.write_text("name,x,y\n" + "".join(f"W{i},0,0\n" for i in range(500)))
    before = mine.read_bytes()
    first = workbook.from_excel(book)["penetrations"]["csv"]
    assert mine.read_bytes() == before
    assert first != str(mine) and len(open(first).readlines()) == 4
    # opening it again reuses the same file instead of piling up copies
    assert workbook.from_excel(book)["penetrations"]["csv"] == first


def test_well_units_survive_excel(tmp_path):
    from containment.io import workbook

    with open(os.path.join(os.path.dirname(__file__), "..", "examples",
                           "epa_hypothetical_site.yaml"), encoding="utf-8") as fh:
        import yaml

        d = yaml.safe_load(fh)
    plain = workbook.to_excel(d, str(tmp_path / "plain.xlsx"))
    d["units"]["length"] = "ft"
    w = d["wells"][0]
    for k in ("latitude", "longitude"):
        w.pop(k, None)
    w.update(x=1000, y=2000, coordinate_unit="m", radius=0.1, radius_unit="m")
    a = Project.from_dict(d).wells[0]
    b = Project.from_dict(workbook.from_excel(
        workbook.to_excel(d, str(tmp_path / "units.xlsx")))).wells[0]
    assert (a.x, a.y, a.radius) == (1000.0, 2000.0, pytest.approx(0.1))
    assert (b.x, b.y, b.radius) == (a.x, a.y, pytest.approx(a.radius))
    # the columns appear only when a well uses them
    import openpyxl

    head = [c.value for c in openpyxl.load_workbook(plain)["Wells"][1]]
    assert "coordinate_unit" not in head and "radius_unit" not in head


def test_a_csv_whose_cells_change_with_time_keeps_its_places(tmp_path):
    from containment.io import importers

    p = tmp_path / "sim.csv"
    p.write_text("x,y,time,dp,sg\n0,0,0,80,0.5\n100,0,0,0,0\n100,0,1,0,0\n200,0,1,0,0.2\n")
    sim = importers.load_grid_csv(str(p), dp_col="dp", plume_col="sg")
    assert list(sim.x) == [0.0, 100.0, 200.0]
    top = sim.dp_max()
    assert U.pressure_out(float(top[0, 0]), "psi") == pytest.approx(80.0)
    assert float(sim.plume_max()[0, 0]) == 0.5 and float(sim.plume_max()[0, 2]) == 0.2
    assert np.isfinite(top).all()
    assert any("not the same at every time" in s for s in sim.notes)


def test_names_are_text_on_the_interactive_map():
    pytest.importorskip("folium")
    from types import SimpleNamespace

    from shapely.geometry import box

    from containment import gis
    from containment.io.exporters import LocalCRS

    bad = "North <b>Test</b><script>alert(1)</script> ${1+2} {{ 6*7 }} `x`"
    res = delineate.AoRResult(aor=box(-900, -900, 900, 900), plume=box(-500, -500, 500, 500),
                              pressure_front=box(-900, -900, 900, 900), threshold_pressure=1e6,
                              plume_criterion=bad)
    ctx = gis.MapContext(LocalCRS(origin_lon=-97.0, origin_lat=30.0), note=bad)
    pen = corrective.ArtificialPenetration(bad, 0.0, 0.0, status=bad, total_depth=2000.0)
    pen.in_aor, pen.action, pen.action_reason, pen.history_note = True, "monitor", bad, bad
    plan = SimpleNamespace(wells=[pen], inside=[pen])
    html = gis.map_html(res, ctx, title=bad, penetrations=plan,
                        wells=[SimpleNamespace(name=bad, x=0.0, y=0.0, kind="injector")])
    assert "<script>alert(1)" not in html and "<b>Test</b>" not in html
    assert "North &lt;b&gt;Test" in html
    assert "${1+2}" not in html and "`x`" not in html and " 42 " not in html
    assert "&#123;&#123; 6*7 &#125;&#125;" in html


def test_a_tough2_table_still_loads_on_one_common_grid(tmp_path):
    from containment.io import importers

    p = tmp_path / "out.txt"
    p.write_text("TIME 0\nELEM X Y Z P SG\nA 0 0 0 100000 0.2\nB 100 0 0 300000 0.4\n"
                 "TIME 10\nELEM X Y Z P SG\nB 100 0 0 200000 0.5\nC 200 0 0 100000 0.1\n")
    sim = importers.load_tough_elem(str(p))
    assert list(sim.x) == [0.0, 100.0, 200.0] and sim.dp.shape == (2, 1, 3)
    assert sim.dp_max().tolist() == [[0.0, 200000.0, 0.0]]
    assert sim.plume_max().tolist() == [[0.2, 0.5, 0.1]]


def test_too_few_cells_to_contour_is_not_called_no_exceedance():
    f = np.array([[8e5, np.nan], [np.nan, 8e5]])
    r = delineate.delineate(np.array([0.0, 100.0]), np.array([0.0, 100.0]),
                            dp_field=f, threshold_pressure=3e5)
    text = " ".join(r.warnings)
    assert "no cell exceeds" not in text and "could not be drawn" in text


def test_a_dotted_shapefile_name_keeps_its_parts(tmp_path):
    pytest.importorskip("shapefile")
    import zipfile

    from shapely.geometry import box

    from containment.io import exporters

    res = delineate.AoRResult(aor=box(0, 0, 10, 10), plume=box(0, 0, 5, 5),
                              pressure_front=box(0, 0, 10, 10), threshold_pressure=1e5)
    with zipfile.ZipFile(exporters.to_shapefile(res, str(tmp_path / "survey.v2.zip"))) as z:
        assert sorted(z.namelist()) == ["survey.v2.dbf", "survey.v2.shp", "survey.v2.shx"]


def test_dissolution_leaves_no_phantom_residual_co2():
    grid, solver = _small_ve(cell=100.0, boundary="noflow", dissolution=1.0)
    wells = [VEWell(f"I{i}{j}", float(x), float(y), [(0.0, 0.05), (U.DAY, 0.0)])
             for i, x in enumerate(grid.xc) for j, y in enumerate(grid.yc)]
    res = solver.run(wells, U.DAY + YR, np.array([0.0, U.DAY, U.DAY + YR]), dt_max=YR)
    assert res.mass_balance_error < 1e-6
    assert float(np.abs(res.hmax[-1]).max()) < 1e-9 and float(res.h[-1].max()) < 1e-9


def test_a_restarted_well_ends_injection_at_its_last_stop():
    from containment.config import WellSpec

    def stop(*steps):
        return WellSpec(name="A", x=0, y=0, schedule=list(steps)).stop_time()

    assert stop((0.0, 3.0), (5.0, 0.0), (8.0, 3.0), (12.0, 0.0)) == 12.0
    assert stop((0.0, 3.0), (5.0, 0.0), (8.0, 3.0)) == 8.0
    assert stop((0.0, 3.0), (5.0, 0.0), (9.0, 0.0)) == 5.0


@pytest.mark.parametrize("well", [
    {"schedule": [{"year": 0, "rate": 1.0}, {"year": 5, "rate": 0.0},
                  {"year": 8, "rate": 1.0}]},
    {"start_date": "2030-01-01", "rate": 1.0},
])
def test_a_well_that_never_stops_injects_to_the_end_of_the_model(well):
    yaml = pytest.importorskip("yaml")
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "..", "examples", "epa_hypothetical_site.yaml"),
              encoding="utf-8") as fh:
        d = yaml.safe_load(fh)
    d["units"]["rate"] = "MMT/yr"
    d["wells"] = [{"name": "INJ-1", "x": 0, "y": 0, **well}]
    d["model"] = {**d["model"], "end_year": 30}
    d["model"].pop("output_years", None)
    p = Project.from_dict(d)
    assert p.injection_end() == pytest.approx(30 * YR)
    years = 27.0 if "schedule" in well else 30.0
    assert p.total_injected_mass() / 1e9 == pytest.approx(years, rel=1e-3)
    assert any("no final stop is given for INJ-1" in w for w in p.warnings)


def test_no_pisc_period_is_given_when_nothing_after_injection_was_modelled():
    r = pisc.PISCResult(
        times_years=np.array([0.0, 10.0, 20.0, 30.0]), plume_area_m2=np.full(4, 1e6),
        pressure_area_m2=np.zeros(4), max_dp=np.zeros(4), mean_dp_in_plume=np.zeros(4),
        injection_end_year=30.0, threshold_pressure=1e6)
    rec = r.recommended_timeframe()
    assert np.isnan(rec["recommended_years"]) and "EXTEND THE SIMULATION" in rec["verdict"]


# ==========================================================================
# a constant-pressure edge of the numerical model
# ==========================================================================
def _edge_project(half_mi, boundary="infinite", threshold=60, stop=10, years=(0, 2, 5, 10, 12, 20),
                  end=20, wells=(), engine="ve"):
    return Project.from_dict({
        "units": {"length": "ft", "rate": "MMT/yr"},
        "formation": {"injection_zone": {
            "top_depth": 6000, "thickness": 100, "porosity": 0.2, "permeability": 100,
            "temperature": 140, "initial_pressure": 2700, "salinity_ppm": 60000}},
        "wells": [{"name": "I", "x": 0, "y": 0, "rate": 1.0, "start_year": 0,
                   "stop_year": stop}, *wells],
        "threshold": {"override": threshold},
        "model": {"engine": engine, "end_year": end, "boundary": boundary,
                  "output_years": list(years),
                  "grid": {"cell_size": 1500, "half_width": half_mi * 5280,
                           "fine_half_width": 9000, "growth": 1.25}}})


def _edge_run(*args, **kw):
    return workflow.run(_edge_project(*args, **kw), run_uncertainty=False)


def test_an_infinite_project_does_not_depend_on_the_width_it_starts_from():
    # two very wide references with opposite edges bracket the unbounded answer
    held, closed = _edge_run(150, "constant_pressure"), _edge_run(150, "noflow")
    assert held.aor.area_sq_mi == pytest.approx(closed.aor.area_sq_mi, rel=1e-3)
    for half in (6, 24):
        r = _edge_run(half)
        assert r.aor.area_sq_mi == pytest.approx(held.aor.area_sq_mi, rel=0.01)
        assert r.aor.plume.area == pytest.approx(held.aor.plume.area, rel=0.01)
        assert r.analytical_checks["boundary_influence"]["verdict"] == workflow.EDGE_OK
        assert any("widened automatically" in w for w in r.warnings)


def test_a_model_that_is_wide_enough_keeps_its_grid():
    r = _edge_run(64)
    assert r.analytical_checks["domain_growth"]["far_field_mi"] == []
    assert not any("widened automatically" in w for w in r.warnings)


def test_wells_far_from_the_centre_widen_the_model_too():
    # four small fronts that no ray from the centre crosses at a high threshold
    more = [{"name": n, "x": x * 5280, "y": y * 5280, "rate": 1.0, "start_year": 0, "stop_year": 10}
            for n, x, y in (("N", 1, 9), ("S", -1, -9), ("E", 9, -1), ("W", -9, 1))]
    p = _edge_project(10, threshold=200, wells=more)
    p.wells = [w for w in p.wells if w.name != "I"]
    g = workflow._grid(p)
    assert workflow._far_field(p, g, U.pressure(200, "psi")).nx > g.nx


def test_a_constant_pressure_edge_stays_and_the_missing_aor_is_reported():
    near, wide = _edge_run(24, "constant_pressure"), _edge_run(150, "constant_pressure")
    c = near.analytical_checks["boundary_influence"]
    missing = 1 - near.aor.area_sq_mi / wide.aor.area_sq_mi
    assert near.analytical_checks["domain_growth"]["far_field_mi"] == []
    assert missing > 0.03                    # the edge really does cut the AoR
    assert c["estimated_aor_missing_fraction"] == pytest.approx(missing, rel=0.3)
    assert any("ENLARGE THE DOMAIN" in w for w in near.warnings)
    assert wide.analytical_checks["boundary_influence"]["verdict"] == workflow.EDGE_OK


def test_an_edge_that_shortens_pisc_is_reported():
    near = _edge_run(24, "constant_pressure", threshold=78)
    assert near.pisc.recommended_timeframe()["recommended_years"] == pytest.approx(10)
    c = near.analytical_checks["boundary_influence"]
    assert c["pisc_shortened_by_edge"] and "PISC period may be too short" in c["verdict"]
    r = _edge_run(24, threshold=78)          # widened: not below the threshold yet
    assert not np.isfinite(r.pisc.recommended_timeframe()["recommended_years"])


def test_a_front_past_a_fixed_edge_is_never_called_negligible():
    p = _edge_project(6, "constant_pressure", threshold=5)
    g = workflow._grid(p)
    ve = type("V", (), {"times": np.array([0.0, p.injection_end()]),
                        "dp": np.full((2, *g.shape), 1e6)})()
    ve.dp[0] = 0.0                           # above the threshold in every cell
    c = workflow._constant_edge_check(p, g, ve, np.zeros_like(ve.dp), U.pressure(5, "psi"))
    assert c["fraction_of_threshold"] > 1 and "past the model edge" in c["verdict"]


def test_a_closed_edge_is_still_judged_by_its_own_buildup():
    c = _edge_run(8, "noflow").analytical_checks["boundary_influence"]
    assert "estimated_aor_missing_fraction" not in c
    assert c["fraction_of_threshold"] > 0.05 and "ENLARGE THE DOMAIN" in c["verdict"]


def test_far_field_cells_leave_the_inner_grid_alone():
    g = workflow._grid(_edge_project(8))
    w = g.widened(80 * 1609.344)
    n = (w.nx - g.nx) // 2
    assert n > 0 and np.allclose(w.dxs[n:-n], g.dxs) and np.allclose(w.xc[n:-n], g.xc)
    assert 0.5 * w.dxs.sum() >= 80 * 1609.344 and g.widened(1.0) is g


@pytest.mark.parametrize("graded", [False, True])
def test_the_constant_pressure_edge_matches_the_analytical_box(graded):
    from containment.analytical.pressure import Boundary
    from containment.numerical import GridProperties, VESolver
    p = _edge_project(12, "constant_pressure", stop=20)
    g = workflow._grid(p) if graded else workflow.Grid(
        nx=61, ny=61, dx=600.0, dy=600.0, x0=-18300.0, y0=-18300.0)
    fs, iz = p.fluid_state(), p.injection_zone
    props = GridProperties(g, permeability=iz.permeability, porosity=iz.porosity,
                           thickness=iz.thickness)
    s = VESolver(props, rho_co2=fs.rho_co2, mu_co2=fs.mu_co2, rho_brine=fs.rho_brine,
                 mu_brine=fs.mu_brine, total_compressibility=p.total_compressibility(),
                 reference_pressure=iz.initial_pressure, relperm=p.relperm,
                 boundary="constant_pressure")
    ve = s.run(workflow._to_ve_wells(p), end_time=p.end_time, output_times=[0.0, p.end_time])
    m = workflow.replace(workflow._analytical_model(p), boundary=Boundary(
        kind="rectangle", xmin=g.xf[0], xmax=g.xf[-1], ymin=g.yf[0], ymax=g.yf[-1],
        sides=("constant_pressure",) * 4))
    X, Y = g.meshgrid()
    exact = m.delta_p(X, Y, p.end_time, workflow._to_analytical_wells(p))
    ring = np.hypot(X, Y) > 0.6 * g.xf[-1]   # away from the plume
    assert np.abs(ve.dp[-1] - exact)[ring].max() < (0.04 if graded else 0.01) * exact[ring].max()


def test_output_years_that_skip_the_end_of_injection_do_not_shrink_the_aor():
    asked = _edge_project(64, threshold=150, stop=9, years=(0, 2, 5, 12, 20))
    assert np.isclose(asked.output_times, 9 * 365.25 * 86400).sum() == 1
    a = workflow.run(asked, run_uncertainty=False)
    b = _edge_run(64, threshold=150, stop=9, years=(0, 2, 5, 9, 12, 20))
    assert a.aor.area_sq_mi == pytest.approx(b.aor.area_sq_mi, rel=1e-6)


def test_extraction_lowers_the_pressure_in_both_engines():
    e = {"name": "E", "kind": "extractor", "x": 15000, "y": 0, "rate": 10000,
         "start_year": 0, "stop_year": 10}
    for engine in ("ve", "analytical"):
        alone, managed = (_edge_run(64, engine=engine, wells=w).aor.area_sq_mi for w in ((), (e,)))
        assert managed < 0.9 * alone, engine


def test_a_peak_between_sampled_stages_still_widens_the_model():
    steps = [[k, 0.01 * (1 + k % 2)] for k in range(24)] + [[24, 1.0], [25, 0.01], [26, 0.0]]
    d = {"units": {"length": "ft", "rate": "MMT/yr"},
         "formation": {"injection_zone": {
             "top_depth": 6000, "thickness": 100, "porosity": 0.2, "permeability": 100,
             "temperature": 140, "initial_pressure": 2700, "salinity_ppm": 60000}},
         "wells": [{"name": "I", "x": 0, "y": 0,
                    "schedule": [{"year": y, "rate": q} for y, q in steps]}],
         "threshold": {"override": 200},
         "model": {"engine": "ve", "end_year": 30, "boundary": "infinite",
                   "grid": {"cell_size": 1500, "half_width": 3 * 5280,
                            "fine_half_width": 9000, "growth": 1.25}}}
    p = Project.from_dict(d)
    g = workflow._grid(p)
    th = U.pressure(200, "psi")
    assert workflow._far_field(p, g, th).nx > g.nx
    # and the one retry after a run always moves the edge
    assert workflow._far_field(p, g, U.pressure(1e5, "psi"), 2.5).nx > g.nx


def test_the_first_saved_time_below_the_threshold_is_checked():
    near = _edge_run(24, "constant_pressure", threshold=122, years=range(21))
    assert near.analytical_checks["boundary_influence"]["pisc_shortened_by_edge"]


def test_a_short_stage_keeps_its_own_output_time():
    p = _edge_project(24, stop=1 / 365.25)
    assert np.isclose(p.output_times, 86400.0).sum() == 1


def test_the_analytical_edge_is_at_the_half_width():
    b = workflow._analytical_model(_edge_project(6, "noflow", engine="analytical")).boundary
    assert b.xmax == pytest.approx(6 * 1609.344) and b.ymin == pytest.approx(-6 * 1609.344)


def test_boundary_names():
    for bad in (False, 0):
        with pytest.raises(ValueError, match="model.boundary"):
            _edge_project(8, bad)
    assert _edge_project(8, "closed").boundary == "noflow"
    assert _edge_project(8, "Constant-Pressure").boundary == "constant_pressure"
    with pytest.raises(ValueError, match="model.boundary"):
        _edge_project(8, "aquifer")


@pytest.mark.parametrize("threshold,depth", [({}, 6150), ({"datum": "top"}, 6000),
                                             ({"datum_depth": 6300}, 6300)])
def test_a_default_pressure_is_taken_at_the_threshold_datum(threshold, depth):
    p = Project.from_dict({
        "units": {"length": "ft"}, "threshold": threshold,
        "formation": {"injection_zone": {"top_depth": 6000, "base_depth": 6300, "thickness": 300,
                                         "porosity": 0.2, "permeability": 100}},
        "wells": [{"name": "I", "x": 0, "y": 0, "rate": 1, "start_year": 0, "stop_year": 5}]})
    assert p.threshold_depth == pytest.approx(depth * 0.3048, abs=0.01)
    psi = U.pressure_out(p.injection_zone.initial_pressure, "psi")
    assert 0.44 * depth < psi < 0.48 * depth
    assert any(f"{depth:,} ft, the threshold datum" in w for w in p.warnings)
