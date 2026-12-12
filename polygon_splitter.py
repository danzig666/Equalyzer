"""Equalyzer — QGIS UI, map tools, cancellable tasks and atomic output.
Original plugin author: Abel Koszeghy.

The source layer is never edited. Geometry computation operates on snapshots,
not layer/project QObjects. Qt/renderer/provider operations stay on the GUI thread.
"""
import json
import math
import os
import traceback
from qgis.PyQt import sip
from qgis.PyQt.QtCore import Qt, QSettings, QTimer, QMetaType
from qgis.PyQt.QtGui import QIcon, QColor
try:  # QAction moved to QtGui in Qt6.
    from qgis.PyQt.QtGui import QAction
except ImportError:
    from qgis.PyQt.QtWidgets import QAction
from qgis.PyQt.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGroupBox,
    QLabel, QPushButton, QDoubleSpinBox, QSpinBox, QCheckBox,
    QMessageBox, QDialogButtonBox, QProgressBar, QTableWidget,
    QTableWidgetItem, QHeaderView, QAbstractItemView,
)
from qgis.core import (
    Qgis, QgsApplication, QgsTask, QgsProject, QgsVectorLayer, QgsFeature,
    QgsFields, QgsField, QgsFieldConstraints, QgsDefaultValue,
    QgsGeometry, QgsCoordinateReferenceSystem,
    QgsCoordinateTransform, QgsPointXY, QgsMessageLog, QgsWkbTypes,
    QgsUnitTypes, QgsVectorLayerSimpleLabeling, QgsPalLayerSettings,
    QgsTextFormat, QgsFillSymbol,
)
from qgis.gui import QgsMapToolEmitPoint, QgsRubberBand, QgsSnapIndicator
from .qgis_backend import QgisBackend, qgis_enum, POLYGON_TYPE
from .split_engine import VERSION, InputFeature, SplitOptions, SplitEngine, SplitError, SplitCancelled
from .output_schema import DIAGNOSTIC_FIELDS, diagnostic_names, diagnostic_values

LINE_TYPE = qgis_enum("GeometryType", "Line", QgsWkbTypes, "LineGeometry")
INFO = qgis_enum("MessageLevel", "Info", Qgis, "Info")
WARNING = qgis_enum("MessageLevel", "Warning", Qgis, "Warning")
CRITICAL = qgis_enum("MessageLevel", "Critical", Qgis, "Critical")
PALETTE = ("#36a997", "#5c95d6", "#e9ad47", "#af83c9", "#dc8276", "#8eaf58", "#68b4c5")


def qt_enum(owner, group, name):
    scoped = getattr(owner, group, None)
    if scoped is not None and hasattr(scoped, name):
        return getattr(scoped, name)
    return getattr(owner, name)


def _dispose_band(canvas, band):
    if band is None:
        return
    try:
        if not sip.isdeleted(band):
            band.hide()
            canvas.scene().removeItem(band)
            sip.delete(band)  # QgsRubberBand is a QGraphicsItem, not a QObject.
    except (RuntimeError, ReferenceError):
        pass


def _new_field(name, kind):
    meta_name = "QString" if kind == "String" else kind
    if Qgis.QGIS_VERSION_INT >= 33800:
        try:
            return QgsField(name, qt_enum(QMetaType, "Type", meta_name))
        except (TypeError, AttributeError):
            pass
    from qgis.PyQt.QtCore import QVariant
    return QgsField(name, getattr(QVariant, kind))


