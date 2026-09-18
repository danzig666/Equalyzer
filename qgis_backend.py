"""QGIS geometry/measurement adapter. No QgsProject, layer or widget access.

Construct this adapter inside the worker using a copied source CRS.
Area is always QgsGeometry.area(), in the square of the source coordinate unit.
No project ellipsoid, project display unit, or alternate measurement is consulted.
"""
import math
from qgis.core import (
    Qgis, QgsCoordinateReferenceSystem, QgsGeometry, QgsPoint, QgsPointXY,
    QgsUnitTypes, QgsWkbTypes,
)
from .split_engine import SplitError


def qgis_enum(group, name, legacy_owner=None, legacy_name=None):
    enum_group = getattr(Qgis, group, None)
    if enum_group is not None and hasattr(enum_group, name):
        return getattr(enum_group, name)
    return getattr(legacy_owner, legacy_name)


POLYGON_TYPE = qgis_enum("GeometryType", "Polygon", QgsWkbTypes, "PolygonGeometry")
DISTANCE_UNKNOWN = qgis_enum("DistanceUnit", "Unknown", QgsUnitTypes, "DistanceUnknownUnit")
DISTANCE_DEGREES = qgis_enum("DistanceUnit", "Degrees", QgsUnitTypes, "DistanceDegrees")
DISTANCE_METERS = qgis_enum("DistanceUnit", "Meters", QgsUnitTypes, "DistanceMeters")
WKB_POLYGON = qgis_enum("WkbType", "Polygon", QgsWkbTypes, "Polygon")
WKB_MULTIPOLYGON = qgis_enum("WkbType", "MultiPolygon", QgsWkbTypes, "MultiPolygon")
WKB_COLLECTION = qgis_enum("WkbType", "GeometryCollection", QgsWkbTypes, "GeometryCollection")


