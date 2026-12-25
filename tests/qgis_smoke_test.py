"""Native PyQGIS checks, without Shapely or any additional Python package.

In the QGIS Python console:
    from Equalyzer.tests.qgis_smoke_test import run
    run(iface)

Without a graphical QGIS window (initialized QgsApplication):
    run()

The tests create local memory layers, but do not add/remove user project layers
or edit source data. GUI checks briefly draw/clear preview bands and restore the
previous map tool. Saved Equalyzer settings are restored after the UI check.
This suite must actually be run on the target QGIS build before claiming native
integration has been tested there.
"""
import io
import json
import math
import unittest
from pathlib import Path
from qgis.PyQt import sip
from qgis.PyQt.QtCore import QEventLoop, QTimer, QSettings, Qt
from qgis.PyQt.QtTest import QTest
from qgis.PyQt.QtGui import QIcon
from qgis.core import (Qgis, QgsApplication, QgsProject, QgsGeometry, QgsFields,
                       QgsCoordinateReferenceSystem, QgsCoordinateTransform,
                       QgsFeature, QgsVectorLayer, QgsSnappingConfig, QgsRectangle,
                       QgsUnitTypes, QgsPointXY, NULL)
from ..split_engine import VERSION, SplitEngine, SplitOptions, InputFeature, SplitError, area_tolerance
from ..parallel_branches import BranchSearchLimit
from ..qgis_backend import QgisBackend, qgis_enum
from ..polygon_splitter import (PolygonSplitter, SplitPreviewDialog, CaptureTool,
                                SplitTask, build_output_layer, _new_field, qt_enum)

IFACE = None
RECT = "POLYGON ((820000 245000,820300 245000,820300 245450,820000 245450,820000 245000))"
U_SHAPE = "POLYGON ((0 0,100 0,100 100,70 100,70 30,30 30,30 100,0 100,0 0))"
HOLE = "POLYGON ((0 0,100 0,100 100,0 100,0 0),(30 30,30 70,70 70,70 30,30 30))"


def backend(crs=None):
    return QgisBackend(crs or QgsCoordinateReferenceSystem("EPSG:23700"))


def split(wkt=RECT, mode="count", value=3, angle=0, crs=None, attributes=(), min_remainder=0.0):
    b = backend(crs)
    options = SplitOptions(mode, value, (
        (0, 0), (100 * math.cos(math.radians(angle)), 100 * math.sin(math.radians(angle)))), min_remainder=min_remainder)
    geometry = QgsGeometry.fromWkt(wkt)
    before = bytes(geometry.asWkb())
    r = SplitEngine(b,options).compute([InputFeature(17,geometry,attributes)])
    assert bytes(geometry.asWkb()) == before, "source geometry mutated"
    return r, b, options


