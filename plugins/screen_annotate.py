"""
plugins/screen_annotate.py — Multi-Monitor Transparent Click-Through Drawing Overlay.

Implements Mark-LVIII Hybrid Phase 2 (§3.13, P2.1–P2.3):
  - One frameless, always-on-top, translucent window PER QScreen (never a single
    virtual-desktop spanning window, which breaks on mixed DPI & portrait layouts).
  - Click-through: Qt.WindowTransparentForInput + WA_TransparentForMouseEvents
    + Windows WS_EX_LAYERED | WS_EX_TRANSPARENT via SetWindowLongW.
  - Capture exclusion: Windows SetWindowDisplayAffinity(hwnd, 0x00000011)
    (WDA_EXCLUDEFROMCAPTURE) on every per-screen window, plus set_capture_hidden(bool)
    for Linux X11 hide-before-capture parity.
  - Normalized 0..1000 coordinate contract per monitor mapped cleanly to QScreen
    logical geometry (handles negative virtual-desktop origins and portrait displays).
  - Read-only visual marking ONLY — zero OS-input calls.
"""
from __future__ import annotations

import math
import sys
import threading
import time
from typing import Any

from PyQt6.QtCore import (
    QLineF,
    QObject,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QGuiApplication,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QScreen,
)
from PyQt6.QtWidgets import QWidget

from gui.theme import C

GWL_EXSTYLE = -20
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_LAYERED = 0x00080000
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x00000011

_VALID_SHAPE_TYPES = frozenset({"circle", "box", "rect", "arrow", "label"})
_FADE_WINDOW_SECS = 0.6


def get_ordered_screens() -> list[QScreen]:
    """Return QScreens ordered consistently with list_monitors (1=Primary, 2..N=others)."""
    screens = list(QGuiApplication.screens())
    if not screens:
        return []
    pri = QGuiApplication.primaryScreen()
    if pri is None or pri not in screens:
        return sorted(screens, key=lambda s: (s.geometry().x(), s.geometry().y()))
    others = sorted(
        (s for s in screens if s is not pri),
        key=lambda s: (s.geometry().x(), s.geometry().y()),
    )
    return [pri] + others


def clamp_norm(val: Any, default: float = 0.0) -> float:
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if math.isnan(v) or math.isinf(v):
        return default
    return max(0.0, min(1000.0, v))


def normalize_to_local_point(geom: QRect, x_norm: float, y_norm: float) -> tuple[float, float]:
    """Map normalized [0..1000] coordinates to local [0..width, 0..height] inside a QScreen."""
    xn = clamp_norm(x_norm, 0.0)
    yn = clamp_norm(y_norm, 0.0)
    w = max(1, geom.width())
    h = max(1, geom.height())
    return (xn / 1000.0) * w, (yn / 1000.0) * h


def normalize_to_screen_point(geom: QRect, x_norm: float, y_norm: float) -> tuple[float, float]:
    """Map normalized [0..1000] coordinates to global logical screen coordinates."""
    lx, ly = normalize_to_local_point(geom, x_norm, y_norm)
    return float(geom.x()) + lx, float(geom.y()) + ly


def _parse_color(value: Any, default_hex: str | None = None) -> QColor:
    if isinstance(value, str) and value.strip():
        c = QColor(value.strip())
        if c.isValid():
            return c
    return QColor(default_hex or C.PRI)