def build_output_layer(crs, source_fields, result, unit, source_name):
    """Build and verify the complete layer BEFORE registering it in a project.

    This function does not modify QgsProject, so provider failures cannot leave
    empty/partly written result layers in the user's project.
    """
    if not result.parts:
        raise SplitError("Üres eredmény nem írható ki.")
    output = QgsVectorLayer("MultiPolygon", "Equalyzer – " + source_name, "memory")
    if not output.isValid():
        raise SplitError("Az ideiglenes eredményréteg nem hozható létre.")
    output.setCrs(QgsCoordinateReferenceSystem(crs))  # Keeps custom CRS without authid too.
    fields = []
    for field in source_fields:
        copy = QgsField(field)
        # One source attribute can occur in several child features, so do not
        # transfer unique/default-expression constraints intended for source IDs.
        copy.setConstraints(QgsFieldConstraints())
        copy.setDefaultValueDefinition(QgsDefaultValue())
        fields.append(copy)
    names = diagnostic_names([f.name() for f in fields])
    fields.extend(_new_field(names[name], kind) for name, kind in DIAGNOSTIC_FIELDS)
    provider = output.dataProvider()
    if not provider.addAttributes(fields):
        raise SplitError("Az attribútummezők létrehozása sikertelen: " + provider.lastError())
    output.updateFields()
    if len(output.fields()) != len(fields):
        raise SplitError("Nem jött létre minden attribútummező.")
    features = []
    source_field_count = len(source_fields)
    for global_id, part in enumerate(result.parts, 1):
        if len(part.attributes) != source_field_count:
            raise SplitError("Az eredeti attribútumok száma nem egyezik a mezők számával.")
        geometry = QgsGeometry(part.geometry)
        if not geometry.isMultipart() and not geometry.convertToMultiType():
            raise SplitError("A poligon nem alakítható biztonságosan eredménygeometriává.")
        feature = QgsFeature(output.fields())
        feature.setGeometry(geometry)
        feature.setAttributes(list(part.attributes) + diagnostic_values(part, global_id, unit))
        features.append(feature)
    add_result = provider.addFeatures(features)
    ok = bool(add_result[0]) if isinstance(add_result, tuple) else bool(add_result)
    output.updateExtents()
    if not ok or output.featureCount() != len(features):
        raise SplitError("Nem sikerült minden eredményrészt kiírni ({} / {}). "
                         "A részleges réteg nem került a projektbe. {}"
                         .format(output.featureCount(), len(features), provider.lastError()))
    output.setCustomProperty("equalyzer/version", VERSION)
    output.setCustomProperty("equalyzer/diagnosticFields", json.dumps(names))
    output.setCustomProperty("equalyzer/audit", json.dumps(result.audits, ensure_ascii=False))
    output.setCustomProperty("equalyzer/statistics", json.dumps(result.statistics, ensure_ascii=False))
    output.setCustomProperty("equalyzer/warnings", json.dumps(result.warnings, ensure_ascii=False))
    output.setCustomProperty("equalyzer/areaUnit", unit)
    label = QgsPalLayerSettings()
    label.fieldName = names["area_txt"]
    label.isExpression = False
    text = QgsTextFormat()
    text.setSize(9)
    text.setColor(QColor("#203942"))
    label.setFormat(text)
    output.setLabeling(QgsVectorLayerSimpleLabeling(label))
    output.setLabelsEnabled(True)
    output.renderer().setSymbol(QgsFillSymbol.createSimple({
        "color": "68,176,157,80", "outline_color": "32,57,66,255", "outline_width": "0.3"
    }))
    return output


class CaptureTool(QgsMapToolEmitPoint):
    """One-shot map capture with exactly one callback and no snapping side effects."""
    def __init__(self, canvas, count, callback):
        super().__init__(canvas)
        self.canvas = canvas
        self.count = count
        self.callback = callback
        self.points = []
        self.previous_tool = canvas.mapTool()
        self._done = False
        self.band = None
        self.indicator = QgsSnapIndicator(canvas)
        if count == 2:
            self.band = QgsRubberBand(canvas, LINE_TYPE)
            self.band.setColor(QColor("#e07a24"))
            self.band.setWidth(2)
        self.setCursor(qt_enum(Qt, "CursorShape", "CrossCursor"))

    def _position(self, event):
        raw = self.toMapCoordinates(event.pos())
        # Honour the project's existing snapping configuration; NEVER replace it.
        match = self.canvas.snappingUtils().snapToMap(raw)
        self.indicator.setMatch(match)
        return match.point() if match.isValid() else raw

    def canvasMoveEvent(self, event):
        if self._done:
            return
        try:
            point = self._position(event)
            if self.band is not None and len(self.points) == 1:
                self.band.reset(LINE_TYPE)
                self.band.addPoint(self.points[0], False)
                self.band.addPoint(point, True)
        except RuntimeError:
            self.cancel()

    def canvasReleaseEvent(self, event):
        if self._done:
            return
        if event.button() == qt_enum(Qt, "MouseButton", "RightButton"):
            self.cancel()
            return
        if event.button() != qt_enum(Qt, "MouseButton", "LeftButton"):
            return
        try:
            point = self._position(event)
            if self.points and point == self.points[0]:
                return  # Ignore a double click at the exact same coordinate.
            self.points.append(QgsPointXY(point))
            if len(self.points) == self.count:
                self._finish(list(self.points))
        except Exception:
            self.cancel()

    def keyPressEvent(self, event):
        if event.key() == qt_enum(Qt, "Key", "Key_Escape"):
            self.cancel()
        else:
            super().keyPressEvent(event)

    def _cleanup_items(self):
        _dispose_band(self.canvas, self.band)
        self.band = None
        if self.indicator is not None:
            try:
                self.indicator.setVisible(False)
                sip.delete(self.indicator)
            except RuntimeError:
                pass
            self.indicator = None

    def _finish(self, points, notify=True):
        if self._done:
            return
        self._done = True
        callback, self.callback = self.callback, None
        try:
            if self.canvas.mapTool() is self:
                self.canvas.unsetMapTool(self)
                if self.previous_tool is not None and not sip.isdeleted(self.previous_tool):
                    self.canvas.setMapTool(self.previous_tool)
        except RuntimeError:
            pass
        self._cleanup_items()
        # Deferred UI restoration avoids focus/modality re-entry inside map-tool deactivation.
        if notify and callback is not None:
            QTimer.singleShot(0, lambda: callback(points))
        self.deleteLater()

    def cancel(self, notify=True):
        self._finish(None, notify)

    def deactivate(self):
        super().deactivate()
        if not self._done:
            # An external map tool took over: do not replace it with previous_tool.
            self._done = True
            callback, self.callback = self.callback, None
            self._cleanup_items()
            if callback is not None:
                QTimer.singleShot(0, lambda: callback(None))
            self.deleteLater()