class QgisBackend:
    def __init__(self, crs):
        self.crs = QgsCoordinateReferenceSystem(crs)
        if not self.crs.isValid():
            raise SplitError("A forrásréteg vetülete nincs érvényesen megadva.")
        self.distance_unit = self.crs.mapUnits()
        if self.crs.isGeographic() or self.distance_unit == DISTANCE_DEGREES:
            raise SplitError("A plugin kizárólag síkbeli területmérést használ a forrásréteg vetületében. "
                             "A fok alapú forrást előbb exportáld megfelelő síkbeli vetületbe (például EOV). "
                             "A projekt megjelenítési vetületének átállítása önmagában nem elegendő.")
        if self.distance_unit == DISTANCE_UNKNOWN:
            raise SplitError("A forrásréteg koordináta-mértékegysége ismeretlen; adj meg érvényes síkbeli vetületet.")
        # Preserve the actual coordinate unit even for centimetres or US survey
        # feet; do not relabel raw geometry area as a different square unit.
        length_label = QgsUnitTypes.toAbbreviatedString(self.distance_unit)
        if not length_label:
            raise SplitError("A forrásréteg koordináta-mértékegysége nem azonosítható.")
        self.unit_abbrev = length_label + "²"
        metres_per_unit = QgsUnitTypes.fromUnitToUnitFactor(self.distance_unit, DISTANCE_METERS)
        square_metres_per_unit = metres_per_unit * metres_per_unit
        if not math.isfinite(square_metres_per_unit) or square_metres_per_unit <= 0:
            raise SplitError("A forrásréteg hosszúságegysége nem használható síkbeli területméréshez.")
        # Conversion is ONLY for the numerical tolerance floor, never for areas.
        self.area_floor = 1e-7 / square_metres_per_unit
        self.measurement_name = "planar:" + (self.crs.authid() or "custom CRS")

    @staticmethod
    def clone(geom):
        return QgsGeometry(geom) if geom is not None else QgsGeometry()

    @staticmethod
    def translated(geom, dx, dy):
        result = QgsGeometry(geom)
        code = result.translate(dx, dy)
        if not QgisBackend._success(code):
            raise SplitError("A számítási origó eltolása sikertelen.")
        return result

    @staticmethod
    def empty(geom):
        return geom is None or geom.isNull() or geom.isEmpty()

    def check_supported(self, geom):
        if self.empty(geom):
            raise SplitError("Üres geometria.")
        if geom.type() != POLYGON_TYPE:
            raise SplitError("Csak poligon- vagy multipoligon-geometria dolgozható fel.")
        wkb = geom.wkbType()
        if QgsWkbTypes.hasZ(wkb) or QgsWkbTypes.hasM(wkb):
            raise SplitError("Ez a változat 2D poligonokat kezel. A Z/M-adatok csendes elvesztése helyett "
                             "leállt a feldolgozás; készíts kifejezetten 2D munkamásolatot.")
        if QgsWkbTypes.isCurvedType(wkb):
            raise SplitError("Íves geometria nem dolgozható fel közvetlenül; készíts szakaszos 2D munkamásolatot.")

    @staticmethod
    def valid(geom):
        return geom is not None and not geom.isNull() and geom.isGeosValid()

    def components(self, geom):
        if self.empty(geom):
            return []
        flat = QgsWkbTypes.flatType(geom.wkbType())
        if flat == WKB_POLYGON:
            return [QgsGeometry(geom)]
        if flat in (WKB_MULTIPOLYGON, WKB_COLLECTION):
            result = []
            for part in geom.asGeometryCollection():
                result.extend(self.components(part))
            return result
        # Lower-dimensional debris from an explicitly requested makeValid has
        # zero polygon area. A whole non-polygon input is rejected above.
        return []

    def make_valid(self, geom):
        repaired = geom.makeValid()
        if self.empty(repaired):
            raise SplitError("A geometriajavítás nem adott poligont: " + repaired.lastError())
        polygons = self.components(repaired)
        if not polygons:
            raise SplitError("A javítás után csak pont-/vonalgeometria maradt.")
        return self.union(polygons)

    @staticmethod
    def vertices(geom):
        for point in geom.vertices():
            yield float(point.x()), float(point.y())

    def rings(self, geom):
        """All original rings of a single polygon, in source coordinates."""
        polygons = self.components(geom)
        if len(polygons) != 1:
            raise SplitError("Az ágkezelés egy összefüggő poligont vár.")
        return [[(float(p.x()), float(p.y())) for p in ring]
                for ring in polygons[0].asPolygon()]

    @staticmethod
    def from_rings(rings):
        return QgsGeometry.fromPolygonXY([[QgsPointXY(*p) for p in ring] for ring in rings])

    @staticmethod
    def wkb(geom):
        return bytes(geom.asWkb())

    @staticmethod
    def contains_point(geom, point):
        return geom.intersects(QgsGeometry.fromPointXY(QgsPointXY(*point)))

    def intersection(self, a, b):
        result = a.intersection(b)
        if result.lastError():
            raise SplitError("Geometriai metszethiba: " + result.lastError())
        return self.union(self.components(result))

    @staticmethod
    def center(geom):
        point = geom.boundingBox().center()
        return float(point.x()), float(point.y())

    def area(self, geom):
        if self.empty(geom):
            return 0.0
        return float(geom.area())

    def planar_area(self, geom):
        return 0.0 if self.empty(geom) else float(geom.area())

    def single(self, geom):
        return not self.empty(geom) and len(self.components(geom)) == 1

    def union(self, geoms):
        geoms = [g for g in geoms if not self.empty(g)]
        if not geoms:
            return QgsGeometry()
        if len(geoms) == 1:
            return QgsGeometry(geoms[0])
        merged = QgsGeometry.unaryUnion(geoms)
        if merged.isNull() or merged.lastError():
            raise SplitError("Poligon-egyesítési hiba: " + merged.lastError())
        return merged

    def difference(self, a, b):
        result = a.difference(b)
        if result.lastError():
            raise SplitError("Geometriai különbségképzési hiba: " + result.lastError())
        return result

    @staticmethod
    def _success(code):
        try:
            return int(getattr(code, "value", code)) == 0
        except (TypeError, ValueError):
            return False

    def cut(self, geom, axis, offset, bounds):
        """Return complete low/high sides; never filter small positive areas.

        QgsPoint (not the removed QgsPointXY overload) is used for splitGeometry.
        Native splitting keeps outer-boundary vertices except at intersections.
        A half-plane overlay is used only for degenerate/tangent trial cuts.
        """
        xmin, ymin, xmax, ymax = bounds
        margin = max(xmax - xmin, ymax - ymin) * 4.0
        margin = max(margin, 1e-10)
        p1 = axis.point(xmin - margin, offset)
        p2 = axis.point(xmax + margin, offset)
        work = QgsGeometry(geom)
        try:
            result = work.splitGeometry([QgsPoint(*p1), QgsPoint(*p2)], False)
        except (TypeError, RuntimeError):
            result = None
        if isinstance(result, tuple) and len(result) >= 2 and self._success(result[0]):
            low, high = [], []
            pieces = [work] + list(result[1])
            for item in pieces:
                for piece in self.components(item):
                    point = piece.pointOnSurface().asPoint()
                    _, y = axis.project((point.x(), point.y()))
                    (low if y <= offset else high).append(piece)
            if low and high:
                return self.union(low), self.union(high)
        # Valid trial cuts can touch vertices or fail the split engine's tolerance.
        points = [axis.point(xmin - margin, ymin - margin),
                  axis.point(xmax + margin, ymin - margin),
                  axis.point(xmax + margin, offset),
                  axis.point(xmin - margin, offset)]
        ring = [QgsPointXY(*p) for p in points + [points[0]]]
        clip = QgsGeometry.fromPolygonXY([ring])
        below = geom.intersection(clip)
        if below.lastError():
            raise SplitError("Vágási metszethiba: " + below.lastError())
        above = geom.difference(clip)
        if above.lastError():
            raise SplitError("Vágási különbséghiba: " + above.lastError())
        return self.union(self.components(below)), self.union(self.components(above))
