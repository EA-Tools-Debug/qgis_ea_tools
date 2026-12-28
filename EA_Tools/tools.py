import os
import re
from qgis.PyQt.QtCore import Qt, QRectF, QPointF, QTimer, QVariant
from qgis.PyQt.QtGui import (
    QColor, QBrush, QPen, QPainter, QPainterPath, QPolygonF, QFont, QFontMetrics, QIcon
)
from qgis.PyQt.QtWidgets import (
    QAction,
    QDialog,
    QVBoxLayout,
    QHBoxLayout,
    QFormLayout,
    QSplitter,
    QWidget,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QLineEdit,
    QDialogButtonBox,
    QMessageBox,
    QPushButton,
    QToolButton,
    QCheckBox,
    QSizePolicy,
    QMenu,
    QApplication,
    QStyle,
    QHeaderView,
    QAbstractItemView,
    QWidgetAction,
)

try:
    from qgis.PyQt import sip
except ImportError:
    try:
        import sip
    except ImportError:
        sip = None

from qgis.core import (
    QgsApplication,
    QgsProject,
    QgsVectorLayer,
    QgsMapLayer,
    QgsFeature,
    QgsGeometry,
    QgsPoint,
    QgsPointXY,
    QgsRectangle,
    QgsWkbTypes,
    QgsLayerTreeModel,
    QgsLayerTreeGroup,
    QgsLayerTreeLayer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsFields,
    QgsFeatureRequest,
    QgsExpression,
    NULL,
)
from qgis.gui import (
    QgsLayerTreeView,
    QgsMapCanvasItem,
    QgsVertexMarker,
)
from qgis.utils import iface
import processing

DEFAULT_ZOOM_SCALE = 10000
_NUM_RE = re.compile(r"^[+-]?(\d+(\.\d*)?|\.\d+)([eE][+-]?\d+)?$")


# ======================================================================
# Go To X & Y Helpers
# ======================================================================
def parse_number(text):
    """Parse pasted or typed numbers cleanly (strips spaces/commas if pasted from sheets/tables)."""
    cleaned = text.strip().replace(",", "")
    if not cleaned or not _NUM_RE.match(cleaned):
        raise ValueError(f"Invalid numeric string: {text!r}")
    return float(cleaned)


def split_coordinate_pair(text):
    """
    Split a pasted coordinate pair string into (first_str, second_str) if valid.
    Supports comma, space, or tab separators.
    """
    raw = text.strip()
    if not raw:
        return None

    if "," in raw:
        parts = [p.strip() for p in raw.split(",")]
        if len(parts) != 2 or not parts[0] or not parts[1]:
            return None
        try:
            parse_number(parts[0])
            parse_number(parts[1])
            return parts[0], parts[1]
        except ValueError:
            return None

    tokens = raw.split()
    if len(tokens) == 2:
        try:
            parse_number(tokens[0])
            parse_number(tokens[1])
            return tokens[0], tokens[1]
        except ValueError:
            return None

    return None


def transform_dd_to_crs(lon, lat, target_crs, project):
    """Convert decimal degrees (Longitude X, Latitude Y in EPSG:4326) to target_crs."""
    pt_dd = QgsPointXY(lon, lat)
    wgs84 = QgsCoordinateReferenceSystem("EPSG:4326")

    if not target_crs or not target_crs.isValid() or target_crs == wgs84:
        return pt_dd

    transform = QgsCoordinateTransform(wgs84, target_crs, project.transformContext())
    if not transform.isValid():
        raise RuntimeError(f"Cannot transform EPSG:4326 to {target_crs.authid()}.")

    return transform.transform(pt_dd)


def remove_temp_crosshair(qgis_iface=None):
    active_iface = qgis_iface or iface
    if not active_iface:
        return
    canvas = active_iface.mapCanvas()
    marker = getattr(active_iface, "_temp_coord_marker", None)
    if marker is not None:
        try:
            if canvas and canvas.scene():
                canvas.scene().removeItem(marker)
        except RuntimeError:
            pass
    active_iface._temp_coord_marker = None
    active_iface._temp_coord_point = None
    active_iface._temp_coord_crs = None
    if canvas:
        canvas.refresh()


def reproject_temp_crosshair(new_crs, qgis_iface=None):
    """Reproject the active crosshair to new_crs and re-center the canvas on it."""
    active_iface = qgis_iface or iface
    if not active_iface:
        return
    marker = getattr(active_iface, "_temp_coord_marker", None)
    old_point = getattr(active_iface, "_temp_coord_point", None)
    old_crs = getattr(active_iface, "_temp_coord_crs", None)

    if marker is None or old_point is None or old_crs is None:
        return
    if not old_crs.isValid() or not new_crs.isValid() or old_crs == new_crs:
        return

    transform = QgsCoordinateTransform(
        old_crs, new_crs, QgsProject.instance().transformContext()
    )
    if not transform.isValid():
        return

    try:
        new_point = transform.transform(old_point)
        marker.setCenter(new_point)
        active_iface._temp_coord_point = new_point
        active_iface._temp_coord_crs = new_crs

        canvas = active_iface.mapCanvas()
        if canvas:
            canvas.setCenter(new_point)
            canvas.refresh()
    except RuntimeError:
        remove_temp_crosshair(active_iface)