class SplitTask(QgsTask):
    def __init__(self, features, options, backend_args, callback):
        super().__init__("Equalyzer – ellenőrzött poligonfelosztás",
                         qt_enum(QgsTask, "Flag", "CanCancel"))
        self.features = features
        self.options = options
        self.backend_args = backend_args
        self.callback = callback
        self.result = None
        self.error = None
        self.trace = None
        self.unit = ""

    def run(self):
        try:
            backend = QgisBackend(**self.backend_args)
            self.unit = backend.unit_abbrev
            engine = SplitEngine(backend, self.options, self.isCanceled, self.setProgress)
            self.result = engine.compute(self.features)
            return not self.isCanceled()
        except SplitCancelled:
            return False
        except Exception as exc:
            self.error = str(exc)
            self.trace = traceback.format_exc()
            return False  # Never let an exception escape QgsTask.run().

    def finished(self, success):
        # QgsTask.finished is called on the main thread.
        callback, self.callback = self.callback, None
        if callback is not None:
            callback(self, success)


class SplitPreviewDialog(QDialog):
    def __init__(self, plugin, layer, mode):
        super().__init__(plugin.iface.mainWindow())
        self.plugin = plugin
        self.iface = plugin.iface
        self.canvas = plugin.canvas
        self.mode = mode
        self.layer_id = layer.id()
        self.source_name = layer.name()
        self.source_crs = QgsCoordinateReferenceSystem(layer.crs())
        self.source_fields = QgsFields(layer.fields())
        self.features = [InputFeature(f.id(), QgsGeometry(f.geometry()), tuple(f.attributes()))
                         for f in layer.selectedFeatures()]
        self.settings = QSettings()
        # Obsolete preferences cannot re-enable removed behaviour.
        self.settings.remove("Equalyzer/measurement")
        self.settings.remove("Equalyzer/allowFallback")
        # Old targetArea values could be in project hectares, not native m².
        self._value_setting = ("targetAreaNative/" + QgsUnitTypes.encodeUnit(self.source_crs.mapUnits())
                               if mode == "area" else "partCount")
        self.direction_points = None
        self.start_point = None
        self.active_tool = None
        self.bands = []
        self.highlight_band = None
        self._highlighted_index = None
        self.result = None
        self.task = None
        self.closed = False
        self._valid_measurement = False
        self._apply_after_task = False
        self._signals = []
        self._capture_crs = None
        self._build_ui()
        self._connect(self.canvas.destinationCrsChanged, self._map_crs_changed)
        self._connect(layer.crsChanged, self._source_changed)
        for name in ("geometryChanged", "attributeValueChanged", "attributeAdded", "attributeDeleted", "dataChanged"):
            signal = getattr(layer, name, None)
            if signal is not None:
                self._connect(signal, self._source_changed)
        self._refresh_measurement()
        self._update_controls()

    def _connect(self, signal, slot):
        signal.connect(slot)
        self._signals.append((signal, slot))

    def _setting(self, name, default, cast):
        try:
            value = self.settings.value("Equalyzer/" + name, default)
            if cast is bool:
                return str(value).lower() in ("true", "1", "yes")
            return cast(value)
        except (TypeError, ValueError):
            return default

    def _build_ui(self):
        self.setWindowTitle("Equalyzer – " + ("célterület szerinti felosztás" if self.mode == "area"
                                             else "N egyenlő területű rész"))
        self.setWindowIcon(QIcon(self.plugin.icon_path(self.mode)))
        self.resize(540, 640)
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        self.info = QLabel()
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.parameters = QGroupBox("Felosztási paraméterek")
        form = QFormLayout(self.parameters)
        if self.mode == "area":
            self.value = QDoubleSpinBox()
            self.value.setDecimals(8)
            self.value.setRange(1e-8, 1e15)
            self.value.setValue(self._setting(self._value_setting, 1000.0, float))
        else:
            self.value = QSpinBox()
            self.value.setRange(2, 10000)
            self.value.setValue(self._setting(self._value_setting, 2, int))
        form.addRow("Célterület részenként:" if self.mode == "area" else "Részek száma elemenként:", self.value)
        self.precision = QSpinBox()
        self.precision.setRange(1, 5)
        self.precision.setValue(self._setting("precision", 3, int))
        self.precision.setToolTip("1 = gyorsabb, kisebb keresési keret; 5 = több ágkombináció és hosszabb keresés.\n"
                                  "Sikertelen próbánál érdemes növelni. A művelet megszakítható.\n"
                                  "A vágásirány és a sikeres eredmény területi tűrése minden fokozaton azonos.")
        form.addRow("Keresési alaposság:", self.precision)
        self.repair = QCheckBox("Érvénytelen geometriák javítása feldolgozási másolaton")
        self.repair.setChecked(self._setting("repairInvalid", True, bool))
        form.addRow(self.repair)
        layout.addWidget(self.parameters)
        self.map_group = QGroupBox("Vágásirány és kezdőoldal")
        direction_layout = QVBoxLayout(self.map_group)
        self.direction_status = QLabel("Még nincs irányvonal. Az osztóvonalak ezzel párhuzamosak lesznek.")
        self.direction_status.setWordWrap(True)
        direction_layout.addWidget(self.direction_status)
        line = QHBoxLayout()
        self.draw_button = QPushButton("Irányvonal: két pont a térképen…")
        self.draw_button.clicked.connect(lambda: self._capture("direction"))
        self.draw_button.setToolTip("A projekt aktuális illesztési beállításait használja. Jobb kattintás / Esc: megszakítás.")
        line.addWidget(self.draw_button)
        self.side_button = QPushButton("Kezdőoldal kijelölése…")
        self.side_button.clicked.connect(lambda: self._capture("side"))
        line.addWidget(self.side_button)
        direction_layout.addLayout(line)
        self.side_status = QLabel("Kezdőoldal: alapértelmezett.")
        direction_layout.addWidget(self.side_status)
        clear_side = QPushButton("Kezdőoldal törlése")
        clear_side.clicked.connect(self._clear_side)
        direction_layout.addWidget(clear_side)
        layout.addWidget(self.map_group)
        self.status = QLabel("Az előnézet nem kötelező. Az eredeti réteg nem változik.")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        layout.addWidget(self.progress)
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Rész", "Terület", "Cél", "Eltérés", "Módszer"])
        self.table.setEditTriggers(qt_enum(QTableWidget, "EditTrigger", "NoEditTriggers"))
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(qt_enum(QAbstractItemView, "SelectionBehavior", "SelectRows"))
        self.table.setSelectionMode(qt_enum(QAbstractItemView, "SelectionMode", "SingleSelection"))
        self.table.setSortingEnabled(False)
        self.table.itemSelectionChanged.connect(self._table_selection_changed)
        self.table.setToolTip("Kattints egy sorra a poligonrész térképi kiemeléséhez. A nyílbillentyűk is használhatók.")
        self.table.horizontalHeader().setSectionResizeMode(qt_enum(QHeaderView, "ResizeMode", "ResizeToContents"))
        self.table.setMaximumHeight(200)
        self.table.hide()
        layout.addWidget(self.table)
        self.selection_info = QLabel("Kattints egy sorra a rész térképi kiemeléséhez.")
        self.selection_info.setWordWrap(True)
        self.selection_info.hide()
        layout.addWidget(self.selection_info)
        row = QHBoxLayout()
        self.preview_button = QPushButton("Előnézet")
        self.preview_button.clicked.connect(self._preview)
        row.addWidget(self.preview_button)
        self.clear_button = QPushButton("Előnézet törlése")
        self.clear_button.clicked.connect(self._clear_preview_only)
        row.addWidget(self.clear_button)
        self.stop_button = QPushButton("Számítás megszakítása")
        self.stop_button.clicked.connect(self._stop_task)
        self.stop_button.hide()
        row.addWidget(self.stop_button)
        layout.addLayout(row)
        box = QDialogButtonBox()
        self.apply_button = box.addButton("Alkalmazás", qt_enum(QDialogButtonBox, "ButtonRole", "ActionRole"))
        self.apply_button.clicked.connect(self._apply)
        cancel = box.addButton("Bezárás", qt_enum(QDialogButtonBox, "ButtonRole", "RejectRole"))
        cancel.clicked.connect(self.reject)
        layout.addWidget(box)
        self.value.valueChanged.connect(self._invalidate)
        self.precision.valueChanged.connect(self._invalidate)
        self.repair.toggled.connect(self._invalidate)
        geometry = self.settings.value("Equalyzer/dialogGeometry")
        if geometry:
            try:
                self.restoreGeometry(geometry)
            except (TypeError, RuntimeError):
                pass

    def _backend_args(self):
        # No project measurement settings or alternate CRS enter the worker.
        return dict(crs=QgsCoordinateReferenceSystem(self.source_crs))

    def _refresh_measurement(self):
        try:
            backend = QgisBackend(**self._backend_args())
            self.unit = backend.unit_abbrev
            total = math.fsum(backend.area(f.geometry) for f in self.features)
            if not math.isfinite(total):
                raise SplitError("Nem véges összterület.")
            crs_name = self.source_crs.authid() or self.source_crs.description() or "egyedi vetület"
            text = ("{} kijelölt elem · összterület: {:.4f} {}\n"
                    "Mérés: kizárólag síkbeli, a forrásréteg vetületében ({}).\n"
                    "A kijelölés megnyitáskori másolata.").format(
                        len(self.features), total, self.unit, crs_name)
            if self.source_crs.authid() == "EPSG:3857":
                text += ("\nFigyelem! A Web Mercator jelentősen torzíthatja a területet. "
                         "Pontos területi felosztáshoz exportáld a forrásréteget megfelelő "
                         "helyi vagy területtartó vetületbe.")
            if self.mode == "area":
                self.value.setSuffix(" " + self.unit)
                text += "\nCélterületű részek + maradék; különálló poligonoknál külön maradék lehet."
            self.info.setText(text)
            self._valid_measurement = True
        except Exception as exc:
            self.info.setText("Területmérési beállítási hiba: " + str(exc))
            self._valid_measurement = False

    def _update_controls(self):
        busy = self.task is not None
        self.parameters.setEnabled(not busy)
        self.map_group.setEnabled(not busy)
        available = bool(self.direction_points) and self._valid_measurement and not busy and not self.closed
        self.preview_button.setEnabled(available)
        self.apply_button.setEnabled(available)
        self.clear_button.setEnabled(not busy)
        self.stop_button.setVisible(busy)
        self.progress.setVisible(busy)

    def _clear_highlight(self):
        _dispose_band(self.canvas, self.highlight_band)
        self.highlight_band = None
        self._highlighted_index = None
        self.selection_info.setText("Kattints egy sorra a rész térképi kiemeléséhez.")

    def _selected_part_index(self):
        if self.result is None:
            return None
        rows = self.table.selectionModel().selectedRows(0)
        if not rows:
            return None
        item = self.table.item(rows[0].row(), 0)
        index = item.data(qt_enum(Qt, "ItemDataRole", "UserRole")) if item is not None else None
        if isinstance(index, int) and 0 <= index < len(self.result.parts):
            return index
        return None

    def _table_selection_changed(self):
        self._clear_highlight()
        if self.closed:
            return
        index = self._selected_part_index()
        if index is None:
            return
        try:
            part = self.result.parts[index]
            geometry = QgsGeometry(part.geometry)
            transform = QgsCoordinateTransform(
                self.source_crs, self.canvas.mapSettings().destinationCrs(), QgsProject.instance())
            geometry.transform(transform)  # Display copy only; measurement/source stays untouched.
            band = QgsRubberBand(self.canvas, POLYGON_TYPE)
            self.highlight_band = band  # Register before any operation that can fail.
            band.setStrokeColor(QColor("#ffe600"))
            band.setSecondaryStrokeColor(QColor("#202020"))
            band.setFillColor(QColor(255, 230, 0, 100))
            band.setWidth(4)
            band.setZValue(10000)
            band.setToGeometry(geometry, None)
            band.show()
            self._highlighted_index = index
            self.selection_info.setText("Kiemelve: {}. rész · {:.8f} {}".format(index + 1, part.area, self.unit))
        except Exception as exc:
            self._clear_highlight()
            self.plugin.log("A kijelölt rész kiemelése sikertelen: " + str(exc), WARNING)
            self.selection_info.setText("A kiemelés nem jeleníthető meg: " + str(exc))

    def _clear_bands(self):
        self._clear_highlight()
        for band in self.bands:
            _dispose_band(self.canvas, band)
        self.bands = []

    def _invalidate(self, *args):
        self._clear_bands()
        self.result = None
        self.table.setRowCount(0)
        self.table.hide()
        self.selection_info.hide()
        self.status.setText("Az előnézet nem kötelező. Az eredeti réteg nem változik.")
        self._update_controls()

    def _clear_preview_only(self):
        # Clear the cache too: the next Preview/Apply is an explicit new computation.
        self._invalidate()

    def _clear_side(self):
        self.start_point = None
        self.side_status.setText("Kezdőoldal: alapértelmezett.")
        self._invalidate()  # Previously missing: a cleared side must invalidate preview.

    def _capture(self, kind):
        if self.task is not None or self.closed:
            return
        self._invalidate()
        self._capture_crs = QgsCoordinateReferenceSystem(self.canvas.mapSettings().destinationCrs())
        self.hide()
        self.active_tool = CaptureTool(self.canvas, 2 if kind == "direction" else 1,
                                       lambda points: self._captured(kind, points))
        self.canvas.setMapTool(self.active_tool)
        self.iface.messageBar().pushMessage("Equalyzer", "Kattints {}. Jobb kattintás vagy Esc: megszakítás.".format(
            "az irányvonal két pontjára" if kind == "direction" else "a kijelölt poligon kívánt kezdőoldalára"),
            level=INFO, duration=6)

    def _captured(self, kind, points):
        self.active_tool = None
        if self.closed:
            return
        try:
            if points:
                transform = QgsCoordinateTransform(self._capture_crs, self.source_crs, QgsProject.instance())
                xy = [transform.transform(p) for p in points]
                tuples = [(p.x(), p.y()) for p in xy]
                if kind == "direction":
                    # Validate coordinates and line length with exactly the engine's rules.
                    SplitEngine(None, SplitOptions(self.mode, self.value.value(), tuple(tuples)))
                    self.direction_points = tuple(tuples)
                    (x1, y1), (x2, y2) = tuples
                    angle = math.degrees(math.atan2(y2-y1, x2-x1)) % 180
                    self.direction_status.setText("Irányvonal beállítva: {:.2f}°. Kizárólag párhuzamos vágások.".format(angle))
                else:
                    point_geom = QgsGeometry.fromPointXY(xy[0])
                    if not any(f.geometry.intersects(point_geom) for f in self.features):
                        raise SplitError("A kezdőpont legyen valamelyik kijelölt poligonon belül vagy a határán.")
                    self.start_point = tuples[0]
                    self.side_status.setText("Kezdőoldal kijelölve ({:.3f}; {:.3f}).".format(*self.start_point))
        except Exception as exc:
            QMessageBox.warning(self, "Equalyzer – pontkijelölés", str(exc))
        self._invalidate()
        self.show()
        self.raise_()
        self.activateWindow()

    def _options(self):
        return SplitOptions(mode=self.mode, value=self.value.value(), direction=self.direction_points,
                            start_point=self.start_point, precision=self.precision.value(),
                            repair_invalid=self.repair.isChecked())

    def _preview(self):
        if self.result is not None:
            self._render_preview()
        else:
            self._start_task(False)

    def _apply(self):
        if self.result is not None:
            self._write_result()
        else:
            self._start_task(True)

    def _start_task(self, apply):
        if self.task is not None or not self.direction_points or self.closed:
            return
        self._clear_bands()
        self._apply_after_task = apply
        self.status.setText("Számítás és ellenőrzés folyamatban… A művelet megszakítható.")
        self.progress.setRange(0, 0)
        self.task = SplitTask(self.features, self._options(), self._backend_args(), self._task_finished)
        self.task.progressChanged.connect(self._progress_changed)
        self._update_controls()
        QgsApplication.taskManager().addTask(self.task)

    def _progress_changed(self, progress):
        if not self.closed and self.task is not None and progress > 0:
            self.progress.setRange(0, 100)
            self.progress.setValue(int(progress))

    def _stop_task(self):
        if self.task is not None:
            self.task.cancel()
            self.status.setText("Megszakítás folyamatban; az aktuális geometriai művelet befejezésére várok…")
            self.stop_button.setEnabled(False)

    def _task_finished(self, task, success):
        if self.closed or sip.isdeleted(self) or task is not self.task:
            return
        self.task = None
        self.stop_button.setEnabled(True)
        self._update_controls()
        if not success or task.isCanceled():
            self.result = None
            self.status.setText("A művelet megszakadt; nem készült eredményréteg.")
            if task.error and not task.isCanceled():
                self.plugin.log(task.trace or task.error, WARNING)
                QMessageBox.warning(self, "Equalyzer – nem készült eredmény", task.error)
            return
        self.result = task.result
        self.unit = task.unit
        try:
            if self._apply_after_task:
                self._write_result()
            else:
                self._render_preview()
        except Exception as exc:
            self._clear_bands()
            self.plugin.log(traceback.format_exc(), CRITICAL)
            QMessageBox.critical(self, "Equalyzer", str(exc))

    def _render_preview(self):
        selected_index = self._selected_part_index()
        self._clear_bands()
        if self.result is None or self.closed:
            return
        transform = QgsCoordinateTransform(self.source_crs, self.canvas.mapSettings().destinationCrs(),
                                           QgsProject.instance())
        parts = self.result.parts
        limit = 1000
        try:
            for index, part in enumerate(parts[:limit]):
                geom = QgsGeometry(part.geometry)
                geom.transform(transform)
                band = QgsRubberBand(self.canvas, POLYGON_TYPE)
                self.bands.append(band)  # Register before any operation that could fail.
                color = QColor(PALETTE[index % len(PALETTE)])
                color.setAlpha(100)
                band.setColor(color)
                band.setFillColor(color)
                band.setWidth(2)
                band.setToGeometry(geom, None)
        except Exception:
            self._clear_bands()
            raise
        previous_block = self.table.blockSignals(True)
        try:
            self.table.clearSelection()
            self.table.setRowCount(min(limit, len(parts)))
            for index, part in enumerate(parts[:limit]):
                method = {"parallel": "párhuzamos", "parallel_local": "párhuzamos · helyi", "unchanged": "változatlan"}[part.method]
                values = [str(index + 1), "{:.8f}".format(part.area), "{:.8f}".format(part.target_area),
                          "{:+.8f}".format(part.area_error), method]
                for col, text in enumerate(values):
                    item = QTableWidgetItem(text)
                    if col == 0:
                        item.setData(qt_enum(Qt, "ItemDataRole", "UserRole"), index)
                    self.table.setItem(index, col, item)
            if selected_index is not None and selected_index < self.table.rowCount():
                self.table.selectRow(selected_index)
        finally:
            self.table.blockSignals(previous_block)
        self.table.show()
        self.selection_info.show()
        self._table_selection_changed()
        message = "{} ellenőrzött rész. Mértékegység: {}. Az Alkalmazás ugyanezeket a geometriákat írja ki.".format(len(parts), self.unit)
        if self.result.statistics.get("branch_components", 0):
            message += "\nÁgkezelés: helyi, továbbra is egyenes és párhuzamos vágásokkal."
        if len(parts) > limit:
            message += "\nAz előnézet és táblázat az első 1000 részt mutatja; az ellenőrzés minden részre lefutott."
        if self.result.warnings:
            message += "\n\n" + "\n".join(self.result.warnings[:5])
            if len(self.result.warnings) > 5:
                message += "\nTovábbi figyelmeztetések a QGIS üzenetnaplójában."
            for warning in self.result.warnings:
                self.plugin.log(warning, WARNING)
        self.status.setText(message)

    def _write_result(self):
        if self.result is None or self.closed:
            return
        try:
            if QgsProject.instance().mapLayer(self.layer_id) is None:
                raise SplitError("A forrásréteg már nincs a projektben.")
            output = build_output_layer(self.source_crs, self.source_fields, self.result,
                                        self.unit, self.source_name)
            added = QgsProject.instance().addMapLayer(output)
            if added is None or not added.isValid():
                raise SplitError("Az ellenőrzött eredményréteg nem adható a projekthez.")
            message = "{} rész elkészült. Az eredmény ideiglenes réteg: a megtartásához mentsd például GeoPackage-be.".format(len(self.result.parts))
            self.plugin.log(json.dumps(self.result.statistics, ensure_ascii=False), INFO)
            for warning in self.result.warnings:
                self.plugin.log(warning, WARNING)
            level = WARNING if self.result.warnings else INFO
            self.iface.messageBar().pushMessage("Equalyzer", message, level=level, duration=12)
            if self.result.warnings:
                QMessageBox.information(self, "Equalyzer – elkészült, figyelmeztetéssel",
                                        message + "\n\n" + "\n".join(self.result.warnings[:8]))
            self.accept()
        except Exception as exc:
            self.plugin.log(traceback.format_exc(), CRITICAL)
            QMessageBox.critical(self, "Equalyzer – kiírási hiba", str(exc))

    def _map_crs_changed(self, *args):
        if self.closed:
            return
        if self.active_tool is not None:
            self.active_tool.cancel()
        elif self.result is not None and (self.bands or self.highlight_band is not None):
            try:
                self._render_preview()
            except Exception as exc:
                self._clear_bands()
                self.status.setText("Az előnézet vetületi átalakítása sikertelen: " + str(exc))

    def _source_changed(self, *args):
        if not self.closed:
            self.iface.messageBar().pushMessage("Equalyzer", "A forrásréteg megváltozott. Nyisd meg újra a felosztást.",
                                                level=WARNING, duration=8)
            self.reject()

    def _cleanup(self):
        if self.closed:
            return
        self.closed = True
        self.settings.setValue("Equalyzer/dialogGeometry", self.saveGeometry())
        self.settings.setValue("Equalyzer/precision", self.precision.value())
        self.settings.setValue("Equalyzer/" + self._value_setting, self.value.value())
        self.settings.setValue("Equalyzer/repairInvalid", self.repair.isChecked())
        if self.task is not None:
            self.task.callback = None
            self.task.cancel()
            self.task = None
        if self.active_tool is not None:
            try:
                if not sip.isdeleted(self.active_tool):
                    self.active_tool.cancel(notify=False)
            except RuntimeError:
                pass
            self.active_tool = None
        self._clear_bands()
        for signal, slot in self._signals:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._signals = []

    def done(self, code):
        self._cleanup()  # Also covers Escape, window X, reject and accept.
        super().done(code)

    def closeEvent(self, event):
        self._cleanup()
        super().closeEvent(event)


