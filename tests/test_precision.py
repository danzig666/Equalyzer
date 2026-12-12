"""Regression cases for nominal areas, branch contacts and numerical stability."""
import math
import unittest
from dataclasses import replace

from shapely import MultiPolygon, Polygon, box
from shapely.affinity import rotate
from shapely.ops import unary_union

from ..parallel_branches import BranchPartitioner, BranchSearchLimit, _Ring, _Span
from ..split_engine import (InputFeature, SplitEngine, SplitError, SplitOptions,
                            area_tolerance, target_areas)
from .test_branches import comb, transformed
from .test_regression import GeosBackend, HOLE, compute

HORIZONTAL = ((0, 0), (1, 0))
CORE = box(0, 0, 10, 10).difference(box(3, 2, 7, 8))
ARM = unary_union([box(-4, 9, 0, 10), box(-4, 2, -3, 9)])
HOOKS = unary_union([CORE, ARM, rotate(ARM, 180, origin=(5, 5))])


class PrecisionTests(unittest.TestCase):
    def test_rounding_dust_is_shared_without_redefining_the_request(self):
        for height in (19.99999901, 20.00000099):
            with self.subTest(height=height):
                r, _, _ = compute(box(0, 0, 10, height), mode="area", value=100)
                self.assertEqual(len(r.parts), 2)
                self.assertTrue(all(p.target_area == 100 and not p.is_remainder for p in r.parts))
                errors = [abs(p.geometry.area - 100) for p in r.parts]
                self.assertLessEqual(max(errors), area_tolerance(100))
                self.assertEqual(max(errors), r.audits[0]["max_absolute_area_error"])

    def test_one_target_roundoff_and_real_shortfall(self):
        rect = box(849200, 247100, 849210.1, 247120.7)
        r, _, _ = compute(rect, mode="area", value=209.07)
        self.assertFalse(r.parts[0].is_remainder)
        self.assertEqual(r.parts[0].target_area, 209.07)
        self.assertTrue(target_areas(99.99, 100)[0][1])
        self.assertTrue(target_areas(100.01, 100)[1][1])

    def test_audit_measures_geometry_instead_of_trusting_cached_values(self):
        source = box(0, 0, 10, 20.00000099)
        r, b, opts = compute(source, mode="area", value=100)
        changed = [replace(p, area=100) for p in r.parts]
        audit = SplitEngine(b, opts).validate_partition(source, changed, 2)
        self.assertEqual(audit["measured_output_area"], source.area)
        self.assertGreater(audit["max_absolute_area_error"], 0)

    def test_adjusted_target_cannot_hide_excess(self):
        source = box(0, 0, 10, 20.00000099)
        r, b, opts = compute(source, mode="area", value=100)
        edge = 9.99999995
        parts = [replace(r.parts[0], geometry=box(0, 0, 10, edge)),
                 replace(r.parts[1], geometry=box(0, edge, 10, 20.00000099),
                         target_area=100.0000099)]
        with self.assertRaises(SplitError):
            SplitEngine(b, opts).validate_partition(source, parts, 2)

    def test_island_budget_scales_per_part(self):
        for delta, feasible in ((.000002, True), (.000006, False)):
            islands = MultiPolygon([box(0, 0, 10, 50+delta), box(20, 0, 30, 50-delta)])
            if not feasible:
                with self.assertRaises(SplitError):
                    compute(islands, value=10)
                continue
            r, _, _ = compute(islands, value=10)
            self.assertEqual([p.component for p in r.parts], [1]*5 + [2]*5)
            self.assertTrue(all(p.target_area == 100 for p in r.parts))
            self.assertTrue(all(abs(p.geometry.area-100) <= area_tolerance(100) for p in r.parts))

    def test_residual_islands_share_error_and_keep_the_remainder(self):
        e = SplitEngine(GeosBackend(), SplitOptions("area", 100, HORIZONTAL))
        rem = [box(0, 0, 10, 50.000002), box(20, 0, 30, 51.999998)]
        jobs = BranchPartitioner(e, True)._allocate(rem, _Span([(100, False)]*10 + [(20, True)]))
        self.assertEqual(len(jobs), 2)
        self.assertEqual(sum(flag for _, plan in jobs for _, flag in plan), 1)
        for g, plan in jobs:
            self.assertAlmostEqual(g.area, math.fsum(a for a, _ in plan))
            for a, flag in plan:
                self.assertLessEqual(abs(a-(20 if flag else 100)), area_tolerance(100))

    def test_hooks_stay_attached_in_both_modes_at_every_search_level(self):
        upper = CORE.intersection(box(0, 5, 10, 10)).union(ARM)
        lower = rotate(upper, 180, origin=(5, 5))
        for mode, value in (("area", 49), ("count", 2)):
            for level in range(1, 6):
                with self.subTest(mode=mode, level=level):
                    r, _, _ = compute(HOOKS, mode=mode, value=value, precision=level)
                    self.assertEqual(len(r.parts), 2)
                    self.assertTrue(all(any(p.geometry.equals(g) for p in r.parts)
                                        for g in (lower, upper)))
                    self.assertGreater(r.statistics["branch_grouped_tests"], 0)

    def test_grouped_contact_away_from_midpoint_and_reverse_preference(self):
        for angle in (0, 17, 45, 65.877, 90, 131):
            g = transformed(HOOKS, angle)
            start = transformed(box(4, 9, 6, 10), angle).centroid
            with self.subTest(angle=angle):
                r, _, _ = compute(g, "area", 53, angle=angle, start_point=(start.x, start.y))
                self.assertEqual([p.is_remainder for p in r.parts], [False, True])
                for p, expected in zip(r.parts, (53, 45)):
                    self.assertAlmostEqual(p.geometry.area, expected, delta=area_tolerance(expected))
                self.assertLess(unary_union([p.geometry for p in r.parts]).symmetric_difference(g).area,
                                1e-7)

    def test_translated_rotated_hole_keeps_all_ten_pieces(self):
        locations = [(838000, 237000)] + [(353559+x, 5262189) for x in (0, .001, .01, .1, 1, 10)]
        for origin in locations:
            g = transformed(HOLE, 65.877, offset=origin)
            with self.subTest(origin=origin):
                r, _, _ = compute(g, value=10, angle=65.877, precision=1)
                self.assertEqual(len(r.parts), 10)
                self.assertTrue(all(p.geometry.is_valid for p in r.parts))
                self.assertLessEqual(r.audits[0]["max_relative_area_error"], 1e-7)

    def test_collapsed_event_does_not_create_a_ring(self):
        e = SplitEngine(GeosBackend(), SplitOptions("count", 2, HORIZONTAL))
        g = Polygon([(0, 0), (1, 1), (2, 0)])
        axis = e._axis(g, 0)
        ring = _Ring(g.exterior.coords, axis)
        self.assertEqual(ring.path(0, 1, axis.project((1, 1))[1]), [])

    def test_constant_width_uses_one_trial_per_cut(self):
        r, _, _ = compute(box(0, 0, 250, 1), value=250)
        self.assertEqual(r.statistics["cut_evaluations"], 249)

    def test_sweep_storage_tracks_changed_edges(self):
        g = comb(range(1, 129))
        engine = SplitEngine(GeosBackend(), SplitOptions("count", 130, HORIZONTAL))
        bp = BranchPartitioner(engine, True)
        _, _, _, layers = bp._events_and_chords(g, engine._axis(g, 0))
        self.assertEqual(sum(map(len, layers)), 129)
        for field in ("max_cells", "max_crossings"):
            bp = BranchPartitioner(engine, True)
            setattr(bp, field, 2)
            with self.assertRaises(BranchSearchLimit):
                bp._events_and_chords(g, engine._axis(g, 0))


if __name__ == "__main__":
    unittest.main()
