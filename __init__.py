"""Equalyzer QGIS plugin entry point (lazy import also permits engine tests)."""

def classFactory(iface):
    from qgis.PyQt.QtCore import QSettings
    from qgis.core import QgsApplication
    from .i18n import set_language

    set_language(QSettings().value("locale/userLocale") or QgsApplication.locale())
    from .polygon_splitter import PolygonSplitter
    return PolygonSplitter(iface)
