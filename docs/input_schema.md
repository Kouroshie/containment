# The project file

One YAML file describes a complete run. It is also the record 40 CFR 146.84(g)
asks you to keep for ten years, and the thing EPA Section 3.5 means by "all
necessary information for the UIC Program Director to evaluate the AoR
delineation results and replicate the computational modeling exercise".

Values are written in whatever units the permit uses. They are converted to SI
once, on the way in.

```python
from containment.config import Project
project = Project.from_yaml("my_site.yaml")
print(project.warnings)      # read these before you trust anything
```

---

## `project`

| key | type | notes |
|---|---|---|
| `name` | string | appears on every figure and in the report title |
| `operator` | string | optional |
| `permit` | string | optional |
| `datum` | string | **state it.** "ground surface, depths positive downward", "MSL", "KB". Threshold pressure is sensitive to the datum and the number is meaningless without it |
| `notes` | string | free text, carried into the report |
| `crs` | mapping | `{epsg: 32614}` for an exact transform (needs `pyproj`), or `{origin_lon: -99.9, origin_lat: 31.97}` for a local tangent-plane approximation. Usually unnecessary: give the wells `latitude`/`longitude` and the frame is built for you. Add `x_offset`/`y_offset` to **pin** the frame, which is required when one site is modelled as several projects (one per storage formation) whose polygons are combined later. **Foot-based CRSs are handled**: a Texas State Plane or BLM zone quoted in US survey feet (EPSG:32040, 32064, 2278 and friends) has its axis unit read from the CRS and converted, and `x_offset`/`y_offset` stay in that CRS's own units so a pinned frame reads like an easting off a plat |

---

## `units`

Defaults in **bold**.

| key | default | accepted |
|---|---|---|
| `length` | **ft** | m, km, ft, mi, in, cm, mm |
| `depth` | **ft** | same as length |
| `pressure` | **psi** | Pa, kPa, MPa, bar, psi, atm |
| `temperature` | **F** | C, F, K, R |
| `permeability` | **mD** | mD, D, uD, nD, m2 |
| `rate` | **MMT/yr** | any `mass/time`: MMT/yr, tonne/day, ton/day, kg/s |
| `brine_rate` | **bbl/day** | any `volume/time`: bbl/day, m3/day, ft3/day |
| `time` | **yr** | s, day, yr |
| `compressibility` | **1/psi** | 1/Pa, 1/psi, 1/bar, 1/MPa |

---

## `formation`

Three intervals. Depths are **positive downward** from the stated datum.

For a well completed in more than one formation, give `injection_zones` (a
list) instead of `injection_zone`. Each entry takes every key the singular
form does, plus a `name`, and may carry its own `confining_zone`; zones left
without one fall back to `formation.confining_zone`. List them shallowest
first.

```yaml
formation:
  injection_zones:
    - name: Frio A
      top_depth: 5200
      thickness: 180
      porosity: 0.20
      permeability: 220
      temperature: 140
      salinity_ppm: 70000
      initial_pressure: 2250
      confining_zone: {top_depth: 5000, base_depth: 5200}
    - name: Frio B
      top_depth: 6000
      thickness: 250
      porosity: 0.18
      permeability: 150
      temperature: 150
      salinity_ppm: 90000
      initial_pressure: 2600
      confining_zone: {top_depth: 5700, base_depth: 6000}
  usdw: {...}
```

Each zone is then modelled on its own grid, with CO2 properties evaluated at
its own pressure and temperature and a threshold pressure computed from its
own depth against the same USDW. The project AoR is the geometric **union** of
the zone AoRs, and the per-zone delineations are reported behind it. Nothing
is averaged across zones.

A single `injection_zones` entry is identical to the singular spelling.

Two project-wide settings can be given per zone, because multi-zone
applications usually state them zone by zone:

```yaml
    - name: Fleming 3
      top_depth: 5002
      ...
      threshold_override: 104.66      # psi; this zone's critical pressure
      relative_permeability: {sgr: 0.20}   # only the keys that differ
```

