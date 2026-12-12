# Equalyzer

Equalyzer is a QGIS Python plugin that splits selected polygon features into parts of a given target area, or into a requested number of equal-area parts, using straight cuts that are strictly parallel to a direction line you draw.

Version 1.6.1 improves the handling of holes, multipart features and rounding at the requested area. It keeps straight, parallel cuts throughout the search. See the [bullet-point changelog](CHANGELOG.md).

> **Experimental release.** Tested with native QGIS 3.40.6 on Debian under WSL and with Shapely on Windows. The Windows QGIS desktop application remains unverified. See [Tests](#tests).
> The user interface is currently in Hungarian; a detailed Hungarian guide is in [`README_HU.txt`](README_HU.txt).

## Requirements

- QGIS 3.16 or newer (metadata allows loading up to 4.99)
- A polygon or multipolygon vector layer in a **projected** CRS
- 2D polygons with straight segments (Z/M and curved geometries are not silently converted)

No extra Python packages are needed to use the plugin.

## Installation

1. Download `Equalyzer_1.6.1.zip` from the [latest release](https://github.com/danzig666/Equalyzer/releases/latest).
2. In QGIS: **Plugins → Manage and Install Plugins… → Install from ZIP**, pick the zip (no need to unpack it).
3. Restart QGIS after upgrading so the new Python modules are loaded instead of the old ones.

## Usage

1. Select one or more polygon features on the source layer.
2. Start one of the two tools from the plugin menu or toolbar:
   - **Split by target area** – full parts of the given area plus a remainder.
   - **Split into N equal parts** – exactly N connected, equal-area parts per feature.
3. Click two points on the map to draw the direction line. All new cut edges are parallel to it.
4. Optionally pick a preferred starting side.
5. Set the target area or the number of parts, and optionally the search thoroughness (1–5, default 3).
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

### Validation

Full parts are checked against the requested area, or the feature area divided by the requested count. Rounding differences can be shared across the working cuts without changing the reported target. A total within tolerance of a single target counts as one full part.

Web Mercator (EPSG:3857) can significantly distort planar area. For parcel measurements, export the source to a suitable local or equal-area CRS. Changing only the map display leaves the measured source area unchanged.

Each result is checked for part count, validity, connectivity and area of every part, full coverage, no overhang or overlap, preservation of the original exterior/interior boundaries, parallelism of new edges, and unchanged number of islands and holes.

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
| `target_val` | Target area for the part |
| `delta_val` | Difference from the target |
| `part_method` | `parallel`, `parallel_local` or `unchanged` |
| `remainder` | True for remainder parts in area mode |

## Tests

`tests/reports` contains logs of the test runs. The QGIS-free regression suites run the production engine with Shapely/GEOS geometries (Shapely is only needed for these):

```bash
python -m Equalyzer.tests.test_regression
python -m Equalyzer.tests.test_branches
python -m Equalyzer.tests.test_precision
```

Native QGIS smoke test, from the QGIS Python console:

```python
from Equalyzer.tests.qgis_smoke_test import run
run(iface)
```

The smoke test restores saved plugin and project settings and does not write to source layers. It includes 144 synthetic requests in EPSG 23700, 32634, 3035, 3857, 32118 and 2263, including expected rejections. It also checks two geographic source CRSs and five small translations of a rotated polygon. The [fixture guide](tests/data/README.md) describes the cases.

## License

See [LICENSE](LICENSE).