class CoordinateDialog(QDialog):
    def __init__(self, menu_dialog=None, parent=None, qgis_iface=None):
        super().__init__(parent)

        self.qgis_iface = qgis_iface or iface
        self.menu_dialog = menu_dialog
        self.project = QgsProject.instance()
        self._splitting_pair = False

        flags = (
            (self.windowFlags() | Qt.WindowStaysOnTopHint)
            & ~Qt.WindowCloseButtonHint
        )
        self.setWindowFlags(flags)

        self.setWindowTitle("Go To X & Y")
        self.setMinimumWidth(360)

        self.form_layout = QFormLayout(self)

        self.crs_label = QLabel(self)
        self.update_crs_label()
        self.form_layout.addRow(self.crs_label)

        self.dd_checkbox = QCheckBox("Input is in Decimal Degrees (EPSG:4326)", self)
        self.dd_checkbox.toggled.connect(self.on_dd_toggled)
        self.form_layout.addRow(self.dd_checkbox)

        self.top_label = QLabel(self)
        self.top_input = QLineEdit(self)
        self.top_input.textChanged.connect(self.on_top_text_changed)

        self.bottom_label = QLabel(self)
        self.bottom_input = QLineEdit(self)

        self.scale_label = QLabel("Zoom Scale (1 : X):", self)
        self.scale_input = QLineEdit(self)
        self.scale_input.setText(str(DEFAULT_ZOOM_SCALE))
        self.scale_input.setPlaceholderText(f"e.g., {DEFAULT_ZOOM_SCALE} for 1:{DEFAULT_ZOOM_SCALE}")

        self.form_layout.addRow(self.top_label, self.top_input)
        self.form_layout.addRow(self.bottom_label, self.bottom_input)
        self.form_layout.addRow(self.scale_label, self.scale_input)

        action_layout = QHBoxLayout()
        self.back_btn = QPushButton("Back to Main Menu", self)
        self.clear_btn = QPushButton("Clear", self)
        self.buttons = QDialogButtonBox(QDialogButtonBox.Ok, self)

        action_layout.addWidget(self.back_btn)
        action_layout.addStretch()
        action_layout.addWidget(self.clear_btn)
        action_layout.addStretch()
        action_layout.addWidget(self.buttons)

        self.back_btn.clicked.connect(self.go_back_to_main_menu)
        self.clear_btn.clicked.connect(self.clear_inputs_and_crosshair)
        self.buttons.accepted.connect(self.apply_go_to)

        self.form_layout.addRow(action_layout)

        self.project.crsChanged.connect(self.on_project_crs_changed)
        self.sync_input_mode_with_crs()
        self.center_in_third_column()

    def center_in_third_column(self):
        screen = self.parent().screen() if self.parent() is not None and hasattr(self.parent(), "screen") else None
        if screen is None and hasattr(self, "screen") and self.screen() is not None:
            screen = self.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return

        avail_geom = screen.availableGeometry()
        col_width = avail_geom.width() // 3
        remainder = avail_geom.width() - (col_width * 3)

        third_col_x = avail_geom.x() + (col_width * 2)
        third_col_w = col_width + remainder
        third_col_y = avail_geom.y()
        third_col_h = avail_geom.height()

        frame_geom = self.frameGeometry()
        win_w = frame_geom.width() if frame_geom.width() > 0 else self.width()
        win_h = frame_geom.height() if frame_geom.height() > 0 else self.height()

        x_pos = third_col_x + max(0, (third_col_w - win_w) // 2)
        y_pos = third_col_y + max(0, (third_col_h - win_h) // 2)
        self.move(x_pos, y_pos)

    def showEvent(self, event):
        super().showEvent(event)
        self.center_in_third_column()
        QTimer.singleShot(0, self.center_in_third_column)

    def reject(self):
        pass

    def bring_to_front(self):
        flags = (
            (self.windowFlags() | Qt.WindowStaysOnTopHint)
            & ~Qt.WindowCloseButtonHint
        )
        self.setWindowFlags(flags)
        self.show()
        self.center_in_third_column()
        self.raise_()
        self.activateWindow()
        self.top_input.setFocus()

    def go_back_to_main_menu(self):
        self.clear_inputs_and_crosshair()
        self.hide()
        if self.menu_dialog is not None:
            try:
                self.menu_dialog.show()
                self.menu_dialog.raise_()
                self.menu_dialog.activateWindow()
            except RuntimeError:
                pass

    def is_dd_mode(self):
        return self.dd_checkbox.isChecked()

    def rebuild_coordinate_rows(self):
        crs = self.project.crs()
        dd_mode = self.is_dd_mode()

        self.form_layout.takeRow(self.top_input)
        self.form_layout.takeRow(self.bottom_input)

        if dd_mode:
            self.top_label.setText("Latitude (Y, decimal deg):")
            self.top_input.setPlaceholderText("e.g., 14.554700")

            self.bottom_label.setText("Longitude (X, decimal deg):")
            self.bottom_input.setPlaceholderText("e.g., 121.024400")
        else:
            unit_name = crs.mapUnits().name if crs.isValid() else "units"
            self.top_label.setText(f"Easting (X, {unit_name}):")
            self.top_input.setPlaceholderText("e.g., 502500.00")

            self.bottom_label.setText(f"Northing (Y, {unit_name}):")
            self.bottom_input.setPlaceholderText("e.g., 1609000.00")

        self.form_layout.insertRow(2, self.top_label, self.top_input)
        self.form_layout.insertRow(3, self.bottom_label, self.bottom_input)

    def on_top_text_changed(self, text):
        if self._splitting_pair:
            return

        pair = split_coordinate_pair(text)
        if pair is not None:
            first_str, second_str = pair
            self._splitting_pair = True
            try:
                self.top_input.setText(first_str)
                self.bottom_input.setText(second_str)
            finally:
                self._splitting_pair = False

    def sync_input_mode_with_crs(self):
        self.dd_checkbox.blockSignals(True)
        self.dd_checkbox.setChecked(True)
        self.dd_checkbox.blockSignals(False)

        self.rebuild_coordinate_rows()

    def on_dd_toggled(self, checked):
        self.rebuild_coordinate_rows()

    def update_crs_label(self):
        crs = self.project.crs()
        crs_text = f"{crs.authid()} - {crs.description()}" if crs.isValid() else "No CRS Set"
        self.crs_label.setText(f"<b>Project CRS:</b> {crs_text}")

    def on_project_crs_changed(self):
        self.update_crs_label()
        self.sync_input_mode_with_crs()
        reproject_temp_crosshair(self.project.crs(), self.qgis_iface)

    def clear_inputs(self):
        self._splitting_pair = True
        try:
            self.top_input.clear()
            self.bottom_input.clear()
        finally:
            self._splitting_pair = False
        self.scale_input.setText(str(DEFAULT_ZOOM_SCALE))
        self.top_input.setFocus()

    def clear_inputs_and_crosshair(self):
        self.clear_inputs()
        remove_temp_crosshair(self.qgis_iface)

    def disconnect_signals(self):
        try:
            self.project.crsChanged.disconnect(self.on_project_crs_changed)
        except (TypeError, RuntimeError):
            pass

    def closeEvent(self, event):
        self.disconnect_signals()
        self.clear_inputs_and_crosshair()
        super().closeEvent(event)

    def apply_go_to(self):
        try:
            first_val = parse_number(self.top_input.text())
            second_val = parse_number(self.bottom_input.text())
            scale_val = int(round(parse_number(self.scale_input.text())))
            if scale_val <= 0:
                raise ValueError("Scale must be positive.")
        except ValueError:
            QMessageBox.warning(
                self,
                "Invalid Input",
                "Please enter or paste valid numbers for both coordinates and a positive number for Zoom Scale."
            )
            return

        project_crs = self.project.crs()
        dd_mode = self.is_dd_mode()

        if dd_mode:
            lat_val = first_val
            lon_val = second_val

            if not (-90.0 <= lat_val <= 90.0 and -180.0 <= lon_val <= 180.0):
                QMessageBox.warning(
                    self,
                    "Out of Range",
                    "Decimal degrees must be between -90 to 90 for Latitude (top) and -180 to 180 for Longitude (bottom)."
                )
                return

            try:
                point = transform_dd_to_crs(lon_val, lat_val, project_crs, self.project)
            except RuntimeError as err:
                QMessageBox.warning(self, "Transform Error", str(err))
                return
        else:
            x_val = first_val
            y_val = second_val
            point = QgsPointXY(x_val, y_val)

        canvas = self.qgis_iface.mapCanvas()
        if not canvas:
            return

        remove_temp_crosshair(self.qgis_iface)

        marker = QgsVertexMarker(canvas)
        marker.setCenter(point)
        marker.setColor(QColor(255, 0, 0))
        marker.setIconSize(20)
        marker.setIconType(QgsVertexMarker.ICON_CROSS)
        marker.setPenWidth(3)

        self.qgis_iface._temp_coord_marker = marker
        self.qgis_iface._temp_coord_point = point
        self.qgis_iface._temp_coord_crs = project_crs

        canvas.setCenter(point)
        canvas.zoomScale(scale_val)
        canvas.refresh()


# ======================================================================
# Boolean Difference Script Helpers
# ======================================================================
def _apply_expression_filter(layer, expression):
    """Filters a layer using a QGIS expression, or returns it unchanged if None/empty."""
    if not expression or not expression.strip():
        return layer

    parsed = QgsExpression(expression)
    if parsed.hasParserError():
        raise ValueError(f"Invalid QGIS expression '{expression}': {parsed.parserErrorString()}")

    return processing.run(
        "native:extractbyexpression",
        {
            "INPUT": layer,
            "EXPRESSION": expression,
            "OUTPUT": "memory:",
        },
    )["OUTPUT"]


def difference_by_expression(
    input_layer,
    overlay_layer,
    input_expression=None,
    overlay_expression=None,
    output_path="memory:",
    add_to_project=True,
):
    """Filters input and overlay layers with custom QGIS expressions, repairs invalid geometries, and computes difference."""
    filtered_input = _apply_expression_filter(input_layer, input_expression)
    filtered_overlay = _apply_expression_filter(overlay_layer, overlay_expression)

    fixed_input = processing.run(
        "native:fixgeometries",
        {"INPUT": filtered_input, "METHOD": 1, "OUTPUT": "memory:"},
    )["OUTPUT"]

    fixed_overlay = processing.run(
        "native:fixgeometries",
        {"INPUT": filtered_overlay, "METHOD": 1, "OUTPUT": "memory:"},
    )["OUTPUT"]

    diff_layer = processing.run(
        "native:difference",
        {
            "INPUT": fixed_input,
            "OVERLAY": fixed_overlay,
            "OUTPUT": output_path,
        },
    )["OUTPUT"]

    if add_to_project and diff_layer.isValid():
        QgsProject.instance().addMapLayer(diff_layer)

    return diff_layer


def _make_memory_layer_uri(wkb_type, crs) -> str:
    geom_str = QgsWkbTypes.displayString(wkb_type) or "MultiPolygon"
    auth_id = crs.authid() if crs and crs.isValid() else ""
    return f"{geom_str}?crs={auth_id}" if auth_id else geom_str


def run_feature_boolean_difference(minuend_feat: QgsFeature, subtrahend_feat: QgsFeature, target_layer: QgsVectorLayer) -> QgsGeometry:
    """Executes the Boolean Difference Script pipeline on two QgsFeature geometries with native:fixgeometries + native:difference."""
    crs = target_layer.crs()

    def _to_single_feature_mem(feat: QgsFeature, name: str):
        geom = QgsGeometry(feat.geometry())
        wkb = geom.wkbType() if not geom.isNull() else target_layer.wkbType()
        uri = _make_memory_layer_uri(wkb, crs)
        mem = QgsVectorLayer(uri, name, "memory")
        if not mem.isValid():
            raise RuntimeError(f"Failed to create temporary memory layer ({uri}).")
        dp = mem.dataProvider()
        f = QgsFeature(mem.fields())
        f.setGeometry(geom)
        dp.addFeature(f)
        mem.updateExtents()
        return mem

    minuend_mem = _to_single_feature_mem(minuend_feat, "minuend_tmp")
    subtrahend_mem = _to_single_feature_mem(subtrahend_feat, "subtrahend_tmp")

    fixed_minuend = processing.run(
        "native:fixgeometries",
        {"INPUT": minuend_mem, "METHOD": 1, "OUTPUT": "memory:"},
    )["OUTPUT"]

    fixed_subtrahend = processing.run(
        "native:fixgeometries",
        {"INPUT": subtrahend_mem, "METHOD": 1, "OUTPUT": "memory:"},
    )["OUTPUT"]

    diff_layer = processing.run(
        "native:difference",
        {
            "INPUT": fixed_minuend,
            "OVERLAY": fixed_subtrahend,
            "OUTPUT": "memory:",
        },
    )["OUTPUT"]

    merged_geom = QgsGeometry()
    for out_feat in diff_layer.getFeatures():
        g = out_feat.geometry()
        if g and not g.isEmpty():
            merged_geom = g if merged_geom.isEmpty() else merged_geom.combine(g)

    return None if merged_geom.isEmpty() else merged_geom


# ======================================================================
# Vertex Editor Components
# ======================================================================
class VertexTableWidget(QTableWidget):
    """Custom QTableWidget that toggles checkboxes on all selected rows when Spacebar is pressed."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.on_spacebar_toggle = None

    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Space and self.state() != QAbstractItemView.EditingState:
            if callable(self.on_spacebar_toggle):
                self.on_spacebar_toggle()
                event.accept()
                return
        super().keyPressEvent(event)


class HashedGreenHighlightItem(QgsMapCanvasItem):
    """Custom map canvas overlay that renders a diagonal cross-hatched (X) green feature highlight and persistent + active vertex markers."""

    def __init__(self, canvas):
        super().__init__(canvas)
        self.canvas = canvas
        self._geom = None
        self._layer_crs = None
        self._active_vertex_pts = []
        self._checked_vertex_pts = []

    def set_feature_geometry(self, geom: QgsGeometry, layer_crs):
        if geom is None or geom.isNull() or geom.isEmpty():
            self._geom = None
            self._layer_crs = None
            self._active_vertex_pts = []
            self._checked_vertex_pts = []
        else:
            self._geom = QgsGeometry(geom)
            self._layer_crs = layer_crs
        self.setVisible(True)
        self.prepareGeometryChange()
        self.updatePosition()
        self.update()

    def set_vertex_highlights(self, active_pts, checked_pts):
        if active_pts is None:
            self._active_vertex_pts = []
        elif isinstance(active_pts, (list, tuple)):
            self._active_vertex_pts = [QgsPointXY(p.x(), p.y()) for p in active_pts if p is not None]
        else:
            self._active_vertex_pts = [QgsPointXY(active_pts.x(), active_pts.y())]
        self._checked_vertex_pts = [QgsPointXY(p.x(), p.y()) for p in (checked_pts or [])]
        if self._geom is not None or self._active_vertex_pts or self._checked_vertex_pts:
            self.setVisible(True)
        self.prepareGeometryChange()
        self.update()

    def clear(self):
        self._geom = None
        self._layer_crs = None
        self._active_vertex_pts = []
        self._checked_vertex_pts = []
        self.prepareGeometryChange()
        self.setVisible(False)
        self.update()
        if self.canvas:
            if self.canvas.scene() is not None:
                self.canvas.scene().update()
            self.canvas.viewport().update()
            self.canvas.refresh()

    def boundingRect(self) -> QRectF:
        return QRectF(self.canvas.viewport().rect())

    def paint(self, painter: QPainter, option=None, widget=None):
        has_geom = self._geom is not None and not self._geom.isNull() and not self._geom.isEmpty()
        has_active = bool(self._active_vertex_pts)
        has_checked = bool(self._checked_vertex_pts)
        if not has_geom and not has_active and not has_checked:
            return

        dest_crs = self.canvas.mapSettings().destinationCrs()
        xform = None
        if self._layer_crs and dest_crs and self._layer_crs != dest_crs:
            xform = QgsCoordinateTransform(self._layer_crs, dest_crs, QgsProject.instance())

        m2p = self.canvas.getCoordinateTransform()

        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)

        if has_geom:
            geom = QgsGeometry(self._geom)
            if xform is not None:
                geom.transform(xform)

            green_stroke = QColor(0, 180, 0, 230)
            green_hatch = QColor(0, 200, 0, 190)

            pen = QPen(green_stroke, 2.0)
            painter.setPen(pen)

            brush = QBrush(green_hatch, Qt.DiagCrossPattern)
            painter.setBrush(brush)

            geom_type = geom.type()
            if geom_type == QgsWkbTypes.PolygonGeometry:
                polygons = geom.asMultiPolygon() if geom.isMultipart() else [geom.asPolygon()]
                for poly in polygons:
                    if not poly:
                        continue
                    path = QPainterPath()
                    for ring in poly:
                        qpoly = QPolygonF([QPointF(*self._to_canvas_xy(m2p, pt)) for pt in ring])
                        path.addPolygon(qpoly)
                    painter.drawPath(path)

            elif geom_type == QgsWkbTypes.LineGeometry:
                lines = geom.asMultiPolyline() if geom.isMultipart() else [geom.asPolyline()]
                for line in lines:
                    if len(line) < 2:
                        continue
                    path = QPainterPath()
                    x0, y0 = self._to_canvas_xy(m2p, line[0])
                    path.moveTo(x0, y0)
                    for pt in line[1:]:
                        x, y = self._to_canvas_xy(m2p, pt)
                        path.lineTo(x, y)
                    halo_pen = QPen(QColor(0, 200, 0, 90), 10.0, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
                    painter.setPen(halo_pen)
                    painter.drawPath(path)
                    painter.setPen(QPen(green_stroke, 2.5, Qt.DashLine))
                    painter.drawPath(path)

            elif geom_type == QgsWkbTypes.PointGeometry:
                pts = geom.asMultiPoint() if geom.isMultipart() else [geom.asPoint()]
                for pt in pts:
                    cx, cy = self._to_canvas_xy(m2p, pt)
                    r = 12
                    painter.drawRect(int(cx - r), int(cy - r), r * 2, r * 2)
                    painter.drawLine(int(cx - r), int(cy - r), int(cx + r), int(cy + r))
                    painter.drawLine(int(cx - r), int(cy + r), int(cx + r), int(cy - r))

            label_font = QFont("Sans Serif", 8)
            label_font.setBold(True)
            painter.setFont(label_font)
            fm = QFontMetrics(label_font)

            geom_verts = list(geom.vertices())
            total_verts = len(geom_verts)
            is_closed_ring = (
                total_verts >= 2
                and abs(geom_verts[0].x() - geom_verts[-1].x()) < 1e-9
                and abs(geom_verts[0].y() - geom_verts[-1].y()) < 1e-9
            )

            dot_path = QPainterPath()
            badge_items = []
            txt_h = fm.height()
            badge_h = txt_h + 2
            width_cache = {}

            for v_idx, f_pt in enumerate(geom_verts, start=1):
                fx, fy = self._to_canvas_xy(m2p, f_pt)
                dot_path.addEllipse(QPointF(fx, fy), 4.5, 4.5)

                display_num = 1 if (v_idx == total_verts and is_closed_ring) else v_idx
                label_txt = str(display_num)
                txt_w = width_cache.get(label_txt)
                if txt_w is None:
                    txt_w = fm.horizontalAdvance(label_txt)
                    width_cache[label_txt] = txt_w
                badge_w = txt_w + 8
                badge_rect = QRectF(
                    fx - badge_w / 2.0,
                    fy - 8.0 - badge_h,
                    badge_w,
                    badge_h,
                )
                badge_items.append((badge_rect, label_txt))

            painter.setBrush(QColor(0, 230, 118, 220))
            painter.setPen(QPen(QColor(0, 90, 0, 255), 1.5))
            painter.drawPath(dot_path)

            badge_brush = QColor(20, 30, 20, 215)
            badge_pen = QPen(QColor(0, 230, 118, 240), 1.0)
            txt_pen = QColor(255, 255, 255, 255)
            for badge_rect, label_txt in badge_items:
                painter.setBrush(badge_brush)
                painter.setPen(badge_pen)
                painter.drawRoundedRect(badge_rect, 3.0, 3.0)

                painter.setPen(txt_pen)
                painter.drawText(badge_rect, Qt.AlignCenter, label_txt)

        num_checked = len(self._checked_vertex_pts)
        if num_checked >= 200:
            outer_path = QPainterPath()
            cross_path = QPainterPath()
            inner_path = QPainterPath()
            arm = 11.0
            for c_pt in self._checked_vertex_pts:
                pt_t = xform.transform(c_pt) if xform is not None else c_pt
                vx, vy = self._to_canvas_xy(m2p, pt_t)
                outer_path.addEllipse(QPointF(vx, vy), 8.0, 8.0)
                cross_path.moveTo(vx - arm, vy - arm)
                cross_path.lineTo(vx + arm, vy + arm)
                cross_path.moveTo(vx - arm, vy + arm)
                cross_path.lineTo(vx + arm, vy - arm)
                inner_path.addEllipse(QPointF(vx, vy), 3.5, 3.5)

            painter.setBrush(QColor(0, 220, 255, 95))
            painter.setPen(QPen(QColor(0, 140, 220, 240), 2.0))
            painter.drawPath(outer_path)
            painter.drawPath(cross_path)

            painter.setBrush(QColor(0, 255, 140, 255))
            painter.setPen(QPen(QColor(0, 100, 160, 255), 1.2))
            painter.drawPath(inner_path)
        else:
            for c_pt in self._checked_vertex_pts:
                pt_t = xform.transform(c_pt) if xform is not None else c_pt
                vx, vy = self._to_canvas_xy(m2p, pt_t)

                painter.setBrush(QColor(0, 220, 255, 110))
                painter.setPen(QPen(QColor(0, 140, 220, 250), 2.5))
                painter.drawEllipse(QPointF(vx, vy), 10.0, 10.0)

                arm = 13.0
                painter.drawLine(QPointF(vx - arm, vy - arm), QPointF(vx + arm, vy + arm))
                painter.drawLine(QPointF(vx - arm, vy + arm), QPointF(vx + arm, vy - arm))

                painter.setBrush(QColor(0, 255, 140, 255))
                painter.setPen(QPen(QColor(0, 100, 160, 255), 1.5))
                painter.drawEllipse(QPointF(vx, vy), 4.0, 4.0)

        if has_active:
            num_active = len(self._active_vertex_pts)
            arm = 15.0
            if num_active >= 200:
                outer_path = QPainterPath()
                cross_path = QPainterPath()
                inner_path = QPainterPath()
                for a_pt in self._active_vertex_pts:
                    v_pt = xform.transform(a_pt) if xform is not None else QgsPointXY(a_pt)
                    vx, vy = self._to_canvas_xy(m2p, v_pt)
                    outer_path.addEllipse(QPointF(vx, vy), 11.0, 11.0)
                    cross_path.moveTo(vx - arm, vy)
                    cross_path.lineTo(vx + arm, vy)
                    cross_path.moveTo(vx, vy - arm)
                    cross_path.lineTo(vx, vy + arm)
                    inner_path.addEllipse(QPointF(vx, vy), 4.0, 4.0)

                painter.setBrush(QColor(255, 50, 50, 75))
                painter.setPen(QPen(QColor(220, 0, 0, 240), 2.5))
                painter.drawPath(outer_path)
                painter.drawPath(cross_path)

                painter.setBrush(QColor(255, 230, 0, 255))
                painter.setPen(QPen(QColor(180, 0, 0, 255), 1.5))
                painter.drawPath(inner_path)
            else:
                for a_pt in self._active_vertex_pts:
                    v_pt = xform.transform(a_pt) if xform is not None else QgsPointXY(a_pt)
                    vx, vy = self._to_canvas_xy(m2p, v_pt)

                    painter.setBrush(QColor(255, 50, 50, 75))
                    painter.setPen(QPen(QColor(220, 0, 0, 240), 2.5))
                    painter.drawEllipse(QPointF(vx, vy), 11.0, 11.0)

                    painter.drawLine(QPointF(vx - arm, vy), QPointF(vx + arm, vy))
                    painter.drawLine(QPointF(vx, vy - arm), QPointF(vx, vy + arm))

                    painter.setBrush(QColor(255, 230, 0, 255))
                    painter.setPen(QPen(QColor(180, 0, 0, 255), 1.5))
                    painter.drawEllipse(QPointF(vx, vy), 4.0, 4.0)

        painter.restore()

    @staticmethod
    def _to_canvas_xy(m2p, pt):
        p = m2p.transform(pt.x(), pt.y())
        return p.x(), p.y()


class VertexEditorDialog(QDialog):
    def __init__(self, menu_dialog=None, parent=None, qgis_iface=None):
        super().__init__(parent)
        self.qgis_iface = qgis_iface or iface
        self.menu_dialog = menu_dialog
        flags = (
            (self.windowFlags() | Qt.WindowStaysOnTopHint)
            & ~Qt.WindowCloseButtonHint
        )
        self.setWindowFlags(flags)
        self.setWindowTitle("Vertex Editor")
        self._apply_one_third_screen_size()

        self.current_layer = None
        self.current_feature_id = None
        self._is_populating = False
        self._edit_mode = False
        self._has_z = False
        self._has_unsaved_vertex_edits = False
        self._has_unsaved_attr_edits = False
        self._has_structural_vertex_edits = False
        self._has_staged_new_features = False
        self._staged_new_fids = []
        self._staged_fid_labels = {}
        self._original_vertex_coords = []
        self._boolean_minuend_ref = None
        self._boolean_subtrahend_ref = None

        self.highlight_overlay = HashedGreenHighlightItem(self.qgis_iface.mapCanvas())
        self.highlight_overlay.setZValue(1000)

        self._setup_ui()
        self._connect_signals()
        self._select_initial_layer()

    def _setup_ui(self):
        self.setMinimumSize(320, 160)
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(6, 6, 6, 6)

        splitter = QSplitter(Qt.Horizontal, self)
        splitter.setChildrenCollapsible(False)

        col1_widget = QWidget()
        col1_layout = QVBoxLayout(col1_widget)
        col1_layout.setContentsMargins(4, 4, 4, 4)

        col1_header = QHBoxLayout()
        col1_header.setSpacing(4)
        col1_header.addWidget(QLabel("<b>Layers</b>"))
        col1_header.addStretch()

        self.btn_collapse_all = QPushButton("")
        self.btn_collapse_all.setIcon(self.style().standardIcon(QStyle.SP_ArrowUp))
        self.btn_collapse_all.setToolTip("Collapse All")
        self.btn_collapse_all.setFixedWidth(26)
        col1_header.addWidget(self.btn_collapse_all)

        self.btn_zoom_group = QPushButton("Zoom to Group")
        self.btn_zoom_group.setEnabled(False)
        col1_header.addWidget(self.btn_zoom_group)
        col1_layout.addLayout(col1_header)

        self.layer_tree_view = QgsLayerTreeView(self)
        self.layer_tree_model = QgsLayerTreeModel(QgsProject.instance().layerTreeRoot(), self)
        self.layer_tree_model.setFlag(QgsLayerTreeModel.AllowNodeChangeVisibility)
        self.layer_tree_model.setFlag(QgsLayerTreeModel.ShowLegend)
        self.layer_tree_model.setFlag(QgsLayerTreeModel.ShowLegendAsTree)
        self.layer_tree_model.setFlag(QgsLayerTreeModel.UseTextFormatting)
        self.layer_tree_model.setAutoCollapseLegendNodes(10)

        self.layer_tree_view.setModel(self.layer_tree_model)
        self.layer_tree_view.setMinimumHeight(48)
        col1_layout.addWidget(self.layer_tree_view)

        col2_widget = QWidget()
        col2_policy = QSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        col2_policy.setHorizontalStretch(3)
        col2_widget.setSizePolicy(col2_policy)
        col2_layout = QVBoxLayout(col2_widget)
        col2_layout.setContentsMargins(4, 4, 4, 4)
        col2_layout.setSpacing(4)

        col2_title_row = QHBoxLayout()
        col2_title_row.setSpacing(4)
        self.lbl_attr_header = QLabel("<b>Attribute Table</b>")
        col2_title_row.addWidget(self.lbl_attr_header)
        col2_title_row.addStretch()

        self.btn_clear_highlights = QPushButton("Clear Highlights")
        self.btn_clear_highlights.setEnabled(False)
        col2_title_row.addWidget(self.btn_clear_highlights)

        self.btn_zoom_feature = QPushButton("Zoom to Feature")
        self.btn_zoom_feature.setEnabled(False)
        col2_title_row.addWidget(self.btn_zoom_feature)
        col2_layout.addLayout(col2_title_row)

        col2_actions_row = QHBoxLayout()
        col2_actions_row.setSpacing(4)

        self.btn_edit_attr = QPushButton("Edit")
        self.btn_edit_attr.setCheckable(True)
        self.btn_edit_attr.setEnabled(False)
        col2_actions_row.addWidget(self.btn_edit_attr)

        self.btn_save_attr = QPushButton("Save")
        self.btn_save_attr.setEnabled(False)
        col2_actions_row.addWidget(self.btn_save_attr)

        self.btn_delete_attr = QPushButton("Delete")
        self.btn_delete_attr.setEnabled(False)
        col2_actions_row.addWidget(self.btn_delete_attr)
        col2_actions_row.addStretch()

        self.txt_attr_search = QLineEdit()
        self.txt_attr_search.setPlaceholderText("Search attributes...")
        self.txt_attr_search.setClearButtonEnabled(True)
        self.txt_attr_search.setMinimumWidth(110)
        self.txt_attr_search.setMaximumWidth(220)
        col2_actions_row.addWidget(self.txt_attr_search)

        self.btn_filter_attr_cols = QToolButton()
        self.btn_filter_attr_cols.setText("Filter")
        self.btn_filter_attr_cols.setPopupMode(QToolButton.InstantPopup)
        self.btn_filter_attr_cols.setToolTip("Select columns to search")
        self.btn_filter_attr_cols.setEnabled(False)
        self.menu_attr_col_filter = QMenu(self.btn_filter_attr_cols)
        self.btn_filter_attr_cols.setMenu(self.menu_attr_col_filter)
        self._attr_col_checkboxes = {}
        col2_actions_row.addWidget(self.btn_filter_attr_cols)



        col2_layout.addLayout(col2_actions_row)

        self.attr_table = QTableWidget()
        self.attr_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.attr_table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.attr_table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed
        )
        self.attr_table.verticalHeader().setVisible(False)
        self.attr_table.setMinimumHeight(48)
        self.attr_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.attr_table.customContextMenuRequested.connect(self._show_attr_table_context_menu)
        col2_layout.addWidget(self.attr_table)

        self.lbl_attr_status = QLabel("Items: 0")
        self.lbl_attr_status.setStyleSheet("color: #444; font-size: 11px; padding: 2px 2px;")
        col2_layout.addWidget(self.lbl_attr_status)

        col3_widget = QWidget()
        col3_policy = QSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        col3_policy.setHorizontalStretch(1)
        col3_widget.setSizePolicy(col3_policy)
        col3_layout = QVBoxLayout(col3_widget)
        col3_layout.setContentsMargins(4, 4, 4, 4)
        col3_layout.setSpacing(4)

        col3_title_row = QHBoxLayout()
        col3_title_row.setSpacing(4)
        self.lbl_vertex_header = QLabel("<b>Vertex Table</b>")
        col3_title_row.addWidget(self.lbl_vertex_header)
        col3_title_row.addStretch()

        self.btn_zoom_vertex = QPushButton("Zoom to Vertex")
        self.btn_zoom_vertex.setEnabled(False)
        col3_title_row.addWidget(self.btn_zoom_vertex)
        col3_layout.addLayout(col3_title_row)

        col3_actions_row = QHBoxLayout()
        col3_actions_row.setSpacing(4)

        self.btn_edit_vertices = QPushButton("Edit")
        self.btn_edit_vertices.setCheckable(True)
        self.btn_edit_vertices.setEnabled(False)
        col3_actions_row.addWidget(self.btn_edit_vertices)

        self.btn_delete_vertices = QPushButton("Delete")
        self.btn_delete_vertices.setEnabled(False)
        col3_actions_row.addWidget(self.btn_delete_vertices)

        self.btn_save_vertices = QPushButton("Save")
        self.btn_save_vertices.setEnabled(False)
        col3_actions_row.addWidget(self.btn_save_vertices)

        self.btn_add_new_feature = QPushButton("Add As New Feature")
        self.btn_add_new_feature.setEnabled(False)
        col3_actions_row.addWidget(self.btn_add_new_feature)
        col3_actions_row.addStretch()
        col3_layout.addLayout(col3_actions_row)

        col3_select_row = QHBoxLayout()
        col3_select_row.setSpacing(4)

        self.btn_select_all = QPushButton("Select All")
        self.btn_select_all.setEnabled(False)
        col3_select_row.addWidget(self.btn_select_all)

        self.btn_deselect_all = QPushButton("Deselect")
        self.btn_deselect_all.setEnabled(False)
        col3_select_row.addWidget(self.btn_deselect_all)

        self.btn_inverse_select = QPushButton("Inverse Select")
        self.btn_inverse_select.setEnabled(False)
        col3_select_row.addWidget(self.btn_inverse_select)
        col3_select_row.addStretch()
        col3_layout.addLayout(col3_select_row)

        self.vertex_table = VertexTableWidget()
        self.vertex_table.setColumnCount(5)
        self.vertex_table.setHorizontalHeaderLabels(["", "#", "X", "Y", "Z"])
        header = self.vertex_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.Interactive)
        header.setSectionResizeMode(3, QHeaderView.Interactive)
        header.setSectionResizeMode(4, QHeaderView.Interactive)
        self.vertex_table.setColumnWidth(2, 108)
        self.vertex_table.setColumnWidth(3, 108)
        self.vertex_table.setColumnWidth(4, 84)
        self.vertex_table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.vertex_table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.vertex_table.verticalHeader().setVisible(False)
        self.vertex_table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.vertex_table.customContextMenuRequested.connect(self._show_vertex_table_context_menu)
        self.vertex_table.on_spacebar_toggle = self._toggle_selected_vertex_checkboxes
        self.vertex_table.setMinimumHeight(48)
        col3_layout.addWidget(self.vertex_table)

        self.lbl_vertex_status = QLabel("Items: 0")
        self.lbl_vertex_status.setStyleSheet("color: #444; font-size: 11px; padding: 2px 2px;")
        col3_layout.addWidget(self.lbl_vertex_status)

        col1_widget.setMinimumWidth(110)
        col2_widget.setMinimumWidth(165)
        col3_widget.setMinimumWidth(150)
        self.splitter = splitter

        splitter.addWidget(col1_widget)
        splitter.addWidget(col2_widget)
        splitter.addWidget(col3_widget)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 2)
        splitter.setStretchFactor(2, 1)
        self._apply_one_third_screen_size()

        main_layout.addWidget(splitter)

        footer_layout = QHBoxLayout()
        self.btn_back_to_menu = QPushButton("Back to Main Menu", self)
        self.btn_back_to_menu.clicked.connect(self.go_back_to_main_menu)
        footer_layout.addWidget(self.btn_back_to_menu)
        footer_layout.addStretch()
        main_layout.addLayout(footer_layout)

    def bring_to_front(self):
        flags = (
            (self.windowFlags() | Qt.WindowStaysOnTopHint)
            & ~Qt.WindowCloseButtonHint
        )
        self.setWindowFlags(flags)
        self._ensure_highlight_overlay()
        if not self._select_contributions_group_default():
            self.sync_with_active_layer()
        self.show()
        self._apply_size_and_snap()
        self.raise_()
        self.activateWindow()

    def go_back_to_main_menu(self):
        if not self._prepare_close_cleanup():
            return
        self.hide()
        if self.menu_dialog is not None:
            try:
                self.menu_dialog.show()
                self.menu_dialog.raise_()
                self.menu_dialog.activateWindow()
            except RuntimeError:
                pass

    def _connect_signals(self):
        self.layer_tree_view.currentLayerChanged.connect(self._on_layer_selected)
        self.layer_tree_view.selectionModel().currentChanged.connect(self._on_tree_node_changed)
        self.attr_table.itemSelectionChanged.connect(self._on_feature_selected)
        self.attr_table.cellClicked.connect(self._on_feature_clicked)
        self.attr_table.itemChanged.connect(self._on_attr_item_changed)
        self.btn_edit_attr.toggled.connect(self._on_edit_toggled)
        self.btn_save_attr.clicked.connect(self._on_save_clicked)
        self.btn_delete_attr.clicked.connect(self._on_delete_attr_features_clicked)
        self.txt_attr_search.returnPressed.connect(self._on_search_attr_clicked)
        self.txt_attr_search.textChanged.connect(self._on_attr_search_text_changed)
        self.vertex_table.itemSelectionChanged.connect(self._on_vertex_selected)
        self.vertex_table.cellClicked.connect(self._on_vertex_clicked)
        self.vertex_table.itemChanged.connect(self._on_vertex_item_changed)

        self.btn_collapse_all.clicked.connect(self._on_collapse_all_clicked)
        self.btn_zoom_group.clicked.connect(self._zoom_to_current_group)
        self.btn_clear_highlights.clicked.connect(self._on_clear_highlights_clicked)
        self.btn_zoom_feature.clicked.connect(self._zoom_to_current_feature)
        self.btn_edit_vertices.toggled.connect(self._on_edit_toggled)
        self.btn_delete_vertices.clicked.connect(self._on_delete_vertices_clicked)
        self.btn_save_vertices.clicked.connect(self._on_save_clicked)
        self.btn_add_new_feature.clicked.connect(self._on_add_new_feature_clicked)
        self.btn_zoom_vertex.clicked.connect(self._zoom_to_current_vertex)

        self.btn_select_all.clicked.connect(self._on_select_all_clicked)
        self.btn_deselect_all.clicked.connect(self._on_deselect_all_clicked)
        self.btn_inverse_select.clicked.connect(self._on_inverse_select_clicked)

    def _get_target_screen(self):
        screen = self.screen() if hasattr(self, "screen") and self.screen() is not None else None
        if screen is None and self.parentWidget() is not None and hasattr(self.parentWidget(), "screen"):
            screen = self.parentWidget().screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        return screen

    def _apply_one_third_screen_size(self):
        screen = self._get_target_screen()
        if screen is None:
            self.resize(640, 720)
            return

        screen_geom = screen.geometry()
        target_outer_w = max(340, int(round(screen_geom.width() / 3.0)))
        target_outer_h = max(240, int(round(screen_geom.height() * 2.0 / 3.0)))

        frame_extra_w = 0
        frame_extra_h = 0
        if self.isVisible():
            fg = self.frameGeometry()
            cg = self.geometry()
            if fg.width() > cg.width():
                frame_extra_w = fg.width() - cg.width()
            if fg.height() > cg.height():
                frame_extra_h = fg.height() - cg.height()

        client_w = max(320, target_outer_w - frame_extra_w)
        client_h = max(160, target_outer_h - frame_extra_h)
        self.resize(client_w, client_h)

        if hasattr(self, "splitter"):
            w1 = max(110, int(round(client_w * 0.23)))
            w2 = max(165, int(round(client_w * 0.47)))
            w3 = max(150, client_w - w1 - w2)
            self.splitter.setSizes([w1, w2, w3])

    def showEvent(self, event):
        super().showEvent(event)
        self._apply_one_third_screen_size()
        self._snap_to_screen_right_edge()
        QTimer.singleShot(0, self._apply_size_and_snap)

    def _apply_size_and_snap(self):
        self._apply_one_third_screen_size()
        self._snap_to_screen_right_edge()

    def _snap_to_screen_right_edge(self):
        screen = self._get_target_screen()
        if screen is None:
            return

        avail = screen.availableGeometry()
        frame_geom = self.frameGeometry()
        outer_w = frame_geom.width() if frame_geom.width() > 0 else self.width()
        outer_h = frame_geom.height() if frame_geom.height() > 0 else self.height()

        target_x = avail.right() - outer_w + 1
        target_y = max(avail.top(), min(self.y(), avail.bottom() - outer_h + 1))
        if target_y <= avail.top() and avail.height() > outer_h:
            target_y = avail.top() + max(0, (avail.height() - outer_h) // 2)
        self.move(target_x, target_y)

    def _prepare_close_cleanup(self) -> bool:
        if getattr(self, "_is_closing_cleanup", False):
            return True
        self._is_closing_cleanup = True
        try:
            if hasattr(self, "btn_edit_vertices") and self.btn_edit_vertices.isChecked():
                self.btn_edit_vertices.setChecked(False)
            elif hasattr(self, "btn_edit_attr") and self.btn_edit_attr.isChecked():
                self.btn_edit_attr.setChecked(False)

            if (
                (hasattr(self, "btn_edit_vertices") and self.btn_edit_vertices.isChecked())
                or (hasattr(self, "btn_edit_attr") and self.btn_edit_attr.isChecked())
                or (self.current_layer is not None and isinstance(self.current_layer, QgsVectorLayer) and self.current_layer.isEditable())
            ):
                return False

            self._clear_highlight(remove_from_scene=True)
            QApplication.processEvents()
            return True
        finally:
            self._is_closing_cleanup = False

    def closeEvent(self, event):
        if not self._prepare_close_cleanup():
            event.ignore()
            return
        super().closeEvent(event)

    def hideEvent(self, event):
        if not getattr(self, "_is_closing_cleanup", False):
            self._clear_highlight(remove_from_scene=True)
        super().hideEvent(event)

    def done(self, result):
        if not self._prepare_close_cleanup():
            return
        super().done(result)

    def reject(self):
        pass

    def _ensure_highlight_overlay(self):
        canvas = self.qgis_iface.mapCanvas()
        if not canvas:
            return
        if self.highlight_overlay is None:
            self.highlight_overlay = HashedGreenHighlightItem(canvas)
            self.highlight_overlay.setZValue(1000)
        elif self.highlight_overlay.scene() is None and canvas.scene() is not None:
            canvas.scene().addItem(self.highlight_overlay)

    def _clear_highlight(self, remove_from_scene: bool = False):
        canvas = self.qgis_iface.mapCanvas()
        if self.highlight_overlay is not None:
            self.highlight_overlay.clear()
            if remove_from_scene:
                scene = self.highlight_overlay.scene()
                if scene is not None:
                    scene.removeItem(self.highlight_overlay)
                self.highlight_overlay = None
        if canvas and canvas.scene() is not None:
            for item in list(canvas.scene().items()):
                if isinstance(item, HashedGreenHighlightItem) and item is not self.highlight_overlay:
                    item.clear()
                    if remove_from_scene:
                        canvas.scene().removeItem(item)
        if remove_from_scene:
            for lyr in QgsProject.instance().mapLayers().values():
                if isinstance(lyr, QgsVectorLayer) and lyr.selectedFeatureCount() > 0:
                    lyr.removeSelection()
        elif self.current_layer and isinstance(self.current_layer, QgsVectorLayer):
            self.current_layer.removeSelection()
        if hasattr(self, "btn_clear_highlights"):
            self.btn_clear_highlights.setEnabled(False)
        if canvas:
            if canvas.scene() is not None:
                canvas.scene().update()
            canvas.viewport().update()
            canvas.refresh()
            QApplication.processEvents()

    def _on_clear_highlights_clicked(self):
        if self.attr_table.rowCount() > 0:
            self._is_populating = True
            self.attr_table.blockSignals(True)
            self.attr_table.setUpdatesEnabled(False)
            try:
                self.attr_table.clearSelection()
                for r in range(self.attr_table.rowCount()):
                    chk_item = self.attr_table.item(r, 0)
                    if self._is_valid_item(chk_item) and chk_item.checkState() == Qt.Checked:
                        chk_item.setCheckState(Qt.Unchecked)
            finally:
                self.attr_table.setUpdatesEnabled(True)
                self.attr_table.blockSignals(False)
                self._is_populating = False
            self._update_attr_delete_button_state()

        if self.vertex_table.rowCount() > 0:
            self._is_populating = True
            self.vertex_table.blockSignals(True)
            self.vertex_table.setUpdatesEnabled(False)
            try:
                self.vertex_table.clearSelection()
                for r in range(self.vertex_table.rowCount()):
                    chk_item = self.vertex_table.item(r, 0)
                    if self._is_valid_item(chk_item) and chk_item.checkState() == Qt.Checked:
                        chk_item.setCheckState(Qt.Unchecked)
            finally:
                self.vertex_table.setUpdatesEnabled(True)
                self.vertex_table.blockSignals(False)
                self._is_populating = False
            self._apply_checked_row_blue_highlight()
            self._update_delete_button_state()
            self._update_bulk_select_buttons_state()
            self._update_add_new_feature_button_state()

        self._clear_highlight(remove_from_scene=False)

    def _select_contributions_group_default(self) -> bool:
        root = QgsProject.instance().layerTreeRoot()
        if root is None:
            return False

        target_group = None
        for grp in root.findGroups():
            if grp.name().strip().lower() == "contributions":
                target_group = grp
                break

        if target_group is None:
            return False

        model = self.layer_tree_view.layerTreeModel()
        if model is not None:
            idx = model.node2index(target_group)
            if idx.isValid():
                self.layer_tree_view.setCurrentIndex(idx)
                self.layer_tree_view.scrollTo(idx)
        if hasattr(self.layer_tree_view, "setCurrentNode"):
            self.layer_tree_view.setCurrentNode(target_group)

        self._on_layer_selected(None)
        self._update_zoom_group_state()
        return True

    def _select_initial_layer(self):
        if self._select_contributions_group_default():
            return

        active = self.qgis_iface.activeLayer()
        if isinstance(active, QgsVectorLayer):
            self.layer_tree_view.setCurrentLayer(active)
            self._on_layer_selected(active)
        else:
            for layer in QgsProject.instance().layerTreeRoot().findLayers():
                lyr = layer.layer()
                if isinstance(lyr, QgsVectorLayer):
                    self.layer_tree_view.setCurrentLayer(lyr)
                    self._on_layer_selected(lyr)
                    break
        self._update_zoom_group_state()

    def sync_with_active_layer(self):
        self._ensure_highlight_overlay()
        active = self.qgis_iface.activeLayer()
        if isinstance(active, QgsVectorLayer):
            self.layer_tree_view.setCurrentLayer(active)
            self._on_layer_selected(active)
        elif self.current_layer and isinstance(self.current_layer, QgsVectorLayer):
            self._on_feature_selected()
        self._update_zoom_group_state()

    def _on_tree_node_changed(self, current, previous):
        self._update_zoom_group_state()

    def _get_target_group(self):
        node = self.layer_tree_view.currentNode()
        if isinstance(node, QgsLayerTreeGroup):
            return node
        if isinstance(node, QgsLayerTreeLayer) and isinstance(node.parent(), QgsLayerTreeGroup):
            if node.parent() != QgsProject.instance().layerTreeRoot():
                return node.parent()
        return None

    def _on_collapse_all_clicked(self):
        if not hasattr(self, "layer_tree_view"):
            return
        self.layer_tree_view.setUpdatesEnabled(False)
        self.layer_tree_view.blockSignals(True)
        try:
            self.layer_tree_view.collapseAll()
        finally:
            self.layer_tree_view.blockSignals(False)
            self.layer_tree_view.setUpdatesEnabled(True)

    def _update_zoom_group_state(self):
        self.btn_zoom_group.setEnabled(self._get_target_group() is not None)

    def _populate_attr_column_filter_menu(self, field_names):
        if not hasattr(self, "menu_attr_col_filter"):
            return
        self.menu_attr_col_filter.clear()
        self._attr_col_checkboxes = {}

        if not field_names and self.current_layer is None:
            self.btn_filter_attr_cols.setEnabled(False)
            return

        all_cols = [(1, "FID")] + [(idx + 2, name) for idx, name in enumerate(field_names)]
        for col_idx, col_label in all_cols:
            cb = QCheckBox(col_label)
            cb.setChecked(False)
            cb.setStyleSheet("padding: 3px 8px;")
            cb.toggled.connect(self._on_attr_col_filter_toggled)

            wa = QWidgetAction(self.menu_attr_col_filter)
            wa.setDefaultWidget(cb)
            self.menu_attr_col_filter.addAction(wa)
            self._attr_col_checkboxes[col_idx] = cb

        self.btn_filter_attr_cols.setEnabled(True)

    def _on_attr_col_filter_toggled(self, checked: bool):
        if hasattr(self, "txt_attr_search") and self.txt_attr_search.text().strip():
            self._on_search_attr_clicked()

    def _on_attr_search_text_changed(self, text: str):
        self._on_search_attr_clicked()

    def _on_search_attr_clicked(self):
        query = self.txt_attr_search.text().strip().lower() if hasattr(self, "txt_attr_search") else ""
        total_rows = self.attr_table.rowCount()
        visible_count = 0

        if hasattr(self, "_attr_col_checkboxes") and self._attr_col_checkboxes:
            checked_cols = [
                col_idx for col_idx, cb in self._attr_col_checkboxes.items() if cb.isChecked()
            ]
            searchable_cols = checked_cols if checked_cols else list(range(1, self.attr_table.columnCount()))
        else:
            searchable_cols = list(range(1, self.attr_table.columnCount()))

        self.attr_table.setUpdatesEnabled(False)
        try:
            for r in range(total_rows):
                if not query:
                    self.attr_table.setRowHidden(r, False)
                    visible_count += 1
                    continue

                matched = False
                for c in searchable_cols:
                    it = self.attr_table.item(r, c)
                    if self._is_valid_item(it) and it.text().strip().lower() == query:
                        matched = True
                        break
                self.attr_table.setRowHidden(r, not matched)
                if matched:
                    visible_count += 1
        finally:
            self.attr_table.setUpdatesEnabled(True)

        self._update_attr_status(visible_count=visible_count)

    def _update_attr_status(self, visible_count=None):
        if not hasattr(self, "lbl_attr_status"):
            return
        total = self.attr_table.rowCount()
        if visible_count is None:
            visible_count = sum(1 for r in range(total) if not self.attr_table.isRowHidden(r))
        if visible_count < total:
            self.lbl_attr_status.setText(f"Items: {visible_count} of {total}")
        else:
            self.lbl_attr_status.setText(f"Items: {total}")

    def _update_vertex_status(self):
        if hasattr(self, "lbl_vertex_status"):
            self.lbl_vertex_status.setText(f"Items: {self.vertex_table.rowCount()}")

    def _zoom_to_current_group(self):
        group = self._get_target_group()
        if not group:
            return

        canvas = self.qgis_iface.mapCanvas()
        dest_crs = canvas.mapSettings().destinationCrs()
        combined_extent = QgsRectangle()

        for tree_layer in group.findLayers():
            lyr = tree_layer.layer()
            if not isinstance(lyr, QgsMapLayer):
                continue
            lyr_extent = lyr.extent()
            if lyr_extent.isNull() or lyr_extent.isEmpty():
                continue

            lyr_crs = lyr.crs()
            if lyr_crs and dest_crs and lyr_crs != dest_crs:
                try:
                    xform = QgsCoordinateTransform(lyr_crs, dest_crs, QgsProject.instance())
                    lyr_extent = xform.transformBoundingBox(lyr_extent)
                except Exception:
                    continue

            combined_extent.combineExtentWith(lyr_extent)

        if not combined_extent.isNull() and not combined_extent.isEmpty():
            combined_extent.scale(1.05)
            canvas.setExtent(combined_extent)
            canvas.refresh()

    def _connect_layer_edit_signals(self, layer):
        if not isinstance(layer, QgsVectorLayer):
            return
        try:
            layer.editingStarted.disconnect(self._on_layer_editing_started)
        except Exception:
            pass
        try:
            layer.editingStopped.disconnect(self._on_layer_editing_stopped)
        except Exception:
            pass
        layer.editingStarted.connect(self._on_layer_editing_started)
        layer.editingStopped.connect(self._on_layer_editing_stopped)

    def _disconnect_layer_edit_signals(self, layer):
        if not isinstance(layer, QgsVectorLayer):
            return
        try:
            layer.editingStarted.disconnect(self._on_layer_editing_started)
        except Exception:
            pass
        try:
            layer.editingStopped.disconnect(self._on_layer_editing_stopped)
        except Exception:
            pass

    def _on_layer_editing_started(self):
        if self.current_layer:
            self._set_edit_mode(True)

    def _on_layer_editing_stopped(self):
        self._has_unsaved_vertex_edits = False
        self._has_unsaved_attr_edits = False
        self._has_structural_vertex_edits = False
        self._has_staged_new_features = False
        self._staged_new_fids = []
        self._staged_fid_labels = {}
        self._set_edit_mode(False)
        if self.current_layer:
            self._on_layer_selected(self.current_layer, select_fid=self.current_feature_id)

    def _on_layer_selected(self, layer, select_fid=None):
        self._update_zoom_group_state()
        if self.current_layer and isinstance(self.current_layer, QgsVectorLayer):
            self.current_layer.removeSelection()
            if self.current_layer != layer:
                self._disconnect_layer_edit_signals(self.current_layer)
                self._has_staged_new_features = False
                self._staged_new_fids = []
                self._staged_fid_labels = {}
        if self.highlight_overlay:
            self.highlight_overlay.clear()

        self._has_unsaved_vertex_edits = False
        self._has_unsaved_attr_edits = False
        self._has_structural_vertex_edits = False
        self._original_vertex_coords = []
        self._is_populating = True
        try:
            self.attr_table.setRowCount(0)
            self.attr_table.setColumnCount(0)
        finally:
            self._is_populating = False
        self._update_attr_status()
        self._clear_vertex_table_safely()
        self.current_feature_id = None
        self.btn_zoom_feature.setEnabled(False)
        self.btn_edit_attr.setEnabled(False)
        self.btn_save_attr.setEnabled(False)
        self.btn_delete_attr.setEnabled(False)
        self.btn_edit_vertices.setEnabled(False)
        self.btn_delete_vertices.setEnabled(False)
        self.btn_save_vertices.setEnabled(False)
        self.btn_add_new_feature.setEnabled(False)
        self.btn_zoom_vertex.setEnabled(False)
        self._update_bulk_select_buttons_state()

        if not isinstance(layer, QgsVectorLayer):
            self.current_layer = None
            self._populate_attr_column_filter_menu([])
            self._set_edit_mode(False)
            self.lbl_attr_header.setText("<b>Attribute Table</b>")
            self.lbl_vertex_header.setText("<b>Vertex Table</b>")
            return

        self.current_layer = layer
        self._connect_layer_edit_signals(layer)
        self.qgis_iface.setActiveLayer(layer)
        self.btn_edit_attr.setEnabled(True)
        self._set_edit_mode(layer.isEditable())
        self.lbl_attr_header.setText(f"<b>Attribute Table — {layer.name()}</b>")

        fields = layer.fields()
        field_names = [f.name() for f in fields]
        self._populate_attr_column_filter_menu(field_names)
        headers = ["", "FID"] + field_names
        pk_attrs = set(layer.primaryKeyAttributes())

        self._is_populating = True
        try:
            self.attr_table.setColumnCount(len(headers))
            self.attr_table.setHorizontalHeaderLabels(headers)
            attr_header = self.attr_table.horizontalHeader()
            attr_header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
            attr_header.setSectionResizeMode(1, QHeaderView.ResizeToContents)
            for c_idx in range(2, len(headers)):
                attr_header.setSectionResizeMode(c_idx, QHeaderView.Interactive)

            features = list(layer.getFeatures())
            self.attr_table.setRowCount(len(features))

            target_row = 0
            self.attr_table.blockSignals(True)
            self.attr_table.setUpdatesEnabled(False)
            for row_idx, feat in enumerate(features):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk_item.setCheckState(Qt.Unchecked)
                self.attr_table.setItem(row_idx, 0, chk_item)

                display_fid = self._staged_fid_labels.get(feat.id(), feat.id())
                fid_item = QTableWidgetItem(str(display_fid))
                fid_item.setData(Qt.UserRole, feat.id())
                fid_item.setFlags(fid_item.flags() & ~Qt.ItemIsEditable)
                self.attr_table.setItem(row_idx, 1, fid_item)
                if select_fid is not None and feat.id() == select_fid:
                    target_row = row_idx

                for f_idx, field_name in enumerate(field_names):
                    col_idx = f_idx + 2
                    val = feat[field_name]
                    val_str = "" if val is None else str(val)
                    attr_item = QTableWidgetItem(val_str)
                    attr_item.setData(Qt.UserRole, f_idx)
                    attr_item.setData(Qt.UserRole + 1, val_str)
                    is_read_only_field = (
                        f_idx in pk_attrs
                        or layer.fields().fieldOrigin(f_idx) == QgsFields.OriginJoin
                        or layer.fields().fieldOrigin(f_idx) == QgsFields.OriginExpression
                    )
                    attr_item.setData(Qt.UserRole + 2, is_read_only_field)
                    self._apply_attr_item_flags(attr_item)
                    self.attr_table.setItem(row_idx, col_idx, attr_item)
        finally:
            self.attr_table.setUpdatesEnabled(True)
            self.attr_table.blockSignals(False)
            self._is_populating = False

        if len(features) < 200:
            self.attr_table.resizeColumnsToContents()
        else:
            self.attr_table.setColumnWidth(0, 28)
            self.attr_table.setColumnWidth(1, 56)
        self._update_attr_status()
        if hasattr(self, "txt_attr_search") and self.txt_attr_search.text().strip():
            self._on_search_attr_clicked()
        self._update_attr_delete_button_state()
        self._update_save_button_state()

        if features:
            if not self.attr_table.isRowHidden(target_row):
                self.attr_table.selectRow(target_row)
            else:
                for r in range(self.attr_table.rowCount()):
                    if not self.attr_table.isRowHidden(r):
                        self.attr_table.selectRow(r)
                        break
        else:
            self.lbl_vertex_header.setText("<b>Vertex Table</b>")

    def _on_feature_clicked(self, row: int, col: int):
        self._on_feature_selected()

    def _on_feature_selected(self):
        selected_rows = self.attr_table.selectionModel().selectedRows()
        if not selected_rows or not self.current_layer:
            self._has_unsaved_vertex_edits = False
            self._original_vertex_coords = []
            self._clear_vertex_table_safely()
            self.current_feature_id = None
            self.btn_zoom_feature.setEnabled(False)
            self.btn_edit_vertices.setEnabled(False)
            self.btn_delete_vertices.setEnabled(False)
            self.btn_save_vertices.setEnabled(False)
            self.btn_add_new_feature.setEnabled(False)
            self.btn_zoom_vertex.setEnabled(False)
            self._update_bulk_select_buttons_state()
            if self.highlight_overlay:
                self.highlight_overlay.clear()
            return

        row = selected_rows[0].row()
        fid = self.attr_table.item(row, 1).data(Qt.UserRole)
        self.current_feature_id = fid
        self._has_unsaved_vertex_edits = False
        self._has_structural_vertex_edits = False
        self._original_vertex_coords = []
        self.btn_clear_highlights.setEnabled(True)
        self.btn_zoom_feature.setEnabled(True)
        self.btn_edit_vertices.setEnabled(True)
        self._set_edit_mode(self.current_layer.isEditable())
        self.btn_add_new_feature.setEnabled(False)
        self.btn_zoom_vertex.setEnabled(False)

        self.current_layer.removeSelection()
        display_fid = self._staged_fid_labels.get(fid, fid)
        self.lbl_vertex_header.setText(f"<b>Vertex Table — FID {display_fid}</b>")

        feat = self.current_layer.getFeature(fid)
        geom = feat.geometry()
        if geom.isNull() or geom.isEmpty():
            self._clear_vertex_table_safely()
            if self.highlight_overlay:
                self.highlight_overlay.clear()
            self._update_delete_button_state()
            self._update_bulk_select_buttons_state()
            return

        self._ensure_highlight_overlay()
        self.highlight_overlay.set_feature_geometry(geom, self.current_layer.crs())

        self._has_z = QgsWkbTypes.hasZ(geom.wkbType())
        self.vertex_table.setColumnHidden(4, not self._has_z)

        vertices = list(geom.vertices())

        self._is_populating = True
        self.vertex_table.blockSignals(True)
        self.vertex_table.setUpdatesEnabled(False)
        try:
            self.vertex_table.setRowCount(len(vertices))

            for v_idx, pt in enumerate(vertices):
                chk_item = QTableWidgetItem()
                chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
                chk_item.setCheckState(Qt.Unchecked)
                self.vertex_table.setItem(v_idx, 0, chk_item)

                idx_item = QTableWidgetItem(str(v_idx + 1))
                idx_item.setData(Qt.UserRole, v_idx)
                idx_item.setFlags(idx_item.flags() & ~Qt.ItemIsEditable)
                self.vertex_table.setItem(v_idx, 1, idx_item)

                x_item = QTableWidgetItem(f"{pt.x():.6f}")
                y_item = QTableWidgetItem(f"{pt.y():.6f}")
                self._apply_coord_item_flags(x_item)
                self._apply_coord_item_flags(y_item)
                self.vertex_table.setItem(v_idx, 2, x_item)
                self.vertex_table.setItem(v_idx, 3, y_item)

                if self._has_z:
                    z_val = pt.z() if pt.z() == pt.z() else 0.0
                    z_item = QTableWidgetItem(f"{z_val:.6f}")
                    self._apply_coord_item_flags(z_item)
                    self.vertex_table.setItem(v_idx, 4, z_item)
                    self._original_vertex_coords.append(
                        (v_idx, round(pt.x(), 6), round(pt.y(), 6), round(z_val, 6))
                    )
                else:
                    self._original_vertex_coords.append((v_idx, round(pt.x(), 6), round(pt.y(), 6)))
        finally:
            self.vertex_table.setUpdatesEnabled(True)
            self.vertex_table.blockSignals(False)
            self._is_populating = False

        self._update_vertex_status()
        if len(vertices) < 200:
            self.vertex_table.resizeColumnToContents(0)
            self.vertex_table.resizeColumnToContents(1)
            self.vertex_table.resizeColumnToContents(2)
            self.vertex_table.resizeColumnToContents(3)
            if self._has_z:
                self.vertex_table.resizeColumnToContents(4)
        else:
            self.vertex_table.setColumnWidth(0, 28)
            self.vertex_table.setColumnWidth(1, max(46, 12 + len(str(len(vertices))) * 8))

        self._update_save_button_state()
        self._update_delete_button_state()
        self._update_add_new_feature_button_state()
        self._update_bulk_select_buttons_state()

        if vertices:
            self.vertex_table.selectRow(0)
            self._refresh_vertex_highlights(active_row=0)
        elif self.highlight_overlay:
            self.highlight_overlay.set_vertex_highlights(None, [])

    def _apply_coord_item_flags(self, item: QTableWidgetItem):
        if self._edit_mode:
            item.setFlags(item.flags() | Qt.ItemIsEditable)
        else:
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)

    def _compute_has_vertex_changes(self) -> bool:
        if not self._original_vertex_coords:
            return False
        if self._has_structural_vertex_edits:
            return True
        if self.vertex_table.rowCount() != len(self._original_vertex_coords):
            return True
        try:
            for r, orig in enumerate(self._original_vertex_coords):
                orig_idx = self.vertex_table.item(r, 1).data(Qt.UserRole)
                x = round(float(self.vertex_table.item(r, 2).text()), 6)
                y = round(float(self.vertex_table.item(r, 3).text()), 6)
                if self._has_z:
                    z = round(float(self.vertex_table.item(r, 4).text()), 6)
                    if (orig_idx, x, y, z) != orig:
                        return True
                else:
                    if (orig_idx, x, y) != orig:
                        return True
        except (ValueError, AttributeError):
            return False
        return False

    def _apply_attr_item_flags(self, item: QTableWidgetItem):
        is_ro = bool(item.data(Qt.UserRole + 2))
        if self._edit_mode and not is_ro:
            item.setFlags(item.flags() | Qt.ItemIsEditable)
        else:
            item.setFlags(item.flags() & ~Qt.ItemIsEditable)

    def _get_checked_attr_rows(self):
        rows = []
        for r in range(self.attr_table.rowCount()):
            chk_item = self.attr_table.item(r, 0)
            if self._is_valid_item(chk_item) and chk_item.checkState() == Qt.Checked:
                rows.append(r)
        return rows

    def _compute_has_attr_changes(self) -> bool:
        try:
            for r in range(self.attr_table.rowCount()):
                for c in range(2, self.attr_table.columnCount()):
                    it = self.attr_table.item(r, c)
                    if self._is_valid_item(it):
                        orig_txt = it.data(Qt.UserRole + 1)
                        if orig_txt is not None and it.text() != orig_txt:
                            return True
        except RuntimeError:
            return False
        return False

    def _update_attr_delete_button_state(self):
        if not hasattr(self, "btn_delete_attr"):
            return
        if not self._edit_mode or self.current_layer is None:
            self.btn_delete_attr.setEnabled(False)
            return
        has_checked = len(self._get_checked_attr_rows()) > 0
        self.btn_delete_attr.setEnabled(has_checked)

    def _on_attr_item_changed(self, item: QTableWidgetItem):
        if self._is_populating or not self.current_layer:
            return
        col = item.column()
        if col == 0:
            self._update_attr_delete_button_state()
            return
        if col >= 2:
            self._has_unsaved_attr_edits = self._compute_has_attr_changes()
            self._update_save_button_state()

    def _on_delete_attr_features_clicked(self):
        if not self._edit_mode or not self.current_layer:
            return
        checked_rows = self._get_checked_attr_rows()
        if not checked_rows:
            return

        self.attr_table.setCurrentItem(None)
        self.vertex_table.setCurrentItem(None)

        fids_to_delete = []
        for r in checked_rows:
            fid_item = self.attr_table.item(r, 1)
            if self._is_valid_item(fid_item):
                fid_val = fid_item.data(Qt.UserRole)
                if fid_val is not None:
                    fids_to_delete.append(fid_val)

        if not fids_to_delete:
            return

        reply = QMessageBox.question(
            self,
            "Delete Selected Features",
            f"Delete {len(fids_to_delete)} checked feature(s) from '{self.current_layer.name()}'?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if reply != QMessageBox.Yes:
            return

        was_editable = self.current_layer.isEditable()
        if not was_editable:
            if not self.current_layer.startEditing():
                QMessageBox.warning(
                    self,
                    "Delete Failed",
                    f"Could not start editing on '{self.current_layer.name()}'.",
                )
                return

        if not self.current_layer.deleteFeatures(fids_to_delete):
            QMessageBox.warning(
                self,
                "Delete Failed",
                "Could not delete the checked feature(s).",
            )
            return

        if not was_editable:
            if not self.current_layer.commitChanges():
                errs = "\n".join(self.current_layer.commitErrors())
                QMessageBox.warning(self, "Delete Failed", f"Failed to commit deletion:\n{errs}")
                return
        else:
            self._has_staged_new_features = True

        self._on_layer_selected(self.current_layer)
        self.current_layer.triggerRepaint()
        self.qgis_iface.mapCanvas().refresh()

    def _update_save_button_state(self):
        can_save_vertices = (
            self.current_layer is not None
            and (
                (self._edit_mode and self.current_feature_id is not None and self._has_unsaved_vertex_edits)
                or self._has_staged_new_features
            )
        )
        self.btn_save_vertices.setEnabled(can_save_vertices)

        can_save_attr = (
            self.current_layer is not None
            and (
                (self._edit_mode and (self._has_unsaved_attr_edits or self._has_unsaved_vertex_edits))
                or self._has_staged_new_features
            )
        )
        if hasattr(self, "btn_save_attr"):
            self.btn_save_attr.setEnabled(can_save_attr)

    def _update_delete_button_state(self):
        if not self._edit_mode or not self.current_layer or self.current_feature_id is None:
            self.btn_delete_vertices.setEnabled(False)
            return
        checked_rows = self._get_checked_rows()
        self.btn_delete_vertices.setEnabled(len(checked_rows) > 0)

    def _get_highlighted_vertex_rows(self):
        if not self.current_layer or self.current_feature_id is None:
            return []
        if self.vertex_table.selectionModel() is not None:
            selected_rows = sorted({idx.row() for idx in self.vertex_table.selectionModel().selectedRows()})
            if selected_rows:
                return selected_rows
        return self._get_checked_rows()

    def _update_zoom_vertex_button_state(self):
        if hasattr(self, "btn_zoom_vertex"):
            self.btn_zoom_vertex.setEnabled(len(self._get_highlighted_vertex_rows()) > 0)

    def _update_bulk_select_buttons_state(self):
        total = self.vertex_table.rowCount()
        has_rows = total > 0 and self.current_layer is not None and self.current_feature_id is not None
        checked_count = len(self._get_checked_rows()) if has_rows else 0

        self.btn_select_all.setEnabled(has_rows and checked_count < total)
        self.btn_deselect_all.setEnabled(has_rows and checked_count > 0)
        self.btn_inverse_select.setEnabled(has_rows)
        self._update_zoom_vertex_button_state()

    def _set_edit_mode(self, enabled: bool):
        self._edit_mode = enabled
        self.btn_edit_vertices.blockSignals(True)
        self.btn_edit_vertices.setChecked(enabled)
        self.btn_edit_vertices.setText("Edit")
        self.btn_edit_vertices.blockSignals(False)

        if hasattr(self, "btn_edit_attr"):
            self.btn_edit_attr.blockSignals(True)
            self.btn_edit_attr.setChecked(enabled)
            self.btn_edit_attr.setText("Edit")
            self.btn_edit_attr.blockSignals(False)

        self._update_save_button_state()
        self._update_delete_button_state()
        self._update_attr_delete_button_state()

        self._is_populating = True
        try:
            for r in range(self.vertex_table.rowCount()):
                for c in (2, 3, 4):
                    it = self.vertex_table.item(r, c)
                    if it:
                        self._apply_coord_item_flags(it)
            for r in range(self.attr_table.rowCount()):
                for c in range(2, self.attr_table.columnCount()):
                    it = self.attr_table.item(r, c)
                    if it:
                        self._apply_attr_item_flags(it)
        finally:
            self._is_populating = False

    def _trigger_qgis_toggle_editing(self):
        if not self.current_layer:
            return
        self.qgis_iface.setActiveLayer(self.current_layer)
        toggle_action = self.qgis_iface.actionToggleEditing()
        if toggle_action and toggle_action.isEnabled():
            toggle_action.trigger()
        else:
            if self.current_layer.isEditable():
                self.current_layer.rollBack()
            else:
                self.current_layer.startEditing()

    def _on_edit_toggled(self, checked: bool):
        if not self.current_layer:
            self._set_edit_mode(False)
            return

        if not checked:
            self.attr_table.setCurrentItem(None)
            self.vertex_table.setCurrentItem(None)

        if checked and not self.current_layer.isEditable():
            self._trigger_qgis_toggle_editing()
            if not self.current_layer.isEditable():
                QMessageBox.warning(
                    self,
                    "Cannot Edit Layer",
                    f"Layer '{self.current_layer.name()}' does not support editing.",
                )
                self._set_edit_mode(False)
                return
            self._set_edit_mode(True)

        elif not checked and self.current_layer.isEditable():
            self._trigger_qgis_toggle_editing()
            still_editing = self.current_layer.isEditable()
            if not still_editing:
                self._has_unsaved_vertex_edits = False
                self._has_staged_new_features = False
                self._staged_new_fids = []
                self._staged_fid_labels = {}
            self._set_edit_mode(still_editing)
            if not still_editing:
                self._on_layer_selected(self.current_layer, select_fid=self.current_feature_id)
        else:
            self._set_edit_mode(checked)

    def _on_select_all_clicked(self):
        self._is_populating = True
        self.vertex_table.blockSignals(True)
        self.vertex_table.setUpdatesEnabled(False)
        try:
            for r in range(self.vertex_table.rowCount()):
                chk_item = self.vertex_table.item(r, 0)
                if chk_item and chk_item.checkState() != Qt.Checked:
                    chk_item.setCheckState(Qt.Checked)
        finally:
            self.vertex_table.setUpdatesEnabled(True)
            self.vertex_table.blockSignals(False)
            self._is_populating = False
        self._refresh_vertex_highlights()
        self._update_delete_button_state()
        self._update_bulk_select_buttons_state()

    def _on_deselect_all_clicked(self):
        self._is_populating = True
        self.vertex_table.blockSignals(True)
        self.vertex_table.setUpdatesEnabled(False)
        try:
            for r in range(self.vertex_table.rowCount()):
                chk_item = self.vertex_table.item(r, 0)
                if chk_item and chk_item.checkState() != Qt.Unchecked:
                    chk_item.setCheckState(Qt.Unchecked)
        finally:
            self.vertex_table.setUpdatesEnabled(True)
            self.vertex_table.blockSignals(False)
            self._is_populating = False
        self._refresh_vertex_highlights()
        self._update_delete_button_state()
        self._update_bulk_select_buttons_state()

    def _on_inverse_select_clicked(self):
        self._is_populating = True
        self.vertex_table.blockSignals(True)
        self.vertex_table.setUpdatesEnabled(False)
        try:
            for r in range(self.vertex_table.rowCount()):
                chk_item = self.vertex_table.item(r, 0)
                if chk_item:
                    new_state = Qt.Unchecked if chk_item.checkState() == Qt.Checked else Qt.Checked
                    chk_item.setCheckState(new_state)
        finally:
            self.vertex_table.setUpdatesEnabled(True)
            self.vertex_table.blockSignals(False)
            self._is_populating = False
        self._refresh_vertex_highlights()
        self._update_delete_button_state()
        self._update_bulk_select_buttons_state()

    def _on_delete_vertices_clicked(self):
        if not self._edit_mode or not self.current_layer or self.current_feature_id is None:
            return

        self.vertex_table.setCurrentItem(None)

        target_rows = self._get_checked_rows()
        if not target_rows:
            self._update_delete_button_state()
            return

        total_rows = self.vertex_table.rowCount()
        remaining = total_rows - len(target_rows)
        geom_type = self.current_layer.geometryType()

        min_required = 1
        geom_label = "feature"
        if geom_type == QgsWkbTypes.LineGeometry:
            min_required = 2
            geom_label = "line feature"
        elif geom_type == QgsWkbTypes.PolygonGeometry:
            min_required = 4
            geom_label = "polygon feature"

        if remaining < min_required:
            QMessageBox.warning(
                self,
                "Cannot Delete Vertices",
                f"Cannot delete {len(target_rows)} vertex(es): a {geom_label} requires at least {min_required} vertices.",
            )
            return

        self._is_populating = True
        for r in sorted(target_rows, reverse=True):
            self.vertex_table.removeRow(r)

        for r in range(self.vertex_table.rowCount()):
            idx_item = self.vertex_table.item(r, 1)
            if idx_item:
                idx_item.setText(str(r + 1))
        self._is_populating = False
        self._update_vertex_status()

        self._has_unsaved_vertex_edits = self._compute_has_vertex_changes()
        self._update_save_button_state()
        self._update_delete_button_state()
        self._update_bulk_select_buttons_state()

        preview_geom = self._build_geometry_from_table(silent=True)
        if preview_geom is not None:
            self._ensure_highlight_overlay()
            self.highlight_overlay.set_feature_geometry(preview_geom, self.current_layer.crs())

        if self.vertex_table.rowCount() > 0:
            next_row = min(target_rows[0], self.vertex_table.rowCount() - 1)
            self.vertex_table.selectRow(next_row)
            self._refresh_vertex_highlights(active_row=next_row)
        elif self.highlight_overlay:
            self.highlight_overlay.set_vertex_highlights(None, [])

    def _read_point_from_row(self, row: int, silent: bool = False):
        try:
            x_item = self.vertex_table.item(row, 2)
            y_item = self.vertex_table.item(row, 3)
            z_item = self.vertex_table.item(row, 4)
            if not self._is_valid_item(x_item) or not self._is_valid_item(y_item):
                raise AttributeError("Missing item")
            x = float(x_item.text())
            y = float(y_item.text())
            z_txt = z_item.text().strip() if (self._has_z and self._is_valid_item(z_item)) else ""
            z = float(z_txt) if (self._has_z and z_txt != "") else (0.0 if self._has_z else None)
            return QgsPoint(x, y, z) if z is not None else QgsPoint(x, y)
        except (ValueError, AttributeError, RuntimeError):
            if not silent:
                QMessageBox.warning(
                    self,
                    "Invalid Coordinate",
                    f"Row {row + 1} contains an invalid numeric coordinate.",
                )
            return None

    def _build_geometry_from_table(self, silent: bool = False):
        if not self.current_layer or self.current_feature_id is None:
            return None

        feat = self.current_layer.getFeature(self.current_feature_id)
        geom = QgsGeometry(feat.geometry())
        if geom.isNull() or geom.isEmpty():
            return None

        pts = []
        has_inserted_rows = False
        orig_total = len(self._original_vertex_coords)
        kept_orig_indices = set()
        row_updates = []

        for r in range(self.vertex_table.rowCount()):
            x_item = self.vertex_table.item(r, 2)
            y_item = self.vertex_table.item(r, 3)
            idx_item = self.vertex_table.item(r, 1)
            x_txt = x_item.text().strip() if self._is_valid_item(x_item) else ""
            y_txt = y_item.text().strip() if self._is_valid_item(y_item) else ""
            orig_idx = idx_item.data(Qt.UserRole) if self._is_valid_item(idx_item) else None
            if orig_idx is None:
                has_inserted_rows = True
                if silent and (not x_txt or not y_txt):
                    continue

            new_pt = self._read_point_from_row(r, silent=silent)
            if new_pt is None:
                return None
            pts.append(new_pt)
            if orig_idx is not None:
                kept_orig_indices.add(orig_idx)
                row_updates.append((orig_idx, new_pt))

        def _rebuild_from_points(point_list):
            geom_type = self.current_layer.geometryType()
            is_multi = QgsWkbTypes.isMultiType(self.current_layer.wkbType())
            if geom_type == QgsWkbTypes.PointGeometry:
                if not point_list:
                    return None
                if is_multi:
                    if self._has_z:
                        mp = QgsGeometry.fromWkt(
                            "MultiPointZ ("
                            + ", ".join(f"({p.x()} {p.y()} {p.z() if p.z() == p.z() else 0.0})" for p in point_list)
                            + ")"
                        )
                        if not mp.isNull() and not mp.isEmpty():
                            return mp
                    pts_xy = [QgsPointXY(p.x(), p.y()) for p in point_list]
                    return QgsGeometry.fromMultiPointXY(pts_xy)
                return QgsGeometry(point_list[0])
            elif geom_type == QgsWkbTypes.LineGeometry:
                if len(point_list) < 2:
                    return None
                new_geom = QgsGeometry.fromPolyline(point_list)
                if is_multi:
                    new_geom.convertToMultiType()
                return new_geom
            elif geom_type == QgsWkbTypes.PolygonGeometry:
                ring = list(point_list)
                if len(ring) >= 3 and (
                    abs(ring[0].x() - ring[-1].x()) > 1e-9 or abs(ring[0].y() - ring[-1].y()) > 1e-9
                ):
                    ring.append(ring[0].clone())
                if len(ring) < 4:
                    return None
                if self._has_z:
                    poly_pts = [QgsPoint(p.x(), p.y(), p.z() if p.z() == p.z() else 0.0) for p in ring]
                    new_geom = QgsGeometry.fromPolygon([poly_pts])
                    if new_geom.isNull() or new_geom.isEmpty():
                        ring_xy = [QgsPointXY(p.x(), p.y()) for p in ring]
                        new_geom = QgsGeometry.fromPolygonXY([ring_xy])
                else:
                    ring_xy = [QgsPointXY(p.x(), p.y()) for p in ring]
                    new_geom = QgsGeometry.fromPolygonXY([ring_xy])
                if is_multi:
                    new_geom.convertToMultiType()
                return new_geom
            return None

        if has_inserted_rows:
            return _rebuild_from_points(pts)

        move_failed = False
        for orig_idx, new_pt in row_updates:
            if not geom.moveVertex(new_pt, orig_idx):
                move_failed = True
                break

        if move_failed:
            return _rebuild_from_points(pts)

        for orig_idx in sorted(range(orig_total), reverse=True):
            if orig_idx not in kept_orig_indices:
                if not geom.deleteVertex(orig_idx):
                    return _rebuild_from_points(pts)

        return geom

    def _get_checked_rows(self):
        checked = []
        for r in range(self.vertex_table.rowCount()):
            chk_item = self.vertex_table.item(r, 0)
            if chk_item and chk_item.checkState() == Qt.Checked:
                checked.append(r)
        return checked

    def _build_geometry_from_checked_rows(self):
        if not self.current_layer:
            return None

        checked_rows = self._get_checked_rows()
        if not checked_rows:
            QMessageBox.information(
                self,
                "No Vertices Checked",
                "Please tick at least one vertex row before adding a new feature.",
            )
            return None

        pts = []
        for r in checked_rows:
            pt = self._read_point_from_row(r)
            if pt is None:
                return None
            pts.append(pt)

        geom_type = self.current_layer.geometryType()
        is_multi = QgsWkbTypes.isMultiType(self.current_layer.wkbType())

        if geom_type == QgsWkbTypes.PointGeometry:
            if is_multi:
                pts_xy = [QgsPointXY(p.x(), p.y()) for p in pts]
                geom = QgsGeometry.fromMultiPointXY(pts_xy)
            else:
                if len(pts) > 1:
                    QMessageBox.warning(
                        self,
                        "Single-Point Layer",
                        f"'{self.current_layer.name()}' is a single-point layer. Please tick only 1 vertex.",
                    )
                    return None
                geom = QgsGeometry(pts[0])
            return geom

        if geom_type == QgsWkbTypes.LineGeometry:
            if len(pts) < 2:
                QMessageBox.warning(
                    self,
                    "Insufficient Vertices",
                    "A line feature requires at least 2 checked vertices.",
                )
                return None
            geom = QgsGeometry.fromPolyline(pts)
            if is_multi:
                geom.convertToMultiType()
            return geom

        if geom_type == QgsWkbTypes.PolygonGeometry:
            ring = list(pts)
            if ring[0].x() == ring[-1].x() and ring[0].y() == ring[-1].y():
                unique_count = len(ring) - 1
            else:
                unique_count = len(ring)
                ring.append(ring[0].clone())

            if unique_count < 3:
                QMessageBox.warning(
                    self,
                    "Insufficient Vertices",
                    "A polygon feature requires at least 3 checked vertices.",
                )
                return None

            ring_xy = [QgsPointXY(p.x(), p.y()) for p in ring]
            geom = QgsGeometry.fromPolygonXY([ring_xy])
            if is_multi:
                geom.convertToMultiType()
            return geom

        return None

    def _get_next_sequential_fid(self, layer: QgsVectorLayer) -> int:
        max_existing = 0
        has_any = False
        pk_attrs = set(layer.primaryKeyAttributes())
        fid_field_indices = [
            idx
            for idx, f in enumerate(layer.fields())
            if idx in pk_attrs or f.name().lower() in ("fid", "ogc_fid", "id")
        ]

        for feat in layer.getFeatures():
            fid_val = feat.id()
            if fid_val in self._staged_fid_labels:
                candidate = self._staged_fid_labels[fid_val]
                if not has_any or candidate > max_existing:
                    max_existing = candidate
                    has_any = True
            elif fid_val >= 0:
                if not has_any or fid_val > max_existing:
                    max_existing = fid_val
                    has_any = True

            for f_idx in fid_field_indices:
                attr_val = feat.attribute(f_idx)
                try:
                    if attr_val is not None:
                        num_val = int(attr_val)
                        if not has_any or num_val > max_existing:
                            max_existing = num_val
                            has_any = True
                except (ValueError, TypeError):
                    pass

        if not has_any:
            return 1
        return max_existing + 1

    def _on_add_new_feature_clicked(self):
        if not self._edit_mode or not self.current_layer or self.current_feature_id is None:
            return

        self.vertex_table.setCurrentItem(None)

        geom = self._build_geometry_from_checked_rows()
        if geom is None or geom.isNull() or geom.isEmpty():
            return

        orig_feat = self.current_layer.getFeature(self.current_feature_id)
        new_feat = QgsFeature(self.current_layer.fields())
        new_feat.setGeometry(geom)

        next_fid = self._get_next_sequential_fid(self.current_layer)

        pk_attrs = set(self.current_layer.primaryKeyAttributes())
        for idx, field in enumerate(self.current_layer.fields()):
            fname_lower = field.name().lower()
            if idx in pk_attrs or fname_lower in ("fid", "ogc_fid", "id"):
                if field.isNumeric():
                    new_feat.setAttribute(idx, next_fid)
                continue
            new_feat.setAttribute(idx, orig_feat.attribute(idx))

        if not self.current_layer.isEditable():
            if not self.current_layer.startEditing():
                QMessageBox.warning(
                    self,
                    "Add As New Feature Failed",
                    f"Could not start editing on '{self.current_layer.name()}'.",
                )
                return

        if not self.current_layer.addFeature(new_feat):
            QMessageBox.warning(
                self,
                "Add As New Feature Failed",
                "Could not add the new feature to the layer edit buffer.",
            )
            return

        self._has_staged_new_features = True
        new_fids = [f.id() for f in self.current_layer.getFeatures()]
        newest_fid = min(new_fids) if new_fids and min(new_fids) < 0 else (max(new_fids) if new_fids else None)
        if newest_fid is not None:
            self._staged_new_fids.append(newest_fid)
            self._staged_fid_labels[newest_fid] = next_fid

        self._on_layer_selected(self.current_layer, select_fid=newest_fid)
        self._update_save_button_state()
        self.current_layer.triggerRepaint()
        self.qgis_iface.mapCanvas().refresh()

    @staticmethod
    def _coerce_attr_value(field, text: str):
        if text == "":
            return NULL
        ftype = field.type()
        try:
            if ftype in (QVariant.Int, QVariant.LongLong, QVariant.UInt, QVariant.ULongLong):
                return int(text)
            if ftype == QVariant.Double:
                return float(text)
            if ftype == QVariant.Bool:
                low = text.strip().lower()
                if low in ("true", "1", "yes", "t"):
                    return True
                if low in ("false", "0", "no", "f"):
                    return False
                return text
        except ValueError:
            return text
        return text

    def _on_save_clicked(self):
        if not self.current_layer:
            return

        if self.vertex_table.state() == QAbstractItemView.EditingState:
            cur_v_item = self.vertex_table.currentItem()
            if cur_v_item is not None:
                self.vertex_table.closePersistentEditor(cur_v_item)
        if self.attr_table.state() == QAbstractItemView.EditingState:
            cur_a_item = self.attr_table.currentItem()
            if cur_a_item is not None:
                self.attr_table.closePersistentEditor(cur_a_item)

        self.attr_table.setCurrentItem(None)
        self.vertex_table.setCurrentItem(None)

        if self._edit_mode and self.current_feature_id is not None and not self._has_unsaved_vertex_edits:
            self._has_unsaved_vertex_edits = self._compute_has_vertex_changes()
        if self._edit_mode and not self._has_unsaved_attr_edits:
            self._has_unsaved_attr_edits = self._compute_has_attr_changes()

        has_vertex_edits = (
            self._edit_mode
            and self.current_feature_id is not None
            and self._has_unsaved_vertex_edits
        )
        has_attr_edits = self._edit_mode and self._has_unsaved_attr_edits

        if not has_vertex_edits and not has_attr_edits and not self._has_staged_new_features:
            return

        if not self.current_layer.isEditable():
            if not self.current_layer.startEditing():
                QMessageBox.warning(
                    self,
                    "Save Failed",
                    f"Could not start editing on '{self.current_layer.name()}'.",
                )
                return

        if has_attr_edits:
            fields = self.current_layer.fields()
            for r in range(self.attr_table.rowCount()):
                fid_item = self.attr_table.item(r, 1)
                if not self._is_valid_item(fid_item):
                    continue
                row_fid = fid_item.data(Qt.UserRole)
                if row_fid is None:
                    continue
                for c in range(2, self.attr_table.columnCount()):
                    it = self.attr_table.item(r, c)
                    if not self._is_valid_item(it):
                        continue
                    orig_txt = it.data(Qt.UserRole + 1)
                    cur_txt = it.text()
                    if orig_txt is not None and cur_txt != orig_txt:
                        f_idx = it.data(Qt.UserRole)
                        if f_idx is not None and 0 <= f_idx < fields.count():
                            new_val = self._coerce_attr_value(fields.field(f_idx), cur_txt)
                            self.current_layer.changeAttributeValue(row_fid, f_idx, new_val)

        if has_vertex_edits:
            geom = self._build_geometry_from_table()
            if geom is None or geom.isNull() or geom.isEmpty():
                QMessageBox.warning(
                    self,
                    "Save Failed",
                    "Could not build a valid geometry from the Vertex Table. Check vertex count and coordinates.",
                )
                return
            if not self.current_layer.changeGeometry(self.current_feature_id, geom):
                QMessageBox.warning(
                    self,
                    "Save Failed",
                    f"Layer '{self.current_layer.name()}' rejected the updated geometry.",
                )
                return

        if not self.current_layer.commitChanges():
            errs = "\n".join(self.current_layer.commitErrors())
            QMessageBox.warning(self, "Save Failed", f"Failed to commit changes:\n{errs}")
            return

        had_new_features = self._has_staged_new_features
        self._has_unsaved_vertex_edits = False
        self._has_unsaved_attr_edits = False
        self._has_structural_vertex_edits = False
        self._has_staged_new_features = False
        self._staged_new_fids = []
        self._staged_fid_labels = {}
        self._set_edit_mode(False)

        if had_new_features:
            all_fids = [f.id() for f in self.current_layer.getFeatures()]
            target_fid = max(all_fids) if all_fids else self.current_feature_id
            self._on_layer_selected(self.current_layer, select_fid=target_fid)
        elif has_attr_edits:
            self._on_layer_selected(self.current_layer, select_fid=self.current_feature_id)
        else:
            self._on_feature_selected()

        self.current_layer.triggerRepaint()
        self.qgis_iface.mapCanvas().refresh()

    def _toggle_selected_vertex_checkboxes(self):
        selected_rows = [idx.row() for idx in self.vertex_table.selectionModel().selectedRows()]
        if not selected_rows:
            return

        any_unchecked = any(
            self.vertex_table.item(r, 0) and self.vertex_table.item(r, 0).checkState() != Qt.Checked
            for r in selected_rows
        )
        target_state = Qt.Checked if any_unchecked else Qt.Unchecked

        self._is_populating = True
        self.vertex_table.blockSignals(True)
        self.vertex_table.setUpdatesEnabled(False)
        try:
            for r in selected_rows:
                chk_item = self.vertex_table.item(r, 0)
                if chk_item and chk_item.checkState() != target_state:
                    chk_item.setCheckState(target_state)
        finally:
            self.vertex_table.setUpdatesEnabled(True)
            self.vertex_table.blockSignals(False)
            self._is_populating = False

        self._refresh_vertex_highlights()
        self._update_delete_button_state()
        self._update_bulk_select_buttons_state()

    def _on_vertex_clicked(self, row: int, col: int):
        self._refresh_vertex_highlights(active_row=row)
        self._update_delete_button_state()

    def _on_vertex_selected(self):
        if self._is_populating:
            return
        selected_rows = self.vertex_table.selectionModel().selectedRows()
        has_selection = bool(selected_rows)
        self._update_zoom_vertex_button_state()
        active_row = selected_rows[-1].row() if has_selection else None
        self._refresh_vertex_highlights(active_row=active_row)
        self._update_delete_button_state()

    def _get_point_from_row(self, row: int):
        try:
            x = float(self.vertex_table.item(row, 2).text())
            y = float(self.vertex_table.item(row, 3).text())
            return QgsPointXY(x, y)
        except (ValueError, AttributeError):
            return None

    @staticmethod
    def _is_valid_item(item) -> bool:
        if item is None:
            return False
        if sip is not None:
            try:
                return not sip.isdeleted(item)
            except Exception:
                return False
        return True

    def _clear_vertex_table_safely(self):
        prev_populating = self._is_populating
        self._is_populating = True
        self.vertex_table.blockSignals(True)
        try:
            self.vertex_table.clearSelection()
            self.vertex_table.setRowCount(0)
        finally:
            self.vertex_table.blockSignals(False)
            self._is_populating = prev_populating
        self._update_vertex_status()

    def _update_add_new_feature_button_state(self):
        can_add = (
            self._edit_mode
            and self.current_layer is not None
            and self.current_feature_id is not None
            and len(self._get_checked_rows()) > 0
        )
        self.btn_add_new_feature.setEnabled(can_add)

    def _apply_checked_row_blue_highlight(self):
        if self._is_populating:
            return

        blue_bg = QBrush(QColor(41, 128, 255, 115))
        blue_fg = QBrush(QColor(255, 255, 255))
        default_bg = QBrush()
        default_fg = QBrush()

        try:
            row_count = self.vertex_table.rowCount()
            col_count = self.vertex_table.columnCount()
        except RuntimeError:
            return

        prev_populating = self._is_populating
        self._is_populating = True
        self.vertex_table.blockSignals(True)
        self.vertex_table.setUpdatesEnabled(False)
        try:
            for r in range(row_count):
                try:
                    chk_item = self.vertex_table.item(r, 0)
                    if not self._is_valid_item(chk_item):
                        continue
                    is_checked = chk_item.checkState() == Qt.Checked
                    prev_styled = chk_item.data(Qt.UserRole + 3)
                    if prev_styled is not None and bool(prev_styled) == is_checked:
                        continue

                    chk_item.setData(Qt.UserRole + 3, is_checked)
                    chk_item.setBackground(default_bg)
                    chk_item.setForeground(default_fg)

                    for c in range(1, col_count):
                        cell = self.vertex_table.item(r, c)
                        if not self._is_valid_item(cell):
                            continue
                        if is_checked and c in (1, 2, 3):
                            cell.setBackground(blue_bg)
                            cell.setForeground(blue_fg)
                        else:
                            cell.setBackground(default_bg)
                            cell.setForeground(default_fg)
                except RuntimeError:
                    continue
        finally:
            self.vertex_table.setUpdatesEnabled(True)
            self.vertex_table.blockSignals(False)
            self._is_populating = prev_populating

    def _refresh_vertex_highlights(self, active_row=None):
        self._apply_checked_row_blue_highlight()

        if not self.current_layer or self.current_feature_id is None:
            self.btn_add_new_feature.setEnabled(False)
            if self.highlight_overlay:
                self.highlight_overlay.set_vertex_highlights(None, [])
            return

        selected_row_indices = []
        if self.vertex_table.selectionModel() is not None:
            selected_row_indices = sorted({idx.row() for idx in self.vertex_table.selectionModel().selectedRows()})
        if not selected_row_indices and active_row is not None:
            selected_row_indices = [active_row]

        active_pts = []
        for r in selected_row_indices:
            pt = self._get_point_from_row(r)
            if pt is not None:
                active_pts.append(pt)

        checked_pts = []
        for r in range(self.vertex_table.rowCount()):
            try:
                chk_item = self.vertex_table.item(r, 0)
                if self._is_valid_item(chk_item) and chk_item.checkState() == Qt.Checked:
                    pt = self._get_point_from_row(r)
                    if pt is not None:
                        checked_pts.append(pt)
            except RuntimeError:
                continue

        self._update_add_new_feature_button_state()
        self._ensure_highlight_overlay()
        self.highlight_overlay.set_vertex_highlights(active_pts, checked_pts)
        if active_pts or checked_pts or (
            self.highlight_overlay._geom is not None and not self.highlight_overlay._geom.isEmpty()
        ):
            self.btn_clear_highlights.setEnabled(True)

    def _fetch_feature_by_fid(self, layer: QgsVectorLayer, fid: int):
        if layer is None or not layer.isValid() or fid is None:
            return None
        req = QgsFeatureRequest().setFilterFid(fid)
        for feat in layer.getFeatures(req):
            return QgsFeature(feat)
        return None

    def _stage_new_feature_on_current_layer(self, geom: QgsGeometry, attr_source_feat: QgsFeature, action_title: str):
        if not self.current_layer or not isinstance(self.current_layer, QgsVectorLayer):
            return False

        if geom is None or geom.isNull() or geom.isEmpty():
            return False

        if QgsWkbTypes.isMultiType(self.current_layer.wkbType()) and not QgsWkbTypes.isMultiType(geom.wkbType()):
            geom.convertToMultiType()

        new_feat = QgsFeature(self.current_layer.fields())
        new_feat.setGeometry(geom)

        next_fid = self._get_next_sequential_fid(self.current_layer)
        pk_attrs = set(self.current_layer.primaryKeyAttributes())
        src_fields = attr_source_feat.fields() if (attr_source_feat and attr_source_feat.isValid()) else None

        for idx, field in enumerate(self.current_layer.fields()):
            fname_lower = field.name().lower()
            if idx in pk_attrs or fname_lower in ("fid", "ogc_fid", "id"):
                if field.isNumeric():
                    new_feat.setAttribute(idx, next_fid)
                continue
            if src_fields is not None:
                src_idx = src_fields.indexOf(field.name())
                if src_idx != -1:
                    new_feat.setAttribute(idx, attr_source_feat.attribute(src_idx))

        if not self.current_layer.isEditable():
            if not self.current_layer.startEditing():
                QMessageBox.warning(
                    self,
                    f"{action_title} Failed",
                    f"Could not start editing on '{self.current_layer.name()}'.",
                )
                return False

        if not self.current_layer.addFeature(new_feat):
            QMessageBox.warning(
                self,
                f"{action_title} Failed",
                "Could not add the new feature to the layer edit buffer.",
            )
            return False

        self._has_staged_new_features = True
        new_fids = [f.id() for f in self.current_layer.getFeatures()]
        newest_fid = min(new_fids) if new_fids and min(new_fids) < 0 else (max(new_fids) if new_fids else None)
        if newest_fid is not None:
            self._staged_new_fids.append(newest_fid)
            self._staged_fid_labels[newest_fid] = next_fid

        self._on_layer_selected(self.current_layer, select_fid=newest_fid)
        self._update_save_button_state()
        self.current_layer.triggerRepaint()
        self.qgis_iface.mapCanvas().refresh()
        return True

    def _show_attr_table_context_menu(self, pos):
        if not self.current_layer:
            return

        index = self.attr_table.indexAt(pos)
        if not index.isValid():
            return

        row = index.row()
        fid_item = self.attr_table.item(row, 1)
        if not self._is_valid_item(fid_item):
            return
        fid = fid_item.data(Qt.UserRole)
        if fid is None:
            return

        self.attr_table.selectRow(row)

        menu = QMenu(self.attr_table)
        act_duplicate = menu.addAction("Duplicate")
        act_duplicate.setEnabled(self._edit_mode)

        act_copy_minuend = menu.addAction("Copy As Minuend")
        act_copy_subtrahend = menu.addAction("Copy As Subtrahend")

        boolean_menu = QMenu("Boolean", menu)
        act_difference = boolean_menu.addAction("Difference")
        act_difference.setEnabled(
            self._edit_mode
            and self._boolean_minuend_ref is not None
            and self._boolean_subtrahend_ref is not None
        )
        menu.addMenu(boolean_menu)

        chosen = menu.exec_(self.attr_table.viewport().mapToGlobal(pos))
        if not chosen:
            return

        if chosen == act_duplicate:
            self._context_duplicate_attr_feature(fid)
        elif chosen == act_copy_minuend:
            self._boolean_minuend_ref = {"layer_id": self.current_layer.id(), "fid": fid}
            self.lbl_attr_status.setText(f"Minuend copied (FID {fid}) — {self.lbl_attr_status.text()}")
        elif chosen == act_copy_subtrahend:
            self._boolean_subtrahend_ref = {"layer_id": self.current_layer.id(), "fid": fid}
            self.lbl_attr_status.setText(f"Subtrahend copied (FID {fid}) — {self.lbl_attr_status.text()}")
        elif chosen == act_difference:
            self._context_run_boolean_difference(fid)

    def _context_duplicate_attr_feature(self, fid: int):
        if not self._edit_mode or not self.current_layer:
            return
        src_feat = self._fetch_feature_by_fid(self.current_layer, fid)
        if not src_feat or not src_feat.isValid() or not src_feat.hasGeometry():
            QMessageBox.warning(self, "Duplicate Failed", "Selected feature has no valid geometry to duplicate.")
            return
        self._stage_new_feature_on_current_layer(
            QgsGeometry(src_feat.geometry()),
            src_feat,
            "Duplicate Feature",
        )

    def _context_run_boolean_difference(self, template_fid: int):
        if not self._edit_mode or not self.current_layer:
            return
        if not self._boolean_minuend_ref or not self._boolean_subtrahend_ref:
            QMessageBox.warning(
                self,
                "Boolean Difference",
                "Please copy both a Minuend and a Subtrahend first.",
            )
            return

        project = QgsProject.instance()
        min_layer = project.mapLayer(self._boolean_minuend_ref["layer_id"])
        sub_layer = project.mapLayer(self._boolean_subtrahend_ref["layer_id"])

        if not isinstance(min_layer, QgsVectorLayer) or not min_layer.isValid() or not isinstance(sub_layer, QgsVectorLayer) or not sub_layer.isValid():
            QMessageBox.warning(
                self,
                "Boolean Difference",
                "One of the copied source layers is no longer available.",
            )
            return

        min_feat = self._fetch_feature_by_fid(min_layer, self._boolean_minuend_ref["fid"])
        sub_feat = self._fetch_feature_by_fid(sub_layer, self._boolean_subtrahend_ref["fid"])

        if not min_feat or not min_feat.isValid() or not sub_feat or not sub_feat.isValid():
            QMessageBox.warning(
                self,
                "Boolean Difference",
                "Could not retrieve the copied Minuend or Subtrahend feature.",
            )
            return

        try:
            diff_geom = run_feature_boolean_difference(min_feat, sub_feat, self.current_layer)
        except Exception as exc:
            QMessageBox.warning(
                self,
                "Boolean Difference Error",
                f"Boolean Difference Script failed:\n{exc}",
            )
            return

        if diff_geom is None or diff_geom.isEmpty():
            QMessageBox.information(
                self,
                "Boolean Difference",
                "The difference result is empty (Subtrahend completely covers Minuend).",
            )
            return

        attr_source = self._fetch_feature_by_fid(self.current_layer, template_fid) or min_feat
        self._stage_new_feature_on_current_layer(
            diff_geom,
            attr_source,
            "Boolean Difference",
        )

    def _show_vertex_table_context_menu(self, pos):
        if not self.current_layer or self.current_feature_id is None:
            return

        selected_rows = sorted(
            {idx.row() for idx in self.vertex_table.selectionModel().selectedRows()}
        )
        if not selected_rows:
            return

        menu = QMenu(self.vertex_table)

        act_copy = menu.addAction("Copy")
        act_paste = menu.addAction("Paste")
        menu.addSeparator()
        act_insert_above = menu.addAction("Insert Row Above")
        act_insert_below = menu.addAction("Insert Row Below")
        menu.addSeparator()
        act_reverse = menu.addAction("Reverse Order")

        clipboard_text = QApplication.clipboard().text().strip()
        can_edit = self._edit_mode

        act_copy.setEnabled(True)
        act_paste.setEnabled(can_edit and bool(clipboard_text))
        act_insert_above.setEnabled(can_edit)
        act_insert_below.setEnabled(can_edit)
        act_reverse.setEnabled(can_edit and len(selected_rows) >= 2)

        chosen = menu.exec_(self.vertex_table.viewport().mapToGlobal(pos))
        if not chosen:
            return

        if chosen == act_copy:
            self._context_copy_vertices(selected_rows)
        elif chosen == act_paste:
            self._context_paste_vertices(selected_rows)
        elif chosen == act_insert_above:
            self._context_insert_vertex_row(selected_rows[0])
        elif chosen == act_insert_below:
            self._context_insert_vertex_row(selected_rows[-1] + 1)
        elif chosen == act_reverse:
            self._context_reverse_vertices(selected_rows)

    def _context_copy_vertices(self, rows):
        lines = []
        for r in rows:
            x_item = self.vertex_table.item(r, 2)
            y_item = self.vertex_table.item(r, 3)
            x_txt = x_item.text() if self._is_valid_item(x_item) else ""
            y_txt = y_item.text() if self._is_valid_item(y_item) else ""
            lines.append(f"{y_txt}\t{x_txt}")
        QApplication.clipboard().setText("\n".join(lines))

    def _context_paste_vertices(self, selected_rows):
        if not self._edit_mode:
            return

        raw = QApplication.clipboard().text().strip()
        if not raw:
            return

        parsed_coords = []
        for line in raw.splitlines():
            parts = [p.strip() for p in line.replace(",", "\t").split("\t") if p.strip()]
            try:
                if len(parts) >= 4:
                    parsed_coords.append((float(parts[1]), float(parts[2]), float(parts[3])))
                elif len(parts) == 3:
                    if self._has_z:
                        parsed_coords.append((float(parts[0]), float(parts[1]), float(parts[2])))
                    else:
                        parsed_coords.append((float(parts[1]), float(parts[2]), 0.0))
                elif len(parts) == 2:
                    # Vertex Table Copy outputs Y\tX; reverse on paste so Y -> Y (col 3) and X -> X (col 2)
                    parsed_coords.append((float(parts[1]), float(parts[0]), 0.0))
            except ValueError:
                continue

        if not parsed_coords:
            QMessageBox.warning(
                self,
                "Invalid Clipboard Data",
                "Clipboard does not contain valid numeric vertex coordinates.",
            )
            return

        self.vertex_table.setCurrentItem(None)
        start_row = selected_rows[0]
        num_selected = len(selected_rows)

        self._is_populating = True
        try:
            for offset, (x_val, y_val, z_val) in enumerate(parsed_coords):
                if offset < num_selected:
                    target_row = selected_rows[offset]
                    self._set_row_coordinates(
                        target_row,
                        x_val,
                        y_val,
                        z_val if self._has_z else 0.0,
                    )
                else:
                    insert_row = selected_rows[-1] + 1 + (offset - num_selected)
                    self._create_vertex_table_row(
                        insert_row,
                        x_val,
                        y_val,
                        z_val if self._has_z else None,
                        orig_idx=None,
                    )
            self._renumber_vertex_indices()
        finally:
            self._is_populating = False

        if len(parsed_coords) > num_selected:
            self._has_structural_vertex_edits = True

        self._finalize_vertex_table_mutation(focus_row=start_row)

    def _context_insert_vertex_row(self, insert_at: int):
        if not self._edit_mode:
            return

        self.vertex_table.setCurrentItem(None)

        self._is_populating = True
        try:
            self._create_vertex_table_row(insert_at, 0.0, 0.0, 0.0 if self._has_z else None, orig_idx=None)
            self._renumber_vertex_indices()
        finally:
            self._is_populating = False

        self._has_structural_vertex_edits = True
        self._finalize_vertex_table_mutation(focus_row=insert_at)

    def _context_reverse_vertices(self, rows):
        if not self._edit_mode or len(rows) < 2:
            return

        self.vertex_table.setCurrentItem(None)
        row_data = []
        for r in rows:
            x_item = self.vertex_table.item(r, 2)
            y_item = self.vertex_table.item(r, 3)
            z_item = self.vertex_table.item(r, 4)
            chk_item = self.vertex_table.item(r, 0)
            x_txt = x_item.text() if self._is_valid_item(x_item) else ""
            y_txt = y_item.text() if self._is_valid_item(y_item) else ""
            z_txt = z_item.text() if (self._has_z and self._is_valid_item(z_item)) else ""
            chk_state = chk_item.checkState() if self._is_valid_item(chk_item) else Qt.Unchecked
            row_data.append((x_txt, y_txt, z_txt, chk_state))

        row_data.reverse()

        self._is_populating = True
        try:
            for r, (x_txt, y_txt, z_txt, chk_state) in zip(rows, row_data):
                self._set_row_coordinate_texts(r, x_txt, y_txt, z_txt)
                chk_item = self.vertex_table.item(r, 0)
                if self._is_valid_item(chk_item):
                    chk_item.setCheckState(chk_state)
            self._renumber_vertex_indices()
        finally:
            self._is_populating = False

        self._has_structural_vertex_edits = True
        self._finalize_vertex_table_mutation(focus_row=rows[0])

    def _create_vertex_table_row(
        self,
        row: int,
        x_val,
        y_val,
        z_val=None,
        orig_idx=None,
    ):
        self.vertex_table.insertRow(row)

        chk_item = QTableWidgetItem()
        chk_item.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled | Qt.ItemIsSelectable)
        chk_item.setCheckState(Qt.Unchecked)
        self.vertex_table.setItem(row, 0, chk_item)

        idx_item = QTableWidgetItem(str(row + 1))
        idx_item.setData(Qt.UserRole, orig_idx)
        idx_item.setFlags(idx_item.flags() & ~Qt.ItemIsEditable)
        self.vertex_table.setItem(row, 1, idx_item)

        x_item = QTableWidgetItem(f"{x_val:.6f}" if x_val is not None else "")
        y_item = QTableWidgetItem(f"{y_val:.6f}" if y_val is not None else "")
        self._apply_coord_item_flags(x_item)
        self._apply_coord_item_flags(y_item)
        self.vertex_table.setItem(row, 2, x_item)
        self.vertex_table.setItem(row, 3, y_item)

        if self._has_z:
            z_item = QTableWidgetItem(f"{z_val:.6f}" if z_val is not None else "")
            self._apply_coord_item_flags(z_item)
            self.vertex_table.setItem(row, 4, z_item)

    def _set_row_coordinates(self, row: int, x_val: float, y_val: float, z_val: float = 0.0):
        self._set_row_coordinate_texts(
            row,
            f"{x_val:.6f}",
            f"{y_val:.6f}",
            f"{z_val:.6f}" if self._has_z else "",
        )

    def _set_row_coordinate_texts(self, row: int, x_txt: str, y_txt: str, z_txt: str = ""):
        x_item = self.vertex_table.item(row, 2)
        y_item = self.vertex_table.item(row, 3)
        if not self._is_valid_item(x_item):
            x_item = QTableWidgetItem()
            self.vertex_table.setItem(row, 2, x_item)
        if not self._is_valid_item(y_item):
            y_item = QTableWidgetItem()
            self.vertex_table.setItem(row, 3, y_item)
        x_item.setText(x_txt)
        y_item.setText(y_txt)
        self._apply_coord_item_flags(x_item)
        self._apply_coord_item_flags(y_item)

        if self._has_z:
            z_item = self.vertex_table.item(row, 4)
            if not self._is_valid_item(z_item):
                z_item = QTableWidgetItem()
                self.vertex_table.setItem(row, 4, z_item)
            z_item.setText(z_txt)
            self._apply_coord_item_flags(z_item)

    def _renumber_vertex_indices(self):
        for r in range(self.vertex_table.rowCount()):
            idx_item = self.vertex_table.item(r, 1)
            if self._is_valid_item(idx_item):
                idx_item.setText(str(r + 1))

    def _finalize_vertex_table_mutation(self, focus_row: int = 0):
        self._update_vertex_status()
        self._has_unsaved_vertex_edits = self._compute_has_vertex_changes()
        self._update_save_button_state()
        self._update_delete_button_state()
        self._update_bulk_select_buttons_state()

        preview_geom = self._build_geometry_from_table(silent=True)
        if preview_geom is not None:
            self._ensure_highlight_overlay()
            self.highlight_overlay.set_feature_geometry(preview_geom, self.current_layer.crs())

        if self.vertex_table.rowCount() > 0:
            clamped_row = max(0, min(focus_row, self.vertex_table.rowCount() - 1))
            self.vertex_table.selectRow(clamped_row)
            self._refresh_vertex_highlights(active_row=clamped_row)
        elif self.highlight_overlay:
            self.highlight_overlay.set_vertex_highlights(None, [])

    def _on_vertex_item_changed(self, item: QTableWidgetItem):
        if self._is_populating or not self.current_layer or self.current_feature_id is None:
            return

        row = item.row()
        col = item.column()

        if col == 0:
            self._refresh_vertex_highlights()
            self._update_delete_button_state()
            self._update_bulk_select_buttons_state()
            return

        if col not in (2, 3, 4):
            return

        try:
            val = float(item.text())
        except ValueError:
            QMessageBox.warning(self, "Invalid Coordinate", "Please enter a valid numeric value.")
            self._on_feature_selected()
            return

        self._is_populating = True
        item.setText(f"{val:.6f}")
        self._is_populating = False

        self._has_unsaved_vertex_edits = self._compute_has_vertex_changes()
        self._update_save_button_state()

        preview_geom = self._build_geometry_from_table(silent=True)
        if preview_geom is not None:
            self._ensure_highlight_overlay()
            self.highlight_overlay.set_feature_geometry(preview_geom, self.current_layer.crs())
        self._refresh_vertex_highlights(active_row=row)

    def _zoom_to_current_feature(self):
        if self.current_layer and self.current_feature_id is not None:
            self.qgis_iface.mapCanvas().zoomToFeatureIds(self.current_layer, [self.current_feature_id])

    def _zoom_to_current_vertex(self):
        if not self.current_layer or self.current_feature_id is None:
            return

        target_rows = self._get_highlighted_vertex_rows()
        if not target_rows:
            return

        canvas = self.qgis_iface.mapCanvas()
        layer_crs = self.current_layer.crs()
        dest_crs = canvas.mapSettings().destinationCrs()
        xform = None
        if layer_crs and dest_crs and layer_crs != dest_crs:
            xform = QgsCoordinateTransform(layer_crs, dest_crs, QgsProject.instance())

        map_pts = []
        for r in target_rows:
            pt = self._get_point_from_row(r)
            if pt is None:
                continue
            if xform is not None:
                pt = xform.transform(pt)
            map_pts.append(pt)

        if not map_pts:
            return

        current_extent = canvas.extent()
        if len(map_pts) == 1:
            map_pt = map_pts[0]
            target_extent = QgsRectangle(map_pt, map_pt)
            buffer_dist = max(current_extent.width(), current_extent.height()) * 0.05
            if buffer_dist <= 0:
                buffer_dist = 1.0
            target_extent.grow(buffer_dist)
            canvas.setCenter(map_pt)
            canvas.setExtent(target_extent)
        else:
            target_extent = QgsRectangle(map_pts[0], map_pts[0])
            for pt in map_pts[1:]:
                target_extent.combineExtentWith(pt)
            if target_extent.width() <= 0 and target_extent.height() <= 0:
                buffer_dist = max(current_extent.width(), current_extent.height()) * 0.05
                if buffer_dist <= 0:
                    buffer_dist = 1.0
                target_extent.grow(buffer_dist)
            else:
                target_extent.scale(1.15)
            canvas.setCenter(target_extent.center())
            canvas.setExtent(target_extent)

        canvas.refresh()


# ======================================================================
# Tools Menu Window
# ======================================================================
class MainMenuDialog(QDialog):
    def __init__(self, parent=None, qgis_iface=None):
        super().__init__(parent)
        self.qgis_iface = qgis_iface or iface
        self.setWindowTitle("EA QGIS Tools")
        self.setMinimumWidth(260)
        self._coord_dialog = None
        self._vertex_dialog = None

        layout = QVBoxLayout(self)

        title_label = QLabel("<b>Select a Tool</b>", self)
        title_label.setAlignment(Qt.AlignCenter)
        layout.addWidget(title_label)

        self.goto_xy_btn = QPushButton("Go To X & Y", self)
        self.goto_xy_btn.setMinimumHeight(36)
        self.goto_xy_btn.clicked.connect(self.open_goto_xy)
        layout.addWidget(self.goto_xy_btn)

        self.vertex_editor_btn = QPushButton("Vertex Editor", self)
        self.vertex_editor_btn.setMinimumHeight(36)
        self.vertex_editor_btn.clicked.connect(self.open_vertex_editor)
        layout.addWidget(self.vertex_editor_btn)

        self.center_in_third_column()

    def center_in_third_column(self):
        screen = self.parent().screen() if self.parent() is not None and hasattr(self.parent(), "screen") else None
        if screen is None and hasattr(self, "screen") and self.screen() is not None:
            screen = self.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return

        avail_geom = screen.availableGeometry()
        col_width = avail_geom.width() // 3
        remainder = avail_geom.width() - (col_width * 3)

        third_col_x = avail_geom.x() + (col_width * 2)
        third_col_w = col_width + remainder
        third_col_y = avail_geom.y()
        third_col_h = avail_geom.height()

        frame_geom = self.frameGeometry()
        win_w = frame_geom.width() if frame_geom.width() > 0 else self.width()
        win_h = frame_geom.height() if frame_geom.height() > 0 else self.height()

        x_pos = third_col_x + max(0, (third_col_w - win_w) // 2)
        y_pos = third_col_y + max(0, (third_col_h - win_h) // 2)
        self.move(x_pos, y_pos)

    def showEvent(self, event):
        super().showEvent(event)
        self.center_in_third_column()
        QTimer.singleShot(0, self.center_in_third_column)

    def open_goto_xy(self):
        self.hide()
        try:
            if self._coord_dialog is None:
                self._coord_dialog = CoordinateDialog(
                    menu_dialog=self,
                    parent=self.qgis_iface.mainWindow(),
                    qgis_iface=self.qgis_iface,
                )
                self.qgis_iface._goto_xy_dialog = self._coord_dialog
            self._coord_dialog.bring_to_front()
        except RuntimeError:
            self._coord_dialog = CoordinateDialog(
                menu_dialog=self,
                parent=self.qgis_iface.mainWindow(),
                qgis_iface=self.qgis_iface,
            )
            self.qgis_iface._goto_xy_dialog = self._coord_dialog
            self._coord_dialog.bring_to_front()

    def open_vertex_editor(self):
        self.hide()
        try:
            if self._vertex_dialog is None:
                self._vertex_dialog = VertexEditorDialog(
                    menu_dialog=self,
                    parent=self.qgis_iface.mainWindow(),
                    qgis_iface=self.qgis_iface,
                )
                self.qgis_iface._vertex_editor_dialog = self._vertex_dialog
            self._vertex_dialog.bring_to_front()
        except RuntimeError:
            self._vertex_dialog = VertexEditorDialog(
                menu_dialog=self,
                parent=self.qgis_iface.mainWindow(),
                qgis_iface=self.qgis_iface,
            )
            self.qgis_iface._vertex_editor_dialog = self._vertex_dialog
            self._vertex_dialog.bring_to_front()

    def closeEvent(self, event):
        for dlg in (self._coord_dialog, self._vertex_dialog):
            if dlg is not None:
                try:
                    dlg.close()
                    dlg.deleteLater()
                except RuntimeError:
                    pass
        self._coord_dialog = None
        self._vertex_dialog = None
        super().closeEvent(event)


# ======================================================================
# QGIS Plugin Wrapper
# ======================================================================
class ToolsPlugin:
    def __init__(self, qgis_iface):
        self.iface = qgis_iface
        self.menu_dialog = None
        self.action = None

    def initGui(self):
        icon_path = os.path.join(os.path.dirname(__file__), "icon.svg")
        plugin_icon = QIcon(icon_path)
        self.action = QAction(plugin_icon, "EA Tools", self.iface.mainWindow())
        self.action.triggered.connect(self.run)
        self.iface.addPluginToMenu("&EA Tools", self.action)
        self.iface.addToolBarIcon(self.action)

    def unload(self):
        if self.menu_dialog is not None:
            try:
                self.menu_dialog.close()
                self.menu_dialog.deleteLater()
            except RuntimeError:
                pass
            self.menu_dialog = None
        remove_temp_crosshair(self.iface)
        self.iface.removePluginMenu("&EA Tools", self.action)
        self.iface.removeToolBarIcon(self.action)

    def run(self):
        if self.menu_dialog is None:
            self.menu_dialog = MainMenuDialog(
                parent=self.iface.mainWindow(),
                qgis_iface=self.iface,
            )
            self.iface._qgis_tools_menu_dialog = self.menu_dialog
        else:
            if self.menu_dialog._coord_dialog and self.menu_dialog._coord_dialog.isVisible():
                self.menu_dialog._coord_dialog.bring_to_front()
                return
            if self.menu_dialog._vertex_dialog and self.menu_dialog._vertex_dialog.isVisible():
                self.menu_dialog._vertex_dialog.bring_to_front()
                return

        self.menu_dialog.show()
        self.menu_dialog.raise_()
        self.menu_dialog.activateWindow()


if __name__ == "__main__":
    for attr in ("_goto_xy_dialog", "_vertex_editor_dialog", "_qgis_tools_menu_dialog"):
        prev = getattr(iface, attr, None)
        if prev is not None:
            try:
                prev.close()
                prev.deleteLater()
            except RuntimeError:
                pass

    menu_dlg = MainMenuDialog(parent=iface.mainWindow(), qgis_iface=iface)
    iface._qgis_tools_menu_dialog = menu_dlg
    menu_dlg.show()
