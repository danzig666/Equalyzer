"""Executable headless regression suite (requires Shapely, not needed by the plugin).

Run: python -m Equalyzer.tests.test_regression
These are real engine tests plus isolated backend/UI-method tests using doubles.
They are NOT native Qt/QGIS or Windows integration tests.
"""
import ast
import inspect
import io
import json
import math
from pathlib import Path
import platform
import random
import sys
import time
import types
import unittest
from dataclasses import replace
from shapely import from_wkb, make_valid
from shapely.geometry import Polygon, MultiPolygon, GeometryCollection, box, MultiPoint
from shapely.ops import unary_union
from shapely.affinity import translate
from ..split_engine import (VERSION, Axis, InputFeature, Part, SplitEngine, SplitOptions,
                            SplitError, SplitCancelled, area_tolerance, target_areas)
from ..output_schema import diagnostic_names, diagnostic_values

ROOT = Path(__file__).resolve().parents[1]
RECT = box(820000, 245000, 820300, 245450)
U = Polygon([(0,0),(100,0),(100,100),(70,100),(70,30),(30,30),(30,100),(0,100)])
HOLE = Polygon([(0,0),(100,0),(100,100),(0,100)], [[(30,30),(30,70),(70,70),(70,30)]])


class GeosBackend:
    area_floor = 1e-7
    measurement_name = 'test-GEOS-planar-native-units'
    def __init__(self):
        self.axes = []
    def clone(self, geom):
        return from_wkb(geom.wkb) if geom is not None else GeometryCollection()
    def translated(self, geom, dx, dy):
        return translate(geom, dx, dy)
    def empty(self, geom):
        return geom is None or geom.is_empty
    def check_supported(self, geom):
        if self.empty(geom) or geom.geom_type not in ('Polygon','MultiPolygon'):
            raise SplitError('Unsupported geometry')
        if geom.has_z:
            raise SplitError('Z is not supported')
    def valid(self, geom):
        return not self.empty(geom) and geom.is_valid
    def components(self, geom):
        if self.empty(geom):
            return []
        if geom.geom_type == 'Polygon':
            return [geom]
        return [p for g in getattr(geom, 'geoms', []) for p in self.components(g)]
    def make_valid(self, geom):
        return self.union(self.components(make_valid(geom)))
    def vertices(self, geom):
        for p in self.components(geom):
            yield from p.exterior.coords
            for ring in p.interiors:
                yield from ring.coords
    def rings(self, geom):
        polygon = self.components(geom)[0]
        return [list(polygon.exterior.coords)] + [list(r.coords) for r in polygon.interiors]
    def from_rings(self, rings):
        return Polygon(rings[0], rings[1:])
    def wkb(self, geom):
        return geom.wkb
    def contains_point(self, geom, point):
        from shapely.geometry import Point
        return geom.covers(Point(*point))
    def intersection(self, a, b):
        return self.union(self.components(a.intersection(b)))
    def eroded(self, geom, distance):
        return geom.buffer(-distance, quad_segs=8)
    def center(self, geom):
        x0,y0,x1,y1=geom.bounds
        return (x0+x1)/2, (y0+y1)/2
    def area(self, geom):
        return 0.0 if self.empty(geom) else geom.area
    planar_area = area
    def single(self, geom):
        return not self.empty(geom) and len(self.components(geom)) == 1
    def union(self, geoms):
        return unary_union([g for g in geoms if not self.empty(g)])
    def difference(self, a, b):
        return a.difference(b)
    def cut(self, geom, axis, offset, bounds):
        self.axes.append((axis.ux, axis.uy))
        xmin,ymin,xmax,ymax=bounds
        margin=max(max(xmax-xmin,ymax-ymin)*4,1e-10)
        clip=Polygon([axis.point(xmin-margin,ymin-margin),axis.point(xmax+margin,ymin-margin),
                      axis.point(xmax+margin,offset),axis.point(xmin-margin,offset)])
        return self.union(self.components(geom.intersection(clip))), self.union(self.components(geom.difference(clip)))


