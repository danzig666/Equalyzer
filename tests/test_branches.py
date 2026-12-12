"""General local-parallel regression matrix, independent coverage checks.

Run: python -m Equalyzer.tests.test_branches
Shapely is TEST ONLY. No native QGIS / Qt claims are made by this suite.
"""
import io
import json
import math
from pathlib import Path
import platform
import sys
import time
import unittest
from unittest.mock import patch
from shapely.geometry import Polygon, MultiPolygon, box, shape
from shapely.ops import unary_union
from shapely.affinity import rotate, translate, scale
from .test_regression import compute, GeosBackend, U, HOLE, ROOT
from ..split_engine import (VERSION, InputFeature, Part, SplitEngine, SplitOptions,
                            SplitError, SplitCancelled, area_tolerance)
from ..parallel_branches import BranchPartitioner, BranchSearchLimit, _Span
from ..geometry_audit import audit_edges, BoundaryAuditError
from ..conforming_edges import conform_partition


def comb(widths=(10,20,30), unit=1000.0, hub_units=2.0):
    x=0.0; arms=[]
    for width in widths:
        arms.append(box(x,-unit/width,x+width,0)); x+=width+10
    width=x-10
    return unary_union(arms+[box(0,0,width,unit*hub_units/width)])


TWO_HOLES = box(0,0,200,100).difference(unary_union([box(30,30,70,70),box(130,30,170,70)]))
H = unary_union([box(0,0,20,100),box(80,0,100,100),box(20,40,80,60)])
SOURCE = shape(json.loads((ROOT/'tests'/'data'/'irregular_eov.geojson').read_text(encoding="utf-8"))['features'][0]['geometry'])


def transformed(g, angle=0, factor=1, offset=(838000,237000)):
    g=scale(g,xfact=factor,yfact=factor,origin=(0,0))
    return translate(rotate(g,angle,origin=(0,0)),*offset)


class BranchTests(unittest.TestCase):
    def verify(self,g,r,b,mode,value):
        # Independent Shapely postconditions, not just the engine's own audit.
        parts=[p.geometry for p in r.parts]
        self.assertTrue(all(p.geom_type=='Polygon' and p.is_valid and p.area>0 for p in parts))
        combined=unary_union(parts)
        bound=max(1e-7,g.area*1e-9)
        self.assertLessEqual(g.symmetric_difference(combined).area,bound)
        self.assertLessEqual(max(0,sum(p.area for p in parts)-combined.area),bound)
        self.assertLessEqual(combined.boundary.hausdorff_distance(g.boundary),
                             max(1e-7,max(abs(v) for v in g.bounds)*3e-13))
        for i,p in enumerate(parts):
            for q in parts[:i]:
                self.assertLessEqual(p.intersection(q).area,bound)
        self.assertEqual(sum(len(p.interiors) for p in b.components(combined)),
                         sum(len(p.interiors) for p in b.components(g)))
        for part in r.parts:
            self.assertLessEqual(abs(part.geometry.area-part.target_area),area_tolerance(part.target_area))
            self.assertEqual(part.attributes,('kept',))
        if mode=='count':
            self.assertEqual(len(parts),value)
            self.assertFalse(any(p.is_remainder for p in r.parts))
        else:
            tail=g.area%value
            approximate_exact=tail<=area_tolerance(value) or value-tail<=area_tolerance(value)
            self.assertEqual(sum(p.is_remainder for p in r.parts),0 if approximate_exact else 1)
            if not approximate_exact:
                self.assertTrue(r.parts[-1].is_remainder)
        self.assertTrue(all(a['parallel_edges_verified'] and a['source_boundary_verified'] for a in r.audits))

    def test_example_five_at_native_coordinates(self):
        r,b,_=compute(SOURCE,value=5)
        self.verify(SOURCE,r,b,'count',5)
        self.assertTrue(r.statistics['branch_components'])
        self.assertAlmostEqual(r.parts[0].target_area,144658.7140040016,places=6)

    def test_exact_whole_target_is_not_remainder(self):
        r,b,_=compute(U,mode='area',value=U.area)
        self.assertFalse(r.parts[0].is_remainder)
        self.assertEqual(r.parts[0].method,'unchanged')

    def test_known_infeasible_U_three_rejected(self):
        # At horizontal directions each isolated upper arm is 2100, less than
        # 7200/3=2400; a three-way connected parallel partition is not produced.
        with self.assertRaises(SplitError):
            compute(U,value=3,angle=0,precision=1)

    def test_budget_failure_does_not_claim_infeasibility(self):
        original=BranchPartitioner.__init__
        def limited(obj,*args,**kwargs):
            original(obj,*args,**kwargs);obj.max_states=0
        with patch.object(BranchPartitioner,'__init__',limited):
            with self.assertRaisesRegex(SplitError,'does not prove'):
                compute(U,value=4)

    def test_branch_cancellation_and_guard_cleanup(self):
        b=GeosBackend(); e=SplitEngine(b,SplitOptions('count',4,((0,0),(1,0))))
        partitioner=BranchPartitioner(e,True)
        calls=[0]
        def canceled():
            calls[0]+=1
            return calls[0]>35
        e.cancelled=canceled
        with self.assertRaises(SplitCancelled):
            partitioner.solve(U,[(U.area/4,False)]*4)
        self.assertIsNone(e._search_guard)
        self.assertLess(calls[0],45)

    def test_diagonal_balanced_partition_is_rejected(self):
        source=box(0,0,10,10)
        triangles=[Polygon([(0,0),(10,0),(10,10)]),Polygon([(0,0),(10,10),(0,10)])]
        b=GeosBackend()
        with self.assertRaises(BoundaryAuditError):
            audit_edges(b,source,triangles,unary_union(triangles),(1,0))
        with self.assertRaises(SplitError):
            conform_partition(b,source,triangles,(1,0))

    def test_tiny_hole_loss_is_rejected(self):
        b=GeosBackend();g=box(0,0,100,100).difference(box(50,50,50+1e-8,50+1e-8))
        with self.assertRaises(BoundaryAuditError):
            audit_edges(b,g,[box(0,0,100,100)],box(0,0,100,100),(1,0))

    def test_multipart_local_keeps_all_islands(self):
        g=MultiPolygon([U,translate(U,250,0)])
        r,b,_=compute(g,value=8)
        self.verify(g,r,b,'count',8)
        self.assertEqual({p.component for p in r.parts},{1,2})

    def test_multipart_area_has_one_remainder_per_original_island(self):
        g=MultiPolygon([comb(hub_units=2.25),translate(comb(hub_units=2.75),250,0)])
        r,b,_=compute(g,mode='area',value=1000)
        self.assertEqual(len(r.parts),12)
        self.assertEqual(sum(p.is_remainder for p in r.parts),2)
        self.assertEqual({round(p.target_area) for p in r.parts if p.is_remainder},{250,750})
        self.assertLess(g.symmetric_difference(unary_union([p.geometry for p in r.parts])).area,1e-6)

    def test_conforming_edges_keep_original_source(self):
        g=transformed(TWO_HOLES,17);before=g.wkb
        r,b,_=compute(g,value=14,angle=17,precision=1)
        self.verify(g,r,b,'count',14)
        self.assertEqual(g.wkb,before)
        for audit in r.audits:
            if audit.get('shared_nodes_conformed'):
                self.assertLessEqual(audit['max_node_displacement'],audit['node_displacement_limit'])

    def test_span_zero_copy_slicing(self):
        s=_Span([(1000,False)]*10000+[(250,True)])
        self.assertIs(s[3:].data,s.data)
        self.assertEqual(s[-1],(250,True))
        self.assertEqual(len(s[3:-1]),9997)

    def test_preview_local_method_and_highlight_are_kept(self):
        from .test_regression import dialog_double
        d=dialog_double()
        d.result.parts[0].method='parallel_local'
        d._render_preview();d.table.selectRow(0)
        self.assertIsNotNone(d.highlight_band)
        self.assertEqual(d._highlighted_index,0)


