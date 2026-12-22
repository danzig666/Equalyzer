"""QGIS geometry/measurement adapter. No QgsProject, layer or widget access.

Construct this adapter inside the worker using a copied source CRS.
Area is always QgsGeometry.area(), in the square of the source coordinate unit.
No project ellipsoid, project display unit, or alternate measurement is consulted.
"""
from .i18n import tr
import math
from qgis.core import (
    Qgis, QgsCoordinateReferenceSystem, QgsGeometry, QgsPoint, QgsPointXY,
    QgsUnitTypes, QgsWkbTypes,
)
from .split_engine import MIN_NECK_METRES, SMALL_REMAINDER_SQUARE_METRES, SplitError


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
            raise SplitError(tr("The source layer has no valid CRS."))
        self.distance_unit = self.crs.mapUnits()
        if self.crs.isGeographic() or self.distance_unit == DISTANCE_DEGREES:
            raise SplitError(tr("Equalyzer measures planar area in the source CRS. Export degree-based layers to a suitable projected CRS first. Changing the map CRS alone is insufficient."))
        if self.distance_unit == DISTANCE_UNKNOWN:
            raise SplitError(tr("Unknown source coordinate unit. Choose a valid projected CRS."))
        # Preserve the actual coordinate unit even for centimetres or US survey
        # feet; do not relabel raw geometry area as a different square unit.
        length_label = QgsUnitTypes.toAbbreviatedString(self.distance_unit)
        if not length_label:
            raise SplitError(tr("Cannot identify the source coordinate unit."))
        self.unit_abbrev = length_label + "²"
        metres_per_unit = QgsUnitTypes.fromUnitToUnitFactor(self.distance_unit, DISTANCE_METERS)
        square_metres_per_unit = metres_per_unit * metres_per_unit
        if not math.isfinite(square_metres_per_unit) or square_metres_per_unit <= 0:
            raise SplitError(tr("The source length unit cannot be used for planar area measurement."))
        # Conversion is ONLY for these limits, never for areas.
        self.area_floor = 1e-7 / square_metres_per_unit
        self.neck_width = MIN_NECK_METRES / metres_per_unit
        self.small_remainder = SMALL_REMAINDER_SQUARE_METRES / square_metres_per_unit
        self.measurement_name = "planar:" + (self.crs.authid() or "custom CRS")

    @staticmethod
    def clone(geom):
        return QgsGeometry(geom) if geom is not None else QgsGeometry()

    @staticmethod
    def translated(geom, dx, dy):
        result = QgsGeometry(geom)
        code = result.translate(dx, dy)
        if not QgisBackend._success(code):
            raise SplitError(tr("Could not shift the calculation origin."))
        return result

    @staticmethod
    def empty(geom):
        return geom is None or geom.isNull() or geom.isEmpty()

    def check_supported(self, geom):
        if self.empty(geom):
            raise SplitError(tr("Empty geometry."))
        if geom.type() != POLYGON_TYPE:
            raise SplitError(tr("Only polygon and multipolygon features are supported."))
        wkb = geom.wkbType()
        if QgsWkbTypes.hasZ(wkb) or QgsWkbTypes.hasM(wkb):
            raise SplitError(tr("Only 2D polygons are supported. Create a 2D working copy to avoid silently discarding Z or M values."))
        if QgsWkbTypes.isCurvedType(wkb):
            raise SplitError(tr("Convert curves to straight segments in a 2D working copy first."))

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
            raise SplitError(tr("Geometry repair returned no polygon: ") + repaired.lastError())
        polygons = self.components(repaired)
        if not polygons:
            raise SplitError(tr("Only points or lines remained after repair."))
        return self.union(polygons)

    @staticmethod
    def vertices(geom):
        for point in geom.vertices():
            yield float(point.x()), float(point.y())

    def rings(self, geom):
        """All original rings of a single polygon, in source coordinates."""
        polygons = self.components(geom)
        if len(polygons) != 1:
            raise SplitError(tr("Branch handling requires one connected polygon."))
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
            raise SplitError(tr("Geometry intersection failed: ") + result.lastError())
        return self.union(self.components(result))

    @staticmethod
    def eroded(geom, distance):
        """Shrunken test copy for the neck check, never an output geometry."""
        return geom.buffer(-distance, 8)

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
            raise SplitError(tr("Polygon union failed: ") + merged.lastError())
        return merged

    def difference(self, a, b):
        result = a.difference(b)
        if result.lastError():
            raise SplitError(tr("Geometry difference failed: ") + result.lastError())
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
            raise SplitError(tr("Cut intersection failed: ") + below.lastError())
        above = geom.difference(clip)
        if above.lastError():
            raise SplitError(tr("Cut difference failed: ") + above.lastError())
        return self.union(self.components(below)), self.union(self.components(above))
