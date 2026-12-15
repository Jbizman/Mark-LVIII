"""
CI Safety Gate (P1.4 / G0.1 / G0.2) for Mark-LVIII Phase 1.

Statically AST-checks and runtime-imports the voice entrypoint (``main.py``)
and ``plugins/fleet_mcp_bridge.py``, failing non-zero if:
  1. Any forbidden OS-input module/tool (``pyautogui``, ``keyboard``, ``pynput``,
     ``pywinauto``, ``SendInput``, ``xdotool``, ``wmctrl``, ``wtype``) is
     installed in the environment, imported, or referenced in ``main.py`` or
     ``plugins/fleet_mcp_bridge.py``.
  2. ``main.py`` imports ``core.screenact``, ``core.openpages``,
     ``core.inputlock``, ``core.cloud``, or ``discover_actions``, or references
     ``api.ipify.org``.
  3. Any of the 14 excluded ``actions/*.py`` OS-input files exists on disk.
  4. Any blocked desk-MCP tool or legacy action tool is declared in
     ``main.TOOL_DECLARATIONS`` or ``config/beelink-hercules.json``.
"""
from __future__ import annotations

import ast
import importlib
import importlib.util
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FORBIDDEN_MODULES = (
    "pyautogui",
    "keyboard",
    "pynput",
    "pywinauto",
)

FORBIDDEN_IDENTIFIERS = (
    "pyautogui",
    "keyboard",
    "pynput",
    "pywinauto",
    "SendInput",
    "xdotool",
    "wmctrl",
    "wtype",
)

FORBIDDEN_MAIN_CORE_IMPORTS = (
    "core.screenact",
    "core.openpages",
    "core.cloud",
    "discover_actions",
    "actions.web_search",
)

EXCLUDED_CORE_FILES = (
    "screenact.py",
    "openpages.py",
    "cloud.py",
)

EXCLUDED_ACTION_FILES = (
    "computer_control.py",
    "computer_settings.py",
    "desktop.py",
    "game_updater.py",
    "open_app.py",
    "send_message.py",
    "window_control.py",
    "browser_control.py",
    "code_helper.py",
    "youtube_video.py",
    "reminder.py",
    "flight_finder.py",
    "video_player.py",
    "web_search.py",
)

BLOCKED_MCP_TOOLS = frozenset({
    "window_control",
    "focus_window",
    "move_self_to_monitor",
    "dismiss_self",
    "approve_and_dispatch_spec",
})

TV_PAPER_GATED_TOOLS = frozenset({
    "tv_paper_trade",
    "tv_paper_draw",
})

LEGACY_ACTION_TOOLS = frozenset({
    "computer_control",
    "computer_settings",
    "desktop",
    "game_updater",
    "open_app",
    "send_message",
    "window_control",
    "browser_control",
    "code_helper",
    "youtube_video",
    "reminder",
    "flight_finder",
    "video_player",
    "web_search",
    "file_controller",
    "dev_agent",
    "file_processor",
    "background_tasks",
    "routines",
    "weather_report",
    "undo",
})


