"""
plugins/orb.py — Dual-Mode Floating Orb Widget for Mark-LVIII Hybrid Phase 2.

Frameless, translucent, always-on-top circular orb styled after Mark-LVIII's
glowing reactor/deck core with live state animations (IDLE, LISTENING, THINKING,
SPEAKING, MUTED, SLEEPING), subtle per-node branding label, cross-monitor
dragging, double-click / right-click expand to Full Command Panel, and
multi-monitor corner positioning via ui__move_orb.

Zero OS-input calls.
"""
from __future__ import annotations

import math
import time
from typing import Any

from PyQt6.QtCore import (
    QLineF,
    QPoint,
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
    QConicalGradient,
    QFont,
    QMouseEvent,
    QPainter,
    QPen,
    QRadialGradient,
)
from PyQt6.QtWidgets import QMenu, QWidget

from gui.style import px_font, with_alpha
from gui.theme import C
from plugins.screen_annotate import get_ordered_screens

VALID_CORNERS = ("bottom_right", "bottom_left", "top_right", "top_left", "center")


def compute_orb_position(
    avail: QRect, orb_w: int, orb_h: int, corner: str = "bottom_right", margin: int = 24
) -> tuple[int, int]:
    """Compute global (x, y) on a monitor's available geometry for the given corner."""
    c = (corner or "bottom_right").strip().lower()
    if c not in VALID_CORNERS:
        c = "bottom_right"

    left = avail.x() + margin
    right = avail.x() + max(margin, avail.width() - orb_w - margin)
    top = avail.y() + margin
    bottom = avail.y() + max(margin, avail.height() - orb_h - margin)
    cx = avail.x() + (avail.width() - orb_w) // 2
    cy = avail.y() + (avail.height() - orb_h) // 2

    if c == "bottom_left":
        return left, bottom
    if c == "top_right":
        return right, top
    if c == "top_left":
        return left, top
    if c == "center":
        return cx, cy
    return right, bottom