def _shape_local_rect(geom: QRect, shape: dict[str, Any]) -> QRectF:
    """Resolve normalized box/rect payload ({x,y,w,h} or {x1,y1,x2,y2}) into local QRectF."""
    if "x1" in shape or "y1" in shape or "x2" in shape or "y2" in shape:
        x1 = clamp_norm(shape.get("x1", shape.get("x", 0.0)))
        y1 = clamp_norm(shape.get("y1", shape.get("y", 0.0)))
        x2 = clamp_norm(shape.get("x2", x1 + float(shape.get("w", shape.get("width", 120.0)))))
        y2 = clamp_norm(shape.get("y2", y1 + float(shape.get("h", shape.get("height", 80.0)))))
        lx1, ly1 = normalize_to_local_point(geom, min(x1, x2), min(y1, y2))
        lx2, ly2 = normalize_to_local_point(geom, max(x1, x2), max(y1, y2))
        return QRectF(lx1, ly1, max(8.0, lx2 - lx1), max(8.0, ly2 - ly1))

    x = clamp_norm(shape.get("x", 500.0))
    y = clamp_norm(shape.get("y", 500.0))
    w_norm = shape.get("w", shape.get("width"))
    h_norm = shape.get("h", shape.get("height"))
    if w_norm is None and h_norm is None:
        # Treat (x, y) as center with sensible default box when dimensions omitted
        w_n, h_n = 140.0, 90.0
        x0 = max(0.0, x - w_n / 2.0)
        y0 = max(0.0, y - h_n / 2.0)
    else:
        w_n = max(1.0, min(1000.0, float(w_norm if w_norm is not None else 120.0)))
        h_n = max(1.0, min(1000.0, float(h_norm if h_norm is not None else 80.0)))
        x0, y0 = x, y
    lx, ly = normalize_to_local_point(geom, x0, y0)
    lw = (w_n / 1000.0) * max(1, geom.width())
    lh = (h_n / 1000.0) * max(1, geom.height())
    return QRectF(lx, ly, max(8.0, lw), max(8.0, lh))


