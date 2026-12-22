"""Equalyzer: validated, parallel-only planar polygon partitioning.

This module deliberately has no Qt/QGIS imports. Production uses QgisBackend;
regression tests can run the *same algorithm* against a GEOS test backend.

Contract: a successful result contains every input polygonal footprint exactly
once, within documented floating-point tolerances. Count mode has exactly N
connected parts per source feature. Area mode has full target-sized parts and
one remainder per disconnected input component. Never discard a small polygon,
keep only the largest component, or substitute a different requested count.

Every cut is straight and parallel to the user-drawn direction in the source
CRS. There is no alternate-angle path or setting. An unsuccessful constrained
partition raises an error instead of silently changing the requested direction.
"""
from .i18n import tr
from dataclasses import dataclass, field, replace
from typing import Any, Callable, List, Optional, Tuple
import math
import time

VERSION = "1.6.5"
MAX_PARTS = 10000
MAX_TOTAL_PARTS = 50000
RELATIVE_AREA_TOLERANCE = 1e-7
MIN_NECK_METRES = 1e-3
SMALL_REMAINDER_SQUARE_METRES = 1.0


class SplitError(ValueError):
    """A request could not be completed without violating the contract."""


class SplitCancelled(Exception):
    pass


class _NoCut(Exception):
    pass


@dataclass
class InputFeature:
    source_id: int
    geometry: Any
    attributes: tuple = ()


@dataclass
class SplitOptions:
    mode: str
    value: float
    direction: Tuple[Tuple[float, float], Tuple[float, float]]
    start_point: Optional[Tuple[float, float]] = None
    precision: int = 3
    repair_invalid: bool = True


@dataclass
class Part:
    source_id: int
    source_index: int
    component: int
    part_index: int
    geometry: Any
    area: float
    target_area: float
    is_remainder: bool
    method: str
    attributes: tuple = ()

    @property
    def area_error(self):
        return self.area - self.target_area


@dataclass
class SplitResult:
    parts: List[Part] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    audits: List[dict] = field(default_factory=list)
    statistics: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Axis:
    """Local Cartesian projection; never used as a CRS for measuring area."""
    cx: float
    cy: float
    ux: float
    uy: float
    vx: float
    vy: float

    def project(self, point):
        x, y = point[0] - self.cx, point[1] - self.cy
        return x * self.ux + y * self.uy, x * self.vx + y * self.vy

    def point(self, x, y):
        return (self.cx + x * self.ux + y * self.vx,
                self.cy + x * self.uy + y * self.vy)


def area_tolerance(target, absolute_floor=1e-7):
    """Default: 0.00001% relative; a bounded roundoff floor for tiny areas."""
    target = abs(float(target))
    return max(target * RELATIVE_AREA_TOLERANCE,
               min(abs(absolute_floor), target * 1e-5))


def target_areas(total, target, absolute_floor=1e-7, min_remainder=0.0):
    """Working cut areas. Full parts are audited against the original request.

    A remainder below min_remainder is shared equally among the full parts. They
    are then audited against that common, slightly larger area.
    """
    if not (math.isfinite(total) and math.isfinite(target)) or total <= 0 or target <= 0:
        raise SplitError(tr("Total area and target area must be positive finite numbers."))
    tol = area_tolerance(target, absolute_floor)
    if target >= total:
        return [(total, target - total > tol)]
    ratio = total / target
    if not math.isfinite(ratio) or ratio > MAX_PARTS + 1:
        raise SplitError(tr("Target area too small. A polygon can have at most 10,000 parts."))
    full = int(math.floor(ratio))
    remainder = total - full * target
    if target - remainder <= tol and full + 1 <= MAX_PARTS:
        # E.g. floating-point representation of 0.3 / 0.1.
        full += 1
        remainder = total - full * target
    if tol < remainder < min_remainder:
        return [(total / full, False)] * full
    count = full + (1 if remainder > tol else 0)
    if count > MAX_PARTS:
        raise SplitError(tr("The split would produce more than 10,000 parts."))
    targets = [(target, False)] * full
    if remainder > tol:
        targets.append((remainder, True))
    elif targets and remainder:
        # Share the discrepancy, leaving headroom for roundoff on every cut.
        targets = [(total / full, False)] * full
    return targets