`threshold_override` replaces the threshold section for that zone only;
zones without one use `threshold:` (an override, or the method computed at the
zone's own depth and pressure). A zone's `relative_permeability` keys are laid
over the project's `relative_permeability`, so a zone states only what
differs. The Excel workbook carries both on the Injection zones sheet, as
`threshold_override` and `rp_swr`, `rp_sgr`, `rp_krw0`, `rp_krg0`, `rp_m`,
`rp_n`; the browser form's zone table has the threshold column.

This is what lets a staged project, where the same wells are recompleted from
one interval to the next, run as one project: list the intervals under
`injection_zones`, give each its own threshold, and list each well once per
interval with `zone:` and the years it injects there (see `wells`).

### `injection_zone`

| key | required | notes |
|---|---|---|
| `top_depth` | yes | |
| `thickness` | yes | **net**, not gross. This is the thickness available to CO2 |
| `base_depth` | no | supplies `thickness` if that is absent |
| `porosity` | yes | fraction |
| `permeability` | yes | horizontal |
| `temperature` | yes | |
| `salinity_ppm` | yes | or `salinity` with `salinity_unit` (ppm, wt%, molal, fraction) |
| `initial_pressure` | yes | measured, at the depth where the threshold is evaluated (`threshold.datum`, by default the mid-point of the zone). A pressure from the top of the zone with a mid-point datum makes the threshold too high and the AoR too small |
| `rock_compressibility` | no | default 4e-6 /psi. Added to the computed brine compressibility |
| `dip_degrees` | no | default 0 |
| `dip_azimuth` | no | compass direction the formation dips **towards**: 0 = north, 90 = east. CO2 migrates the opposite way |
| `anisotropy_kv_kh` | no | not used by the VE solver, which is vertically integrated |

### `confining_zone`

`top_depth` and `base_depth`. Used by the corrective-action screen to decide
which penetrations reach the confining zone, and to decide whether a recorded
plug sits across it. If omitted, the screen assumes a 100 ft interval directly
above the injection zone and says so.

### `usdw`

The **lowermost** USDW, which is the one the threshold pressure is measured
against.

| key | required | notes |
|---|---|---|
| `base_depth` | yes | |
| `initial_pressure` | strongly recommended | if absent, hydrostatic at 0.433 psi/ft is assumed and the fact is recorded as a warning |
| `temperature` | no | default 70 degF |
| `salinity_ppm` | no | default 500 ppm |

---

## `relative_permeability`

```yaml
relative_permeability:
  model: brooks_corey     # or van_genuchten
  swr: 0.35               # residual brine
  sgr: 0.20               # residual (trapped) CO2
  krw0: 1.0
  krg0: 0.30
  m: 3.0                  # brine exponent
  n: 3.0                  # CO2 exponent
```

For van Genuchten: `swr`, `sgr`, `lambda`, `krg0`.

`sgr` is the single most consequential number for post-injection behaviour: it
sets how much CO2 is left behind as the plume migrates, and therefore whether
migration ever stops. `krg0` and the exponents set the mobility ratio, which
sets how far ahead of a volume balance the plume nose runs.

Literature ranges (EASiTool user manual, Table): `swr` 0.2-0.6, `sgr`
0.1-0.35, exponents 1.5-4.0, `krg0` 0.1-0.6.

---

## `threshold`

```yaml
threshold:
  method: auto           # auto | method1 | method2 | method2b | mud_column
  mud_weight_ppg: 9.0
  gel_strength: 10       # in the project pressure unit
  mud_datum_depth: 6000  # optional; defaults to the injection-zone mid-depth
  datum: top             # where dP_c is evaluated: `top` or a depth below
  datum_depth: 5862      # optional explicit depth, overrides `datum`
  override: 313          # optional; skips all methods and uses this dP_c
```

**`datum` is not cosmetic.** The threshold pressure is evaluated at a depth,
and the default here is the mid-point of the injection zone. Many published
applications quote it at the **top** of the injection zone instead, which is
where the topmost perforation and the shallowest conduit connection are.
Moving the datum across a 313 ft interval changes `dP_c` by the weight of
157 ft of brine; on one published Texas site that is 714 psi at the top
versus 790 psi at mid-perforation, a 10 % difference in the number that sets
the whole pressure front. Set it explicitly and say which you used.

With stacked injection zones, `datum: top` (and the mid-point default) are
applied zone by zone: each zone's threshold is evaluated at its own top or
mid-point, exactly as if that zone were run alone. A fixed `datum_depth` is
used for every zone as given, and the run warns about it.

`auto` runs every method and selects the smallest `dP_c` that is applicable to
the site's pressure regime, which gives the largest pressure front and the
most protective AoR. All methods appear in the report regardless.

`override` records itself as "supplied directly and not derived" so it cannot
pass unnoticed.

---

## `wells`

Wells take **either** local `x`/`y` **or** `latitude`/`longitude`. Latitude and
longitude is the better path: the local frame is built around the well field
automatically, the UTM zone is chosen for you, and the GIS map becomes
available without you computing anything.

Schedules may be written in **calendar dates** instead of years:

```yaml
project:
  start_date: 2027-04-01      # model time is measured from here
wells:
  - {name: INJ-1, x: 0, y: 0, rate: 0.7, max_bhp: 3200,
     start_date: 2027-04-01, stop_date: 2042-04-01}
```

With a start date in play, results carry real dates as well as model years:
the AoR re-evaluation table gains a `date` column and the well-pressure check
reports the date of peak pressure. Omit `project.start_date` and the earliest
well date is used. Omit dates entirely and `start_year`/`stop_year` behave as
they always have, with results left undated.

`max_bhp` gives a well a pressure limit. Every run then reports the highest
bottomhole pressure the model demanded of that well, with a pass or an
`EXCEEDS LIMIT` verdict and a warning, because an AoR computed from a rate
that cannot be injected is not that project's AoR.

Add `zone:` to send a completion's whole rate to one named injection zone of
a stacked project. A well with no `zone` is treated as commingled and its rate
is split between zones in proportion to flow capacity `k*h`, which is
recorded in the result and flagged as an assumption. To use a measured zonal
allocation, give one well row per zone with the same name and coordinates,
each naming its zone and carrying its own rate:

```yaml
wells:
  - {name: INJ-1, latitude: 31.9686, longitude: -99.9018, zone: Frio A,
     rate: 0.6, start_year: 0, stop_year: 20}
  - {name: INJ-1, latitude: 31.9686, longitude: -99.9018, zone: Frio B,
     rate: 0.4, start_year: 0, stop_year: 20}
```

```yaml
wells:
  # the recommended form
  - name: INJ-0
    latitude: 31.9686
    longitude: -99.9018
    rate: 1.0
    start_year: 0
    stop_year: 20

  # local coordinates still work
  - name: INJ-1
    x: 0                  # in units.length, from an arbitrary project origin
    y: 0
    kind: injector        # injector | extractor
    rate: 1.0             # in units.rate
    start_year: 0
    stop_year: 20
    radius: 0.33          # ft
    max_bhp: 4200         # optional, psi
    # staged completion (optional): the stage's rate goes into a thin interval
    # modelled as its own isolated layer of the zone; see the README
    interval: stage 1     # optional name shared by wells in the same stage
    open_top_depth: 7300  # optional, in units.depth
    open_thickness: 90    # net thickness open in this stage, in units.length

  # a stepped schedule instead of start/stop:
  - name: INJ-2
    x: 4000
    y: 0
    schedule:
      - {year: 0,  rate: 0.4}
      - {year: 5,  rate: 1.2}
      - {year: 18, rate: 0.6}
      - {year: 25, rate: 0.0}   # always end with a zero rate

  # brine extraction for pressure management
  - name: EXT-1
    x: 2000
    y: 3000
    kind: extractor
    rate: 12000           # in units.brine_rate, positive
    start_year: 2
    stop_year: 20
```

Rates are held constant until the next entry. A rate of 0 shuts the well in.
The VE solver lands a timestep exactly on every rate change.

---

## `model`

```yaml
model:
  engine: ve                 # ve | analytical
  boundary: infinite         # infinite | constant_pressure | noflow
  end_year: 130
  output_years: [0, 1, 2, 5, 10, 20, 30, 50, 80, 130]   # optional
  aor_reevaluation_years: 5  # 40 CFR 146.84(e) cadence; the AoR is also
                             # delineated at each of these dates
  grid:
    cell_size: 400           # the fine cell
    fine_half_width: 6000    # extent of the fine cells around the well field
    half_width: 40000        # total domain half-width -> telescoping grid
    growth: 1.14             # geometric growth factor outside the fine region
    # or, for a uniform grid:
    nx: 161
    ny: 161
```

**engine**

* `ve` - the vertical-equilibrium numerical solver. Handles dip, structure,
  heterogeneity, faults, residual trapping and post-injection migration. Use
  this unless you have a reason not to.
* `analytical` - superposition of line sources plus radial Buckley-Leverett
  plumes. Seconds instead of tens of seconds, homogeneous and horizontal, and
  it stops at the end of injection. Use it for screening, for Monte Carlo, and
  as a cross-check.

**boundary**

* `infinite` - infinite-acting, the choice for a laterally extensive formation.
  The VE engine needs a finite grid, so it adds coarse far-field cells until
  its constant-pressure edge is too far away to drain the pressure front. Your
  `half_width` is then a minimum; the run reports the width it used. The width
  is chosen for the pressure front. In checks with a still wider model the CO2
  plume area moved by up to 2 % and the PISC year by several years with no
  trend, so do not rely on one PISC year.
* `constant_pressure` - the original pressure held at `half_width`. Use it only
  for a real pressure support at that distance. **An edge that is too close
  makes the AoR and the PISC period too small**, and the run warns about it.
  The VE engine still moves this edge out when the plume or the pressure front
  reaches it, and reports that too.
* `noflow` - a genuinely closed compartment. **Pressure never dissipates in a
  closed box**, so the post-injection pressure front never shrinks and the
  PISC analysis will say so. Use it only if the reservoir really is
  compartmentalised.

**grid** - giving `half_width` switches on a telescoping grid: `cell_size`
cells over `+/- fine_half_width`, growing by `growth` out to `half_width`.
With `boundary: infinite` coarser cells are added outside that when the
pressure front needs them; the fine cells do not change.
Without it you get a uniform `nx` by `ny` grid. If neither is given, the
domain is sized automatically from the estimated pressure radius.

**output_years** - the start, stop and rate changes of the wells are always
added to your list, because the pressure front is largest there. If omitted, the toolkit builds a schedule that is dense
during injection, lands on every rate change, and spaces logarithmically
afterwards. Post-injection points spaced more than about five years apart make
migration rates long-interval averages, and you will be told so.

---

## `plume`

```yaml
plume:
  cutoff: 0.01
  criterion: "column-averaged CO2 saturation >= 0.01"
```

`cutoff` is applied to the column-averaged CO2 saturation from the VE solver.
`criterion` is free text that travels with the AoR polygon into the GeoJSON,
the KML and the report, because a plume outline without its cutoff is not a
statement about anything.

Common operator choices are 0.01 to 0.05. A tighter cutoff pulls the outline
in; the sensitivity is usually modest in the body of the plume and large at
the tapering nose, which is exactly where an AoR boundary sits.

---

## `penetrations`

```yaml
penetrations:
  csv: legacy_wells.csv
  coordinate_unit: ft
```

The path is read by the command line and by projects on your own machine. A YAML
file uploaded to the browser app cannot open a file by its path: upload the list
on the Corrective action page, or use the Excel workbook, which carries it.

CSV columns, all optional except `name`, `x`, `y`:

| column | notes |
|---|---|
| `name`, `api` | identifiers |
| `x`, `y` | in `coordinate_unit`, same origin as the project wells |
| `latitude`, `longitude` | decimal degrees, used in preference to `x`/`y` when the project is georeferenced. This is how well lists arrive from RRC, TWDB and commercial databases |
| `type` / `kind` | oil, gas, injection, water, dry hole, mine |
| `status` | active, shut-in, plugged, abandoned, unknown |
| `total_depth` | in `coordinate_unit`. **Missing depth is flagged**: 40 CFR 146.84(c)(2) requires it |
| `year_drilled`, `year_abandoned` | pre-1952 abandonment routes to field testing; abandonment year also drives the Texas well-history note (1967 RRC Rule 14, 1919), and a pre-1930 drilling year with no depth notes a probably shallow well |
| `plug_depths` | cement plug **tops**, semicolon separated, e.g. `500;5800;6400` |
| `plug_bases` | plug bases in the same order, optional; needed to credit a plug that starts above the confining zone |
| `plug_material` | cement, mechanical, bridge plug, mud, unknown |
| `cased` | true/false. Uncased holes get a Texas closure note by longitude (east of 99 W probably closed, west of it open) |
| `records_complete` | true/false. **Blank means unknown, which routes to field testing** |
| `mit_passed` | true/false |
| `notes` | free text |

---

## `faults`

```yaml
faults:
  - name: Fault A
    multiplier: 0.0          # 0 = sealing, 1 = open, anything between = partly sealing
    latlon:                  # decimal degrees, when the project is georeferenced
      - [28.799, -95.828]
      - [28.858, -95.720]
  - name: growth fault B
    multiplier: 0.05
    points:                  # or in units.length from the project origin
      - [-33000, -39000]
      - [ 33000,  21000]
```

Every grid face the trace crosses gets `multiplier` as a transmissibility
multiplier. A fault that holds is often the thing that **sets** the AoR
boundary on one side rather than merely perturbing it -- several Gulf Coast
applications say exactly that -- so a model with no way to express one will
over-predict in that direction and there will be nothing in the output to
suggest why. Give the trace enough length to cross the whole domain; a trace
that stops inside it lets the plume and the pressure front walk around the end,
which is a real behaviour but rarely the one intended.

Faults apply to the VE engine only. The analytical engine is homogeneous by
construction and ignores them; when both are run, the cross-check will
disagree, and that disagreement is the point.

---

## `uncertainty`

```yaml
uncertainty:
  enabled: true
  realisations: 200
  spread: 0.5      # fractional half-range; 0.5 means permeability varies by ~2x either way
  seed: 0
```

Runs a tornado and a Latin-hypercube Monte Carlo on the fast analytical
engine, producing percentiles of AoR area, rank correlations, and a
probabilistic AoR (P10/P50/P90 boundaries). Re-run the two or three most
influential cases through the VE engine to confirm.

In the browser app, loading a project file or shipped example with
`enabled: true` ticks 'run uncertainty analysis' and sets the realisations
from the file, and the run uses the file's `spread` and `seed`. The Coastal
Bend Storage Hub example (`showcase_full.yaml`) has it on, so that one
project exercises the tornado, the Monte Carlo and the probabilistic AoR.

---

## The Excel workbook

Everything below can be held in one workbook instead of a YAML file, which is
usually the faster way to get a team started:

```python
from containment.config import Project
from containment.io import workbook

workbook.to_excel(Project.from_yaml("project.yaml"), "project.xlsx")
project = Project.from_excel("project.xlsx")     # or Project.load(...)
```

```bash
containment run project.xlsx        # the CLI takes either format
```

One sheet per part of the project: Project, Units, Injection zones (one row per
zone, each with its own confining interval), USDW, Relative permeability,
Threshold, Model, Plume, Wells, Faults, Penetrations and Uncertainty. The
penetration list travels inside the workbook rather than as a separate CSV, and
is written back out beside it when the workbook is read.

Numbers keep the units declared on the Units sheet. Nothing is converted on the
way in or out, so changing a unit there changes how every number on the other
sheets is read.

The cells to fill in are shaded yellow. Each key/value sheet (Project, Units,
USDW, Offshore, Relative permeability, Threshold, Model, Plume, Uncertainty) has
the columns `key`, then the shipped value (`example value` in the template the
app offers, `value in this project` in an export), then an empty `your value`
column, then the typical range and the reason. Containment reads `your value`
where it is filled and the value beside it where it is blank. When that value is
an example, the run adds one warning per sheet saying how many example values it
used, so nothing from the example slips into a run unnoticed. The table sheets
(Injection zones, Wells, Faults, Penetrations) are one row per item and are
edited in place, with 40 shaded blank rows below for added items. A workbook
written before the `your value` column existed still loads as key, value.

The Uncertainty sheet always lists `enabled`, `realisations`, `spread` and
`seed`, filled with off, 120, 0.5 and 42 when the project has no uncertainty
section. `enabled` takes TRUE or FALSE, or yes or no typed as text.

## Validation on load

`Project.from_dict` checks and reports, without stopping:

* no wells, or no injector;
* the injection zone not below the lowermost USDW (a datum or sign error);
* confining zone overlapping the injection zone;
* missing injection-zone or USDW initial pressure;
* missing or non-positive net thickness;
* porosity outside (0, 1);
* a VE domain smaller than 5 miles across;
* a closed no-flow domain used for a run longer than 30 years.

Read `project.warnings` before trusting a result. The CLI and the app print
them; the report puts them at the top.