class ScreenAnnotationWindow(QWidget):
    """Per-QScreen frameless, translucent, click-through, capture-excluded overlay."""

    def __init__(self, screen: QScreen, monitor_id: int, parent: QWidget | None = None):
        super().__init__(parent)
        self._screen = screen
        self._monitor_id = int(monitor_id)
        self._shapes: list[dict[str, Any]] = []
        self._opacity = 1.0
        self._fade_start_at = 0.0
        self._expire_at = 0.0
        self._persistent = False
        self._capture_hidden = False
        self._native_status: dict[str, Any] = {
            "hwnd": 0,
            "ws_ex_transparent": False,
            "exclude_from_capture": False,
        }

        self.setWindowTitle(f"HerculesOverlay-M{self._monitor_id}")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._sync_screen_geometry()

        self._fade_timer = QTimer(self)
        self._fade_timer.setInterval(33)
        self._fade_timer.timeout.connect(self._on_fade_tick)

    @property
    def monitor_id(self) -> int:
        return self._monitor_id

    @property
    def screen_obj(self) -> QScreen:
        return self._screen

    @property
    def shapes(self) -> list[dict[str, Any]]:
        return list(self._shapes)

    @property
    def native_status(self) -> dict[str, Any]:
        return dict(self._native_status)

    def _sync_screen_geometry(self) -> None:
        geom = self._screen.geometry()
        self.setGeometry(geom)

    def apply_native_flags(self) -> dict[str, Any]:
        """Apply Windows WS_EX_LAYERED|WS_EX_TRANSPARENT and WDA_EXCLUDEFROMCAPTURE."""
        status = {
            "hwnd": 0,
            "ws_ex_transparent": False,
            "exclude_from_capture": False,
        }
        try:
            hwnd = int(self.winId())
        except Exception:
            hwnd = 0
        status["hwnd"] = hwnd

        if sys.platform != "win32" or not hwnd:
            self._native_status = status
            return status

        try:
            import ctypes

            user32 = ctypes.windll.user32
            ex_style = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
            desired = (
                ex_style
                | WS_EX_LAYERED
                | WS_EX_TRANSPARENT
                | WS_EX_TOOLWINDOW
                | WS_EX_NOACTIVATE
            )
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, desired)
            read_back = int(user32.GetWindowLongW(hwnd, GWL_EXSTYLE))
            status["ws_ex_transparent"] = bool(
                (read_back & WS_EX_TRANSPARENT) and (read_back & WS_EX_LAYERED)
            )
            aff_res = int(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
            status["exclude_from_capture"] = bool(aff_res != 0)
        except Exception:
            pass

        self._native_status = status
        return status

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.apply_native_flags()

    def set_shapes(self, shapes: list[dict[str, Any]], duration_secs: float = 8.0) -> None:
        self._sync_screen_geometry()
        self._shapes = [dict(s) for s in (shapes or []) if isinstance(s, dict)]
        if not self._shapes:
            self.clear()
            return

        self._opacity = 1.0
        dur = float(duration_secs)
        if dur <= 0.0:
            self._persistent = True
            self._fade_timer.stop()
        else:
            dur = max(0.2, min(120.0, dur))
            self._persistent = False
            now = time.monotonic()
            self._expire_at = now + dur
            fade_len = min(_FADE_WINDOW_SECS, dur * 0.35)
            self._fade_start_at = self._expire_at - fade_len
            self._fade_timer.start()

        if not self._capture_hidden:
            self.show()
            self.raise_()
        self.apply_native_flags()
        self.update()

    def clear(self) -> None:
        self._fade_timer.stop()
        self._shapes = []
        self._opacity = 0.0
        self.hide()
        self.update()

    def set_capture_hidden(self, hidden: bool) -> None:
        self._capture_hidden = bool(hidden)
        if self._capture_hidden:
            self.hide()
        elif self._shapes:
            self.show()
            self.raise_()
            self.apply_native_flags()
            self.update()

    def _on_fade_tick(self) -> None:
        if self._persistent:
            self._fade_timer.stop()
            return
        now = time.monotonic()
        if now >= self._expire_at:
            self.clear()
            return
        if now >= self._fade_start_at:
            span = max(0.05, self._expire_at - self._fade_start_at)
            self._opacity = max(0.0, min(1.0, (self._expire_at - now) / span))
        else:
            self._opacity = 1.0
        self.update()

    def paintEvent(self, _event) -> None:
        if not self._shapes or self._opacity <= 0.01:
            return
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setOpacity(self._opacity)

        geom = QRect(0, 0, self.width(), self.height())
        for shape in self._shapes:
            stype = str(shape.get("type") or shape.get("kind") or "circle").strip().lower()
            if stype not in _VALID_SHAPE_TYPES:
                continue
            col = _parse_color(shape.get("color"))
            stroke_w = max(1.5, min(10.0, float(shape.get("stroke_width", 3.0) or 3.0)))
            label_txt = str(shape.get("label") or shape.get("text") or "").strip()

            if stype == "circle":
                lx, ly = normalize_to_local_point(
                    geom, shape.get("x", 500.0), shape.get("y", 500.0)
                )
                rad_norm = max(5.0, min(500.0, float(shape.get("radius", 42.0) or 42.0)))
                rad_px = (rad_norm / 1000.0) * min(max(1, geom.width()), max(1, geom.height()))
                rad_px = max(12.0, rad_px)
                self._draw_circle(p, lx, ly, rad_px, col, stroke_w)
                if label_txt:
                    self._draw_label_pill(p, lx, max(24.0, ly - rad_px - 18.0), label_txt, col, geom)

            elif stype in ("box", "rect"):
                rect = _shape_local_rect(geom, shape)
                self._draw_box(p, rect, col, stroke_w)
                if label_txt:
                    self._draw_label_pill(
                        p,
                        rect.center().x(),
                        max(24.0, rect.top() - 18.0),
                        label_txt,
                        col,
                        geom,
                    )

            elif stype == "arrow":
                x1 = shape.get("x1", shape.get("x", 400.0))
                y1 = shape.get("y1", shape.get("y", 400.0))
                x2 = shape.get("x2", shape.get("to_x", 550.0))
                y2 = shape.get("y2", shape.get("to_y", 550.0))
                p1x, p1y = normalize_to_local_point(geom, x1, y1)
                p2x, p2y = normalize_to_local_point(geom, x2, y2)
                self._draw_arrow(p, p1x, p1y, p2x, p2y, col, stroke_w)
                if label_txt:
                    self._draw_label_pill(p, p1x, max(24.0, p1y - 18.0), label_txt, col, geom)

            elif stype == "label":
                lx, ly = normalize_to_local_point(
                    geom, shape.get("x", 500.0), shape.get("y", 500.0)
                )
                if label_txt:
                    self._draw_label_pill(p, lx, ly, label_txt, col, geom)

        p.end()

    @staticmethod
    def _draw_circle(p: QPainter, cx: float, cy: float, r: float, col: QColor, w: float) -> None:
        glow = QColor(col)
        glow.setAlpha(70)
        p.setPen(QPen(glow, w + 6.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), r, r)

        fill = QColor(col)
        fill.setAlpha(28)
        p.setBrush(QBrush(fill))
        p.setPen(QPen(col, w))
        p.drawEllipse(QPointF(cx, cy), r, r)

        inner = QColor(255, 255, 255, 180)
        p.setPen(QPen(inner, 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(cx, cy), max(4.0, r - 6.0), max(4.0, r - 6.0))

    @staticmethod
    def _draw_box(p: QPainter, rect: QRectF, col: QColor, w: float) -> None:
        glow = QColor(col)
        glow.setAlpha(65)
        p.setPen(QPen(glow, w + 5.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 4.0, 4.0)

        fill = QColor(col)
        fill.setAlpha(24)
        p.setBrush(QBrush(fill))
        p.setPen(QPen(col, w))
        p.drawRoundedRect(rect, 4.0, 4.0)

        # Crisp corner ticks
        arm = min(18.0, rect.width() * 0.25, rect.height() * 0.25)
        accent = QPen(QColor(255, 255, 255, 220), max(1.5, w * 0.75))
        p.setPen(accent)
        x0, y0, x1, y1 = rect.left(), rect.top(), rect.right(), rect.bottom()
        for (px, py, dx, dy) in (
            (x0, y0, 1, 1),
            (x1, y0, -1, 1),
            (x0, y1, 1, -1),
            (x1, y1, -1, -1),
        ):
            p.drawLine(QLineF(px, py, px + dx * arm, py))
            p.drawLine(QLineF(px, py, px, py + dy * arm))

    @staticmethod
    def _draw_arrow(
        p: QPainter, x1: float, y1: float, x2: float, y2: float, col: QColor, w: float
    ) -> None:
        glow = QColor(col)
        glow.setAlpha(75)
        pen_g = QPen(glow, w + 6.0)
        pen_g.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen_g)
        p.drawLine(QLineF(x1, y1, x2, y2))

        pen = QPen(col, w)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawLine(QLineF(x1, y1, x2, y2))

        ang = math.atan2(y2 - y1, x2 - x1)
        head_len = max(14.0, w * 4.5)
        spread = math.radians(26.0)
        p_left = QPointF(
            x2 - head_len * math.cos(ang - spread),
            y2 - head_len * math.sin(ang - spread),
        )
        p_right = QPointF(
            x2 - head_len * math.cos(ang + spread),
            y2 - head_len * math.sin(ang + spread),
        )
        poly = QPolygonF([QPointF(x2, y2), p_left, p_right])
        p.setBrush(QBrush(col))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPolygon(poly)

    @staticmethod
    def _draw_label_pill(
        p: QPainter, cx: float, cy: float, text: str, col: QColor, bounds: QRect
    ) -> None:
        font = QFont("Segoe UI", 10, QFont.Weight.DemiBold)
        p.setFont(font)
        fm = p.fontMetrics()
        tw = fm.horizontalAdvance(text)
        th = fm.height()
        pw = tw + 18.0
        ph = th + 10.0
        left = max(6.0, min(bounds.width() - pw - 6.0, cx - pw / 2.0))
        top = max(6.0, min(bounds.height() - ph - 6.0, cy - ph / 2.0))
        pill = QRectF(left, top, pw, ph)

        path = QPainterPath()
        path.addRoundedRect(pill, 6.0, 6.0)
        p.fillPath(path, QBrush(QColor(2, 14, 22, 220)))
        p.setPen(QPen(col, 1.5))
        p.drawPath(path)

        p.setPen(QPen(QColor(235, 250, 255)))
        p.drawText(pill, Qt.AlignmentFlag.AlignCenter, text)


class ScreenAnnotationManager(QObject):
    """Owns one ScreenAnnotationWindow per QScreen and exposes thread-safe signals."""

    _annotate_sig = pyqtSignal(int, object, float)
    _clear_sig = pyqtSignal()
    _capture_hidden_sig = pyqtSignal(bool)

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._windows: list[ScreenAnnotationWindow] = []
        self._lock = threading.RLock()
        self._rebuild_windows()

        self._annotate_sig.connect(self._on_annotate)
        self._clear_sig.connect(self._on_clear)
        self._capture_hidden_sig.connect(self._on_capture_hidden)

        app = QGuiApplication.instance()
        if app is not None:
            try:
                app.screenAdded.connect(lambda _s: self._rebuild_windows())
                app.screenRemoved.connect(lambda _s: self._rebuild_windows())
                app.primaryScreenChanged.connect(lambda _s: self._rebuild_windows())
            except Exception:
                pass

    @property
    def windows(self) -> list[ScreenAnnotationWindow]:
        return list(self._windows)

    def _rebuild_windows(self) -> None:
        with self._lock:
            for w in self._windows:
                try:
                    w.clear()
                    w.close()
                    w.deleteLater()
                except Exception:
                    pass
            screens = get_ordered_screens()
            self._windows = [
                ScreenAnnotationWindow(scr, idx + 1)
                for idx, scr in enumerate(screens)
            ]

    def _on_annotate(self, monitor: int, shapes: object, duration_secs: float) -> None:
        self.annotate(monitor, list(shapes or []), duration_secs)

    def _on_clear(self) -> None:
        self.clear()

    def _on_capture_hidden(self, hidden: bool) -> None:
        for w in self._windows:
            w.set_capture_hidden(hidden)

    def annotate_threadsafe(
        self, monitor: int, shapes: list[dict[str, Any]], duration_secs: float = 8.0
    ) -> dict[str, Any]:
        """Thread-safe entrypoint for background/async tool callers."""
        screens = get_ordered_screens()
        if monitor < 1 or monitor > len(screens):
            return {
                "ok": False,
                "error": f"Invalid monitor {monitor}; available monitors: 1..{len(screens)}",
            }
        if not shapes:
            return {"ok": False, "error": "shapes list must not be empty"}
        self._annotate_sig.emit(int(monitor), list(shapes), float(duration_secs))
        return {
            "ok": True,
            "monitor": int(monitor),
            "shape_count": len(shapes),
            "duration_secs": float(duration_secs),
        }

    def clear_threadsafe(self) -> dict[str, Any]:
        self._clear_sig.emit()
        return {"ok": True, "cleared": True}

    def set_capture_hidden(self, hidden: bool) -> None:
        """Hide/restore overlays around capture on X11 (no-op visually on Windows WDA)."""
        self._capture_hidden_sig.emit(bool(hidden))

    def annotate(
        self, monitor: int, shapes: list[dict[str, Any]], duration_secs: float = 8.0
    ) -> dict[str, Any]:
        """Qt-thread method: paint shapes on monitor 1..N."""
        if not self._windows:
            self._rebuild_windows()
        idx = int(monitor) - 1
        if idx < 0 or idx >= len(self._windows):
            return {
                "ok": False,
                "error": f"Invalid monitor {monitor}; available monitors: 1..{len(self._windows)}",
            }
        win = self._windows[idx]
        win.set_shapes(shapes, duration_secs=duration_secs)
        return {
            "ok": True,
            "monitor": int(monitor),
            "shape_count": len(win.shapes),
            "duration_secs": float(duration_secs),
            "native_status": win.native_status,
        }

    def clear(self) -> dict[str, Any]:
        """Qt-thread method: clear all per-screen overlays."""
        for w in self._windows:
            w.clear()
        return {"ok": True, "cleared": True, "window_count": len(self._windows)}

    def shutdown(self) -> None:
        for w in self._windows:
            try:
                w.clear()
                w.close()
            except Exception:
                pass
