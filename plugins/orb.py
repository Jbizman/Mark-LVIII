"""
plugins/orb.py — Dual-Mode Floating Orb / Avatar Widget for Mark-LVIII Hybrid Phase 2.

Supports selectable avatar styles (`orb`, `bot`, `ring`, `custom`) and selectable
sizes (`small` 96x96, `medium` 148x148, `large` 210x210), live state animations
(IDLE, LISTENING, THINKING, SPEAKING, MUTED, SLEEPING), cross-monitor dragging,
double-click / right-click expand to Full Command Panel, and multi-monitor
corner positioning via ui__move_orb.

Zero OS-input calls.
"""
from __future__ import annotations

import math
import time
from pathlib import Path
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
    QAction,
    QActionGroup,
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRadialGradient,
)
from PyQt6.QtWidgets import QApplication, QMenu, QWidget

from gui.style import px_font, with_alpha
from gui.theme import C
from memory.config_manager import (
    VALID_AVATAR_STYLES,
    VALID_LIVE_VOICES,
    VALID_ORB_SIZES,
    save_node_identity_prefs,
)
from plugins.screen_annotate import get_ordered_screens

VALID_CORNERS = ("bottom_right", "bottom_left", "top_right", "top_left", "center")
AVATAR_STYLES = VALID_AVATAR_STYLES
ORB_SIZES: dict[str, int] = {
    "small": 96,
    "medium": 148,
    "large": 210,
}
LIVE_VOICE_OPTIONS: tuple[tuple[str, str], ...] = (
    ("Fenrir", "Fenrir (Male)"),
    ("Charon", "Charon (Male)"),
    ("Orus", "Orus (Male)"),
    ("Puck", "Puck (Male)"),
    ("Aoede", "Aoede (Female)"),
    ("Kore", "Kore (Female)"),
    ("Leda", "Leda (Female)"),
    ("Zephyr", "Zephyr (Female)"),
)
_VOICE_CANONICAL = {v.lower(): v for v in VALID_LIVE_VOICES}

_DEFAULT_AVATARS_DIR = Path(__file__).resolve().parent.parent / "assets" / "avatars"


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


def clamp_rect_to_bounds(x: int, y: int, w: int, h: int, bounds: QRect) -> tuple[int, int]:
    """Clamp widget top-left (x, y) so (w x h) remains inside bounds."""
    if bounds.isEmpty():
        return x, y
    min_x = bounds.x()
    max_x = bounds.x() + max(0, bounds.width() - w)
    min_y = bounds.y()
    max_y = bounds.y() + max(0, bounds.height() - h)
    return max(min_x, min(max_x, x)), max(min_y, min(max_y, y))