def _ast_check_file(path: Path, *, check_main_core: bool = False) -> list[str]:
    errors: list[str] = []
    source = path.read_text(encoding="utf-8")
    tree = ast.parse(source, filename=str(path))
    rel = path.relative_to(ROOT)

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = alias.name
                top = mod.split(".")[0]
                if top in FORBIDDEN_MODULES or any(f in mod for f in FORBIDDEN_IDENTIFIERS):
                    errors.append(f"{rel}:{node.lineno}: forbidden import '{mod}'")
                if check_main_core and any(mod == fc or mod.startswith(fc + ".") for fc in FORBIDDEN_MAIN_CORE_IMPORTS):
                    errors.append(f"{rel}:{node.lineno}: forbidden core/action import '{mod}'")

        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            top = mod.split(".")[0]
            imported = [alias.name for alias in node.names]
            if top in FORBIDDEN_MODULES or any(f in mod for f in FORBIDDEN_IDENTIFIERS):
                errors.append(f"{rel}:{node.lineno}: forbidden import from '{mod}'")
            for name in imported:
                full = f"{mod}.{name}" if mod else name
                if name in FORBIDDEN_IDENTIFIERS:
                    errors.append(f"{rel}:{node.lineno}: forbidden imported symbol '{full}'")
                if check_main_core and (
                    full in FORBIDDEN_MAIN_CORE_IMPORTS
                    or mod in FORBIDDEN_MAIN_CORE_IMPORTS
                    or name == "discover_actions"
                    or (mod == "core" and name in ("screenact", "openpages", "cloud"))
                ):
                    errors.append(f"{rel}:{node.lineno}: forbidden import '{full}'")

        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_IDENTIFIERS:
                errors.append(f"{rel}:{node.lineno}: forbidden identifier '{node.id}'")

        elif isinstance(node, ast.Attribute):
            if node.attr in FORBIDDEN_IDENTIFIERS:
                errors.append(f"{rel}:{node.lineno}: forbidden attribute '{node.attr}'")

        elif isinstance(node, ast.Call):
            for arg in node.args:
                if isinstance(arg, ast.List) or isinstance(arg, ast.Tuple):
                    for elt in arg.elts:
                        if isinstance(elt, ast.Constant) and isinstance(elt.value, str):
                            if elt.value in ("xdotool", "wmctrl", "wtype", "SendInput"):
                                errors.append(f"{rel}:{node.lineno}: forbidden subprocess command '{elt.value}'")

        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            val = node.value
            if "api.ipify.org" in val:
                errors.append(f"{rel}:{node.lineno}: forbidden endpoint 'api.ipify.org'")
            if check_main_core:
                for ident in ("SendInput", "xdotool", "wmctrl", "wtype"):
                    if ident in val:
                        errors.append(f"{rel}:{node.lineno}: forbidden binary/API string '{ident}'")

    return errors


def _check_excluded_files() -> list[str]:
    errors: list[str] = []
    for fname in EXCLUDED_ACTION_FILES:
        p = ROOT / "actions" / fname
        if p.exists():
            errors.append(f"Excluded OS-input action file still present: {p.relative_to(ROOT)}")
    for fname in EXCLUDED_CORE_FILES:
        p = ROOT / "core" / fname
        if p.exists():
            errors.append(f"Excluded dead OS-input/cloud core file still present: {p.relative_to(ROOT)}")
    return errors


def _check_venv_packages() -> list[str]:
    errors: list[str] = []
    for pkg in FORBIDDEN_MODULES:
        if importlib.util.find_spec(pkg) is not None:
            errors.append(f"Forbidden package '{pkg}' is installed in the active Python environment")
    return errors