def matrix_test(factory,angle,mode,value,factor=1,offset=(838000,237000),precision=1):
    def test(self):
        g=transformed(factory(),angle,factor,offset)
        wanted=value*factor*factor if mode=='area' else value
        r,b,_=compute(g,mode=mode,value=wanted,angle=angle,precision=precision)
        self.verify(g,r,b,mode,wanted)
    return test


# Families are constructed with known feasible branch masses, not arbitrary
# shapes treated as 'must succeed' without a geometric reason.
for arms in (2,3,5,8,12):
    for angle in (0,17,45,89,131):
        widths=tuple(7+i*3 for i in range(arms))
        setattr(BranchTests,'test_comb_%d_count_angle_%d'%(arms,angle),
                matrix_test(lambda w=widths:comb(w),angle,'count',arms+2))
        setattr(BranchTests,'test_comb_%d_remainder_angle_%d'%(arms,angle),
                matrix_test(lambda w=widths:comb(w,hub_units=2.25),angle,'area',1000))
for count in (4,5):
    for angle in (0,17,45,89,131):
        setattr(BranchTests,'test_U_%d_angle_%d'%(count,angle),matrix_test(lambda:U,angle,'count',count))
for count in (7,8,9,10,12):
    for angle in (0,17,45,89,131):
        setattr(BranchTests,'test_hole_%d_angle_%d'%(count,angle),matrix_test(lambda:HOLE,angle,'count',count))
for angle in (0,15,17,30,45,89,90,131):
    setattr(BranchTests,'test_two_holes_angle_%d'%angle,matrix_test(lambda:TWO_HOLES,angle,'count',14))
    setattr(BranchTests,'test_H_angle_%d'%angle,matrix_test(lambda:H,angle,'count',8))
for factor in (.01,1,100):
    for precision in (1,3,5):
        setattr(BranchTests,'test_scale_%s_precision_%d'%(str(factor).replace('.','_'),precision),
                matrix_test(comb,27,'count',5,factor=factor,offset=(0,0),precision=precision))
for angle in (17,45,89,131):
    def make_example():
        return translate(SOURCE,-838000,-237000)
    setattr(BranchTests,'test_example_rotation_%d'%angle,matrix_test(make_example,angle,'count',5))


def run(report_directory=None):
    start=time.monotonic();out=io.StringIO()
    result=unittest.TextTestRunner(stream=out,verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(BranchTests))
    summary=dict(version=VERSION,tests_run=result.testsRun,failures=len(result.failures),errors=len(result.errors),
                 skipped=len(result.skipped),seconds=round(time.monotonic()-start,3),python=platform.python_version(),
                 environment=platform.platform(),backend='Actual production algorithm with Shapely/GEOS test backend',
                 native_QGIS_executed=False,native_Windows_executed=False)
    text=out.getvalue();print(text);print(json.dumps(summary,indent=2))
    if report_directory:
        dest=Path(report_directory);dest.mkdir(parents=True,exist_ok=True)
        (dest/'branch_test_log.txt').write_text(text,encoding='utf-8')
        (dest/'branch_test_results.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    return result

if __name__=='__main__':
    result=run(ROOT/'tests'/'reports')
    sys.exit(0 if result.wasSuccessful() else 1)