class SplitEngine:
    """Backend requirements are implemented in qgis_backend.py.

    All areas handled by this engine are planar areas in source-coordinate units squared.
    All input/output coordinates remain in the source CRS. Cut search uses
    dot products in a local frame, not rotated geometries passed to a CRS-aware
    area calculator.
    """
    def __init__(self, backend, options, cancelled=None, progress=None):
        self.b = backend
        self.o = options
        self.cancelled = cancelled or (lambda: False)
        self.progress = progress or (lambda value: None)
        self.calls = 0
        self.searches = 0
        self._progress_value = 0.0
        self._done = 0
        self._expected = 1
        self._preferred = self._validate_options()
        self._floor = getattr(backend, "area_floor", 1e-7)
        self._neck = getattr(backend, "neck_width", MIN_NECK_METRES)
        self._neck_source = None
        self._small_remainder = getattr(backend, "small_remainder", SMALL_REMAINDER_SQUARE_METRES)
        self._search_limit = 0
        self._search_guard = None
        self.branch_statistics = {}
        self.branch_components = 0

    def _validate_options(self):
        o = self.o
        if o.mode not in ("area", "count"):
            raise SplitError(tr("Unknown split mode."))
        if isinstance(o.value, bool) or not math.isfinite(float(o.value)) or o.value <= 0:
            raise SplitError(tr("The target must be a positive finite number."))
        if o.mode == "count" and (int(o.value) != o.value or not 2 <= int(o.value) <= MAX_PARTS):
            raise SplitError(tr("Enter a whole number from 2 to 10,000 for the part count."))
        if not isinstance(o.precision, int) or not 1 <= o.precision <= 5:
            raise SplitError(tr("Search effort must be a whole number from 1 to 5."))
        try:
            (x1, y1), (x2, y2) = o.direction
            if not all(math.isfinite(float(v)) for v in (x1, y1, x2, y2)):
                raise ValueError()
            dx, dy = x2 - x1, y2 - y1
            length = math.hypot(dx, dy)
            coordinate_scale = max(abs(x1), abs(y1), abs(x2), abs(y2), 1.0)
            if length <= coordinate_scale * 2e-15:
                raise ValueError()
            if o.start_point is not None and not all(math.isfinite(float(v)) for v in o.start_point):
                raise ValueError()
        except (ValueError, TypeError, OverflowError):
            raise SplitError(tr("Choose two distinct valid points for the direction line."))
        # Undirected line orientation: reversing clicks must not reverse default sweep.
        return ((math.degrees(math.atan2(dy, dx)) + 90.0) % 180.0) - 90.0

    def _tick(self):
        if self.cancelled():
            raise SplitCancelled()
        if self._search_guard is not None:
            self._search_guard()

    def _area(self, geom):
        self._tick()
        value = self.b.area(geom)
        if not math.isfinite(value) or value < 0:
            raise SplitError(tr("Invalid planar area. Check the source CRS and geometry."))
        return value

    def _tol(self, target):
        return area_tolerance(target, self._floor)

    def _hairline(self, geom, source, margin=1.0):
        """True if a cut left a part joined only by a hairline strip.

        The area tolerance can hide a strip some nanometres wide, which makes two
        separate pieces formally connected. Trim a thin margin off a TEST COPY and
        see whether it falls apart. Output geometry is never buffered.
        """
        area = self._area(geom)
        xs, ys = zip(*self.b.vertices(geom))
        diagonal = math.hypot(max(xs) - min(xs), max(ys) - min(ys))
        # A part can be thin as a whole, e.g. a small remainder. Compare the neck
        # with the part's own mean width so such a part is not rejected.
        trim = min(self._neck, area / diagonal / 100.0) * margin / 2.0

        def lobes(polygon):
            return [g for g in self.b.components(self.b.eroded(polygon, trim))
                    if self._area(g) > area * 1e-3]

        found = lobes(geom)
        if len(found) < 2:
            return False
        if source is None:
            return True
        # A neck that is already in the source polygon was not made by a cut.
        # Then its two sides also lie in different lobes of the trimmed source.
        homes = set()
        outer = lobes(source)
        for lobe in found:
            homes.add(max(range(len(outer)), key=lambda i: self._area(
                self.b.intersection(outer[i], lobe))) if outer else None)
        return len(homes) < len(found)

    def _prepare(self, feature, warnings):
        self._tick()
        geom = self.b.clone(feature.geometry)
        self.b.check_supported(geom)
        if self.b.empty(geom):
            raise SplitError(tr("Empty geometry."))
        for pt in self.b.vertices(geom):
            if not all(math.isfinite(float(v)) for v in pt):
                raise SplitError(tr("The geometry contains a nonfinite coordinate."))
        if not self.b.valid(geom):
            if not self.o.repair_invalid:
                raise SplitError(tr("Invalid geometry. Geometry repair is disabled."))
            geom = self.b.make_valid(geom)
            warnings.append(tr("Feature {} was repaired on a working copy. Validation uses the repaired geometry.").format(feature.source_id))
        components = self.b.components(geom)
        if not components or any(self.b.empty(g) or not self.b.valid(g) for g in components):
            raise SplitError(tr("Could not produce valid polygon geometry."))
        if any(self._area(g) <= 0 for g in components):
            raise SplitError(tr("A polygon component has zero area."))
        footprint = self.b.union(components)
        if not self.b.valid(footprint):
            raise SplitError(tr("The union of the polygon components is invalid."))
        # Merge components sharing an actual edge after makeValid; point-touching
        # islands stay separate. components() never chooses just the largest.
        components = self.b.components(footprint)
        axis = self._axis(footprint, self._preferred)
        if self.o.start_point is not None:
            _, sv = axis.project(self.o.start_point)
            vals = [axis.project(p)[1] for p in self.b.vertices(footprint)]
            from_low = sv <= (min(vals) + max(vals)) / 2.0
        else:
            from_low = True
        components.sort(key=lambda g: axis.project(self.b.center(g))[1], reverse=not from_low)
        return footprint, components, from_low

    def _component_targets(self, components):
        """Return a nominal full area and a separate working plan per island."""
        areas = [self._area(g) for g in components]
        if self.o.mode == "area":
            target = float(self.o.value)
            # Under 1 square metre a remainder is only a useless strip. The 1% cap
            # keeps real remainders when the target itself is just a few square metres.
            small = min(self._small_remainder, target / 100.0)
            plans = [target_areas(a, target, self._floor, small) for a in areas]
            nominals = []
            for area, plan in zip(areas, plans):
                # Only a shared remainder can exceed the tolerance without a part of its own.
                shared = not plan[-1][1] and area - len(plan) * target > self._tol(target)
                nominals.append(area / len(plan) if shared else target)
            return nominals, plans
        count = int(self.o.value)
        total = math.fsum(areas)
        target = total / count
        if len(components) == 1:
            return [target], [[(target, False)] * count]
        allocations = [int(round(a / target)) for a in areas]
        if (sum(allocations) != count or any(n < 1 for n in allocations) or
                any(abs(a / n - target) > self._tol(target) for a, n in zip(areas, allocations))):
            raise SplitError(
                tr("Cannot split {} islands into {} connected parts of equal area. Each island must contain a whole number of target areas. Change the count or separate the source features.")
                .format(len(components), count))
        return [target] * len(areas), [[(area / n, False)] * n for area, n in zip(areas, allocations)]

    def compute(self, features):
        start_time = time.monotonic()
        features = list(features)
        if not features:
            raise SplitError(tr("No selected features can be processed."))
        result = SplitResult()
        plans = []
        self._expected = 0
        # Validate the complete batch before producing any output.
        for feature in features:
            try:
                source, components, from_low = self._prepare(feature, result.warnings)
                nominals, targets = self._component_targets(components)
            except SplitError as exc:
                raise SplitError(tr("Feature {}: {}").format(feature.source_id, exc)) from exc
            self._expected += sum(len(t) for t in targets)
            if self._expected > MAX_TOTAL_PARTS:
                raise SplitError(tr("A single operation can produce at most 50,000 parts."))
            plans.append((feature, source, components, nominals, targets, from_low))
        self._search_limit = max(2000, self._expected * (16 + self.o.precision * 8))
        shared_remainders = 0
        for source_index, (feature, source, components, nominals, targets, from_low) in enumerate(plans):
            source_parts = []
            try:
                for component_idx, (component, nominal, specs) in enumerate(zip(components, nominals, targets), 1):
                    self._tick()
                    local = False
                    self._neck_source = component
                    try:
                        pieces = self._partition(component, specs, from_low, 0)
                    except _NoCut:
                        from .parallel_branches import BranchPartitioner
                        local = True
                        # Translation only, NOT reprojection or rotation: units,
                        # planar areas and the fixed cut direction are unchanged.
                        # Keep overlay arithmetic near the origin so almost-
                        # coincident EOV edges do not grow false microscopic
                        # spikes over repeated source-coordinate GEOS overlays.
                        cx, cy = self.b.center(component)
                        working = self.b.translated(component, -cx, -cy)
                        self._neck_source = working
                        original_options = self.o
                        if self.o.start_point is not None:
                            self.o = replace(self.o, start_point=(self.o.start_point[0]-cx,
                                                                self.o.start_point[1]-cy))
                        try:
                            try:
                                local_pieces = self._partition(working, specs, from_low, 0)
                            except _NoCut:
                                def check_local_solution(candidate):
                                    from .conforming_edges import conform_partition
                                    axis = self._axis(component, self._preferred)
                                    restored = [self.b.translated(g, cx, cy) for g, _ in candidate]
                                    stable, _ = conform_partition(self.b, component, restored,
                                                                 (axis.ux, axis.uy), self._tick)
                                    trial = [Part(feature.source_id, source_index, component_idx,
                                                  i + 1, g, self._area(g), spec[0] if spec[1] else nominal, spec[1],
                                                  "parallel_local", feature.attributes)
                                             for i, (g, (_, spec)) in enumerate(zip(stable, candidate))]
                                    self.validate_partition(component, trial, len(specs), nominal)
                                local_pieces = BranchPartitioner(self, from_low).solve(
                                    working, specs, check_local_solution)
                            pieces = [(self.b.translated(g, cx, cy), spec) for g, spec in local_pieces]
                        finally:
                            self.o = original_options
                        self.branch_components += 1
                    for piece, spec in pieces:
                        working_area, remainder = spec
                        target = working_area if remainder else nominal
                        area = self._area(piece)
                        method = ("unchanged" if len(specs) == 1 else
                                  "parallel_local" if local else "parallel")
                        source_parts.append(Part(
                            feature.source_id, source_index, component_idx,
                            len(source_parts) + 1, piece, area, target, remainder,
                            method, feature.attributes))
                expected_count = sum(len(s) for s in targets)
                from .geometry_audit import BoundaryAuditError
                node_audit = {}
                if any(p.method == "parallel_local" for p in source_parts):
                    from .conforming_edges import conform_partition
                    axis = self._axis(source, self._preferred)
                    conformed, node_audit = conform_partition(
                        self.b, source, [p.geometry for p in source_parts],
                        (axis.ux, axis.uy), self._tick)
                    source_parts = [replace(p, geometry=g, area=self._area(g))
                                    for p, g in zip(source_parts, conformed)]
                try:
                    audit = self.validate_partition(source, source_parts, expected_count, nominals)
                except BoundaryAuditError:
                    # Overlay roundoff may leave differently noded copies of a
                    # shared cut. Original vertices are protected, new nodes can
                    # move only by the explicit numerical bound. Then ALL area,
                    # coverage, connectivity, direction and outline checks rerun.
                    from .conforming_edges import conform_partition
                    axis = self._axis(source, self._preferred)
                    conformed, node_audit = conform_partition(
                        self.b, source, [p.geometry for p in source_parts],
                        (axis.ux, axis.uy), self._tick)
                    source_parts = [replace(p, geometry=g, area=self._area(g))
                                    for p, g in zip(source_parts, conformed)]
                    audit = self.validate_partition(source, source_parts, expected_count, nominals)
                audit.update(node_audit)
                audit["source_id"] = feature.source_id
                audit["input_components"] = len(components)
                if self.o.mode == "area":
                    shared = {i: n for i, n in enumerate(nominals, 1) if n != float(self.o.value)}
                    if shared:
                        audit["shared_remainder_targets"] = shared
                        shared_remainders += len(shared)
                if self.o.mode == "area" and len(components) > 1:
                    result.warnings.append(tr("Feature {} has {} separate polygons. Each may have its own remainder.").format(feature.source_id, len(components)))
                result.audits.append(audit)
            except _NoCut as exc:
                raise SplitError(tr("Feature {} could not be split into valid connected parts using parallel cuts in this direction. The local branch search also failed. This does not prove that a split is impossible. Try a different line, count or target area. No other direction was used and no layer was created.").format(feature.source_id)) from exc
            except SplitError as exc:
                raise SplitError(tr("Feature {}: {}").format(feature.source_id, exc)) from exc
            result.parts.extend(source_parts)
            self._done += len(source_parts)
            self._report_progress(95.0 * self._done / max(1, self._expected))
        self._tick()
        self._report_progress(100.0)
        result.statistics = {
            "parts": len(result.parts), "input_features": len(features),
            "cut_evaluations": self.calls, "axis_searches": self.searches,
            "seconds": round(time.monotonic() - start_time, 3),
            "relative_area_tolerance": RELATIVE_AREA_TOLERANCE,
            "measurement": getattr(self.b, "measurement_name", "unspecified"),
            "branch_components": self.branch_components,
            "shared_remainders": shared_remainders,
            **self.branch_statistics,
        }
        return result

    def _report_progress(self, value):
        value = max(self._progress_value, min(100.0, value))
        self._progress_value = value
        self.progress(value)

    def _axis(self, geom, angle):
        cx, cy = self.b.center(geom)
        angle = ((angle + 90.0) % 180.0) - 90.0
        rad = math.radians(angle)
        ux, uy = math.cos(rad), math.sin(rad)
        # Snap only direction-vector roundoff, never source coordinates.
        ux = 0.0 if abs(ux) < 1e-14 else ux
        uy = 0.0 if abs(uy) < 1e-14 else uy
        return Axis(cx, cy, ux, uy, -uy, ux)

    def _partition(self, geom, specs, from_low, depth):
        self._tick()
        if len(specs) == 1:
            if abs(self._area(geom) - specs[0][0]) > self._tol(specs[0][0]):
                raise _NoCut()
            # Slightly stricter than the final check, so roundoff cannot fail it.
            if self._hairline(geom, self._neck_source, 1.1):
                raise _NoCut()
            return [(geom, specs[0])]
        if depth > 64 or self.searches > self._search_limit:
            raise _NoCut()
        # Balanced recursion avoids a deep stack even for thousands of parts.
        # The direction is invariant at every depth; only the offset changes.
        mid = len(specs) // 2
        left_specs, right_specs = specs[:mid], specs[mid:]
        axis = self._axis(geom, self._preferred)
        split = self._find_cut(
            geom, math.fsum(s[0] for s in left_specs),
            math.fsum(s[0] for s in right_specs), axis, from_low,
            min(s[0] for s in specs))
        if split is None:
            raise _NoCut()
        first, second = split
        return (self._partition(first, left_specs, from_low, depth + 1) +
                self._partition(second, right_specs, from_low, depth + 1))

    def _find_cut(self, geom, wanted, other_wanted, axis, from_low, smallest,
                  allow_multi_first=False):
        self.searches += 1
        coordinates = [axis.project(p) for p in self.b.vertices(geom)]
        if not coordinates:
            return None
        xs, ys = zip(*coordinates)
        bounds = min(xs), min(ys), max(xs), max(ys)
        low, high = bounds[1], bounds[3]
        if high <= low:
            return None
        # Search more tightly than acceptance so errors do not accumulate at leaves.
        goal = self._tol(smallest) / 32.0
        best = None
        best_error = float("inf")
        last_mid = None
        # Exact for constant cross-section. Otherwise the trial tightens the
        # bisection bracket, with the same connectivity and area checks.
        fraction = (wanted if from_low else other_wanted) / (wanted + other_wanted)
        for step in range(64 + self.o.precision * 4):
            self._tick()
            mid = low + (high - low) * (fraction if step == 0 else 0.5)
            if step == 0 and not low < mid < high:
                continue
            if mid == last_mid or mid == low or mid == high:
                break
            last_mid = mid
            self.calls += 1
            below, above = self.b.cut(geom, axis, mid, bounds)
            first, second = (below, above) if from_low else (above, below)
            area = self._area(first) if not self.b.empty(first) else 0.0
            error = abs(area - wanted)
            if error < best_error and not self.b.empty(first) and not self.b.empty(second):
                if (allow_multi_first or self.b.single(first)) and self.b.single(second):
                    second_area = self._area(second)
                    if abs(second_area - other_wanted) <= self._tol(smallest):
                        best = (first, second)
                        best_error = error
            if error <= goal:
                break
            if (area < wanted) == from_low:
                low = mid
            else:
                high = mid
        if best is None or best_error > self._tol(smallest) / 4.0:
            return None
        return best

    def validate_partition(self, source, parts, expected_count, nominal=None):
        """Independent postcondition checks; no 'best effort' success path.

        nominal is the full area, or a list with one full area per component.
        """
        self._tick()
        if len(parts) != expected_count:
            raise SplitError(tr("Expected {} parts but got {}.").format(expected_count, len(parts)))
        if not parts:
            raise SplitError(tr("Empty result."))
        if nominal is None:
            nominal = (float(self.o.value) if self.o.mode == "area" else
                       self._area(source) / int(self.o.value))
        measured, errors, relative = [], [], []
        for index, part in enumerate(parts, 1):
            self._tick()
            if self.b.empty(part.geometry) or not self.b.valid(part.geometry) or not self.b.single(part.geometry):
                raise SplitError(tr("Part {} is not a valid connected polygon.").format(index))
            if self._hairline(part.geometry, source):
                raise SplitError(tr("Part {} is held together only by a hairline strip. No layer was created.").format(index))
            actual = self._area(part.geometry)
            full = nominal[part.component - 1] if isinstance(nominal, list) else nominal
            target = part.target_area if part.is_remainder else full
            if (not math.isfinite(target) or target <= 0 or
                    (part.is_remainder and self.o.mode != "area") or
                    abs(part.target_area - target) > self._tol(target)):
                raise SplitError(tr("Invalid target area or remainder flag."))
            if actual <= 0 or abs(actual - target) > self._tol(target):
                raise SplitError(tr("Part {} has a planar area error of {:.10g}, exceeding the tolerance of {:.10g}. No layer was created.")
                                 .format(index, actual - target, self._tol(target)))
            measured.append(actual)
            errors.append(abs(actual - target))
            relative.append(errors[-1] / target)
        geometries = [p.geometry for p in parts]
        union = self.b.union(geometries)
        if self.b.empty(union) or not self.b.valid(union):
            raise SplitError(tr("The union of the output parts is invalid."))
        source_area = self.b.planar_area(source)
        vertices = list(self.b.vertices(source))
        coord_scale = max((max(abs(x), abs(y)) for x, y in vertices), default=1.0)
        xs, ys = zip(*vertices)
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        # Local roundoff estimate for large EOV coordinates; still never a license
        # to discard components: every area target must also pass the tests above.
        topology_tol = max(source_area * 1e-9, span * max(1.0, coord_scale) * 2e-14)
        missing = self.b.planar_area(self.b.difference(source, union))
        outside = self.b.planar_area(self.b.difference(union, source))
        summed = math.fsum(self.b.planar_area(g) for g in geometries)
        overlap = max(0.0, summed - self.b.planar_area(union))
        if max(missing, outside, overlap) > topology_tol:
            raise SplitError(tr("Topology check failed. Gap {:.10g}, overhang {:.10g}, overlap {:.10g} in squared layer units. Tolerance {:.10g}.")
                             .format(missing, outside, overlap, topology_tol))
        from .geometry_audit import audit_edges
        axis = self._axis(source, self._preferred)
        edge_audit = audit_edges(self.b, source, geometries, union, (axis.ux, axis.uy), self._tick)
        return {
            **edge_audit,
            "parts": len(parts), "missing_planar_area": missing,
            "outside_planar_area": outside, "overlap_planar_area": overlap,
            "topology_tolerance": topology_tol,
            "max_absolute_area_error": max(errors),
            "max_relative_area_error": max(relative),
            "measured_source_area": self._area(source),
            "measured_output_area": math.fsum(measured),
        }