class QgisTests(unittest.TestCase):
    def assert_area_unit(self, backend, unit):
        # QGIS translates the abbreviation, e.g. "ft" becomes "láb" in Hungarian.
        expected = qgis_enum("DistanceUnit", unit, QgsUnitTypes, "Distance" + unit)
        self.assertEqual(backend.distance_unit, expected)
        self.assertEqual(backend.unit_abbrev, QgsUnitTypes.toAbbreviatedString(expected) + "²")

    def test_native_synthetic_projected_cases(self):
        path = Path(__file__).parent / "data" / "crs_cases.json"
        fixtures = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(len(fixtures), 144)
        for case in fixtures:
            epsg = case["epsg"]
            b = backend(QgsCoordinateReferenceSystem("EPSG:{}".format(epsg)))
            source = QgsGeometry.fromWkt(case["wkt"])
            options = SplitOptions(case["mode"], case["value"], case["direction"],
                                   repair_invalid=False)
            shifts = (0, .001, .01, .1, 1, 10) if (epsg, case["id"]) == (32634, "D05") else (0,)
            for dx in shifts:
                with self.subTest(epsg=epsg, case=case["id"], shift=dx):
                    g = b.translated(source, dx, 0) if dx else source
                    engine = SplitEngine(b, options)
                    if case["count"] == 0:
                        with self.assertRaises(SplitError) as caught:
                            engine.compute([InputFeature(1, g)])
                        self.assertNotIsInstance(caught.exception.__cause__, BranchSearchLimit)
                        continue
                    result = engine.compute([InputFeature(1, g)])
                    self.assertEqual(len(result.parts), case["count"])
                    self.assertEqual(sum(p.is_remainder for p in result.parts), case["remainders"])
                    nominal = (case["value"] if case["mode"] == "area"
                               else b.area(g) / case["count"])
                    for part in result.parts:
                        if not part.is_remainder:
                            self.assertAlmostEqual(part.target_area, nominal,
                                                   delta=area_tolerance(nominal, b.area_floor))
                            self.assertLessEqual(abs(b.area(part.geometry) - nominal),
                                                 area_tolerance(nominal, b.area_floor))
                    self.assertTrue(result.audits[0]["parallel_edges_verified"])
                    self.assertTrue(result.audits[0]["source_boundary_verified"])

    def test_native_count(self):
        r, b, _ = split()
        self.assertEqual(len(r.parts),3)
        for p in r.parts:
            self.assertLess(abs(b.area(p.geometry)-45000),.005)
            self.assertTrue(p.geometry.isGeosValid())

    def test_native_target_and_remainder(self):
        r, _, _ = split(mode="area",value=40000)
        self.assertEqual(len(r.parts),4)
        for p,a in zip(r.parts,[40000,40000,40000,15000]):
            self.assertLess(abs(p.area-a),.005)

    def test_native_small_remainder(self):
        r,_,_=split("POLYGON ((0 0,10 0,10 10,0 10,0 0))",mode="area",value=99.95)
        self.assertEqual(len(r.parts),2)
        self.assertLess(abs(r.parts[1].area-.05),1e-6)

    def test_native_small_remainder_is_shared(self):
        wkt = ("POLYGON ((848000 247000,848100 247000,848100 247100.0003,"
               "848000 247100.0003,848000 247000))")
        self.assertEqual(len(split(wkt, mode="area", value=2500)[0].parts), 5)
        r, b, _ = split(wkt, mode="area", value=2500, min_remainder=1)
        self.assertEqual(len(r.parts), 4)
        total = b.area(QgsGeometry.fromWkt(wkt))
        for part in r.parts:
            self.assertFalse(part.is_remainder)
            self.assertLessEqual(abs(part.area - total / 4), area_tolerance(total / 4))
        output = build_output_layer(b.crs, QgsFields(), r, b.unit_abbrev, "SHARED")
        self.assertEqual({f["remainder"] for f in output.getFeatures()}, {False})

    def test_native_oblique(self):
        split(angle=37,value=7)

    def test_native_hole(self):
        r,_,_=split(HOLE,value=2)
        union=QgsGeometry.unaryUnion([p.geometry for p in r.parts])
        self.assertLess(union.symDifference(QgsGeometry.fromWkt(HOLE)).area(),1e-5)

    def test_native_concave_good_parallel_direction(self):
        r,_,_=split(U_SHAPE,value=3,angle=90)
        self.assertEqual(len(r.parts),3)
        self.assertFalse(r.warnings)
        self.assertTrue(all(p.method=="parallel" for p in r.parts))

    def test_native_parallel_only_rejects_bad_direction(self):
        with self.assertRaises(SplitError):
            split(U_SHAPE,value=3)

    def test_native_local_U_four(self):
        r, b, _ = split(U_SHAPE, value=4)
        self.assertEqual(len(r.parts), 4)
        self.assertGreater(r.statistics["branch_components"], 0)
        self.assertTrue(all(p.method == "parallel_local" for p in r.parts))
        self.assertTrue(all(p.geometry.isGeosValid() and b.single(p.geometry) for p in r.parts))

    def test_native_local_hole_cycle_seven(self):
        r, b, _ = split(HOLE, value=7)
        self.assertEqual(len(r.parts), 7)
        union = b.union([p.geometry for p in r.parts])
        self.assertLess(union.symDifference(QgsGeometry.fromWkt(HOLE)).area(), 1e-5)
        self.assertEqual(sum(len(b.rings(g))-1 for g in b.components(union)), 1)

    def test_native_local_two_holes_oblique(self):
        wkt = ("POLYGON ((0 0,200 0,200 100,0 100,0 0),"
               "(30 30,30 70,70 70,70 30,30 30),"
               "(130 30,130 70,170 70,170 30,130 30))")
        b = backend()
        source = QgsGeometry.fromWkt(wkt)
        for angle in (0, 17, 45, 89, 131):
            with self.subTest(angle=angle):
                rad = math.radians(angle)
                c, s = math.cos(rad), math.sin(rad)
                rings = [[(838000+x*c-y*s, 237000+x*s+y*c) for x,y in ring]
                         for ring in b.rings(source)]
                rotated = b.from_rings(rings)
                r, _, _ = split(rotated.asWkt(17), value=14, angle=angle)
                self.assertEqual(len(r.parts), 14)
                self.assertTrue(all(a["parallel_edges_verified"] and a["source_boundary_verified"]
                                    for a in r.audits))
                self.assertTrue(all(p.geometry.isGeosValid() and b.single(p.geometry) for p in r.parts))

    def test_native_irregular_fixture(self):
        path = Path(__file__).parent / "data" / "irregular_eov.geojson"
        layer = QgsVectorLayer(str(path), "Equalyzer fixture - not registered", "ogr")
        self.assertTrue(layer.isValid())
        feature = next(layer.getFeatures())
        before = bytes(feature.geometry().asWkb())
        b = backend(layer.crs())
        r = SplitEngine(b, SplitOptions("count",5,((0,0),(1,0)))).compute(
            [InputFeature(feature.id(), feature.geometry())])
        self.assertEqual(len(r.parts),5)
        self.assertEqual(bytes(feature.geometry().asWkb()),before)
        self.assertTrue(all(a["parallel_edges_verified"] for a in r.audits))

    def test_native_local_remainder_not_per_branch(self):
        # Three 1000-unit arms, a 2000-unit hub, and a 250-unit final remainder.
        wkt = ("POLYGON ((0 0,0 -100,10 -100,10 0,20 0,20 -50,40 -50,40 0,"
               "50 0,50 -33.333333333333336,80 -33.333333333333336,80 0,"
               "80 28.125,0 28.125,0 0))")
        r, b, _ = split(wkt, mode="area", value=1000)
        self.assertEqual(len(r.parts),6)
        self.assertEqual(sum(p.is_remainder for p in r.parts),1)
        self.assertTrue(r.parts[-1].is_remainder)
        self.assertLess(abs(r.parts[-1].area-250),1e-4)
        self.assertTrue(all(b.single(p.geometry) for p in r.parts))

    def test_native_roundoff_sliver_does_not_veto_a_good_cut(self):
        wkt = ("POLYGON ((125.776 61.929,80.233 41.89,80.237 62.943,87.192 66.003,87.195 77.89,"
               "49.935 61.495,49.931 40.121,75.889 51.543,75.887 39.978,-0.255 6.475,-0.253 18.04,"
               "42.41 36.812,42.414 58.186,-0.248 39.414,-0.248 40.679,-1.36 45.944,-1.528 46.189,"
               "124.612 101.485,124.671 101.398,125.783 96.134,125.783 94.869,94.617 81.156,"
               "94.615 69.269,125.78 82.982,125.776 61.929))")
        r, b, _ = split(wkt, value=3, angle=23.749855)
        self.assertEqual(len(r.parts), 3)
        self.assertTrue(all(b.single(p.geometry) for p in r.parts))

    def test_native_hairline_strip_is_not_a_connection(self):
        # Impossible request at EOV coordinates, formerly "solved" with a strip
        # about 100 nm wide between two separate pieces.
        wkt = ("POLYGON ((848000 247000,848210 247000,848210 247060,848060 247060,848060 247120,"
               "848180 247120,848180 247180,848060 247180,848060 247240,848240 247240,"
               "848240 247300,848000 247300,848000 247000))")
        with self.assertRaises(SplitError):
            split(wkt, value=5, angle=90)

    def test_native_neck_of_the_source_polygon_is_kept(self):
        wkt = ("POLYGON ((0 0,100 0,100 50,110 50,110 0,210 0,210 100,110 100,"
               "110 50.0001,100 50.0001,100 100,0 100,0 0))")
        r, _, _ = split(wkt, value=3, angle=90)
        self.assertEqual(len(r.parts), 3)

    def test_native_translation_keeps_planar_units(self):
        b = backend()
        source = QgsGeometry.fromWkt(RECT)
        local = b.translated(source,-820000,-245000)
        self.assertAlmostEqual(b.area(local),b.area(source),places=7)
        self.assertLess(source.symDifference(b.translated(local,820000,245000)).area(),1e-7)

    def test_native_diagonal_partition_is_rejected(self):
        from ..geometry_audit import audit_edges
        b = backend()
        source = QgsGeometry.fromWkt("POLYGON ((0 0,10 0,10 10,0 10,0 0))")
        parts = [QgsGeometry.fromWkt("POLYGON ((0 0,10 0,10 10,0 0))"),
                 QgsGeometry.fromWkt("POLYGON ((0 0,10 10,0 10,0 0))")]
        with self.assertRaises(SplitError):
            audit_edges(b,source,parts,b.union(parts),(1,0))

    def test_native_whole_target_not_remainder(self):
        r, _, _ = split(value=135000,mode="area")
        self.assertEqual(len(r.parts),1)
        self.assertFalse(r.parts[0].is_remainder)

    def test_native_multipart(self):
        wkt="MULTIPOLYGON (((0 0,20 0,20 10,0 10,0 0)),((30 0,40 0,40 10,30 10,30 0)))"
        r,_,_=split(wkt,value=3)
        self.assertEqual(len(r.parts),3)

    def test_native_multipart_impossible(self):
        wkt="MULTIPOLYGON (((0 0,3 0,3 10,0 10,0 0)),((10 0,17 0,17 10,10 10,10 0)))"
        with self.assertRaises(SplitError):
            split(wkt,value=2)

    def test_native_area_is_raw_source_geometry_area(self):
        r,b,_=split()
        self.assert_area_unit(b, "Meters")
        self.assertEqual(b.area(QgsGeometry.fromWkt(RECT)),135000.0)
        for part in r.parts:
            self.assertEqual(part.area,part.geometry.area())

    def test_native_project_measurement_settings_have_no_effect(self):
        project=QgsProject.instance()
        old_unit,old_ellipsoid,old_dirty=project.areaUnits(),project.ellipsoid(),project.isDirty()
        try:
            project.setEllipsoid("GRS80")
            project.setAreaUnits(qgis_enum("AreaUnit","Hectares",QgsUnitTypes,"AreaHectares"))
            r,b,_=split(mode="area",value=40000)
            self.assert_area_unit(b, "Meters")
            self.assertEqual(len(r.parts),4)
            self.assertLess(abs(r.parts[-1].area-15000),.005)
        finally:
            project.setAreaUnits(old_unit)
            project.setEllipsoid(old_ellipsoid)
            project.setDirty(old_dirty)

    def test_native_feet_are_not_relabelled_as_square_metres(self):
        crs=QgsCoordinateReferenceSystem()
        self.assertTrue(crs.createFromProj("+proj=aeqd +lat_0=47 +lon_0=21 +datum=WGS84 +units=ft +no_defs"))
        b=backend(crs)
        self.assert_area_unit(b, "Feet")
        self.assertEqual(b.area(QgsGeometry.fromWkt("POLYGON ((0 0,10 0,10 10,0 10,0 0))")),100.0)

    def test_native_removed_options_cannot_be_passed(self):
        with self.assertRaises(TypeError):
            QgisBackend(QgsCoordinateReferenceSystem("EPSG:23700"),planar=False)
        with self.assertRaises(TypeError):
            SplitOptions("count",3,((0,0),(1,0)),allow_fallback=True)

    def test_native_geographic_planar_rejected(self):
        for epsg in (4326, 4258):
            with self.subTest(epsg=epsg), self.assertRaises(SplitError):
                backend(QgsCoordinateReferenceSystem("EPSG:{}".format(epsg)))

    def test_native_Z_rejected(self):
        with self.assertRaises(SplitError):
            split("POLYGON Z ((0 0 5,10 0 5,10 10 5,0 10 5,0 0 5))",value=2)

    def test_native_invalid_repair_reported(self):
        r,_,_=split("POLYGON ((0 0,10 10,10 0,0 10,0 0))",value=4)
        from ..i18n import tr
        warning = tr("Feature {} was repaired on a working copy. Validation uses the repaired geometry.")
        self.assertIn(warning.format(17), r.warnings)

    def test_native_output_and_attribute_collisions(self):
        fields=QgsFields()
        fields.append(_new_field("source_fid","String"))
        fields.append(_new_field("area_val","Double"))
        r,b,_=split(attributes=("original",42.5))
        before=set(QgsProject.instance().mapLayers())
        output=build_output_layer(b.crs,fields,r,b.unit_abbrev,"SMOKE")
        self.assertEqual(output.featureCount(),3)
        self.assertEqual(set(QgsProject.instance().mapLayers()),before)
        self.assertGreaterEqual(output.fields().indexFromName("source_fid_2"),0)
        self.assertGreaterEqual(output.fields().indexFromName("area_val_2"),0)
        for f in output.getFeatures():
            self.assertEqual(f["source_fid"],"original")
            self.assertEqual(f["area_val"],42.5)
            self.assertEqual(f["source_fid_2"],17)
        self.assertEqual(output.crs(),b.crs)

    def test_native_field_types_unknown_to_memory_layers(self):
        big = 2 ** 64 - 1
        for kind, value, expected in (
                ("UInt", 2 ** 32 - 1, 2 ** 32 - 1), ("ULongLong", 2 ** 63 - 1, 2 ** 63 - 1),
                ("ULongLong", big, str(big)), ("Float", 0.5, 0.5), ("UInt", None, None)):
            with self.subTest(kind=kind, value=value):
                field = _new_field("ID", kind)
                field.setAlias("Alias")
                fields = QgsFields()
                fields.append(field)
                r, b, _ = split(attributes=(value,))
                output = build_output_layer(b.crs, fields, r, b.unit_abbrev, "TYPES")
                self.assertEqual(output.fields()[0].alias(), "Alias")
                for f in output.getFeatures():
                    got = f["ID"]
                    self.assertEqual(None if got == NULL else got, expected)

    def test_native_custom_CRS(self):
        crs=QgsCoordinateReferenceSystem()
        self.assertTrue(crs.createFromProj("+proj=aeqd +lat_0=47.53129 +lon_0=21.62591 +datum=WGS84 +units=m +no_defs"))
        r,b,_=split("POLYGON ((0 0,100 0,100 100,0 100,0 0))",value=3,crs=crs)
        output=build_output_layer(crs,QgsFields(),r,b.unit_abbrev,"CUSTOM_CRS")
        self.assertEqual(output.crs(),crs)
        self.assertTrue(output.crs().isValid())

    def test_native_icons_render(self):
        for mode in ("area","count"):
            icon=QIcon(PolygonSplitter.icon_path(mode))
            self.assertFalse(icon.isNull())
            for size in (16,24,32,48):
                self.assertFalse(icon.pixmap(size,size).isNull())

    def test_native_task_completion(self):
        finished=[]
        loop=QEventLoop()
        timer=QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        def callback(task,success):
            finished.append((success,task.error,len(task.result.parts) if task.result else 0))
            loop.quit()
        args=dict(crs=QgsCoordinateReferenceSystem("EPSG:23700"))
        task=SplitTask([InputFeature(1,QgsGeometry.fromWkt(RECT))],
                       SplitOptions("count",3,((0,0),(1,0))),args,callback)
        QgsApplication.taskManager().addTask(task)
        timer.start(30000)
        execute=getattr(loop,"exec",None) or loop.exec_
        execute()  # Test wait only; production never calls exec/exec_.
        timer.stop()
        if not finished:
            task.callback=None
            task.cancel()
        self.assertTrue(finished,"QGIS task did not finish within 30 seconds")
        self.assertEqual(finished[0],(True,None,3))

    def test_gui_capture_cleanup_and_snapping(self):
        if IFACE is None:
            self.skipTest("No iface supplied: GUI/map tool test not run")
        canvas=IFACE.mapCanvas()
        previous=canvas.mapTool()
        config=QgsSnappingConfig(canvas.snappingUtils().config())
        callbacks=[]
        tool=CaptureTool(canvas,2,callbacks.append)
        canvas.setMapTool(tool)
        tool.cancel()
        QgsApplication.processEvents()
        self.assertEqual(callbacks,[None])
        self.assertEqual(canvas.snappingUtils().config(),config)
        if previous is not None:
            self.assertIs(canvas.mapTool(),previous)

    def test_gui_preview_reject_cleanup(self):
        if IFACE is None:
            self.skipTest("No iface supplied: GUI/dialog test not run")
        settings=QSettings()
        saved={key:settings.value(key) for key in settings.allKeys() if key.startswith("Equalyzer/")}
        source=QgsVectorLayer("Polygon?crs=EPSG:23700","Equalyzer smoke test — not added","memory")
        feature=QgsFeature()
        feature.setGeometry(QgsGeometry.fromWkt(RECT))
        ok, feats=source.dataProvider().addFeatures([feature])
        self.assertTrue(ok)
        source.selectByIds([feats[0].id()])
        plugin=PolygonSplitter(IFACE)  # No initGui: no duplicate toolbar/menu.
        dialog=None
        try:
            dialog=SplitPreviewDialog(plugin,source,"count")
            dialog.direction_points=((0,0),(1,0))
            dialog.result,b,_=split()
            dialog.unit=b.unit_abbrev
            dialog._render_preview()
            self.assertEqual(len(dialog.bands),3)
            self.assertFalse(hasattr(dialog,"measurement"))
            self.assertFalse(hasattr(dialog,"fallback"))
            dialog.table.selectRow(1)
            self.assertEqual(dialog._highlighted_index,1)
            self.assertIsNotNone(dialog.highlight_band)
            first_highlight=dialog.highlight_band
            dialog.table.selectRow(2)
            self.assertTrue(sip.isdeleted(first_highlight))
            self.assertEqual(dialog._highlighted_index,2)
            dialog._render_preview()
            self.assertEqual(dialog._highlighted_index,2)
            highlight=dialog.highlight_band
            dialog._clear_side()
            self.assertTrue(sip.isdeleted(highlight))
            self.assertIsNone(dialog.highlight_band)
            self.assertIsNone(dialog.result)
            self.assertFalse(dialog.bands)
            dialog.result,_,_=split()
            dialog._render_preview()
            # Exercise an actual table mouse click, not just direct selection.
            dialog.show()
            QgsApplication.processEvents()
            table = dialog.table
            self.assertTrue(table.verticalHeader().isHidden())
            self.assertEqual(table.item(0, 1).text(), "45000.00")
            self.assertEqual(float(table.item(0, 1).toolTip().split()[0]),
                             dialog.result.parts[0].area)
            heights = []
            for width, height in ((460, 530), (760, 820)):
                dialog.resize(width, height)
                QgsApplication.processEvents()
                self.assertLessEqual(abs(table.horizontalHeader().length() - table.viewport().width()), 1)
                heights.append(table.height())
            self.assertGreater(heights[1], max(200, heights[0]))
            rect=dialog.table.visualItemRect(dialog.table.item(0,0))
            QTest.mouseClick(dialog.table.viewport(),qt_enum(Qt,"MouseButton","LeftButton"),
                             pos=rect.center())
            QgsApplication.processEvents()
            self.assertEqual(dialog._highlighted_index,0)
            expected=QgsGeometry(dialog.result.parts[0].geometry)
            expected.transform(QgsCoordinateTransform(dialog.source_crs,
                               IFACE.mapCanvas().mapSettings().destinationCrs(),QgsProject.instance()))
            self.assertLess(dialog.highlight_band.asGeometry().symDifference(expected).area(),1e-6)
            last_highlight=dialog.highlight_band
            dialog.reject()
            self.assertTrue(sip.isdeleted(last_highlight))
            self.assertIsNone(dialog.highlight_band)
            self.assertTrue(dialog.closed)
            self.assertFalse(dialog.bands)
        finally:
            if dialog is not None:
                dialog._cleanup()
                dialog.deleteLater()
            settings.remove("Equalyzer")
            for key,value in saved.items():
                settings.setValue(key,value)


    def test_gui_smallest_remainder(self):
        if IFACE is None:
            self.skipTest("No iface supplied: GUI/dialog test not run")
        from ..i18n import tr
        settings=QSettings()
        saved={key:settings.value(key) for key in settings.allKeys() if key.startswith("Equalyzer/")}
        source=QgsVectorLayer("Polygon?crs=EPSG:23700","Equalyzer smoke test — not added","memory")
        feature=QgsFeature()
        feature.setGeometry(QgsGeometry.fromWkt(RECT))
        ok, feats=source.dataProvider().addFeatures([feature])
        self.assertTrue(ok)
        source.selectByIds([feats[0].id()])
        dialog=None
        try:
            settings.remove("Equalyzer")
            dialog=SplitPreviewDialog(PolygonSplitter(IFACE),source,"area")
            self.assertEqual(dialog.min_remainder.text(),tr("Off"))
            dialog.direction_points=((0,0),(1,0))
            self.assertEqual(dialog._options().min_remainder,0)
            dialog.value.setValue(44999)
            dialog.min_remainder.setValue(5)
            options=dialog._options()
            self.assertEqual(options.min_remainder,5)
            dialog.result=SplitEngine(backend(),options).compute(dialog.features)
            dialog._render_preview()
            self.assertEqual(dialog.table.rowCount(),3)
            self.assertEqual(dialog.table.item(0,2).text(),"45000.00")
            self.assertIn(tr("\nSmall remainders shared equally among the parts: {}.").format(1),dialog.status.text())
            dialog.min_remainder.setValue(2)  # A changed limit must discard the preview.
            self.assertIsNone(dialog.result)
            dialog.reject()
            dialog.deleteLater()
            dialog=SplitPreviewDialog(PolygonSplitter(IFACE),source,"area")
            self.assertEqual(dialog.min_remainder.value(),2)
        finally:
            if dialog is not None:
                dialog._cleanup()
                dialog.deleteLater()
            settings.remove("Equalyzer")
            for key,value in saved.items():
                settings.setValue(key,value)


def run(iface=None, report_path=None):
    """Return unittest result; optionally write the native log to report_path."""
    global IFACE
    IFACE=iface
    print("Equalyzer " + VERSION + " native smoke test | QGIS " + Qgis.QGIS_VERSION)
    output=io.StringIO()
    suite=unittest.defaultTestLoader.loadTestsFromTestCase(QgisTests)
    result=unittest.TextTestRunner(stream=output,verbosity=2).run(suite)
    text=output.getvalue()
    print(text)
    if report_path:
        with open(report_path,"w",encoding="utf-8") as handle:
            handle.write("Equalyzer " + VERSION + " | QGIS " + Qgis.QGIS_VERSION + "\n" + text)
    IFACE=None
    return result