def compute(geometry=RECT, mode='count', value=3, angle=0, precision=3, start_point=None, repair=True, min_remainder=0.0):
    radians=math.radians(angle)
    direction=((0.0,0.0),(100*math.cos(radians),100*math.sin(radians)))
    opts=SplitOptions(mode,value,direction,start_point,precision,repair,min_remainder)
    backend=GeosBackend()
    before=geometry.wkb
    result=SplitEngine(backend,opts).compute([InputFeature(17,geometry,('kept',))])
    assert geometry.wkb==before
    assert all(abs(ux*direction[1][1]-uy*direction[1][0])<1e-9 for ux,uy in backend.axes)
    assert all(part.method in ('parallel','parallel_local','unchanged') for part in result.parts)
    return result,backend,opts


class EngineTests(unittest.TestCase):
    def test_target_remainder(self):
        result,_,_=compute(mode='area',value=40000)
        self.assertEqual(len(result.parts),4)
        for p,want in zip(result.parts,[40000,40000,40000,15000]):
            self.assertAlmostEqual(p.area,want,delta=area_tolerance(want))
        self.assertEqual([p.is_remainder for p in result.parts],[False,False,False,True])
    def test_tiny_remainder_preserved(self):
        r,_,_=compute(box(0,0,10,10),mode='area',value=99.95)
        self.assertEqual(len(r.parts),2)
        self.assertAlmostEqual(r.parts[-1].area,.05,delta=5e-8)
    def test_small_remainder_is_shared_equally(self):
        source=box(0,0,100,100.0003)  # 0.03 square metres over four parts of 2,500
        kept,_,_=compute(source,mode='area',value=2500)
        self.assertEqual([p.is_remainder for p in kept.parts],[False]*4+[True])
        r,_,_=compute(source,mode='area',value=2500,min_remainder=1)
        self.assertEqual(len(r.parts),4)
        for p in r.parts:
            self.assertFalse(p.is_remainder)
            self.assertAlmostEqual(p.target_area,2500.0075,places=9)
            self.assertAlmostEqual(p.area,2500.0075,delta=area_tolerance(2500))
        self.assertEqual(r.statistics['shared_remainders'],1)
        self.assertEqual(list(r.audits[0]['shared_remainder_targets']),[1])
        self.assertEqual(kept.statistics['shared_remainders'],0)
        self.assertNotIn('shared_remainder_targets',kept.audits[0])
    def test_remainder_at_the_limit_is_kept(self):
        for limit,count in ((15000,4),(15000.001,3)):
            r,_,_=compute(mode='area',value=40000,min_remainder=limit)
            self.assertEqual(len(r.parts),count)
            self.assertEqual(sum(p.is_remainder for p in r.parts),count-3)
    def test_each_island_shares_only_its_own_remainder(self):
        geom=MultiPolygon([box(0,0,10,20.01),box(20,0,30,25),box(40,0,50,5)])
        r,_,_=compute(geom,mode='area',value=100,min_remainder=1)
        by_island={}
        for p in r.parts:
            by_island.setdefault(round(p.geometry.centroid.x//20),[]).append((round(p.area,6),p.is_remainder))
        self.assertEqual(by_island[0],[(100.05,False)]*2)
        self.assertEqual(by_island[1],[(100,False),(100,False),(50,True)])
        self.assertEqual(by_island[2],[(50,True)])  # Smaller than one target: nothing to share with.
        self.assertEqual(r.statistics['shared_remainders'],1)
    def test_shared_remainder_can_reach_the_part_limit(self):
        self.assertEqual(len(target_areas(10000.5,1,min_remainder=1)),10000)
        with self.assertRaises(SplitError):
            target_areas(10000.5,1)
    def test_smallest_remainder_does_not_change_count_mode(self):
        a,_,_=compute(value=7); b,_,_=compute(value=7,min_remainder=1e6)
        self.assertEqual([p.geometry.wkb for p in a.parts],[p.geometry.wkb for p in b.parts])
    def test_bad_smallest_remainder(self):
        for value in (-1,math.inf,math.nan,True):
            with self.subTest(value=value), self.assertRaisesRegex(SplitError,'smallest remainder'):
                compute(mode='area',value=40000,min_remainder=value)
    def test_shared_target_is_still_audited(self):
        source=box(0,0,100,100.0003)
        r,b,o=compute(source,mode='area',value=2500,min_remainder=1)
        SplitEngine(b,o).validate_partition(source,r.parts,4,[source.area/4])
        with self.assertRaises(SplitError):
            SplitEngine(b,o).validate_partition(source,r.parts,4)
    def test_target_larger_than_source(self):
        r,_,_=compute(mode='area',value=200000)
        self.assertEqual(len(r.parts),1)
        self.assertEqual(r.parts[0].method,'unchanged')
    def test_floating_point_targets(self):
        self.assertEqual(len(target_areas(.3,.1)),3)
        self.assertAlmostEqual(sum(t[0] for t in target_areas(.3,.1)),.3)
    def test_1000_parts(self):
        r,_,_=compute(box(0,0,1000,100),value=1000)
        self.assertEqual(len(r.parts),1000)
    def test_attributes_preserved(self):
        r,_,_=compute()
        self.assertTrue(all(p.attributes==('kept',) and p.source_id==17 for p in r.parts))
    def test_exact_multiple(self):
        r,_,_=compute(mode='area',value=45000)
        self.assertEqual(len(r.parts),3)
        self.assertFalse(any(p.is_remainder for p in r.parts))
    def test_start_side_controls_remainder_position(self):
        low,_,_=compute(mode='area',value=40000,start_point=(820100,245010))
        high,_,_=compute(mode='area',value=40000,start_point=(820100,245440))
        self.assertGreater(low.parts[-1].geometry.centroid.y,high.parts[-1].geometry.centroid.y)
    def test_reversing_direction_points_does_not_reverse_sweep(self):
        r,b,o=compute(mode='area',value=40000,angle=37)
        rr=SplitEngine(b,replace(o,direction=o.direction[::-1])).compute([InputFeature(17,RECT)])
        for a,c in zip(r.parts,rr.parts):
            self.assertLess(a.geometry.symmetric_difference(c.geometry).area,.001)
    def test_concave_good_parallel_direction(self):
        r,_,_=compute(U,value=3,angle=90)
        self.assertEqual(len(r.parts),3)
        self.assertFalse(r.warnings)
    def test_hole_bisected_with_parallel_cut(self):
        r,_,_=compute(HOLE,value=2)
        self.assertLess(unary_union([p.geometry for p in r.parts]).symmetric_difference(HOLE).area,1e-7)
    def test_no_backdoor_option(self):
        with self.assertRaises(TypeError):
            SplitOptions('count',3,((0,0),(1,0)),allow_fallback=True)
        self.assertFalse(hasattr(SplitEngine,'_angles'))
    def test_impossible_parallel_direction_never_rotates(self):
        b=GeosBackend()
        engine=SplitEngine(b,SplitOptions('count',3,((0,0),(1,0)),precision=5))
        with self.assertRaisesRegex(SplitError,'parallel'):
            engine.compute([InputFeature(1,U)])
        self.assertTrue(b.axes)
        self.assertTrue(all(abs(uy)<1e-14 for ux,uy in b.axes))
    def test_multipart_all_islands_retained(self):
        geom=MultiPolygon([box(0,0,20,10),box(30,0,40,10)])
        r,_,_=compute(geom,value=3)
        self.assertEqual(len(r.parts),3)
        self.assertLess(unary_union([p.geometry for p in r.parts]).symmetric_difference(geom).area,1e-6)
    def test_multipart_impossible_count_rejected(self):
        with self.assertRaises(SplitError):
            compute(MultiPolygon([box(0,0,3,10),box(10,0,17,10)]),value=2)
    def test_multipart_target_separate_remainders(self):
        r,_,_=compute(MultiPolygon([box(0,0,3,10),box(10,0,17,10)]),mode='area',value=20)
        self.assertEqual(len(r.parts),6)
        self.assertEqual(sum(p.is_remainder for p in r.parts),2)
    def test_invalid_repair_is_explicit(self):
        g=Polygon([(0,0),(10,10),(10,0),(0,10)])
        with self.assertRaises(SplitError):
            compute(g,value=4,repair=False)
        r,_,_=compute(g,value=4)
        self.assertTrue(r.warnings)
    def test_cancelled(self):
        with self.assertRaises(SplitCancelled):
            SplitEngine(GeosBackend(),SplitOptions('count',3,((0,0),(1,0))),lambda:True).compute([InputFeature(1,RECT)])
    def test_count_limit(self):
        with self.assertRaises(SplitError):
            compute(value=10001)
    def test_target_limit(self):
        with self.assertRaises(SplitError):
            compute(mode='area',value=1e-12)
    def test_bad_direction(self):
        with self.assertRaises(SplitError):
            SplitEngine(GeosBackend(),SplitOptions('count',3,((1,1),(1,1))))
    def test_overlap_rejected(self):
        r,b,o=compute(box(0,0,100,100),value=2)
        parts=[r.parts[0],replace(r.parts[1],geometry=r.parts[0].geometry)]
        with self.assertRaisesRegex(SplitError,'Topology'):
            SplitEngine(b,o).validate_partition(box(0,0,100,100),parts,2)
    def test_incorrect_count_rejected(self):
        r,b,o=compute()
        with self.assertRaises(SplitError):
            SplitEngine(b,o).validate_partition(RECT,r.parts[:-1],3)
    def test_wrong_area_rejected(self):
        r,b,o=compute()
        with self.assertRaises(SplitError):
            SplitEngine(b,o).validate_partition(RECT,[replace(p,target_area=p.target_area+1) for p in r.parts],3)
    def test_eov_user_polygon(self):
        g=Polygon([(849216.900,247113.140),(849264.732,247295.092),(849287.387,247295.577),
                   (849287.790,247252.660),(849281.330,247202.450),(849270.190,247109.650)])
        r,_,_=compute(g,value=5,angle=11)
        self.assertEqual(len(r.parts),5)
    def test_output_schema_collisions(self):
        names=diagnostic_names(['area_val','SOURCE_FID','area_val_2'])
        self.assertEqual(names['area_val'],'area_val_3')
        self.assertEqual(names['source_fid'],'source_fid_2')
        r,_,_=compute()
        self.assertEqual(len(diagnostic_values(r.parts[0],1,'m²')),10)


# Independent randomized convex input cases: all directions must work and stay parallel.
def convex_case(seed):
    def test(self):
        rng=random.Random(seed)
        g=MultiPoint([(rng.random()*300,rng.random()*450) for _ in range(25)]).convex_hull
        if seed%2:
            g=translate(g,849200,247100)
        count=2+seed%15
        r,_,_=compute(g,value=count,angle=(seed*23.71)%180,precision=1+seed%5)
        self.assertEqual(len(r.parts),count)
    return test
for seed in range(80):
    setattr(EngineTests,'test_convex_%03d'%seed,convex_case(seed))


def compile_methods(path, class_name, names, globals_dict):
    tree=ast.parse(path.read_text(encoding="utf-8"))
    source_class=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name==class_name)
    functions=[n for n in source_class.body if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in names]
    assert len(functions)==len(names)
    cls=ast.ClassDef(name='Extracted',bases=[],keywords=[],body=functions,decorator_list=[])
    mod=ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[]))
    from ..i18n import tr
    env=dict(globals_dict, tr=tr)
    exec(compile(mod,str(path),'exec'),env)
    return env['Extracted']