class FloatingOrbWidget(QWidget):
    """Mark-LVIII translucent always-on-top floating orb."""

    expand_requested = pyqtSignal()
    dismiss_requested = pyqtSignal()
    mute_toggled = pyqtSignal()
    interrupt_requested = pyqtSignal()
    move_monitor_requested = pyqtSignal(int, str)
    quit_requested = pyqtSignal()

    _SIZE = 156

    def __init__(self, assistant_name: str = "HERCULES", parent: QWidget | None = None):
        super().__init__(parent)
        self._assistant_name = (assistant_name or "HERCULES").strip().upper()
        self._state = "IDLE"
        self._muted = False
        self._live_amp = 0.0
        self._amp_disp = 0.0
        self._phase = 0.0
        self._last_t = time.monotonic()
        self._drag_offset: QPoint | None = None
        self._current_monitor = 1
        self._current_corner = "bottom_right"

        self.setWindowTitle(f"{self._assistant_name} Orb")
        self.setFixedSize(self._SIZE, self._SIZE)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setToolTip(
            f"{self._assistant_name} — Double-click to open Command Panel · Right-click for options"
        )

        self._tmr = QTimer(self)
        self._tmr.setInterval(33)
        self._tmr.timeout.connect(self._step)
        self._tmr.start()

        self.move_to_monitor(1, "bottom_right")

    @property
    def assistant_name(self) -> str:
        return self._assistant_name

    @property
    def current_state(self) -> str:
        return self._state

    @property
    def current_monitor(self) -> int:
        return self._current_monitor

    def set_assistant_name(self, name: str) -> None:
        self._assistant_name = (name or "HERCULES").strip().upper()
        self.setWindowTitle(f"{self._assistant_name} Orb")
        self.setToolTip(
            f"{self._assistant_name} — Double-click to open Command Panel · Right-click for options"
        )
        self.update()

    def set_state(self, state: str) -> None:
        s = str(state or "IDLE").strip().upper()
        self._state = s
        self._muted = s == "MUTED"
        self.update()

    def set_muted(self, muted: bool) -> None:
        self._muted = bool(muted)
        if self._muted:
            self._state = "MUTED"
        elif self._state == "MUTED":
            self._state = "LISTENING"
        self.update()

    def set_audio_level(self, level: float) -> None:
        try:
            lv = max(0.0, min(1.0, float(level)))
        except (TypeError, ValueError):
            return
        if lv > self._live_amp:
            self._live_amp = lv

    def move_to_monitor(self, monitor: int, corner: str = "bottom_right") -> dict[str, Any]:
        """Move the orb cleanly onto Monitor 1..N at the requested corner."""
        screens = get_ordered_screens()
        if not screens:
            return {"ok": False, "error": "No screens available"}
        try:
            idx = int(monitor) - 1
        except (TypeError, ValueError):
            return {"ok": False, "error": f"Invalid monitor index: {monitor!r}"}
        if idx < 0 or idx >= len(screens):
            return {
                "ok": False,
                "error": f"Monitor {monitor} out of range (1..{len(screens)})",
            }
        c = (corner or "bottom_right").strip().lower()
        if c not in VALID_CORNERS:
            c = "bottom_right"

        scr = screens[idx]
        avail = scr.availableGeometry()
        if avail.isEmpty():
            avail = scr.geometry()

        x, y = compute_orb_position(avail, self.width(), self.height(), corner=c)
        self.move(x, y)
        self._current_monitor = int(monitor)
        self._current_corner = c
        return {
            "ok": True,
            "monitor": self._current_monitor,
            "corner": c,
            "x": x,
            "y": y,
            "screen_geometry": {
                "x": scr.geometry().x(),
                "y": scr.geometry().y(),
                "width": scr.geometry().width(),
                "height": scr.geometry().height(),
            },
        }

    def _step(self) -> None:
        now = time.monotonic()
        dt = min(0.1, max(0.0, now - self._last_t))
        self._last_t = now

        self._live_amp *= 0.86
        self._amp_disp += (self._live_amp - self._amp_disp) * 0.42

        speed = 0.8
        if self._state in ("THINKING", "PROCESSING"):
            speed = 2.6
        elif self._state == "SPEAKING":
            speed = 2.0 + self._amp_disp * 1.4
        elif self._state == "LISTENING":
            speed = 1.25
        elif self._state in ("SLEEPING", "MUTED"):
            speed = 0.35

        self._phase += dt * speed
        if self.isVisible():
            self.update()

    def _palette_for_state(self) -> tuple[QColor, QColor]:
        pri = QColor(C.PRI)
        if self._muted or self._state == "MUTED":
            m = QColor(C.MUTED_C)
            return m, m
        if self._state == "SPEAKING":
            return pri, QColor(C.AMB)
        if self._state in ("THINKING", "PROCESSING"):
            return pri, QColor(C.ACC2)
        if self._state == "LISTENING":
            return pri, QColor(C.GREEN)
        if self._state == "SLEEPING":
            return QColor(C.PRI_DIM), QColor(C.PRI_DIM)
        return pri, pri

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        if not p.isActive():
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        W, H = self.width(), self.height()
        cx, cy = W / 2.0, H / 2.0
        r = min(W, H) * 0.43
        t = self._phase
        amp = self._amp_disp
        main, acc = self._palette_for_state()
        dim_state = self._state in ("SLEEPING", "MUTED")

        # 1. Soft outer ambient halo
        halo_r = r * (1.14 + 0.08 * amp)
        halo = QRadialGradient(cx, cy, halo_r)
        halo.setColorAt(0.0, with_alpha(acc, 0.25 if not dim_state else 0.12))
        halo.setColorAt(0.65, with_alpha(main, 0.20 if not dim_state else 0.08))
        halo.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # 2. Dark translucent core backing
        bg_r = r * 0.90
        bg_grad = QRadialGradient(cx, cy, bg_r)
        bg_grad.setColorAt(0.0, QColor(3, 20, 30, 232))
        bg_grad.setColorAt(0.75, QColor(1, 10, 16, 224))
        bg_grad.setColorAt(1.0, QColor(0, 6, 10, 200))
        p.setBrush(QBrush(bg_grad))
        p.setPen(QPen(with_alpha(main, 0.65), 1.6))
        p.drawEllipse(QPointF(cx, cy), bg_r, bg_r)

        # 3. Rotating segmented outer arcs
        arc_r = r * 0.84
        box = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)
        for i in range(4):
            start_deg = (i * 90.0 + t * 38.0) % 360.0
            pen = QPen(with_alpha(acc if i % 2 == 0 else main, 0.85 if not dim_state else 0.45), 2.4)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(box, int(start_deg * 16), int(56 * 16))

        # 4. Counter-rotating inner sweep ring
        sweep_r = r * 0.68
        cg = QConicalGradient(cx, cy, (t * 95.0) % 360.0)
        cg.setColorAt(0.0, with_alpha(acc, 0.55 if not dim_state else 0.20))
        cg.setColorAt(0.28, with_alpha(main, 0.12))
        cg.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(QPen(QBrush(cg), 3.0))
        p.drawEllipse(QPointF(cx, cy), sweep_r, sweep_r)

        # 5. Reactive voice bars around center
        bar_inner = r * 0.46
        n_bars = 24
        for i in range(n_bars):
            ang = (i / n_bars) * math.tau - math.pi / 2.0
            idle_wob = 0.16 + 0.10 * math.sin(t * 2.5 + i * 0.7)
            live_wob = amp * (0.55 + 0.45 * abs(math.sin(t * 7.0 + i * 0.9)))
            bar_len = r * 0.14 * max(idle_wob, min(1.0, live_wob * 1.6))
            if self._muted:
                bar_len = r * 0.03
            pen = QPen(with_alpha(acc if amp > 0.05 else main, 0.82 if not dim_state else 0.35), 2.0)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawLine(
                QLineF(
                    cx + math.cos(ang) * bar_inner,
                    cy + math.sin(ang) * bar_inner,
                    cx + math.cos(ang) * (bar_inner + bar_len),
                    cy + math.sin(ang) * (bar_inner + bar_len),
                )
            )

        # 6. Breathing inner core glow
        breathe = 1.0 + 0.07 * math.sin(t * 2.4) + 0.22 * amp
        core_r = r * 0.24 * breathe
        core_grad = QRadialGradient(cx, cy - 4.0, core_r)
        core_grad.setColorAt(0.0, with_alpha(QColor(C.WHITE), 0.92 if not dim_state else 0.45))
        core_grad.setColorAt(0.45, with_alpha(acc, 0.65 if not dim_state else 0.25))
        core_grad.setColorAt(1.0, with_alpha(acc, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(core_grad))
        p.drawEllipse(QPointF(cx, cy - 4.0), core_r, core_r)

        # 7. Subtle HERCULES label + state indicator pill
        p.setFont(px_font(8, QFont.Weight.Bold, spacing=1.6))
        p.setPen(QPen(with_alpha(QColor(C.WHITE), 0.92)))
        p.drawText(
            QRectF(cx - bg_r, cy + r * 0.14, bg_r * 2.0, 15.0),
            Qt.AlignmentFlag.AlignCenter,
            self._assistant_name[:12],
        )

        p.setFont(px_font(7, QFont.Weight.DemiBold, spacing=1.2))
        p.setPen(QPen(with_alpha(acc, 0.90)))
        p.drawText(
            QRectF(cx - bg_r, cy + r * 0.38, bg_r * 2.0, 13.0),
            Qt.AlignmentFlag.AlignCenter,
            self._state[:10],
        )

        p.end()

    # ── Mouse drag, double-click expand, right-click menu ─────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            target = event.globalPosition().toPoint() - self._drag_offset
            self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            self.setCursor(Qt.CursorShape.OpenHandCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.expand_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def contextMenuEvent(self, event) -> None:
        menu = QMenu(self)
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: #021018;
                color: {C.WHITE};
                border: 1px solid {C.BORDER_B};
                padding: 4px;
            }}
            QMenu::item {{
                padding: 5px 14px;
            }}
            QMenu::item:selected {{
                background-color: {C.PRI_GHO};
                color: {C.PRI};
            }}
        """)

        act_expand = menu.addAction("Open Command Panel")
        act_mute = menu.addAction("Unmute Mic" if self._muted else "Mute Mic")
        act_intr = menu.addAction("Interrupt Speech")

        move_menu = menu.addMenu("Move to Monitor")
        screens = get_ordered_screens()
        mon_actions = {}
        for i, scr in enumerate(screens, start=1):
            g = scr.geometry()
            tag = " (Primary)" if i == 1 else ""
            a = move_menu.addAction(f"Monitor {i}{tag} [{g.width()}x{g.height()}]")
            mon_actions[a] = i

        menu.addSeparator()
        act_dismiss = menu.addAction("Dismiss (Hide to Tray)")
        act_quit = menu.addAction(f"Quit {self._assistant_name}")

        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if chosen == act_expand:
            self.expand_requested.emit()
        elif chosen == act_mute:
            self.mute_toggled.emit()
        elif chosen == act_intr:
            self.interrupt_requested.emit()
        elif chosen in mon_actions:
            self.move_monitor_requested.emit(mon_actions[chosen], "bottom_right")
        elif chosen == act_dismiss:
            self.dismiss_requested.emit()
        elif chosen == act_quit:
            self.quit_requested.emit()
