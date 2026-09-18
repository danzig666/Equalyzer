"""Independent straight/parallel-edge and unchanged-boundary postconditions.

Pure Cartesian segment math with a bounding-volume index. No rasterization,
geometry modification, buffer tolerance or dependency on the cut search itself.
All tolerances are linear SOURCE-coordinate tolerances, independent of the map
canvas CRS or project measurement settings.
"""
import math
from .split_engine import SplitError


class BoundaryAuditError(SplitError):
    """Direction/boundary audit failed; bounded node conformance may be tried."""


def _segments(backend, geometry):
    for polygon in backend.components(geometry):
        for ring in backend.rings(polygon):
            points = list(ring)
            if points and points[-1] != points[0]:
                points.append(points[0])
            for a, b in zip(points, points[1:]):
                if a != b:
                    yield (a, b)


def _bounds(segments):
    return (min(min(a[0], b[0]) for a, b in segments),
            min(min(a[1], b[1]) for a, b in segments),
            max(max(a[0], b[0]) for a, b in segments),
            max(max(a[1], b[1]) for a, b in segments))


class _Index:
    def __init__(self, segments):
        self.bounds = _bounds(segments)
        self.children = None
        self.segments = None
        if len(segments) <= 12:
            self.segments = segments
        else:
            box = self.bounds
            dimension = 0 if box[2] - box[0] >= box[3] - box[1] else 1
            segments.sort(key=lambda s: s[0][dimension] + s[1][dimension])
            mid = len(segments) // 2
            self.children = (_Index(segments[:mid]), _Index(segments[mid:]))

    def query(self, bounds, epsilon):
        a, b = self.bounds, bounds
        if a[0] > b[2] + epsilon or a[2] < b[0] - epsilon or a[1] > b[3] + epsilon or a[3] < b[1] - epsilon:
            return
        if self.segments is not None:
            yield from self.segments
        else:
            for child in self.children:
                yield from child.query(bounds, epsilon)


def _covered(a, b, index, epsilon):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length = math.hypot(dx, dy)
    if length <= epsilon:
        # Still require a nearby, collinear source edge for tiny nonparallel
        # segments; do not globally discard short edges from the audit.
        pass
    ux, uy = dx / length, dy / length
    box = min(a[0], b[0]), min(a[1], b[1]), max(a[0], b[0]), max(a[1], b[1])
    intervals = []
    for c, d in index.query(box, epsilon):
        sx, sy = d[0] - c[0], d[1] - c[1]
        source_length = math.hypot(sx, sy)
        if source_length > length:
            # A very short rounded intersection edge must not define the line
            # used to test a kilometre-long original boundary edge.
            sux, suy = sx / source_length, sy / source_length
            distances = (abs((p[0] - c[0]) * suy - (p[1] - c[1]) * sux) for p in (a, b))
        else:
            distances = (abs((p[0] - a[0]) * uy - (p[1] - a[1]) * ux) for p in (c, d))
        if any(distance > epsilon for distance in distances):
            continue
        lo, hi = sorted(((c[0] - a[0]) * ux + (c[1] - a[1]) * uy,
                         (d[0] - a[0]) * ux + (d[1] - a[1]) * uy))
        if hi >= -epsilon and lo <= length + epsilon:
            intervals.append((lo, hi))
    intervals.sort()
    covered = 0.0
    for lo, hi in intervals:
        if lo > covered + epsilon:
            break
        covered = max(covered, hi)
        if covered >= length - epsilon:
            return True
    return False


def audit_edges(backend, source, geometries, union, direction, tick=lambda: None):
    source_segments = list(_segments(backend, source))
    if not source_segments:
        raise BoundaryAuditError("Az eredeti poligonhatár nem ellenőrizhető.")
    bounds = _bounds(source_segments)
    span = max(bounds[2] - bounds[0], bounds[3] - bounds[1])
    coordinate_scale = max(abs(value) for value in bounds)
    # Enough for native-CRS intersection roundoff, not a cartographic tolerance.
    epsilon = max(span * 2e-11, coordinate_scale * 4e-15, 1e-12)
    index = _Index(list(source_segments))
    ux, uy = direction
    new_edge_count, max_normal_error = 0, 0.0
    for geom in geometries:
        for a, b in _segments(backend, geom):
            tick()
            dx, dy = b[0] - a[0], b[1] - a[1]
            perpendicular = abs(dx * uy - dy * ux)
            if perpendicular <= epsilon:
                new_edge_count += 1
                max_normal_error = max(max_normal_error, perpendicular)
            elif not _covered(a, b, index, epsilon):
                raise BoundaryAuditError("Az eredményben az eredeti határhoz nem tartozó, nem párhuzamos "
                                 "osztóél található. Az eredményréteg nem készült el.")
    source_components = backend.components(source)
    output_components = backend.components(union)
    source_holes = sum(len(backend.rings(g)) - 1 for g in source_components)
    output_holes = sum(len(backend.rings(g)) - 1 for g in output_components)
    if len(source_components) != len(output_components) or source_holes != output_holes:
        raise BoundaryAuditError("Az egyesített eredmény szigeteinek vagy belső lyukainak száma megváltozott.")
    # Full bidirectional boundary coverage: keeps holes and narrow notches,
    # and checks more than just a small symmetric-difference AREA.
    union_segments = list(_segments(backend, union))
    if not union_segments:
        raise BoundaryAuditError("Az egyesített eredmény poligonhatára hiányzik.")
    union_index = _Index(list(union_segments))
    for segments, other_index in ((source_segments, union_index), (union_segments, index)):
        for a, b in segments:
            tick()
            if not _covered(a, b, other_index, epsilon):
                raise BoundaryAuditError("Az eredeti külső vagy belső poligonhatár elmozdult a megengedett "
                                 "numerikus tűrésen túl. Nem készült eredményréteg.")
    return dict(parallel_edges_verified=True, source_boundary_verified=True,
                linear_tolerance=epsilon, parallel_segment_occurrences=new_edge_count,
                max_parallel_normal_error=max_normal_error)