class LanguageTests(unittest.TestCase):
    def test_language_selection(self):
        from .. import i18n
        original = i18n._messages
        self.addCleanup(setattr, i18n, "_messages", original)
        for locale in ("hu", "hu_HU", "HU-hu", "en_US", "de_DE", "fr", "", None):
            with self.subTest(locale=locale):
                i18n.set_language(locale)
                expected = "Előnézet" if locale in ("hu", "hu_HU", "HU-hu") else "Preview"
                self.assertEqual(i18n.tr("Preview"), expected)

    def test_catalogue_and_format_fields(self):
        from string import Formatter
        from ..i18n import _HUNGARIAN
        messages = set()
        for path in ROOT.glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "tr":
                    messages.add(ast.literal_eval(node.args[0]))
        self.assertEqual(messages, set(_HUNGARIAN))
        def fields(text):
            return [item[1:] for item in Formatter().parse(text) if item[1] is not None]
        for message, translated in _HUNGARIAN.items():
            self.assertEqual(fields(message), fields(translated), message)


class BackendContractTests(unittest.TestCase):
    def backend_class(self):
        class CRS:
            def __init__(self,value):
                self.spec=value.spec if isinstance(value,CRS) else value
            def isValid(self): return self.spec.get('valid',True)
            def isGeographic(self): return self.spec.get('geographic',False)
            def mapUnits(self): return self.spec.get('unit','m')
            def authid(self): return self.spec.get('authid','EPSG:23700')
        class Units:
            @staticmethod
            def toAbbreviatedString(unit): return unit
            @staticmethod
            def fromUnitToUnitFactor(unit,to): return {'m':1,'ft':.3048,'cm':.01,'km':1000,'us-ft':1200/3937}[unit]
        class Geometry:
            def __init__(self,area=120): self.number=area
            def isNull(self): return False
            def isEmpty(self): return False
            def area(self): return self.number
        cls=compile_methods(ROOT/'qgis_backend.py','QgisBackend',{'__init__','area','planar_area','empty'},
             dict(math=math,QgsCoordinateReferenceSystem=CRS,QgsUnitTypes=Units,SplitError=SplitError,
                  MIN_NECK_METRES=1e-3,DISTANCE_METERS='m',DISTANCE_DEGREES='deg',DISTANCE_UNKNOWN='unknown'))
        return cls,Geometry
    def test_area_equals_raw_geometry(self):
        cls,g=self.backend_class()
        for unit in ('m','ft','cm','km','us-ft'):
            b=cls({'unit':unit})
            self.assertEqual(b.area(g(123.456)),123.456)
            self.assertEqual(b.unit_abbrev,unit+'²')
            self.assertTrue(b.measurement_name.startswith('planar:'))
    def test_geographic_rejected(self):
        cls,_=self.backend_class()
        with self.assertRaisesRegex(SplitError,'planar'):
            cls({'geographic':True,'unit':'deg'})
    def test_invalid_crs_rejected(self):
        cls,_=self.backend_class()
        with self.assertRaises(SplitError): cls({'valid':False})
    def test_unknown_units_rejected(self):
        cls,_=self.backend_class()
        with self.assertRaises(SplitError): cls({'unit':'unknown'})
    def test_custom_crs_preserved(self):
        cls,_=self.backend_class()
        b=cls({'authid':''})
        self.assertEqual(b.measurement_name,'planar:custom CRS')
    def test_no_alternate_mode_accepted(self):
        cls,_=self.backend_class()
        self.assertEqual(list(inspect.signature(cls).parameters),['crs'])
        with self.assertRaises(TypeError): cls({'unit':'m'},ellipsoid='GRS80')
        with self.assertRaises(TypeError): cls({'unit':'m'},planar=False)
    def test_tolerance_floor_native_units(self):
        cls,_=self.backend_class()
        self.assertAlmostEqual(cls({'unit':'ft'}).area_floor,1e-7/(.3048**2))
        self.assertAlmostEqual(cls({'unit':'ft'}).neck_width,1e-3/.3048)
    def test_no_measurement_project_calls_in_backend(self):
        tree=ast.parse((ROOT/'qgis_backend.py').read_text(encoding="utf-8"))
        names={n.id for n in ast.walk(tree) if isinstance(n,ast.Name)}
        self.assertNotIn('QgsDistanceArea',names)
        self.assertNotIn('QgsProject',names)


