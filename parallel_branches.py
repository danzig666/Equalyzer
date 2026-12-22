"""Exact-boundary, fixed-direction local polygon partitioning (no Qt imports).

A moving line is considered only between consecutive projected boundary vertex
ordinates. Within such an event interval its intersection endpoints stay on the
same edges. A separating chord's signed area is quadratic in the ordinate; we
solve that area equation, then construct/verify the actual source-CRS geometry.
Only the chord is new: all other mask edges are unchanged source-ring edges.

This is not a raster/strip approximation. Event intervals locate topology
changes; their edges are NOT written to the output. Non-separating chords around
holes are supplemented with connected half-plane caps, also event-tracked.

The iterative depth-first search tries alternate branches and both sweep sides,
never alternate directions. It backtracks on a dead end, permits a remainder in
any geometrically feasible location (reported last), and allocates a disconnected
remainder only when every component can receive exact remaining area targets.
Search is deliberately bounded and cancellable, not an infeasibility oracle.
"""
from .i18n import tr
from dataclasses import dataclass
import hashlib
import math
import time

from .split_engine import SplitError, _NoCut


class BranchSearchLimit(SplitError):
    """A resource bound was reached, NOT proof of geometric impossibility."""


class _Span:
    """O(1) slices for a potentially long list of equal targets + one remainder."""
    __slots__ = ("data", "start", "stop")

    def __init__(self, data, start=0, stop=None):
        self.data = data if isinstance(data, tuple) else tuple(data)
        self.start = start
        self.stop = len(self.data) if stop is None else stop

    def __len__(self):
        return self.stop - self.start

    def __iter__(self):
        for i in range(self.start, self.stop):
            yield self.data[i]

    def __getitem__(self, index):
        if isinstance(index, slice):
            a, b, step = index.indices(len(self))
            if step != 1:
                return tuple(self)[index]
            return _Span(self.data, self.start + a, self.start + b)
        if index < 0:
            index += len(self)
        if not 0 <= index < len(self):
            raise IndexError(index)
        return self.data[self.start + index]


def _cross(a, b):
    return a[0] * b[1] - a[1] * b[0]


def _inside(point, ring):
    """For candidate ordering only, never a geometry-validity predicate."""
    x, y = point
    odd = False
    for p, q in zip(ring, ring[1:] + ring[:1]):
        if (p[1] > y) != (q[1] > y):
            if x < p[0] + (y - p[1]) * (q[0] - p[0]) / (q[1] - p[1]):
                odd = not odd
    return odd


class _Ring:
    def __init__(self, coords, axis):
        coords = list(coords)
        if coords and coords[-1] == coords[0]:
            coords.pop()
        self.original = coords
        self.xy = [axis.project(p) for p in coords]
        self.prefix = [0.0]
        for a, b in zip(self.xy, self.xy[1:]):
            self.prefix.append(self.prefix[-1] + _cross(a, b))

    def point(self, edge, ordinate, source=False):
        a, b = self.xy[edge], self.xy[(edge + 1) % len(self.xy)]
        fraction = (ordinate - a[1]) / (b[1] - a[1])
        # Event endpoints should be the exact original vertex, not a near-copy.
        fraction = min(1.0, max(0.0, fraction))
        if source:
            a, b = self.original[edge], self.original[(edge + 1) % len(self.xy)]
        if fraction == 0.0:
            return a
        if fraction == 1.0:
            return b
        return (a[0] + fraction * (b[0] - a[0]),
                a[1] + fraction * (b[1] - a[1]))

    def signed_area(self, first, second, ordinate):
        a = self.point(first, ordinate)
        b = self.point(second, ordinate)
        return 0.5 * math.fsum((
            _cross(a, self.xy[first + 1]),
            self.prefix[second] - self.prefix[first + 1],
            _cross(self.xy[second], b), _cross(b, a)))

    def path(self, first, second, ordinate):
        points = [self.point(first, ordinate, True)]
        points.extend(self.original[first + 1:second + 1])
        points.append(self.point(second, ordinate, True))
        clean = []
        for point in points:
            if not clean or point != clean[-1]:
                clean.append(point)
        if clean and clean[-1] != clean[0]:
            clean.append(clean[0])
        # A sub-ulp event can project back to a point or a line. Do not send
        # an undersized ring to a backend polygon constructor.
        return clean if len(clean) >= 4 and len(set(clean)) >= 3 else []


@dataclass
class _Chord:
    ring: int
    first: int
    second: int
    low: float
    high: float


@dataclass
class _Cell:
    low: float
    high: float
    left: tuple
    right: tuple


@dataclass
class _Frame:
    jobs: list
    entry_length: int
    base_length: int = 0
    candidates: object = None
    key: object = None