class FloatingOrbWidget(QWidget):
    """Mark-LVIII translucent always-on-top floating orb with selectable avatar styles & sizes."""

    expand_requested = pyqtSignal()
    dismiss_requested = pyqtSignal()
    mute_toggled = pyqtSignal()
    interrupt_requested = pyqtSignal()
    move_monitor_requested = pyqtSignal(int, str)
    style_changed = pyqtSignal(str)
    size_changed = pyqtSignal(str)
    voice_changed = pyqtSignal(str)
    tv_paper_toggled = pyqtSignal(bool)
    quit_requested = pyqtSignal()

    def __init__(
        self,
        assistant_name: str = "HERCULES",
        avatar_style: str = "orb",
        orb_size: str = "medium",
        voice_name: str = "Fenrir",
        avatars_dir: Path | None = None,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._assistant_name = (assistant_name or "HERCULES").strip().upper()
        self._avatar_style = (
            str(avatar_style or "orb").strip().lower()
            if str(avatar_style or "").strip().lower() in AVATAR_STYLES
            else "orb"
        )
        self._orb_size = (
            str(orb_size or "medium").strip().lower()
            if str(orb_size or "").strip().lower() in VALID_ORB_SIZES
            else "medium"
        )
        self._voice_name = _VOICE_CANONICAL.get(str(voice_name or "").strip().lower(), "Fenrir")
        self._avatars_dir = Path(avatars_dir) if avatars_dir is not None else _DEFAULT_AVATARS_DIR
        self._custom_pixmap_key: tuple[str, int] | None = None
        self._custom_pixmap: QPixmap | None = None

        self._state = "IDLE"
        self._muted = False
        self._tv_paper_armed = False
        self._live_amp = 0.0
        self._amp_disp = 0.0
        self._phase = 0.0
        self._last_t = time.monotonic()
        self._blink_next_t = self._last_t + 3.2
        self._blink_until = 0.0
        self._drag_offset: QPoint | None = None
        self._press_pos: QPoint | None = None
        self._system_move_active = False
        self._current_monitor = 1
        self._current_corner = "bottom_right"

        px = ORB_SIZES[self._orb_size]
        self.setWindowTitle(f"{self._assistant_name} Orb")
        self.setFixedSize(px, px)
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
    def avatar_style(self) -> str:
        return self._avatar_style

    @property
    def orb_size(self) -> str:
        return self._orb_size

    @property
    def voice_name(self) -> str:
        return self._voice_name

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

    def set_avatar_style(self, style: str, *, persist: bool = True) -> str:
        st = str(style or "orb").strip().lower()
        if st not in AVATAR_STYLES:
            st = "orb"
        self._avatar_style = st
        self._custom_pixmap_key = None
        if persist:
            try:
                save_node_identity_prefs(avatar_style=st)
            except Exception:
                pass
        self.update()
        self.style_changed.emit(st)
        return st

    def set_orb_size(self, size: str, *, persist: bool = True) -> str:
        sz = str(size or "medium").strip().lower()
        if sz not in ORB_SIZES:
            sz = "medium"
        self._orb_size = sz
        px = ORB_SIZES[sz]

        old_geo = self.geometry()
        old_cx = old_geo.x() + old_geo.width() // 2
        old_cy = old_geo.y() + old_geo.height() // 2
        self.setFixedSize(px, px)
        self._custom_pixmap_key = None

        new_x = old_cx - px // 2
        new_y = old_cy - px // 2
        screens = get_ordered_screens()
        if 1 <= self._current_monitor <= len(screens):
            scr = screens[self._current_monitor - 1]
            avail = scr.availableGeometry()
            if avail.isEmpty():
                avail = scr.geometry()
            new_x, new_y = clamp_rect_to_bounds(new_x, new_y, px, px, avail)
        self.move(new_x, new_y)

        if persist:
            try:
                save_node_identity_prefs(orb_size=sz)
            except Exception:
                pass
        self.update()
        self.size_changed.emit(sz)
        return sz

    def set_voice_name(self, voice: str, *, persist: bool = True) -> str:
        vn = _VOICE_CANONICAL.get(str(voice or "").strip().lower(), "Fenrir")
        self._voice_name = vn
        if persist:
            try:
                save_node_identity_prefs(voice_name=vn)
            except Exception:
                pass
        self.voice_changed.emit(vn)
        return vn

    def set_tv_paper_armed(self, armed: bool) -> None:
        self._tv_paper_armed = bool(armed)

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

        if now >= self._blink_next_t:
            self._blink_until = now + 0.14
            self._blink_next_t = now + 3.4 + (hash(int(now * 10)) % 18) * 0.1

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

    def _load_custom_pixmap(self, target_px: int) -> QPixmap | None:
        """Load the first PNG/WebP in assets/avatars/ scaled to target_px."""
        if not self._avatars_dir.is_dir():
            return None
        candidates = sorted(
            [
                p
                for p in self._avatars_dir.iterdir()
                if p.is_file() and p.suffix.lower() in (".png", ".webp")
            ],
            key=lambda p: p.name.lower(),
        )
        if not candidates:
            return None
        chosen = candidates[0]
        key = (str(chosen), int(target_px))
        if self._custom_pixmap_key == key and self._custom_pixmap is not None:
            return self._custom_pixmap

        pm = QPixmap(str(chosen))
        if pm.isNull():
            return None
        scaled = pm.scaled(
            target_px,
            target_px,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        # Center-crop to square
        if scaled.width() != target_px or scaled.height() != target_px:
            ox = max(0, (scaled.width() - target_px) // 2)
            oy = max(0, (scaled.height() - target_px) // 2)
            scaled = scaled.copy(ox, oy, target_px, target_px)

        self._custom_pixmap_key = key
        self._custom_pixmap = scaled
        return scaled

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

        if self._avatar_style == "bot":
            self._paint_bot(p, W, H, cx, cy, r, t, amp, main, acc, dim_state)
        elif self._avatar_style == "ring":
            self._paint_ring(p, W, H, cx, cy, r, t, amp, main, acc, dim_state)
        elif self._avatar_style == "custom":
            self._paint_custom(p, W, H, cx, cy, r, t, amp, main, acc, dim_state)
        else:
            self._paint_orb(p, W, H, cx, cy, r, t, amp, main, acc, dim_state)

        p.end()

    def _paint_orb(
        self,
        p: QPainter,
        W: int,
        H: int,
        cx: float,
        cy: float,
        r: float,
        t: float,
        amp: float,
        main: QColor,
        acc: QColor,
        dim_state: bool,
    ) -> None:
        """Mark-LVIII glowing cyan/emerald circular HUD orb."""
        halo_r = r * (1.14 + 0.08 * amp)
        halo = QRadialGradient(cx, cy, halo_r)
        halo.setColorAt(0.0, with_alpha(acc, 0.25 if not dim_state else 0.12))
        halo.setColorAt(0.65, with_alpha(main, 0.20 if not dim_state else 0.08))
        halo.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        bg_r = r * 0.90
        bg_grad = QRadialGradient(cx, cy, bg_r)
        bg_grad.setColorAt(0.0, QColor(3, 20, 30, 232))
        bg_grad.setColorAt(0.75, QColor(1, 10, 16, 224))
        bg_grad.setColorAt(1.0, QColor(0, 6, 10, 200))
        p.setBrush(QBrush(bg_grad))
        p.setPen(QPen(with_alpha(main, 0.65), max(1.2, r * 0.025)))
        p.drawEllipse(QPointF(cx, cy), bg_r, bg_r)

        arc_r = r * 0.84
        box = QRectF(cx - arc_r, cy - arc_r, arc_r * 2.0, arc_r * 2.0)
        for i in range(4):
            start_deg = (i * 90.0 + t * 38.0) % 360.0
            pen = QPen(
                with_alpha(acc if i % 2 == 0 else main, 0.85 if not dim_state else 0.45),
                max(1.6, r * 0.038),
            )
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(box, int(start_deg * 16), int(56 * 16))

        sweep_r = r * 0.68
        cg = QConicalGradient(cx, cy, (t * 95.0) % 360.0)
        cg.setColorAt(0.0, with_alpha(acc, 0.55 if not dim_state else 0.20))
        cg.setColorAt(0.28, with_alpha(main, 0.12))
        cg.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(QPen(QBrush(cg), max(2.0, r * 0.045)))
        p.drawEllipse(QPointF(cx, cy), sweep_r, sweep_r)

        bar_inner = r * 0.46
        n_bars = 24
        for i in range(n_bars):
            ang = (i / n_bars) * math.tau - math.pi / 2.0
            idle_wob = 0.16 + 0.10 * math.sin(t * 2.5 + i * 0.7)
            live_wob = amp * (0.55 + 0.45 * abs(math.sin(t * 7.0 + i * 0.9)))
            bar_len = r * 0.14 * max(idle_wob, min(1.0, live_wob * 1.6))
            if self._muted:
                bar_len = r * 0.03
            pen = QPen(
                with_alpha(acc if amp > 0.05 else main, 0.82 if not dim_state else 0.35),
                max(1.3, r * 0.03),
            )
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

        breathe = 1.0 + 0.07 * math.sin(t * 2.4) + 0.22 * amp
        core_r = r * 0.24 * breathe
        core_grad = QRadialGradient(cx, cy - r * 0.06, core_r)
        core_grad.setColorAt(0.0, with_alpha(QColor(C.WHITE), 0.92 if not dim_state else 0.45))
        core_grad.setColorAt(0.45, with_alpha(acc, 0.65 if not dim_state else 0.25))
        core_grad.setColorAt(1.0, with_alpha(acc, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(core_grad))
        p.drawEllipse(QPointF(cx, cy - r * 0.06), core_r, core_r)

        name_fs = max(6, int(round(W * 0.054)))
        state_fs = max(5, int(round(W * 0.045)))
        p.setFont(px_font(name_fs, QFont.Weight.Bold, spacing=1.2))
        p.setPen(QPen(with_alpha(QColor(C.WHITE), 0.92)))
        p.drawText(
            QRectF(cx - bg_r, cy + r * 0.14, bg_r * 2.0, name_fs + 7.0),
            Qt.AlignmentFlag.AlignCenter,
            self._assistant_name[:12],
        )
        p.setFont(px_font(state_fs, QFont.Weight.DemiBold, spacing=1.0))
        p.setPen(QPen(with_alpha(acc, 0.90)))
        p.drawText(
            QRectF(cx - bg_r, cy + r * 0.38, bg_r * 2.0, state_fs + 6.0),
            Qt.AlignmentFlag.AlignCenter,
            self._state[:10],
        )

    def _paint_bot(
        self,
        p: QPainter,
        W: int,
        H: int,
        cx: float,
        cy: float,
        r: float,
        t: float,
        amp: float,
        main: QColor,
        acc: QColor,
        dim_state: bool,
    ) -> None:
        """Original PyQt6 vector friendly metallic-silver & blue robot head."""
        # Subtle hover bob when awake
        bob = 0.0 if dim_state else math.sin(t * 2.0) * (r * 0.035)
        cy_b = cy + bob

        # Ambient state halo behind head
        halo_r = r * (1.12 + 0.06 * amp)
        halo = QRadialGradient(cx, cy_b, halo_r)
        halo.setColorAt(0.0, with_alpha(acc, 0.24 if not dim_state else 0.10))
        halo.setColorAt(0.7, with_alpha(main, 0.12 if not dim_state else 0.05))
        halo.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(QPointF(cx, cy_b), halo_r, halo_r)

        # Head dimensions
        hw = r * 1.48
        hh = r * 1.24
        head_rect = QRectF(cx - hw / 2.0, cy_b - hh / 2.0 + r * 0.08, hw, hh)

        # Dual antennae
        ant_base_y = head_rect.top() + hh * 0.06
        ant_tip_y = head_rect.top() - r * 0.26
        for side in (-1.0, 1.0):
            ax0 = cx + side * hw * 0.24
            ax1 = cx + side * hw * 0.34
            p.setPen(QPen(QColor("#8aa6c1"), max(2.0, r * 0.045)))
            p.drawLine(QLineF(ax0, ant_base_y, ax1, ant_tip_y))
            tip_r = max(3.2, r * 0.075)
            tip_col = acc if not dim_state else QColor("#4d6982")
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(with_alpha(tip_col, 0.45)))
            p.drawEllipse(QPointF(ax1, ant_tip_y), tip_r * 1.6, tip_r * 1.6)
            p.setBrush(QBrush(tip_col))
            p.drawEllipse(QPointF(ax1, ant_tip_y), tip_r, tip_r)

        # Ear pods (blue metallic accents)
        ear_w = r * 0.18
        ear_h = hh * 0.42
        ear_y = head_rect.center().y() - ear_h / 2.0
        for side_x in (head_rect.left() - ear_w * 0.55, head_rect.right() - ear_w * 0.45):
            ear_rect = QRectF(side_x, ear_y, ear_w, ear_h)
            p.setBrush(QBrush(QColor("#1e5b88")))
            p.setPen(QPen(with_alpha(main, 0.85), max(1.2, r * 0.022)))
            p.drawRoundedRect(ear_rect, ear_w * 0.4, ear_w * 0.4)

        # Metallic-silver rounded robot head shell
        shell_grad = QLinearGradient(head_rect.topLeft(), head_rect.bottomRight())
        shell_grad.setColorAt(0.0, QColor("#eef5fc"))
        shell_grad.setColorAt(0.45, QColor("#b8cae0"))
        shell_grad.setColorAt(1.0, QColor("#6e88a6"))
        p.setBrush(QBrush(shell_grad))
        p.setPen(QPen(QColor("#33597c"), max(1.6, r * 0.032)))
        p.drawRoundedRect(head_rect, r * 0.44, r * 0.44)

        # Top blue forehead crest
        crest_w = hw * 0.46
        crest_h = hh * 0.10
        crest_rect = QRectF(cx - crest_w / 2.0, head_rect.top() + hh * 0.05, crest_w, crest_h)
        p.setBrush(QBrush(QColor("#1f6ea8")))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(crest_rect, crest_h / 2.0, crest_h / 2.0)

        # Curved dark-blue visor
        vw = hw * 0.78
        vh = hh * 0.58
        visor_rect = QRectF(cx - vw / 2.0, head_rect.top() + hh * 0.22, vw, vh)
        visor_grad = QLinearGradient(visor_rect.topLeft(), visor_rect.bottomLeft())
        visor_grad.setColorAt(0.0, QColor("#061b33"))
        visor_grad.setColorAt(0.6, QColor("#041224"))
        visor_grad.setColorAt(1.0, QColor("#092746"))
        p.setBrush(QBrush(visor_grad))
        p.setPen(QPen(with_alpha(main, 0.88), max(1.4, r * 0.026)))
        p.drawRoundedRect(visor_rect, r * 0.24, r * 0.24)

        # Expressive glowing cyan eyes inside visor
        now = time.monotonic()
        blinking = now < self._blink_until
        eye_y = visor_rect.top() + vh * 0.40
        eye_dx = vw * 0.22
        eye_w = vw * 0.16
        eye_h = vh * 0.28

        if self._state == "THINKING" or self._state == "PROCESSING":
            # Thinking glance shift
            eye_shift = math.sin(t * 4.0) * (vw * 0.06)
        else:
            eye_shift = 0.0

        eye_col = QColor("#00e5ff") if not dim_state else QColor("#35738a")
        if self._state == "LISTENING":
            eye_col = QColor("#29ffaa")
        elif self._muted:
            eye_col = QColor(C.MUTED_C)

        for side in (-1.0, 1.0):
            ex = cx + side * eye_dx + eye_shift
            if blinking or self._state == "SLEEPING":
                p.setPen(QPen(eye_col, max(2.0, r * 0.04)))
                p.drawLine(QLineF(ex - eye_w * 0.55, eye_y, ex + eye_w * 0.55, eye_y))
            elif self._state in ("THINKING", "PROCESSING"):
                # Focused horizontal LED eyes
                er = QRectF(ex - eye_w * 0.5, eye_y - eye_h * 0.26, eye_w, eye_h * 0.52)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(eye_col))
                p.drawRoundedRect(er, eye_h * 0.25, eye_h * 0.25)
            else:
                # Glowing oval eyes with highlight
                er = QRectF(ex - eye_w * 0.5, eye_y - eye_h * 0.5, eye_w, eye_h)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(with_alpha(eye_col, 0.35)))
                p.drawEllipse(er.adjusted(-2.5, -2.5, 2.5, 2.5))
                p.setBrush(QBrush(eye_col))
                p.drawEllipse(er)
                p.setBrush(QBrush(QColor(235, 252, 255, 210)))
                p.drawEllipse(QPointF(ex - eye_w * 0.16, eye_y - eye_h * 0.16), eye_w * 0.14, eye_w * 0.14)

        # Animated glowing smile / mouth synced to SPEAKING
        mouth_y = visor_rect.top() + vh * 0.74
        mouth_w = vw * 0.36
        if self._state == "SPEAKING" and not self._muted:
            open_h = max(r * 0.04, r * (0.06 + 0.18 * amp))
            mouth_rect = QRectF(cx - mouth_w * 0.5, mouth_y - open_h * 0.5, mouth_w, open_h)
            p.setBrush(QBrush(QColor(C.AMB)))
            p.setPen(QPen(QColor(255, 240, 200, 220), 1.2))
            p.drawRoundedRect(mouth_rect, open_h * 0.45, open_h * 0.45)
        elif self._muted:
            p.setPen(QPen(QColor(C.MUTED_C), max(1.8, r * 0.032)))
            p.drawLine(QLineF(cx - mouth_w * 0.4, mouth_y, cx + mouth_w * 0.4, mouth_y))
        else:
            # Friendly glowing smile arc
            smile_box = QRectF(cx - mouth_w * 0.48, mouth_y - vh * 0.12, mouth_w * 0.96, vh * 0.22)
            smile_pen = QPen(eye_col, max(2.0, r * 0.036))
            smile_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(smile_pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(smile_box, 200 * 16, 140 * 16)

        # Subtle chin name label
        chin_fs = max(6, int(round(W * 0.05)))
        p.setFont(px_font(chin_fs, QFont.Weight.Bold, spacing=1.1))
        p.setPen(QPen(QColor("#0a233d")))
        p.drawText(
            QRectF(head_rect.left(), head_rect.bottom() - hh * 0.18, hw, hh * 0.16),
            Qt.AlignmentFlag.AlignCenter,
            self._assistant_name[:10],
        )

    def _paint_ring(
        self,
        p: QPainter,
        W: int,
        H: int,
        cx: float,
        cy: float,
        r: float,
        t: float,
        amp: float,
        main: QColor,
        acc: QColor,
        dim_state: bool,
    ) -> None:
        """Minimal sleek EricTechPro-style pulsing neon halo ring."""
        pulse = 1.0 + 0.045 * math.sin(t * 2.8) + 0.10 * amp
        ring_r = r * 0.78 * pulse

        # Soft outer neon glow
        glow = QRadialGradient(cx, cy, ring_r * 1.25)
        glow.setColorAt(0.55, with_alpha(acc, 0.0))
        glow.setColorAt(0.78, with_alpha(acc, 0.28 if not dim_state else 0.10))
        glow.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(glow))
        p.drawEllipse(QPointF(cx, cy), ring_r * 1.25, ring_r * 1.25)

        # Subtle dark glass core
        p.setBrush(QBrush(QColor(2, 10, 18, 170)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx, cy), ring_r * 0.86, ring_r * 0.86)

        # Primary luminous halo ring
        ring_w = max(3.0, r * (0.075 + 0.05 * amp))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(with_alpha(acc, 0.92 if not dim_state else 0.45), ring_w))
        p.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

        # Rotating crisp specular arc
        box = QRectF(cx - ring_r, cy - ring_r, ring_r * 2.0, ring_r * 2.0)
        spec_pen = QPen(with_alpha(QColor(C.WHITE), 0.88 if not dim_state else 0.35), max(1.6, ring_w * 0.45))
        spec_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(spec_pen)
        p.drawArc(box, int(((t * 110.0) % 360.0) * 16), int(64 * 16))

        name_fs = max(6, int(round(W * 0.052)))
        p.setFont(px_font(name_fs, QFont.Weight.DemiBold, spacing=1.2))
        p.setPen(QPen(with_alpha(QColor(C.WHITE), 0.85)))
        p.drawText(
            QRectF(cx - ring_r, cy - name_fs, ring_r * 2.0, name_fs * 2.0),
            Qt.AlignmentFlag.AlignCenter,
            self._assistant_name[:10],
        )

    def _paint_custom(
        self,
        p: QPainter,
        W: int,
        H: int,
        cx: float,
        cy: float,
        r: float,
        t: float,
        amp: float,
        main: QColor,
        acc: QColor,
        dim_state: bool,
    ) -> None:
        """User-supplied transparent PNG/WebP from assets/avatars/ inside a live glowing state ring."""
        ring_r = r * 0.84
        inner_d = max(16, int(round(ring_r * 1.82)))
        pm = self._load_custom_pixmap(inner_d)

        if pm is None:
            # Graceful fallback when assets/avatars/ has no image yet
            self._paint_orb(p, W, H, cx, cy, r, t, amp, main, acc, dim_state)
            return

        # Outer state glow
        halo_r = r * (1.12 + 0.08 * amp)
        halo = QRadialGradient(cx, cy, halo_r)
        halo.setColorAt(0.45, with_alpha(acc, 0.25 if not dim_state else 0.10))
        halo.setColorAt(1.0, with_alpha(main, 0.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(halo))
        p.drawEllipse(QPointF(cx, cy), halo_r, halo_r)

        # Clip custom avatar into circular portrait
        clip = QPainterPath()
        img_r = inner_d / 2.0
        clip.addEllipse(QPointF(cx, cy), img_r, img_r)
        p.save()
        p.setClipPath(clip)
        p.drawPixmap(int(round(cx - img_r)), int(round(cy - img_r)), pm)
        p.restore()

        # Live glowing state ring around portrait
        ring_w = max(2.5, r * (0.065 + 0.04 * amp))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(with_alpha(acc, 0.92 if not dim_state else 0.45), ring_w))
        p.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

        box = QRectF(cx - ring_r, cy - ring_r, ring_r * 2.0, ring_r * 2.0)
        arc_pen = QPen(with_alpha(main, 0.85), max(1.5, ring_w * 0.5))
        arc_pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(arc_pen)
        p.drawArc(box, int(((t * 85.0) % 360.0) * 16), int(75 * 16))

    # ── Mouse drag, double-click expand, right-click menu ─────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            self._press_pos = gpos
            self._drag_offset = gpos - self.frameGeometry().topLeft()
            self._system_move_active = False
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            gpos = event.globalPosition().toPoint()
            if self._press_pos is not None:
                dist = (gpos - self._press_pos).manhattanLength()
                if dist < QApplication.startDragDistance():
                    event.accept()
                    return
            if not self._system_move_active:
                wh = self.windowHandle()
                if wh is not None and wh.startSystemMove():
                    self._system_move_active = True
                    self._drag_offset = None
                    self._press_pos = None
                    self.setCursor(Qt.CursorShape.OpenHandCursor)
                    event.accept()
                    return
            target = gpos - self._drag_offset
            self.move(target)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            self._press_pos = None
            self._system_move_active = False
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

        style_menu = menu.addMenu("Avatar Style")
        style_group = QActionGroup(style_menu)
        style_group.setExclusive(True)
        style_actions: dict[QAction, str] = {}
        for key, label in (
            ("orb", "Orb (Mark-LVIII)"),
            ("bot", "Bot (Vector Robot)"),
            ("ring", "Ring (Neon Halo)"),
            ("custom", "Custom (assets/avatars/)"),
        ):
            a = style_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self._avatar_style == key)
            style_group.addAction(a)
            style_actions[a] = key

        size_menu = menu.addMenu("Orb Size")
        size_group = QActionGroup(size_menu)
        size_group.setExclusive(True)
        size_actions: dict[QAction, str] = {}
        for key, label in (
            ("small", "Small (96x96)"),
            ("medium", "Medium (148x148)"),
            ("large", "Large (210x210)"),
        ):
            a = size_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self._orb_size == key)
            size_group.addAction(a)
            size_actions[a] = key

        voice_menu = menu.addMenu("Voice")
        voice_group = QActionGroup(voice_menu)
        voice_group.setExclusive(True)
        voice_actions: dict[QAction, str] = {}
        for key, label in LIVE_VOICE_OPTIONS:
            a = voice_menu.addAction(label)
            a.setCheckable(True)
            a.setChecked(self._voice_name == key)
            voice_group.addAction(a)
            voice_actions[a] = key

        move_menu = menu.addMenu("Move to Monitor")
        screens = get_ordered_screens()
        mon_actions = {}
        for i, scr in enumerate(screens, start=1):
            g = scr.geometry()
            tag = " (Primary)" if i == 1 else ""
            a = move_menu.addAction(f"Monitor {i}{tag} [{g.width()}x{g.height()}]")
            mon_actions[a] = i

        menu.addSeparator()
        act_tv_paper = menu.addAction("TV Paper Controls (CDP 9223)")
        act_tv_paper.setCheckable(True)
        act_tv_paper.setChecked(self._tv_paper_armed)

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
        elif chosen in style_actions:
            self.set_avatar_style(style_actions[chosen], persist=True)
        elif chosen in size_actions:
            self.set_orb_size(size_actions[chosen], persist=True)
        elif chosen in voice_actions:
            self.set_voice_name(voice_actions[chosen], persist=True)
        elif chosen in mon_actions:
            self.move_monitor_requested.emit(mon_actions[chosen], "bottom_right")
        elif chosen == act_tv_paper:
            self.tv_paper_toggled.emit(not self._tv_paper_armed)
        elif chosen == act_dismiss:
            self.dismiss_requested.emit()
        elif chosen == act_quit:
            self.quit_requested.emit()