# Lightweight UI doubles exercise the actual source methods, not a rewritten controller.
class Label:
    def __init__(self): self.text=''; self.visible=False
    def setText(self,text): self.text=text
    def show(self): self.visible=True
    def hide(self): self.visible=False
class Color:
    def __init__(self,*args): self.args=args; self.alpha=255
    def setAlpha(self,alpha): self.alpha=alpha
class Item:
    def __init__(self,text): self.text=text; self.values={}
    def setToolTip(self, text): self.tooltip = text
    def setTextAlignment(self, alignment): self.alignment = alignment
    def setData(self,role,value): self.values[role]=value
    def data(self,role): return self.values.get(role)
class Table:
    def __init__(self): self.items={}; self.selected=None; self.count=0; self.blocked=False; self.callback=None
    def selectionModel(self): return self
    def selectedRows(self,column):
        return [] if self.selected is None else [types.SimpleNamespace(row=lambda:self.selected)]
    def item(self,r,c): return self.items.get((r,c))
    def rowCount(self): return self.count
    def setRowCount(self,count):
        self.count=count
        self.items={key:item for key,item in self.items.items() if key[0]<count}
        if self.selected is not None and self.selected>=count: self.clearSelection()
    def clearSelection(self): self.selected=None; self.emit()
    def selectRow(self,row): self.selected=row; self.emit()
    def emit(self):
        if not self.blocked and self.callback: self.callback()
    def blockSignals(self,value): old=self.blocked; self.blocked=value; return old
    def setItem(self,row,col,item): self.items[row,col]=item
    def show(self): pass
    def hide(self): pass
