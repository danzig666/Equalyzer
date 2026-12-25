# Equalyzer

Equalyzer is a QGIS Python plugin that splits selected polygon features into parts of a given target area, or into a requested number of equal-area parts, using straight cuts that are strictly parallel to a direction line you draw.

![Equalyzer splits a forked 12,000 m² parcel into six connected 2,000 m² parts using parallel cuts](docs/split.gif)

The animation shows how a cut can stop at the edge of one arm. All five cuts follow the same direction, and each of the six parts stays connected.

**Version 1.6.6** · [Download the QGIS plugin](https://github.com/danzig666/Equalyzer/releases/download/v1.6.6/Equalyzer_1.6.6.zip) · [Changelog](CHANGELOG.md)

**Tested on Windows with QGIS Desktop 4.4.0 (Auckland).** Both splitting tools passed automated desktop checks in English and Hungarian QGIS. See [Tests](#tests) for coverage and results.

**Language** — Equalyzer uses Hungarian when the QGIS interface is Hungarian and English for all other interface languages. Restart QGIS after changing its language. QGIS controls regional number formatting and unit labels. See the [Hungarian guide](README_HU.txt).

## One parcel, two ways to split it

Both examples use the same 9,600 m² parcel in EPSG:23700 and a horizontal direction line. The parcel narrows toward the top, so the upper strips need more height to reach the same area.

| Choose a count of 4 | Choose a target of 2,000 m² |
|---|---|
| ![Four 2,400 square metre parts](docs/count-map.png) | ![Four 2,000 square metre parts and a gold 1,600 square metre remainder](docs/area-map.png) |
| Four equal parts of 2,400 m². | Four full parts and one 1,600 m² remainder in gold. |

The diagrams use the computed boundaries. The screenshots below show the English Equalyzer dialogs captured directly in QGIS Desktop (count: 4.4.0 on Windows, target area: 4.4.1 on Linux). Select a row to highlight its part on the map. Resize the dialog to see more rows or hover over a numeric cell for the unrounded value.

The table normally shows two decimals. A difference of `≈0.00` is nonzero but rounds to zero. Tiny areas stay visible, and the target field accepts up to eight decimal places. Display rounding does not affect calculations or the output layer.

| Equal parts preview | Target area preview |
|---|---|
| [![Count preview with the second of four rows highlighted](docs/count.png)](docs/count.png) | [![Area preview showing the fifth part as the remainder](docs/area.png)](docs/area.png) |

## Requirements

- QGIS 3.16–4.99 is the loading range declared in the plugin metadata. See [Tests](#tests) for the versions tested.
- A polygon or multipolygon vector layer in a **projected** CRS
- 2D polygons with straight segments (Z/M and curved geometries are not silently converted)

No extra Python packages are needed to use the plugin.

## Installation

1. Download `Equalyzer_1.6.6.zip` from the [latest release](https://github.com/danzig666/Equalyzer/releases/latest).
2. In QGIS: **Plugins → Manage and Install Plugins… → Install from ZIP**, pick the zip (no need to unpack it).
3. Restart QGIS after upgrading so the new Python modules are loaded instead of the old ones.

## Usage

1. Select one or more polygon features on the source layer.
2. Start one of the two tools from the plugin menu or toolbar:
   - **Split by target area** – full parts of the given area plus a remainder.
   - **Split into N equal parts** – exactly N connected, equal-area parts per feature.
3. Click two points on the map to draw the direction line. All new cut edges are parallel to it.
4. Optionally pick a preferred starting side.
5. Set the target area or the number of parts, and optionally the search thoroughness (1–5, default 3). In target area mode you can also set the smallest remainder to keep.
6. Use **Preview** to inspect the result. Clicking a row (or moving with the arrow keys) in the result table highlights that part on the map.
7. **Apply** writes the validated parts to a new temporary layer. Save it (e.g. to GeoPackage) to keep it. The source layer is never modified.

A long computation can be stopped with the cancel button.

## How splitting works

- **Parallel cuts first.** The fast full-width parallel split is tried first. If it cannot produce valid connected parts, local branch handling starts automatically – no extra option and no manual branch selection needed.
- **Local branch cuts.** A local cut crosses only the chosen branch and may end at that branch's existing boundary instead of cutting through other branches. The engine follows the topological events between projected vertices; it does not rasterize or merge approximate cells.
- **Branch corridors and holes.** Pieces between two parallel cuts in a monotone branch corridor can be separated, which also allows splitting shapes that wrap around interior holes.
- **Grouped cuts.** When two regions meet along multiple segments around a hole, the solver can cut those segments together and keep other arms attached. It also tries bands between two full cuts to isolate multiple side corridors at once.
- **Bounded backtracking.** Alternative branches and cut orders are searched, and the *complete* final partition is validated, not just the next part. Higher thoroughness widens the search; it never loosens the accepted accuracy.

### Fixed rules

- Every new edge is a straight line parallel to the direction line (in source-layer coordinates). There are no alternate angles, stepped connectors or artificial corridors. The starting side is only a preference.
- Area is **planar only**: `QgsGeometry.area()` in the source layer's coordinate units squared (m² for metric CRSs, ft² for foot-based ones). Project ellipsoid, area units and map CRS have no effect. Geographic (degree-based) layers must first be exported to a suitable projected CRS – changing the map CRS is not enough.
- **Count mode:** exactly N connected, equal-area parts per selected feature.
- **Area mode:** full target-area parts plus at most one remainder per originally connected input polygon (separate islands may get their own remainder). Remainders are listed after the parts of their component. If the area divides exactly, there is no remainder.
- **Smallest remainder** (area mode, off by default): a remainder below this area is shared equally among the parts of its polygon, so each part gets slightly more than the target. For example, a 10,000.03 m² parcel with a 2,500 m² target and a 1 m² limit gives four parts of 2,500.0075 m² instead of four full parts and a 0.3 mm wide strip. A polygon smaller than one target area always stays whole.

### Validation

Full parts are checked against the requested area, or the feature area divided by the requested count. Rounding differences can be shared across the working cuts without changing the reported target. A total within tolerance of a single target counts as one full part.

Web Mercator (EPSG:3857) can significantly distort planar area. For parcel measurements, export the source to a suitable local or equal-area CRS. Changing only the map display leaves the measured source area unchanged.

Each result is checked for part count, validity, connectivity and area of every part, full coverage, no overhang or overlap, preservation of the original exterior/interior boundaries, parallelism of new edges, and unchanged number of islands and holes. A part does not count as connected if a cut left its sides joined only by a strip thinner than 1 mm. Narrow necks of the source polygon itself are accepted.

The relative area tolerance is 1e-7, with a small absolute rounding tolerance for tiny areas. Shared cut nodes are conformed numerically within a strict, scale-derived bound (original vertices are protected; no grid snapping or buffering). Audit values are stored in the output layer's custom properties.

If no valid partition is found, no partial or invalid output is produced and the cut direction is never changed. Running out of search budget is reported separately from a genuinely failed search – try thoroughness 4 or 5. Note that a given direction, target and connectivity requirement can be genuinely impossible to satisfy.

Limits: at most 10,000 parts per polygon and 50,000 per operation. Preview and table show the first 1,000 parts; validation and Apply handle all of them.

## Output layer

The output keeps the source attributes and adds these diagnostic fields (renamed with a suffix if they collide with existing names):

| Field | Meaning |
|---|---|
| `source_fid` | Feature ID of the source polygon |
| `part_id` | Global part number |
| `source_part` | Part index within the source feature |
| `component_id` | Connected component of the source feature |
| `area_val` / `area_txt` | Planar area (numeric / label with unit) |
| `target_val` | Target area for the part, including its share of a small remainder |
| `delta_val` | Difference from the target |
| `part_method` | `parallel`, `parallel_local` or `unchanged` |
| `remainder` | True for remainder parts in area mode |

## Tests

For 1.6.6, [all 36 native tests passed](tests/reports/qgis_4_4_1_linux_1_6_6.txt) in **QGIS Desktop 4.4.1 on Linux** with the English and Hungarian interfaces. The current suite of 37 native tests also passed on **Windows** with the Python environment of QGIS 4.4.1 and on **QGIS 3.44.17** on Linux, both without a visible window. On Windows the plugin was also loaded and unloaded in QGIS Desktop 4.4.1.

For 1.6.5, [desktop layout checks](tests/reports/layout_1_6_5.txt) cover compact, default and expanded dialogs in English and Hungarian QGIS, including a 32-part preview.

For 1.6.4 on **QGIS Desktop 4.4.0 for Windows**, [all 31 native tests passed](tests/reports/languages_1_6_4.txt) in English, Hungarian and German with no skips. German QGIS exercised the English fallback. The [Windows test report](tests/reports/qgis_4_4_windows.txt) includes two additional checks that used the toolbar, drew the direction line on the map, highlighted a preview row and clicked **Apply**.

| Mode | Source CRS | Result |
|---|---|---|
| Equal parts | EPSG:23700 (EOV) | Four parts of 2,400 m² each |
| Target area | EPSG:2263 (New York Long Island, US survey feet) | Four full parts and one remainder |

In both checks the output matched the preview. The source layer's geometry and attributes stayed unchanged.

QGIS localizes unit labels. The test bundled in the 1.6.2 ZIP expects `ft²` and can report a failure for the Hungarian label `láb²`. The current test checks the CRS unit and its localized label. The area calculations are unchanged.

Earlier runs covered [native QGIS 3.40.6 on Debian under WSL](tests/reports/native_qgis_log.txt) and [Shapely/GEOS on Windows](tests/reports/release_verification.json). Only the QGIS-free regression suites require Shapely. Run them from the parent of the `Equalyzer` directory.

```bash
python -m Equalyzer.tests.test_regression
python -m Equalyzer.tests.test_branches
python -m Equalyzer.tests.test_precision
```

To run the native suite, enter these commands in the QGIS Python console.

```python
from Equalyzer.tests.qgis_smoke_test import run
run(iface)
```

The suite restores saved plugin and project settings and leaves source layers untouched. The [144 synthetic requests](tests/data/README.md) cover EPSG:23700, 32634, 3035, 3857, 32118 and 2263. Of these, 132 produced the expected partitions and 12 were correctly rejected. The suite also checks rejection of geographic sources (EPSG:4326 and 4258) and repeats a rotated polygon cut after five small translations.

## License

See [LICENSE](LICENSE).
