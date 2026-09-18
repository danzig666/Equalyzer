"""Equalyzer QGIS plugin entry point (lazy import also permits engine tests)."""

def classFactory(iface):
    from .polygon_splitter import PolygonSplitter
    return PolygonSplitter(iface)