class Geometry:
    def __init__(self,other): self.geometry=other.geometry if isinstance(other,Geometry) else other
    def transform(self,transform): self.geometry=translate(self.geometry,transform.shift,0)
class Transform:
    def __init__(self,source,destination,project): self.shift=destination
class Band:
    fail=False
    def __init__(self,canvas,kind): self.disposed=False; self.geometry=None; self.visible=False; self.styles={}; canvas.items.append(self)
    def setColor(self,c): self.styles['color']=c
    def setFillColor(self,c): self.styles['fill']=c
    def setStrokeColor(self,c): self.styles['stroke']=c
    def setSecondaryStrokeColor(self,c): self.styles['secondary']=c
    def setWidth(self,w): self.styles['width']=w
    def setZValue(self,z): self.styles['z']=z
    def setToGeometry(self,g,layer):
        if self.fail: raise RuntimeError('simulated renderer error')
        self.geometry=g.geometry
    def show(self): self.visible=True
class Canvas:
    def __init__(self): self.crs=0; self.items=[]
    def mapSettings(self): return self
    def destinationCrs(self): return self.crs


def dialog_double():
    def dispose(canvas,band):
        if band is not None: band.disposed=True
    env=dict(qt_enum=lambda owner,group,name:name,Qt=object(),_dispose_band=dispose,
             QgsGeometry=Geometry,QgsCoordinateTransform=Transform,QgsRubberBand=Band,QColor=Color,
             QgsProject=types.SimpleNamespace(instance=lambda:None),QTableWidgetItem=Item,
             POLYGON_TYPE='polygon',WARNING='warning',PALETTE=['blue','green','red'],
             QgsCoordinateReferenceSystem=lambda crs:crs)
    names={'_preview_number','_clear_highlight','_selected_part_index','_table_selection_changed','_clear_bands',
           '_invalidate','_clear_preview_only','_clear_side','_render_preview','_map_crs_changed','_backend_args',
           '_shared_message'}
    cls=compile_methods(ROOT/'polygon_splitter.py','SplitPreviewDialog',names,env)
    d=cls(); d.canvas=Canvas(); d.closed=False; d.highlight_band=None; d._highlighted_index=None
    d.result=compute()[0]; d.bands=[]; d.source_crs='source'; d.unit='m²'; d.active_tool=None
    d.table=Table(); d.table.callback=d._table_selection_changed
    d.selection_info=Label(); d.status=Label(); d.side_status=Label()
    d.plugin=types.SimpleNamespace(log=lambda *args:None)
    d._update_controls=lambda:None
    d._render_preview()
    return d