class PolygonSplitter:
    def __init__(self, iface):
        self.iface = iface
        self.canvas = iface.mapCanvas()
        self.actions = []
        self.toolbar = None
        self.dialog = None
        self._signals = []
        self._watched_layer = None
        self.menu = "&Equalyzer"

    @staticmethod
    def icon_path(mode):
        return os.path.join(os.path.dirname(__file__), "icon_{}.svg".format(mode))

    @staticmethod
    def log(message, level=INFO):
        QgsMessageLog.logMessage(str(message), "Equalyzer", level)

    def initGui(self):
        self.toolbar = self.iface.addToolBar("Equalyzer")
        self.toolbar.setObjectName("Equalyzer")
        commands = (
            ("area", "Célterület szerinti felosztás", "Célterületű poligonok és maradék, síkbeli méréssel, kizárólag párhuzamos vágásokkal."),
            ("count", "Felosztás N egyenlő területű részre", "Pontosan a megadott számú, összefüggő, egyenlő területű rész."),
        )
        for mode, text, tooltip in commands:
            action = QAction(QIcon(self.icon_path(mode)), text, self.iface.mainWindow())
            action.setToolTip(tooltip)
            action.setStatusTip(tooltip)
            action.triggered.connect(lambda checked=False, m=mode: self.start_split(m))
            self.iface.addPluginToMenu(self.menu, action)
            self.toolbar.addAction(action)
            self.actions.append(action)
        self.equal_area_action, self.equal_parts_action = self.actions
        for signal, slot in (
            (self.iface.currentLayerChanged, self._layer_changed),
            (QgsProject.instance().layersWillBeRemoved, self._layers_removed),
            (QgsProject.instance().cleared, self._project_cleared),
        ):
            signal.connect(slot)
            self._signals.append((signal, slot))
        self._layer_changed(self.iface.activeLayer())
        self.log("Equalyzer {} betöltve.".format(VERSION))

    def _layer_changed(self, layer):
        if self._watched_layer is not None:
            try:
                self._watched_layer.selectionChanged.disconnect(self._update_actions)
            except (RuntimeError, TypeError, AttributeError):
                pass
        self._watched_layer = layer if isinstance(layer, QgsVectorLayer) else None
        if self._watched_layer is not None:
            self._watched_layer.selectionChanged.connect(self._update_actions)
        self._update_actions()

    def _update_actions(self, *args):
        layer = self.iface.activeLayer()
        try:
            enabled = (self.dialog is None and isinstance(layer, QgsVectorLayer)
                       and layer.isValid() and layer.geometryType() == POLYGON_TYPE
                       and layer.selectedFeatureCount() > 0)
        except RuntimeError:
            enabled = False
        for action in self.actions:
            action.setEnabled(enabled)

    def start_split(self, mode):
        if self.dialog is not None:
            self.dialog.show()
            self.dialog.raise_()
            return
        try:
            layer = self.iface.activeLayer()
            if not isinstance(layer, QgsVectorLayer) or not layer.isValid() or layer.geometryType() != POLYGON_TYPE:
                raise SplitError("Jelölj ki egy érvényes poligonréteget.")
            if layer.selectedFeatureCount() == 0:
                raise SplitError("Jelölj ki legalább egy poligonelemet.")
            dialog = SplitPreviewDialog(self, layer, mode)
            self.dialog = dialog
            dialog.finished.connect(lambda _code, d=dialog: self._dialog_finished(d))
            dialog.setModal(True)
            dialog.show()  # Never start a nested exec()/exec_() event loop.
            self._update_actions()
        except Exception as exc:
            self.log(traceback.format_exc(), CRITICAL)
            QMessageBox.warning(self.iface.mainWindow(), "Equalyzer", str(exc))

    def _dialog_finished(self, dialog):
        if self.dialog is dialog:
            self.dialog = None
        dialog.deleteLater()
        self._update_actions()

    def _layers_removed(self, ids):
        if self.dialog is not None and self.dialog.layer_id in ids:
            self.dialog.reject()

    def _project_cleared(self, *args):
        if self.dialog is not None:
            self.dialog.reject()

    def unload(self):
        if self.dialog is not None:
            self.dialog.reject()
        if self._watched_layer is not None:
            try:
                self._watched_layer.selectionChanged.disconnect(self._update_actions)
            except (RuntimeError, TypeError):
                pass
            self._watched_layer = None
        for signal, slot in self._signals:
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._signals = []
        for action in self.actions:
            self.iface.removePluginMenu(self.menu, action)
            if self.toolbar is not None:
                self.toolbar.removeAction(action)
            action.deleteLater()
        self.actions = []
        if self.toolbar is not None:
            self.toolbar.hide()
            self.toolbar.deleteLater()
            self.toolbar = None