class BranchPartitioner:
    def __init__(self, engine, from_low):
        self.e = engine
        self.b = engine.b
        self.from_low = from_low
        precision = engine.o.precision
        self.max_states = (128, 512, 2048, 8192, 32768)[precision - 1]
        self.max_seconds = (15, 35, 90, 180, 300)[precision - 1]
        self.max_events = (20000, 50000, 150000, 400000, 1000000)[precision - 1]
        self.max_crossings = self.max_events * 64
        self.max_cells = self.max_events * 2
        self.start_time = time.monotonic()
        self.stats = dict(states=0, candidates=0, backtracks=0,
                          event_intervals=0, chord_tests=0, cap_tests=0,
                          crossings=0, cells=0, grouped_tests=0)
        self.failed = set()
        self._ticks = 0

    def _guard(self):
        self._ticks += 1
        if self.stats["states"] > self.max_states or self.stats["event_intervals"] > self.max_events:
            self._limit()
        if self._ticks % 64 == 0 and time.monotonic() - self.start_time > self.max_seconds:
            self._limit()

    def _limit(self):
        raise BranchSearchLimit(
            tr("The branch search reached its limit. This does not prove that a split is impossible. Increase search effort or change the count or target area. The direction was preserved and no partial layer was created."))

    def _key(self, geom, specs):
        canonical = []
        for coords in self.b.rings(geom):
            points = list(coords)
            if points and points[-1] == points[0]:
                points.pop()
            if not points:
                continue
            # Canonicalize only the cache key, never the output geometry.
            # No coordinate rounding: distinct floating-point states stay distinct.
            cleaned = []
            for i, point in enumerate(points):
                before, after = points[i - 1], points[(i + 1) % len(points)]
                a = point[0] - before[0], point[1] - before[1]
                b = after[0] - point[0], after[1] - point[1]
                if _cross(a, b) == 0 and a[0] * b[0] + a[1] * b[1] >= 0:
                    continue
                cleaned.append(point)
            if len(cleaned) >= 3:
                points = cleaned
            index = min(range(len(points)), key=lambda i: points[i])
            forward = tuple(points[index:] + points[:index])
            reverse = (forward[0],) + tuple(reversed(forward[1:]))
            canonical.append(min(forward, reverse))
        digest = hashlib.sha256(repr(sorted(canonical)).encode("ascii"))
        digest.update(repr(tuple(specs)).encode("ascii"))
        return digest.digest()

    def solve(self, geometry, specs, solution_check=None):
        self.e._search_guard = self._guard
        # The wall-clock and state bounds govern this search, not the old fast
        # path's small aggregate axis-search counter.
        self.e._search_limit += self.max_states * max(16, len(specs) * 4)
        selected = []
        stack = [_Frame([(geometry, _Span(specs))], 0)]
        try:
            while stack:
                self.e._tick()
                frame = stack[-1]
                if frame.candidates is None:
                    self.stats["states"] += 1
                    self.e._tick()
                    # Independent components can use the fast balanced splitter.
                    while frame.jobs:
                        geom, plan = frame.jobs[0]
                        try:
                            solved = self.e._partition(geom, plan, self.from_low, 0)
                        except _NoCut:
                            break
                        selected.extend(solved)
                        frame.jobs.pop(0)
                    if not frame.jobs:
                        # Internal solve order may put the unique remainder early;
                        # its presentation/order is always last per input component.
                        complete = sorted(selected, key=lambda item: item[1][1])
                        if solution_check is not None:
                            self.e._tick()
                            try:
                                solution_check(complete)
                            except SplitError:
                                # A numerically degenerate final coverage is a
                                # dead end, not an excuse to output bad polygons.
                                # Continue with the preceding branch choice.
                                stack.pop()
                                del selected[frame.entry_length:]
                                self.stats["backtracks"] += 1
                                continue
                        return complete
                    geom, plan = frame.jobs[0]
                    frame.key = tuple(self._key(g, p) for g, p in frame.jobs)
                    if frame.key in self.failed:
                        stack.pop()
                        del selected[frame.entry_length:]
                        self.stats["backtracks"] += 1
                        continue
                    frame.base_length = len(selected)
                    frame.candidates = self._candidates(geom, plan)
                del selected[frame.base_length:]
                try:
                    piece, spec, jobs = next(frame.candidates)
                except StopIteration:
                    self.failed.add(frame.key)
                    stack.pop()
                    del selected[frame.entry_length:]
                    self.stats["backtracks"] += 1
                    continue
                self.stats["candidates"] += 1
                if self.e._hairline(piece, self.e._neck_source, 1.1):
                    continue
                selected.append((piece, spec))
                stack.append(_Frame(jobs + frame.jobs[1:], len(selected)))
                # Report tentative progress without counting rejected pieces as
                # final. QgsTask progress remains monotone through backtracking.
                self.e._report_progress(90.0 * (self.e._done + len(selected)) /
                                        max(1, self.e._expected))
            raise _NoCut()
        finally:
            self.e._search_guard = None
            for name, value in self.stats.items():
                key = "branch_" + name
                self.e.branch_statistics[key] = self.e.branch_statistics.get(key, 0) + value

    def _events_and_chords(self, geometry, axis):
        rings = [_Ring(coords, axis) for coords in self.b.rings(geometry)]
        starts, ends = {}, {}
        for r, ring in enumerate(rings):
            for i, a in enumerate(ring.xy):
                b = ring.xy[(i + 1) % len(ring.xy)]
                if a[1] == b[1]:
                    continue
                low, high = sorted((a[1], b[1]))
                starts.setdefault(low, []).append((r, i))
                ends.setdefault(high, []).append((r, i))
        events = sorted(set(starts) | set(ends))
        active, chords, previous = set(), [], {}
        last_cells = {}
        intervals, layers = [], []
        for low, high in zip(events, events[1:]):
            self.e._tick()
            self.stats["event_intervals"] += 1
            active.difference_update(ends.get(low, ()))
            active.update(starts.get(low, ()))
            middle = low + (high - low) / 2.0
            if middle == low or middle == high:
                # No representable floating point ordinate in this interval.
                previous = {}
                last_cells = {}
                continue
            self.stats["crossings"] += len(active)
            if self.stats["crossings"] > self.max_crossings:
                self._limit()
            crossings = sorted((rings[r].point(i, middle)[0], r, i) for r, i in active)
            if len(crossings) % 2:
                # Do not invent a branch across numerically inconsistent topology.
                previous = {}
                last_cells = {}
                continue
            intervals.append((low, high))
            current, cells, row = {}, [], {}
            for left, right in zip(crossings[::2], crossings[1::2]):
                if left[0] < right[0]:
                    # A distant vertex need not subdivide a continuous span.
                    # Store each pair of bounding edges only when it begins.
                    pair = (left[1:], right[1:])
                    cell = last_cells.get(pair)
                    if cell is None:
                        self.stats["cells"] += 1
                        if self.stats["cells"] > self.max_cells:
                            self._limit()
                        cell = _Cell(low, high, *pair)
                        cells.append(cell)
                    else:
                        cell.high = high
                    row[pair] = cell
                if left[1] != right[1] or left[0] >= right[0]:
                    continue  # A chord between different rings is not a separator.
                r = left[1]
                a, b = sorted((left[2], right[2]))
                key = (r, a, b)
                if key in previous and previous[key].high == low:
                    chord = previous[key]
                    chord.high = high
                else:
                    chord = _Chord(r, a, b, low, high)
                    chords.append(chord)
                current[key] = chord
            previous = current
            last_cells = row
            layers.append(cells)
        return rings, chords, intervals, layers

    def _numeric_chord_options(self, geometry, rings, chords, wanted, smallest):
        total = self.e._area(geometry)
        proposals = []
        has_holes = len(rings) > 1
        anchor = self.e.o.start_point
        if anchor is not None and not self.b.contains_point(geometry, anchor):
            anchor = None
        for chord in chords:
            self.e._tick()
            self.stats["chord_tests"] += 1
            ring = rings[chord.ring]
            middle = chord.low + (chord.high - chord.low) / 2.0
            raw_middle = abs(ring.signed_area(chord.first, chord.second, middle))
            if raw_middle <= 0:
                continue
            hole_adjustment = 0.0
            if has_holes:
                path = ring.path(chord.first, chord.second, middle)
                if not path:
                    continue
                mask = self.b.from_rings([path])
                if not self.b.valid(mask):
                    continue
                part = self.b.intersection(geometry, mask)
                if self.b.empty(part) or not self.b.single(part):
                    continue
                hole_adjustment = raw_middle - self.e._area(part)
            def area_at(ordinate):
                return abs(ring.signed_area(chord.first, chord.second, ordinate)) - hole_adjustment
            low_area, high_area = area_at(chord.low), area_at(chord.high)
            increasing = high_area > low_area
            if abs(high_area - low_area) <= 0:
                continue
            for inverted in (False, True):
                raw_target = total - wanted if inverted else wanted
                if not min(low_area, high_area) - self.e._tol(smallest) / 16 <= raw_target <= max(low_area, high_area) + self.e._tol(smallest) / 16:
                    continue
                lo, hi = chord.low, chord.high
                best_y, best_error = middle, float("inf")
                for _ in range(72):
                    self.e._tick()
                    y = lo + (hi - lo) / 2.0
                    area = area_at(y)
                    error = abs(area - raw_target)
                    if error < best_error:
                        best_y, best_error = y, error
                    if y in (lo, hi):
                        break
                    if (area < raw_target) == increasing:
                        lo = y
                    else:
                        hi = y
                # Explicitly test the vertex event itself too. This matters for
                # exact target multiples at a branch junction.
                for y in (chord.low, chord.high):
                    error = abs(area_at(y) - raw_target)
                    if error < best_error:
                        best_y, best_error = y, error
                if best_error > self.e._tol(smallest) / 8.0:
                    continue
                preferred_side = (increasing != inverted) == self.from_low
                path = ring.path(chord.first, chord.second, best_y)
                if not path:
                    continue
                anchor_penalty = 0
                if anchor is not None:
                    anchor_penalty = int(_inside(anchor, path[:-1]) == inverted)
                reach = best_y if self.from_low else -best_y
                width = abs(ring.point(chord.first, best_y)[0] - ring.point(chord.second, best_y)[0])
                score = (anchor_penalty, not preferred_side, reach, width, chord.ring, chord.first, chord.second, inverted)
                proposals.append((score, path, inverted))
        proposals.sort(key=lambda item: item[0])
        return proposals

    def _without_slivers(self, geometry, polygons):
        """Drop overlay roundoff debris, far below every area tolerance.

        Final validation still audits full coverage and the original boundary.
        """
        if len(polygons) < 2:
            return polygons
        xs, ys = zip(*self.b.vertices(geometry))
        span = max(max(xs) - min(xs), max(ys) - min(ys))
        scale = max(max(map(abs, xs)), max(map(abs, ys)), 1.0)
        limit = max(self.e._area(geometry) * 1e-13, span * scale * 2e-15)
        return [p for p in polygons if self.e._area(p) > limit]

    def _tidy(self, geometry, piece):
        """A piece plus roundoff debris is still one connected piece."""
        polygons = self.b.components(piece)
        kept = self._without_slivers(geometry, polygons)
        return kept[0] if len(kept) == 1 < len(polygons) else piece

    def _finish_candidate(self, geometry, piece, rest_plan, wanted, smallest, remaining=None):
        if self.b.empty(piece) or not self.b.single(piece) or not self.b.valid(piece):
            return None
        if abs(self.e._area(piece) - wanted) > self.e._tol(smallest) / 4.0:
            return None
        if remaining is None:
            remaining = self.b.difference(geometry, piece)
        if self.b.empty(remaining) or not self.b.valid(remaining):
            return None
        # A zero-width sliver along a rotated edge must not veto a good cut.
        components = self._without_slivers(geometry, self.b.components(remaining))
        if not components or any(not self.b.valid(p) or self.e._area(p) <= 0 for p in components):
            return None
        return self._allocate(components, rest_plan)

    def _allocate(self, components, specs):
        """Allocate exact uniform targets and at most one original remainder."""
        smallest = min(s[0] for s in specs)
        if len(components) == 1:
            if abs(self.e._area(components[0]) - math.fsum(s[0] for s in specs)) > self.e._tol(smallest):
                return None
            return [(components[0], specs)]
        if len(components) > len(specs):
            return None
        axis = self.e._axis(self.b.union(components), self.e._preferred)
        components.sort(key=lambda g: axis.project(self.b.center(g))[1], reverse=not self.from_low)
        full = specs[:-1] if specs[-1][1] else specs
        remainder = specs[-1:] if specs[-1][1] else None
        if not full:
            return None
        unit = full[0][0]
        areas = [self.e._area(g) for g in components]
        # Test which component, if any, receives the one pre-existing remainder.
        for r_index in (range(len(components)) if remainder else (-1,)):
            counts = []
            for i, area in enumerate(areas):
                tail = remainder[0][0] if i == r_index else 0.0
                n = int(round((area - tail) / unit))
                if n < 0 or (n == 0 and i != r_index):
                    break
                if n and abs((area - tail) / n - unit) > self.e._tol(unit):
                    break
                if not n and abs(area - tail) > self.e._tol(tail):
                    break
                counts.append(n)
            if len(counts) != len(components) or sum(counts) != len(full):
                continue
            jobs, start = [], 0
            for i, (component, n) in enumerate(zip(components, counts)):
                plan = full[start:start + n]
                start += n
                # Balance accumulated roundoff across this island only. Final
                # acceptance always uses the unchanged nominal per-part target.
                tail = remainder[0][0] if i == r_index else 0.0
                if n and abs(areas[i] - tail - n * unit) > self.e._tol(smallest):
                    plan = _Span((((areas[i] - tail) / n, False),) * n)
                if i == r_index:
                    plan = _Span(tuple(plan) + tuple(remainder))
                if not plan or abs(self.e._area(component) - math.fsum(s[0] for s in plan)) > self.e._tol(smallest):
                    break
                jobs.append((component, plan))
            if len(jobs) == len(components):
                return jobs
        return None

    def _middle_band(self, geometry, axis, specs, width, smallest):
        """Try two full cuts enclosing one full piece in each side corridor.

        For a cycle, peeling one arm at a time can leave a microscopic sliver
        along the other arm. Construct both caps and all arms by complementary
        splits. An unsuitable band simply falls through to the local search.
        """
        first = (len(specs) - width) // 2
        if first < 1:
            return
        end = first + width
        before, band, after = specs[:first], specs[first:end], specs[end:]
        a, b, c = (math.fsum(item[0] for item in group) for group in (before, band, after))
        outer = self.e._find_cut(geometry, a, b + c, axis, self.from_low, smallest)
        if outer is None:
            return
        cap, rest = outer
        next_axis = self.e._axis(rest, self.e._preferred)
        inner = self.e._find_cut(rest, b, c, next_axis, self.from_low, smallest,
                                 allow_multi_first=True)
        if inner is None:
            return
        middle, tail = inner
        arms = self.b.components(middle)
        if len(arms) != width:
            return
        for arm, spec in zip(arms, band):
            self.e._tick()
            if not self.b.valid(arm) or abs(self.e._area(arm) - spec[0]) > self.e._tol(spec[0]):
                return
        jobs = [(arm, band[i:i+1]) for i, arm in enumerate(arms) if i]
        jobs.extend(((cap, before), (tail, after)))
        yield arms[0], band[0], jobs

    def _candidates(self, geometry, specs):
        if len(specs) == 1:
            return  # One part left, and it was rejected as a hairline shape.
        axis = self.e._axis(geometry, self.e._preferred)
        smallest = min(s[0] for s in specs)
        ring_count = len(self.b.rings(geometry))
        if ring_count > 1:
            for width in sorted({2, ring_count}):
                yield from self._middle_band(geometry, axis, specs, width, smallest)
        rings, chords, intervals, layers = self._events_and_chords(geometry, axis)
        seen = set()
        choices = [0]
        if specs[-1][1] and len(specs) > 1:
            choices.append(len(specs) - 1)
        # Opening a hole cycle early avoids exploring permutations of many
        # end-cap cuts while the same non-separating cycle still blocks progress.
        if len(rings) > 1:
            for choice in choices:
                spec = specs[choice]
                rest = specs[1:] if choice == 0 else specs[:-1]
                for mask in self._corridor_masks(geometry, axis, rings, layers, spec[0], smallest, specs, cycles_only=True):
                    self.e._tick()
                    if not self.b.valid(mask):
                        continue
                    piece = self._tidy(geometry, self.b.intersection(geometry, mask))
                    key = self.b.wkb(piece)
                    if key in seen:
                        continue
                    seen.add(key)
                    jobs = self._finish_candidate(geometry, piece, rest, spec[0], smallest)
                    if jobs is not None:
                        yield piece, spec, jobs
        # Full target first. A remainder can be cut earlier internally, but no
        # extra remainder is created for branches of a connected source polygon.
        for choice in choices:
            spec = specs[choice]
            rest = specs[1:] if choice == 0 else specs[:-1]
            for _score, path, inverted in self._numeric_chord_options(geometry, rings, chords, spec[0], smallest):
                self.e._tick()
                mask = self.b.from_rings([path])
                if not self.b.valid(mask):
                    continue
                piece = self._tidy(geometry, self.b.difference(geometry, mask) if inverted
                                   else self.b.intersection(geometry, mask))
                key = self.b.wkb(piece)
                if key in seen:
                    continue
                seen.add(key)
                jobs = self._finish_candidate(geometry, piece, rest, spec[0], smallest)
                if jobs is not None:
                    yield piece, spec, jobs
        # A corridor segment between TWO parallel cuts can open a hole cycle.
        # E.g. remove one side arm of an annulus, then split the C-shaped rest.
        # It also permits exact target allocations on both sides of a neck.
        for choice in choices:
            spec = specs[choice]
            rest = specs[1:] if choice == 0 else specs[:-1]
            for mask in self._corridor_masks(geometry, axis, rings, layers, spec[0], smallest, specs):
                self.e._tick()
                if not self.b.valid(mask):
                    continue
                piece = self._tidy(geometry, self.b.intersection(geometry, mask))
                key = self.b.wkb(piece)
                if key in seen:
                    continue
                seen.add(key)
                jobs = self._finish_candidate(geometry, piece, rest, spec[0], smallest)
                if jobs is not None:
                    yield piece, spec, jobs
        if len(rings) == 1:
            return
        # Around holes a successful cap may require several collinear segments
        # at once. Track a connected component within one vertex-event interval;
        # never binary-search a component chosen merely by size/centroid.
        for choice in choices:
            spec = specs[choice]
            rest = specs[1:] if choice == 0 else specs[:-1]
            for piece, complement in self._cap_candidates(geometry, axis, intervals, rings, layers,
                                                         spec[0], smallest):
                key = self.b.wkb(piece)
                if key in seen:
                    continue
                seen.add(key)
                jobs = self._finish_candidate(geometry, piece, rest, spec[0], smallest, complement)
                if jobs is not None:
                    yield piece, spec, jobs

    def _corridor_masks(self, geometry, axis, rings, layers, wanted, smallest, specs, cycles_only=False):
        """Continuous Reeb-edge corridors; no internal slab edges in output."""
        flat, starts, ends = [], {}, {}
        for layer in layers:
            for cell in layer:
                index = len(flat)
                starts.setdefault(cell.low, []).append(index)
                ends.setdefault(cell.high, []).append(index)
                flat.append(cell)
        previous, following = [[] for _ in flat], [[] for _ in flat]

        def x_at(cell, side, y):
            r, edge = getattr(cell, side)
            return rings[r].point(edge, y)[0]

        # Compare only cells which actually end or begin at this ordinate.
        for y, lower_ids in ends.items():
            upper_ids = starts.get(y)
            if not upper_ids:
                continue
            lower_ids.sort(key=lambda i: x_at(flat[i], "left", y))
            upper_ids.sort(key=lambda i: x_at(flat[i], "left", y))
            i = j = 0
            while i < len(lower_ids) and j < len(upper_ids):
                self.e._tick()
                a, b = lower_ids[i], upper_ids[j]
                al, ar = x_at(flat[a], "left", y), x_at(flat[a], "right", y)
                bl, br = x_at(flat[b], "left", y), x_at(flat[b], "right", y)
                if min(ar, br) > max(al, bl):
                    following[a].append(b)
                    previous[b].append(a)
                if ar <= br:
                    i += 1
                if br <= ar:
                    j += 1
        chains = []
        for index in range(len(flat)):
            if len(previous[index]) == 1 and len(following[previous[index][0]]) == 1:
                continue
            chain = [flat[index]]
            cursor = index
            while len(following[cursor]) == 1 and len(previous[following[cursor][0]]) == 1:
                self.e._tick()
                cursor = following[cursor][0]
                chain.append(flat[cursor])
            chains.append(chain)
        if not self.from_low:
            chains.reverse()
        for chain in chains:
            self.e._tick()
            if cycles_only and not any(c.left[0] != c.right[0] for c in chain):
                continue
            widths = []
            cumulative = [0.0]
            for cell in chain:
                low_width = x_at(cell, "right", cell.low) - x_at(cell, "left", cell.low)
                high_width = x_at(cell, "right", cell.high) - x_at(cell, "left", cell.high)
                widths.append((low_width, high_width))
                cumulative.append(cumulative[-1] + (low_width + high_width) * (cell.high - cell.low) / 2.0)
            total = cumulative[-1]
            if total < wanted - self.e._tol(smallest) / 8.0:
                continue
            slack = max(0.0, total - wanted)

            def ordinate(mass):
                if mass <= 0:
                    return chain[0].low
                if mass >= total:
                    return chain[-1].high
                import bisect
                index = min(len(chain) - 1, bisect.bisect_right(cumulative, mass) - 1)
                cell = chain[index]
                w0, w1 = widths[index]
                target = mass - cumulative[index]
                height = cell.high - cell.low
                low, high = 0.0, height
                for _ in range(64):
                    mid = low + (high - low) / 2.0
                    area = w0 * mid + (w1 - w0) * mid * mid / (2.0 * height)
                    if mid in (low, high):
                        break
                    if area < target:
                        low = mid
                    else:
                        high = mid
                return cell.low + low + (high - low) / 2.0

            fractions = [0.0, 1.0, 0.5]
            if self.e.o.precision >= 3:
                fractions.extend((0.25, 0.75))
            if self.e.o.precision >= 5:
                fractions.extend((0.125, 0.375, 0.625, 0.875))
            if not self.from_low:
                fractions = [1.0 - value for value in fractions]
            # Align the residual mass at a corridor junction with an integral
            # number of targets (optionally plus the ONE requested remainder).
            # These analytic breakpoints are much stronger than just sampling
            # arbitrary offsets, especially for cycles around polygon holes.
            strategic = []
            full_target = next((s[0] for s in specs if not s[1]), None)
            extras = [0.0] + [s[0] for s in specs if s[1]]
            if slack > 0 and full_target is not None:
                coordinates = [axis.project(p) for p in self.b.vertices(geometry)]
                xx, yy = zip(*coordinates)
                bounds = min(xx), min(yy), max(xx), max(yy)
                for end, side in ((chain[0].low, 0), (chain[-1].high, 1)):
                    self.e._tick()
                    self.e.calls += 1
                    cap = self.b.cut(geometry, axis, end, bounds)[side]
                    for component in self.b.components(cap):
                        base_area = self.e._area(component)
                        for extra in extras:
                            first = max(0, int(math.ceil((base_area - extra) / full_target - 1e-12)))
                            last = min(len(specs), int(math.floor((base_area + slack - extra) / full_target + 1e-12)))
                            indices = list(range(first, last + 1))
                            if len(indices) > 8 * self.e.o.precision:
                                count = 8 * self.e.o.precision
                                indices = sorted(set(indices[round(i * (len(indices) - 1) / (count - 1))]
                                                     for i in range(count)))
                            for count in indices:
                                mass = count * full_target + extra - base_area
                                if side == 1:
                                    mass = slack - mass
                                if -self.e._tol(smallest) / 16 <= mass <= slack + self.e._tol(smallest) / 16:
                                    strategic.append(min(slack, max(0.0, mass)))
            strategic.sort(reverse=not self.from_low)
            masses = strategic + [fraction * slack for fraction in fractions]
            used = set()
            for start_mass in masses:
                lower, upper = ordinate(start_mass), ordinate(start_mass + wanted)
                if (lower, upper) in used or lower >= upper:
                    continue
                used.add((lower, upper))
                sides = []
                for side in ("left", "right"):
                    points, last_edge = [], None
                    for cell in chain:
                        lo, hi = max(lower, cell.low), min(upper, cell.high)
                        if lo >= hi:
                            continue
                        ring_id, edge = getattr(cell, side)
                        ring = rings[ring_id]
                        a, b = ring.point(edge, lo, True), ring.point(edge, hi, True)
                        if last_edge == (ring_id, edge) and points and points[-1] == a:
                            points[-1] = b  # Do not insert a vertex at unrelated events.
                        else:
                            if not points or points[-1] != a:
                                points.append(a)
                            if points[-1] != b:
                                points.append(b)
                        last_edge = (ring_id, edge)
                    sides.append(points)
                points = sides[0] + list(reversed(sides[1]))
                clean = []
                for point in points:
                    if not clean or point != clean[-1]:
                        clean.append(point)
                if clean and clean[-1] != clean[0]:
                    clean.append(clean[0])
                if len(clean) >= 4 and len(set(clean)) >= 3:
                    yield self.b.from_rings([clean])

    def _grouped_caps(self, geometry, axis, rings, live, low, high, at_middle,
                      wanted, smallest, sample, match):
        """Find cuts consisting of several contacts between the same two caps.

        A full sweep line can also cross unrelated hooks. Removing just one
        adjacency in the graph below leaves those hooks on their original side.
        No connector edge is constructed: only the selected spans are cut.
        """
        below, above = (self.b.components(g) for g in at_middle)
        if len(below) < 2 or len(above) < 2:
            return  # A single connected cap is covered by the ordinary search.
        nodes = below + above
        middle = low + (high - low) / 2.0
        neighbors = [set() for _ in nodes]
        contacts = {}

        def x_at(edge, y):
            return rings[edge[0]].point(edge[1], y)[0]

        def locate(cell, y, parts):
            x = (x_at(cell.left, y) + x_at(cell.right, y)) / 2.0
            point = axis.point(x, y)
            for i, part in enumerate(parts):
                self.e._tick()
                if self.b.contains_point(part, point):
                    return i
            return None

        # Probe strictly inside each half of this vertex-event interval.
        for cell in live:
            i = locate(cell, low + (middle - low) / 2.0, below)
            j = locate(cell, middle + (high - middle) / 2.0, above)
            if i is None or j is None:
                return
            j += len(below)
            neighbors[i].add(j)
            neighbors[j].add(i)
            contacts.setdefault((i, j), []).append(cell)

        total = self.e._area(geometry)
        for (i, j), spans in contacts.items():
            if len(spans) < 2:
                continue
            self.stats["grouped_tests"] += 1
            reached, stack = {i}, [i]
            while stack:
                self.e._tick()
                u = stack.pop()
                for v in neighbors[u]:
                    if v not in reached and (u, v) != (i, j):
                        reached.add(v)
                        stack.append(v)
            if j in reached:
                continue  # Other contacts still connect both sides.
            base = math.fsum(self.e._area(nodes[k]) for k in sorted(reached))

            def width(y):
                return math.fsum(x_at(s.right, y) - x_at(s.left, y) for s in spans)

            # Only these contacts transfer area across the chosen boundary.
            # Their total width varies linearly between consecutive events.
            w0, w1 = width(low), width(high)
            slope = (w1 - w0) / (high - low)
            wm = width(middle)

            def area(y):
                delta = y - middle
                return base + delta * (wm + slope * delta / 2.0)

            tol = self.e._tol(smallest) / 16.0
            for invert in (not self.from_low, self.from_low):
                target = total - wanted if invert else wanted
                if not area(low) - tol <= target <= area(high) + tol:
                    continue
                lo, hi = low, high
                for _ in range(64):
                    self.e._tick()
                    y = lo + (hi - lo) / 2.0
                    error = area(y) - target
                    if abs(error) <= tol or y in (lo, hi):
                        break
                    if error < 0:
                        lo = y
                    else:
                        hi = y
                moved = None if y == middle else [self.b.components(g) for g in sample(y)]
                selected, others = [], []
                for k, node in enumerate(nodes):
                    part = node if moved is None else match(moved[int(k >= len(below))], node)
                    if part is None:
                        break
                    (selected if (k in reached) != invert else others).append(part)
                else:
                    if selected and others:
                        # Reuse both sides of the very same split. A second
                        # difference along a rotated edge can invent slivers.
                        yield self.b.union(selected), self.b.union(others)

    def _cap_candidates(self, geometry, axis, intervals, rings, layers, wanted, smallest):
        coords = [axis.project(p) for p in self.b.vertices(geometry)]
        xs, ys = zip(*coords)
        bounds = min(xs), min(ys), max(xs), max(ys)
        ordered = intervals if self.from_low else list(reversed(intervals))
        starts = {}
        for layer in layers:
            for cell in layer:
                starts.setdefault(cell.low if self.from_low else cell.high, []).append(cell)
        live = []

        def sample(y):
            self.e._tick()
            self.e.calls += 1
            return self.b.cut(geometry, axis, y, bounds)

        def match(components, reference):
            matches = []
            for candidate in components:
                self.e._tick()
                overlap = self.b.intersection(candidate, reference)
                if not self.b.empty(overlap) and self.e._area(overlap) > 0:
                    matches.append(candidate)
            return matches[0] if len(matches) == 1 else None

        for lower, upper in ordered:
            self.e._tick()
            live = [c for c in live if c.low <= lower and c.high >= upper]
            live.extend(starts.get(lower if self.from_low else upper, ()))
            self.stats["cap_tests"] += 1
            middle = lower + (upper - lower) / 2.0
            quarter = (upper - lower) / 4.0
            if middle - quarter <= lower or middle + quarter >= upper:
                continue
            at_middle = sample(middle)
            if len(live) >= 4:
                yield from self._grouped_caps(geometry, axis, rings, live, lower, upper,
                                              at_middle, wanted, smallest, sample, match)
            at_low = sample(middle - quarter)
            at_high = sample(middle + quarter)
            for from_low in (self.from_low, not self.from_low):
                side = 0 if from_low else 1
                references = self.b.components(at_middle[side])
                low_parts = self.b.components(at_low[side])
                high_parts = self.b.components(at_high[side])
                for reference in references:
                    low_ref, high_ref = match(low_parts, reference), match(high_parts, reference)
                    if low_ref is None or high_ref is None:
                        continue
                    minus, constant, plus = (self.e._area(low_ref), self.e._area(reference),
                                              self.e._area(high_ref))
                    linear = (plus - minus) / 2.0
                    quadratic = (plus + minus) / 2.0 - constant
                    end0 = constant - 2 * linear + 4 * quadratic
                    end1 = constant + 2 * linear + 4 * quadratic
                    if not min(end0, end1) - self.e._tol(smallest) / 8 <= wanted <= max(end0, end1) + self.e._tol(smallest) / 8:
                        continue
                    # Planar polygon area is quadratic between vertex events.
                    # Use that only to locate a candidate; actual GEOS geometry
                    # and connectivity are checked again at the final ordinate.
                    lo, hi = -2.0, 2.0
                    for _ in range(64):
                        self.e._tick()
                        z = lo + (hi - lo) / 2.0
                        area = constant + linear * z + quadratic * z * z
                        if z in (lo, hi):
                            break
                        if (area < wanted) == from_low:
                            lo = z
                        else:
                            hi = z
                    y = middle + (lo + (hi - lo) / 2.0) * quarter
                    candidate = match(self.b.components(sample(y)[side]), reference)
                    if candidate is None:
                        continue
                    error = abs(self.e._area(candidate) - wanted)
                    if error <= self.e._tol(smallest) / 8.0:
                        yield candidate, None
                        continue
                    # Numerical interpolation may be less accurate on large
                    # coordinates: refine only this genuinely bracketed branch.
                    lo, hi = lower, upper
                    best, error_best = candidate, error
                    for _ in range(64 + self.e.o.precision * 4):
                        self.e._tick()
                        y = lo + (hi - lo) / 2.0
                        candidate = match(self.b.components(sample(y)[side]), reference)
                        if candidate is None:
                            break
                        area = self.e._area(candidate)
                        error = abs(area - wanted)
                        if error < error_best:
                            best, error_best = candidate, error
                        if error <= self.e._tol(smallest) / 64.0 or y in (lo, hi):
                            break
                        if (area < wanted) == from_low:
                            lo = y
                        else:
                            hi = y
                    if error_best <= self.e._tol(smallest) / 8.0:
                        yield best, None