class HighlightTests(unittest.TestCase):
    def test_preview_area_formatting(self):
        number = dialog_double()._preview_number
        self.assertEqual(number(2400.000007), "2400.00")
        self.assertEqual(number(-0.000007, True), "≈0.00")
        self.assertEqual(number(-0.0, True), "0.00")
        self.assertEqual(number(0.1251, True), "+0.13")
        self.assertEqual(number(-0.1251, True), "-0.13")
        self.assertEqual(float(number(1e-8)), 1e-8)

    def test_preview_tooltips_keep_unrounded_values(self):
        d = dialog_double()
        part = d.result.parts[0]
        for col, value in enumerate((part.area, part.target_area, part.area_error), 1):
            self.assertEqual(d.table.item(0, col).tooltip, repr(float(value)) + " m²")
        self.assertEqual(d.table.item(0, 1).text, "45000.00")

    def tearDown(self): Band.fail=False
    def test_table_click_highlights_corresponding_part(self):
        d=dialog_double(); d.table.selectRow(1)
        self.assertEqual(d._highlighted_index,1)
        self.assertTrue(d.highlight_band.visible)
        self.assertTrue(d.highlight_band.geometry.equals(d.result.parts[1].geometry))
    def test_switch_disposes_previous_overlay(self):
        d=dialog_double(); d.table.selectRow(0); old=d.highlight_band; d.table.selectRow(2)
        self.assertTrue(old.disposed); self.assertEqual(d._highlighted_index,2)
    def test_selection_clear_removes_highlight(self):
        d=dialog_double(); d.table.selectRow(0); old=d.highlight_band; d.table.clearSelection()
        self.assertTrue(old.disposed); self.assertIsNone(d.highlight_band)
    def test_highlight_above_preview_with_strong_outline(self):
        d=dialog_double(); d.table.selectRow(0)
        self.assertGreaterEqual(d.highlight_band.styles['width'],4)
        self.assertEqual(d.highlight_band.styles['z'],10000)
        self.assertIn('secondary',d.highlight_band.styles)
    def test_preview_clear_cleans_highlight_and_selection(self):
        d=dialog_double(); d.table.selectRow(2); old=d.highlight_band; d._clear_preview_only()
        self.assertIsNone(d.result); self.assertFalse(d.bands)
        self.assertIsNone(d.highlight_band); self.assertTrue(old.disposed)
        self.assertEqual(d.table.rowCount(),0)
    def test_repeated_preview_keeps_selection(self):
        d=dialog_double(); d.table.selectRow(1); d._render_preview()
        self.assertEqual(d._highlighted_index,1)
    def test_crs_change_reprojects_highlight_only_not_result(self):
        d=dialog_double(); d.table.selectRow(1); original=d.result.parts[1].geometry.wkb
        d.canvas.crs=1000; d._map_crs_changed()
        self.assertEqual(d._highlighted_index,1)
        self.assertTrue(d.highlight_band.geometry.equals(translate(d.result.parts[1].geometry,1000,0)))
        self.assertEqual(d.result.parts[1].geometry.wkb,original)
    def test_side_change_invalidates_highlight(self):
        d=dialog_double(); d.table.selectRow(0); old=d.highlight_band; d._clear_side()
        self.assertIsNone(d.highlight_band); self.assertTrue(old.disposed)
    def test_closed_dialog_cannot_rehighlight(self):
        d=dialog_double(); d.closed=True; d.table.selectRow(0)
        self.assertIsNone(d.highlight_band)
    def test_bad_row_data_cannot_select_different_part(self):
        d=dialog_double(); d.table.item(0,0).setData('UserRole',123456); d.table.selectRow(0)
        self.assertIsNone(d.highlight_band)
    def test_renderer_failure_leaves_no_overlay(self):
        d=dialog_double(); Band.fail=True; d.table.selectRow(0)
        self.assertIsNone(d.highlight_band)
        self.assertIn('Cannot display',d.selection_info.text)
    def test_backend_args_only_source_crs(self):
        d=dialog_double(); self.assertEqual(d._backend_args(),{'crs':'source'})
    def test_signal_is_connected_to_selection_change(self):
        source=(ROOT/'polygon_splitter.py').read_text(encoding="utf-8")
        self.assertIn('self.table.itemSelectionChanged.connect(self._table_selection_changed)',source)
        self.assertIn('"SelectRows"',source)
        self.assertIn('"SingleSelection"',source)
        tree=ast.parse(source)
        attrs={n.attr for n in ast.walk(tree) if isinstance(n,ast.Attribute)}
        self.assertNotIn('fallback',attrs)
        self.assertNotIn('measurement',attrs)
        self.assertNotIn('ellipsoid',attrs)
        self.assertNotIn('areaUnits',attrs)