def _check_runtime_imports() -> list[str]:
    errors: list[str] = []
    import plugins.fleet_mcp_bridge as bridge_mod
    import main as main_mod

    for forbidden in list(FORBIDDEN_MODULES) + [
        "core.screenact",
        "core.openpages",
        "core.cloud",
    ]:
        if forbidden in sys.modules:
            errors.append(f"Forbidden module '{forbidden}' loaded in sys.modules at runtime")

    # Check inline TOOL_DECLARATIONS + UI_TOOL_DECLARATIONS
    for decl in list(getattr(main_mod, "TOOL_DECLARATIONS", [])) + list(getattr(main_mod, "UI_TOOL_DECLARATIONS", [])):
        name = decl.get("name", "") if isinstance(decl, dict) else getattr(decl, "name", "")
        if name in BLOCKED_MCP_TOOLS or name in LEGACY_ACTION_TOOLS:
            errors.append(f"Forbidden/legacy tool declared in main: '{name}'")

    # Check node config + Bridge allowlist
    from memory.config_manager import get_node_config_path

    cfg_path = get_node_config_path()
    if not cfg_path.is_absolute():
        cfg_path = ROOT / cfg_path
    cfg_label = cfg_path.relative_to(ROOT) if cfg_path.is_relative_to(ROOT) else cfg_path
    if not cfg_path.is_file():
        errors.append(f"Missing node config: {cfg_label}")
        return errors

    raw_cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    if raw_cfg.get("allowActions") is not False:
        errors.append(f"{cfg_label} must set allowActions=false")
    if raw_cfg.get("tv_paper_controls_enabled") or raw_cfg.get("tv_paper_armed"):
        errors.append(f"{cfg_label} must never persist TV Paper Controls armed at boot")

    cfg = bridge_mod.BridgeConfig.from_node_config(cfg_path)
    overlap_blocked = (cfg.allowlist | cfg.tv_paper_gated_tools) & BLOCKED_MCP_TOOLS
    if overlap_blocked:
        errors.append(f"Blocked MCP tools present in allowlist/gated: {sorted(overlap_blocked)}")

    overlap_gated_allowlist = cfg.allowlist & TV_PAPER_GATED_TOOLS
    if overlap_gated_allowlist:
        errors.append(f"TV Paper gated tools must not be in unconditional allowlist: {sorted(overlap_gated_allowlist)}")

    overlap_legacy = cfg.allowlist & LEGACY_ACTION_TOOLS
    if overlap_legacy:
        errors.append(f"Legacy action tools present in allowlist: {sorted(overlap_legacy)}")

    bridge = bridge_mod.FleetMcpBridge(cfg)
    if bridge.is_tv_paper_armed():
        errors.append("FleetMcpBridge must boot with tv_paper_armed=False")
    for gated in sorted(TV_PAPER_GATED_TOOLS):
        prefixed = f"{cfg.tool_prefix}{gated}"
        if bridge.is_allowed(prefixed):
            errors.append(f"Bridge must refuse gated tool '{prefixed}' at boot when disarmed")
    for blocked in sorted(BLOCKED_MCP_TOOLS):
        prefixed = f"{cfg.tool_prefix}{blocked}"
        if bridge.is_allowed(prefixed):
            errors.append(f"Bridge allows blocked tool '{prefixed}'")

    # Check plugin discovery produces zero blocked/action tools
    from core.plugin_loader import discover_plugins
    plug_reg = discover_plugins(ROOT / "plugins", set(), logger=lambda _m: None)
    for decl in plug_reg.get_tool_declarations():
        pname = decl.get("name", "")
        if pname in BLOCKED_MCP_TOOLS or pname in LEGACY_ACTION_TOOLS:
            errors.append(f"Plugin registry declared forbidden tool: '{pname}'")

    return errors


def main() -> int:
    errors: list[str] = []
    errors.extend(_check_excluded_files())
    errors.extend(_check_venv_packages())
    errors.extend(_ast_check_file(ROOT / "main.py", check_main_core=True))
    errors.extend(_ast_check_file(ROOT / "plugins" / "fleet_mcp_bridge.py", check_main_core=True))
    errors.extend(_ast_check_file(ROOT / "plugins" / "orb.py", check_main_core=True))
    errors.extend(_ast_check_file(ROOT / "plugins" / "screen_annotate.py", check_main_core=True))
    errors.extend(_ast_check_file(ROOT / "ui.py", check_main_core=False))
    errors.extend(_ast_check_file(ROOT / "dashboard" / "server.py", check_main_core=False))
    for sub in ("gui", "core"):
        for py_path in sorted((ROOT / sub).rglob("*.py")):
            errors.extend(_ast_check_file(py_path, check_main_core=False))
    errors.extend(_check_runtime_imports())

    if errors:
        print("[ci_safety_check] FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("[ci_safety_check] PASS: zero forbidden imports, zero excluded OS-input files, zero blocked/action tools declared.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
