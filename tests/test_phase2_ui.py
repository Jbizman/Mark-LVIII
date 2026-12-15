"""
Phase 2 verification suite for Mark-LVIII Hybrid (Beelink Hercules Pilot).

Tests:
  - Per-node identity & branding: HERCULES / FLEET VOICE DIRECTOR across config,
    MainWindow title/header/HUD, and Gemini Live system prompt (zero JARVIS).
  - Normalized 0..1000 -> screen coordinate mapping across all 4 Beelink monitors
    (including (-560, -1149) and 1080x1920 portrait) within +/-1 px (P2.1).
  - Per-QScreen overlay instantiation (4 windows on Beelink), click-through
    (WindowTransparentForInput + WS_EX_TRANSPARENT) (P2.3), and capture
    exclusion (SetWindowDisplayAffinity WDA_EXCLUDEFROMCAPTURE) (P2.2).
  - Dual-mode Orb <-> Command Panel toggle, ui__dismiss_orb hide & restore,
    ui__move_orb across monitors/corners, ui__annotate_screen shapes & auto-fade,
    and ui__clear_annotations.
  - All 5 ui__* tool declarations valid for Gemini LiveConnectConfig.
  - Desktop & Start Menu Hercules Voice.lnk shortcuts + launch-hercules.vbs + icon.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PyQt6.QtCore import QPointF, QRect, Qt
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication

# Ensure PassThrough policy is set before any QApplication is instantiated
if QApplication.instance() is None:
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    return app


def test_per_node_hercules_branding_and_prompt(qapp, tmp_path, monkeypatch):
    import memory.config_manager as cm
    import main as main_mod
    from ui import JarvisUI

    # Isolate api_keys.json so no custom user override masks node config
    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"local_only": True}), encoding="utf-8")
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cm, "get_gemini_key", lambda: "AIzaDummyTestKey_123456789012345")

    node_cfg = json.loads((ROOT / "config" / "beelink-hercules.json").read_text(encoding="utf-8"))
    assert node_cfg["allowActions"] is False
    ident = node_cfg["identity"]
    assert ident["display_name"] == "HERCULES"
    assert ident["subtitle"] == "FLEET VOICE DIRECTOR"
    assert ident["default_view_mode"] == "orb"
    assert ident["avatar_style"] == "orb"
    assert ident["orb_size"] == "medium"
    assert ident["voice_name"] == "Fenrir"
    assert "hey hercules" in ident["wake_words"]
    assert "that's all for now" in ident["dismiss_phrases"]
    assert "JARVIS" not in json.dumps(node_cfg).upper()

    assert cm.get_assistant_name() == "HERCULES"
    assert cm.get_assistant_subtitle() == "FLEET VOICE DIRECTOR"

    ui = JarvisUI("face.png")
    try:
        win = ui._win
        assert "HERCULES" in win.windowTitle()
        assert "JARVIS" not in win.windowTitle().upper()
        assert win._title_lbl.text() == "HERCULES"
        assert "FLEET VOICE DIRECTOR" in win._sub_lbl.text()
        assert win.hud._assistant_name == "HERCULES"
        assert win._orb.assistant_name == "HERCULES"
        assert win._log._ai_name_lc == "hercules"
        assert hasattr(win, "_orb_mode_btn")

        # Build Gemini Live config and verify HERCULES branding + concise guidance
        fake_live = SimpleNamespace(
            _node_identity=cm.get_node_identity(),
            _asst_name=cm.get_assistant_name(),
            _asst_subtitle=cm.get_assistant_subtitle(),
            _action_registry=SimpleNamespace(get_tool_declarations=lambda: []),
            _plugin_registry=SimpleNamespace(get_tool_declarations=lambda: []),
            _mcp_bridge=SimpleNamespace(get_tool_declarations=lambda: []),
            _engine_caps=None,
            _resume_handle=None,
            _enhanced_live=False,
            _tuned_live=False,
        )
        monkeypatch.setattr(main_mod, "API_CONFIG_PATH", cfg_file)
        live_cfg = main_mod.JarvisLive._build_config(fake_live)
        sys_inst = str(live_cfg.system_instruction)
        assert "HERCULES" in sys_inst
        assert "FLEET VOICE DIRECTOR" in sys_inst
        assert "brief" in sys_inst.lower()
        assert "open control panel" in sys_inst.lower()
        assert "orb mode" in sys_inst.lower()
        assert "JARVIS" not in sys_inst.upper()

        # Verify all 5 ui__* declarations are present in LiveConnectConfig
        by_name = {d.name: d for d in live_cfg.tools[0].function_declarations}
        decl_names = set(by_name.keys())
        assert "open control panel" in by_name["ui__set_view_mode"].description.lower()
        assert {
            "ui__set_view_mode",
            "ui__dismiss_orb",
            "ui__move_orb",
            "ui__annotate_screen",
            "ui__clear_annotations",
        } <= decl_names
    finally:
        win = ui._win
        win._orb.hide()
        win._annotations.shutdown()
        win.hide()
        win._clock_tmr.stop()
        win._metric_tmr.stop()
        win._tasks_tmr.stop()
        win._apps_tmr.stop()


def test_normalized_coordinate_mapping_all_beelink_monitors(qapp):
    from plugins.screen_annotate import (
        get_ordered_screens,
        normalize_to_local_point,
        normalize_to_screen_point,
    )

    # Exact Beelink G0.3 monitor rectangles (2 landscape + 2 portrait, negative origins)
    beelink_rects = [
        QRect(0, 0, 1360, 768),          # Monitor 1 Primary
        QRect(-560, -1149, 1920, 1080),  # Monitor 2 negative X & Y
        QRect(1360, -1144, 1080, 1920),  # Monitor 3 90-deg portrait
        QRect(2440, -1138, 1080, 1920),  # Monitor 4 270-deg portrait
    ]

    for rect in beelink_rects:
        # Center (500, 500)
        gx, gy = normalize_to_screen_point(rect, 500, 500)
        lx, ly = normalize_to_local_point(rect, 500, 500)
        assert abs(gx - (rect.x() + rect.width() * 0.5)) <= 1.0
        assert abs(gy - (rect.y() + rect.height() * 0.5)) <= 1.0
        assert abs(lx - rect.width() * 0.5) <= 1.0
        assert abs(ly - rect.height() * 0.5) <= 1.0

        # Corners (0,0) and (1000,1000)
        gx0, gy0 = normalize_to_screen_point(rect, 0, 0)
        gx1, gy1 = normalize_to_screen_point(rect, 1000, 1000)
        assert abs(gx0 - rect.x()) <= 1.0
        assert abs(gy0 - rect.y()) <= 1.0
        assert abs(gx1 - (rect.x() + rect.width())) <= 1.0
        assert abs(gy1 - (rect.y() + rect.height())) <= 1.0

        # Arbitrary target (250, 750)
        gxa, gya = normalize_to_screen_point(rect, 250, 750)
        assert abs(gxa - (rect.x() + rect.width() * 0.25)) <= 1.0
        assert abs(gya - (rect.y() + rect.height() * 0.75)) <= 1.0

    # Also verify against live QGuiApplication.screens()
    live_screens = get_ordered_screens()
    assert len(live_screens) >= 1
    for scr in live_screens:
        g = scr.geometry()
        gx, gy = normalize_to_screen_point(g, 500, 500)
        assert abs(gx - (g.x() + g.width() * 0.5)) <= 1.0
        assert abs(gy - (g.y() + g.height() * 0.5)) <= 1.0


def test_per_screen_overlay_clickthrough_and_capture_exclusion(qapp):
    from plugins.screen_annotate import (
        ScreenAnnotationManager,
        WS_EX_LAYERED,
        WS_EX_TRANSPARENT,
        get_ordered_screens,
    )

    screens = get_ordered_screens()
    mgr = ScreenAnnotationManager()
    try:
        assert len(mgr.windows) == len(screens)
        if len(screens) == 4:
            assert len(mgr.windows) == 4

        for idx, (win, scr) in enumerate(zip(mgr.windows, screens), start=1):
            assert win.monitor_id == idx
            assert win.geometry() == scr.geometry()

            flags = win.windowFlags()
            assert bool(flags & Qt.WindowType.FramelessWindowHint)
            assert bool(flags & Qt.WindowType.WindowStaysOnTopHint)
            assert bool(flags & Qt.WindowType.WindowTransparentForInput)
            assert bool(flags & Qt.WindowType.Tool)
            assert win.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            assert win.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

        # Paint a shape on every monitor and verify native Win32 flags (P2.2 + P2.3)
        for mon_idx in range(1, len(mgr.windows) + 1):
            res = mgr.annotate(
                mon_idx,
                [
                    {"type": "circle", "x": 500, "y": 500, "radius": 40, "label": f"M{mon_idx}"},
                    {"type": "box", "x": 100, "y": 100, "w": 150, "h": 100},
                    {"type": "arrow", "x1": 200, "y1": 200, "x2": 450, "y2": 450},
                    {"type": "label", "x": 600, "y": 300, "text": "TEST"},
                ],
                duration_secs=4.0,
            )
            assert res["ok"] is True
            qapp.processEvents()

            win = mgr.windows[mon_idx - 1]
            assert win.isVisible()
            if sys.platform == "win32":
                import ctypes

                hwnd = int(win.winId())
                assert hwnd != 0
                ex_style = int(ctypes.windll.user32.GetWindowLongW(hwnd, -20))
                assert (ex_style & WS_EX_TRANSPARENT) != 0
                assert (ex_style & WS_EX_LAYERED) != 0
                assert win.native_status["ws_ex_transparent"] is True
                assert win.native_status["exclude_from_capture"] is True

        # Capture-hidden hook parity
        mgr.set_capture_hidden(True)
        qapp.processEvents()
        for win in mgr.windows:
            assert not win.isVisible()

        mgr.set_capture_hidden(False)
        qapp.processEvents()
        for win in mgr.windows:
            assert win.isVisible()

        # Clear immediately
        clr = mgr.clear()
        qapp.processEvents()
        assert clr["ok"] is True
        for win in mgr.windows:
            assert not win.isVisible()
            assert win.shapes == []

        # Auto-fade timer expires cleanly
        mgr.annotate(1, [{"type": "circle", "x": 500, "y": 500, "radius": 30}], duration_secs=0.25)
        qapp.processEvents()
        assert mgr.windows[0].isVisible()
        deadline = time.monotonic() + 1.5
        while time.monotonic() < deadline and mgr.windows[0].isVisible():
            qapp.processEvents()
            time.sleep(0.03)
        assert not mgr.windows[0].isVisible()
        assert mgr.windows[0].shapes == []
    finally:
        mgr.shutdown()


def test_orb_panel_toggle_dismiss_and_move_across_monitors(qapp, tmp_path, monkeypatch):
    import memory.config_manager as cm
    from plugins.screen_annotate import get_ordered_screens
    from ui import JarvisUI

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"local_only": True}), encoding="utf-8")
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cm, "get_gemini_key", lambda: "AIzaDummyTestKey_123456789012345")

    ui = JarvisUI("face.png")
    win = ui._win
    try:
        qapp.processEvents()
        # Default mode on Beelink is "orb"
        assert win._view_mode == "orb"
        assert win._orb.isVisible()
        assert not win.isVisible()

        # Toggle Orb -> Panel via ui.set_view_mode("panel")
        r_panel = ui.set_view_mode("panel")
        qapp.processEvents()
        assert r_panel["ok"] is True
        assert win._view_mode == "panel"
        assert win.isVisible()
        assert not win._orb.isVisible()

        # Collapse Panel -> Orb via "ORB MODE" header button click
        win._orb_mode_btn.click()
        qapp.processEvents()
        assert win._view_mode == "orb"
        assert win._orb.isVisible()
        assert not win.isVisible()

        # Double-click orb -> expands back to Panel
        win._orb.expand_requested.emit()
        qapp.processEvents()
        assert win._view_mode == "panel"
        assert win.isVisible()
        assert not win._orb.isVisible()

        # Back to orb and move across all available monitors & corners
        ui.set_view_mode("orb")
        qapp.processEvents()
        screens = get_ordered_screens()
        for mon in range(1, len(screens) + 1):
            for corner in ("bottom_right", "top_left", "center"):
                res = ui.move_orb(mon, corner)
                qapp.processEvents()
                assert res["ok"] is True
                scr_geom = screens[mon - 1].geometry()
                orb_center = win._orb.geometry().center()
                assert scr_geom.contains(orb_center), (
                    f"Orb center {orb_center} not inside Monitor {mon} {scr_geom}"
                )

        # Auto-dismiss hides orb & panel; restore brings orb back
        d_res = ui.dismiss_orb(delay_secs=0.0)
        qapp.processEvents()
        assert d_res["ok"] is True
        assert win._dismissed is True
        assert not win._orb.isVisible()
        assert not win.isVisible()

        ui.restore_from_dismiss()
        qapp.processEvents()
        assert win._dismissed is False
        assert win._orb.isVisible()
    finally:
        win._orb.hide()
        win._annotations.shutdown()
        win.hide()
        win._clock_tmr.stop()
        win._metric_tmr.stop()
        win._tasks_tmr.stop()
        win._apps_tmr.stop()


def test_desktop_and_start_menu_shortcuts_exist():
    vbs = ROOT / "scripts" / "launch-hercules.vbs"
    ico = ROOT / "assets" / "hercules.ico"
    desktop_lnk = Path.home() / "Desktop" / "Hercules Voice.lnk"
    start_menu_lnk = (
        Path(os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming")))
        / "Microsoft"
        / "Windows"
        / "Start Menu"
        / "Programs"
        / "Hercules Voice.lnk"
    )

    assert vbs.is_file()
    assert "switch-voice.ps1" in vbs.read_text(encoding="utf-8")
    assert ico.is_file() and ico.stat().st_size > 1000
    assert desktop_lnk.is_file()
    assert start_menu_lnk.is_file()

    try:
        from win32com.client import Dispatch  # type: ignore

        sh = Dispatch("WScript.Shell")
        for lnk in (desktop_lnk, start_menu_lnk):
            sc = sh.CreateShortCut(str(lnk))
            assert sc.TargetPath.lower().endswith("wscript.exe")
            assert "launch-hercules.vbs" in sc.Arguments
            assert "hercules.ico" in sc.IconLocation.lower()
    except ImportError:
        pass


def test_orb_avatar_style_and_size_switching_and_persistence(qapp, tmp_path, monkeypatch):
    import shutil
    import PIL.Image
    import memory.config_manager as cm
    from plugins.orb import FloatingOrbWidget, ORB_SIZES
    from plugins.screen_annotate import get_ordered_screens

    # Copy node config to tmp_path so persistence tests never dirty the repo config
    node_copy = tmp_path / "beelink-hercules.json"
    shutil.copy2(ROOT / "config" / "beelink-hercules.json", node_copy)
    monkeypatch.setenv("MARK_LVIII_NODE_CONFIG", str(node_copy))

    avatars_dir = tmp_path / "avatars"
    avatars_dir.mkdir()
    custom_png = avatars_dir / "custom_bot.png"
    PIL.Image.new("RGBA", (128, 128), (0, 212, 255, 220)).save(custom_png, format="PNG")

    orb = FloatingOrbWidget(
        assistant_name="HERCULES",
        avatar_style="orb",
        orb_size="medium",
        avatars_dir=avatars_dir,
    )
    try:
        orb.show()
        qapp.processEvents()

        # Verify size switching (small/medium/large) + monitor bounds clamp + persistence
        screens = get_ordered_screens()
        avail = screens[0].availableGeometry()
        if avail.isEmpty():
            avail = screens[0].geometry()

        for sz_name, expected_px in ORB_SIZES.items():
            # Place near bottom-right corner before resizing up to verify clamp
            orb.move(avail.right() - 40, avail.bottom() - 40)
            chosen = orb.set_orb_size(sz_name, persist=True)
            qapp.processEvents()
            assert chosen == sz_name
            assert orb.orb_size == sz_name
            assert orb.width() == expected_px and orb.height() == expected_px
            assert avail.contains(orb.geometry()) or (
                orb.x() >= avail.x() and orb.y() >= avail.y()
            )
            persisted = json.loads(node_copy.read_text(encoding="utf-8"))
            assert persisted["identity"]["orb_size"] == sz_name

        # Verify style switching (orb / bot / ring / custom) across states + repaint + persistence
        for st_name in ("orb", "bot", "ring", "custom"):
            chosen_st = orb.set_avatar_style(st_name, persist=True)
            assert chosen_st == st_name
            assert orb.avatar_style == st_name
            for state in ("IDLE", "LISTENING", "THINKING", "SPEAKING", "MUTED", "SLEEPING"):
                orb.set_state(state)
                orb.set_audio_level(0.65 if state == "SPEAKING" else 0.0)
                orb.repaint()
                qapp.processEvents()
            persisted = json.loads(node_copy.read_text(encoding="utf-8"))
            assert persisted["identity"]["avatar_style"] == st_name

        assert orb._load_custom_pixmap(96) is not None
        # Re-read via config_manager confirms round-trip persistence
        reloaded = cm.get_node_identity()
        assert reloaded["avatar_style"] == "custom"
        assert reloaded["orb_size"] == "large"
    finally:
        orb.hide()
        orb.close()


def test_live_voice_selection_persistence_and_reconnect(qapp, tmp_path, monkeypatch):
    import shutil
    import main as main_mod
    import memory.config_manager as cm
    from ui import JarvisUI

    node_copy = tmp_path / "beelink-hercules.json"
    shutil.copy2(ROOT / "config" / "beelink-hercules.json", node_copy)
    monkeypatch.setenv("MARK_LVIII_NODE_CONFIG", str(node_copy))

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"local_only": True}), encoding="utf-8")
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cm, "get_gemini_key", lambda: "AIzaDummyTestKey_123456789012345")
    monkeypatch.setattr(main_mod, "API_CONFIG_PATH", cfg_file)

    assert cm.VALID_LIVE_VOICES == (
        "Fenrir", "Charon", "Orus", "Puck", "Aoede", "Kore", "Leda", "Zephyr"
    )
    assert cm.get_node_identity()["voice_name"] == "Fenrir"

    ui = JarvisUI("face.png")
    win = ui._win
    try:
        reconnect_calls = []
        win.on_voice_change = lambda: reconnect_calls.append("reconnected")

        # Switch to a female voice via MainWindow / Orb menu action
        chosen = win.set_voice_name("Aoede")
        qapp.processEvents()
        assert chosen == "Aoede"
        assert win._orb.voice_name == "Aoede"
        assert reconnect_calls == ["reconnected"]

        persisted = json.loads(node_copy.read_text(encoding="utf-8"))
        assert persisted["identity"]["voice_name"] == "Aoede"

        # Verify LiveConnectConfig SpeechConfig reads Aoede from node identity
        fake_live = SimpleNamespace(
            _node_identity=cm.get_node_identity(),
            _asst_name=cm.get_assistant_name(),
            _asst_subtitle=cm.get_assistant_subtitle(),
            _action_registry=SimpleNamespace(get_tool_declarations=lambda: []),
            _plugin_registry=SimpleNamespace(get_tool_declarations=lambda: []),
            _mcp_bridge=SimpleNamespace(get_tool_declarations=lambda: []),
            _engine_caps=None,
            _resume_handle=None,
            _enhanced_live=False,
            _tuned_live=False,
            request_reconnect=lambda **kw: reconnect_calls.append(kw),
        )
        live_cfg = main_mod.JarvisLive._build_config(fake_live)
        assert live_cfg.speech_config.voice_config.prebuilt_voice_config.voice_name == "Aoede"

        # Verify JarvisLive.set_voice triggers reconnect with keep_context=False
        fake_live._on_voice_change = lambda: main_mod.JarvisLive._on_voice_change(fake_live)
        chosen2 = main_mod.JarvisLive.set_voice(fake_live, "Charon")
        assert chosen2 == "Charon"
        assert fake_live._node_identity["voice_name"] == "Charon"
        assert reconnect_calls[-1] == {"keep_context": False, "reason": "new voice"}
    finally:
        win._orb.hide()
        win._annotations.shutdown()
        win.hide()
        win._clock_tmr.stop()
        win._metric_tmr.stop()
        win._tasks_tmr.stop()
        win._apps_tmr.stop()


def test_orb_system_move_and_double_click_preserved(qapp, monkeypatch):
    from PyQt6.QtCore import QPoint, QPointF
    from PyQt6.QtGui import QMouseEvent
    from plugins.orb import FloatingOrbWidget

    orb = FloatingOrbWidget(assistant_name="HERCULES")
    try:
        orb.show()
        qapp.processEvents()

        # 1) Double-click emits expand_requested cleanly
        expanded = []
        orb.expand_requested.connect(lambda: expanded.append(True))
        local_pt = QPointF(40.0, 40.0)
        global_pt = QPointF(orb.mapToGlobal(QPoint(40, 40)))
        dbl = QMouseEvent(
            QMouseEvent.Type.MouseButtonDblClick,
            local_pt,
            global_pt,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        orb.mouseDoubleClickEvent(dbl)
        assert expanded == [True]

        # 2) Drag past startDragDistance invokes windowHandle().startSystemMove()
        sys_move_calls = []
        fake_wh = SimpleNamespace(startSystemMove=lambda: sys_move_calls.append(True) or True)
        monkeypatch.setattr(orb, "windowHandle", lambda: fake_wh)

        p0 = QPointF(orb.x() + 40, orb.y() + 40)
        press = QMouseEvent(
            QMouseEvent.Type.MouseButtonPress,
            QPointF(40.0, 40.0),
            p0,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        orb.mousePressEvent(press)
        assert sys_move_calls == []  # not called before drag threshold (protects double-click)

        # Tiny jitter below drag threshold does not trigger startSystemMove
        jitter = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(41.0, 41.0),
            QPointF(p0.x() + 1.0, p0.y() + 1.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        orb.mouseMoveEvent(jitter)
        assert sys_move_calls == []

        # Drag beyond drag threshold triggers startSystemMove
        drag = QMouseEvent(
            QMouseEvent.Type.MouseMove,
            QPointF(70.0, 70.0),
            QPointF(p0.x() + 30.0, p0.y() + 30.0),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        orb.mouseMoveEvent(drag)
        assert sys_move_calls == [True]

        rel = QMouseEvent(
            QMouseEvent.Type.MouseButtonRelease,
            QPointF(70.0, 70.0),
            QPointF(p0.x() + 30.0, p0.y() + 30.0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        orb.mouseReleaseEvent(rel)
    finally:
        orb.hide()
        orb.close()


def test_tv_paper_toggle_boot_off_sync_and_dismiss_disarms(qapp, tmp_path, monkeypatch):
    import memory.config_manager as cm
    from plugins.fleet_mcp_bridge import BridgeConfig, FleetMcpBridge
    from ui import JarvisUI

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"local_only": True}), encoding="utf-8")
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cm, "get_gemini_key", lambda: "AIzaDummyTestKey_123456789012345")

    bridge = FleetMcpBridge(BridgeConfig.from_node_config(ROOT / "config" / "beelink-hercules.json"))
    ui = JarvisUI("face.png")
    win = ui._win
    try:
        ui.on_tv_paper_toggle = bridge.set_tv_paper_armed

        # Boot default is ALWAYS OFF
        assert win._tv_paper_armed is False
        assert bridge.is_tv_paper_armed() is False
        assert win._tv_paper_btn.text() == "TV PAPER: OFF"
        assert win._tv_paper_btn.isChecked() is False
        assert win._orb._tv_paper_armed is False

        # Arm via Command Panel toggle button
        win._tv_paper_btn.click()
        qapp.processEvents()
        assert win._tv_paper_armed is True
        assert bridge.is_tv_paper_armed() is True
        assert win._tv_paper_btn.text() == "TV PAPER: ON (9223)"
        assert win._orb._tv_paper_armed is True

        # dismiss_orb automatically disarms back to OFF
        ui.dismiss_orb(delay_secs=0.0)
        qapp.processEvents()
        assert win._tv_paper_armed is False
        assert bridge.is_tv_paper_armed() is False
        assert win._tv_paper_btn.text() == "TV PAPER: OFF"
        assert win._orb._tv_paper_armed is False

        # Arm via orb signal and disarm via thread-safe JarvisUI.set_tv_paper_armed
        win._orb.tv_paper_toggled.emit(True)
        qapp.processEvents()
        assert bridge.is_tv_paper_armed() is True
        ui.set_tv_paper_armed(False)
        qapp.processEvents()
        assert bridge.is_tv_paper_armed() is False
    finally:
        win._orb.hide()
        win._annotations.shutdown()
        win.hide()
        win._clock_tmr.stop()
        win._metric_tmr.stop()
        win._tasks_tmr.stop()
        win._apps_tmr.stop()


def test_shutdown_audio_aborts_closes_streams_and_respects_tray_dismiss(qapp, tmp_path, monkeypatch):
    import asyncio
    import sounddevice as sd
    import main as main_mod
    import memory.config_manager as cm
    from PyQt6.QtGui import QCloseEvent
    from ui import JarvisUI

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"local_only": True}), encoding="utf-8")
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)
    monkeypatch.setattr(cm, "get_gemini_key", lambda: "AIzaDummyTestKey_123456789012345")

    sd_stop_calls = []
    monkeypatch.setattr(sd, "stop", lambda: sd_stop_calls.append(True))

    class _FakeStream:
        def __init__(self, fail_abort: bool = False):
            self.events: list[str] = []
            self._fail_abort = fail_abort

        def abort(self):
            self.events.append("abort")
            if self._fail_abort:
                raise RuntimeError("backend busy")

        def stop(self):
            self.events.append("stop")

        def close(self):
            self.events.append("close")

    playback = _FakeStream()
    mic = _FakeStream(fail_abort=True)

    # Lightweight instance via __new__ plus _AUDIO_SHUTDOWN_LOCK registration
    fake_live = main_mod.JarvisLive.__new__(main_mod.JarvisLive)
    fake_live._audio_closing = False
    fake_live._interrupted = False
    fake_live._speaking_lock = main_mod.threading.Lock()
    fake_live._is_speaking = True
    fake_live._visemes = None
    fake_live._play_cursor = 1.25
    fake_live._engine = None
    fake_live.ui = SimpleNamespace(set_state=lambda *_a: None)
    fake_live._wake_enabled = False
    fake_live._awake = True
    fake_live._playback_stream = playback
    fake_live._mic_stream = mic
    fake_live.audio_in_queue = asyncio.Queue()
    fake_live.out_queue = asyncio.Queue()
    fake_live.audio_in_queue.put_nowait(b"\x00\x01" * 100)
    fake_live.out_queue.put_nowait({"data": b"\x02\x03", "mime_type": "audio/pcm"})
    main_mod._ACTIVE_AUDIO_OWNERS[id(fake_live)] = fake_live

    try:
        fake_live.shutdown_audio(drain_ms=5.0)
        assert playback.events == ["abort", "stop", "close"]
        assert mic.events == ["abort", "stop", "close"]
        assert fake_live.audio_in_queue.empty()
        assert fake_live.out_queue.empty()
        assert fake_live._playback_stream is None
        assert fake_live._mic_stream is None
        assert fake_live._audio_closing is True
        assert len(sd_stop_calls) >= 1

        # Idempotent second call must not raise or re-abort cleared streams
        prev_len = len(sd_stop_calls)
        main_mod.shutdown_audio(drain_ms=0.0)
        assert playback.events == ["abort", "stop", "close"]
        assert mic.events == ["abort", "stop", "close"]
        assert len(sd_stop_calls) >= prev_len

        # Verify MainWindow: hide-to-tray does NOT fire on_quit; closeEvent DOES fire on_quit
        ui = JarvisUI("face.png")
        win = ui._win
        quit_calls = []
        ui.on_quit = lambda: quit_calls.append("quit")
        try:
            ui.dismiss_orb(delay_secs=0.0)
            qapp.processEvents()
            assert quit_calls == []

            monkeypatch.setattr(qapp, "quit", lambda: None)
            ev = QCloseEvent()
            win.closeEvent(ev)
            assert win._quitting is True
            assert quit_calls == ["quit"]
        finally:
            win._orb.hide()
            win._annotations.shutdown()
            win.hide()
            win._clock_tmr.stop()
            win._metric_tmr.stop()
            win._tasks_tmr.stop()
            win._apps_tmr.stop()
    finally:
        main_mod._ACTIVE_AUDIO_OWNERS.pop(id(fake_live), None)