def run(report_directory=None):
    start=time.monotonic(); output=io.StringIO()
    suite=unittest.TestSuite(unittest.defaultTestLoader.loadTestsFromTestCase(c)
                             for c in (EngineTests,BackendContractTests,HighlightTests))
    result=unittest.TextTestRunner(stream=output,verbosity=2).run(suite)
    summary={'version':VERSION,'tests_run':result.testsRun,'failures':len(result.failures),
             'errors':len(result.errors),'skipped':len(result.skipped),
             'seconds':round(time.monotonic()-start,3),
             'python':platform.python_version(),'environment':platform.platform(),
             'engine_backend':'Shapely/GEOS; native planar areas; actual production engine',
             'UI_tests':'Actual production selection/preview methods with test doubles, NOT native Qt',
             'backend_tests':'Actual backend initialization/area methods with test doubles, NOT native QGIS',
             'native_QGIS_executed':False,'native_Windows_executed':False}
    text=output.getvalue(); print(text); print(json.dumps(summary,indent=2))
    if report_directory:
        path=Path(report_directory); path.mkdir(parents=True,exist_ok=True)
        (path/'regression_test_log.txt').write_text(text,encoding='utf-8')
        (path/'regression_test_results.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    return result

if __name__=='__main__':
    result=run(ROOT/'tests'/'reports')
    sys.exit(0 if result.wasSuccessful() else 1)
