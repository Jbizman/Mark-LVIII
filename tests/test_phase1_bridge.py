"""
Phase 1 verification suite for Mark-LVIII Hybrid (Beelink Hercules Pilot).

Tests:
  - Live MCP discovery from http://127.0.0.1:8797/mcp: 21 SAFE desk__* tools (+2 gated = 23), 0 blocked.
  - Policy enforcement: desk__window_control and desk__tv_paper_trade return blocked_by_policy.
  - Async execution: desk__list_monitors succeeds and returns monitor info.
  - Schema sanitizer: handles anyOf (e.g. brain_save) and strips unsupported keywords.
  - toolCallCancellation: cancels in-flight task, tracks 256-ID ring, drops late result.
  - Loopback guard, NON_BLOCKING/WHEN_IDLE metadata, session approval-state stripping,
    and main.py SessionResumptionConfig / ContextWindowCompressionConfig wiring.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from plugins.fleet_mcp_bridge import (  # noqa: E402
    BridgeConfig,
    FleetMcpBridge,
    sanitize_schema,
)
import memory.memory_manager as mm  # noqa: E402

CONFIG_PATH = ROOT / "config" / "beelink-hercules.json"

EXPECTED_SAFE_21 = {
    "desk__list_monitors",
    "desk__capture_monitor",
    "desk__list_windows",
    "desk__brain_search",
    "desk__brain_save",
    "desk__web_lookup",
    "desk__ask_council",
    "desk__write_desktop_note",
    "desk__scratchpad_remember",
    "desk__scratchpad_recall",
    "desk__list_mastermind_specs",
    "desk__read_mastermind_spec",
    "desk__ask_hercules",
    "desk__ask_model",
    "desk__open_url",
    "desk__tv_paper_status",
    "desk__tv_paper_log_result",
    "desk__tv_trading_lab_save",
    "desk__drive_list",
    "desk__drive_read",
    "desk__drive_save",
}

TV_PAPER_GATED_2 = {
    "desk__tv_paper_trade",
    "desk__tv_paper_draw",
}

EXPECTED_DECLARED_23 = EXPECTED_SAFE_21 | TV_PAPER_GATED_2

BLOCKED_5 = {
    "desk__window_control",
    "desk__focus_window",
    "desk__move_self_to_monitor",
    "desk__dismiss_self",
    "desk__approve_and_dispatch_spec",
}


def _make_bridge() -> FleetMcpBridge:
    cfg = BridgeConfig.from_node_config(CONFIG_PATH)
    return FleetMcpBridge(cfg)


def test_loopback_guard_rejects_remote_hosts():
    with pytest.raises(ValueError, match="loopback-only"):
        FleetMcpBridge(BridgeConfig(endpoint="http://100.126.73.77:8797/mcp"))
    with pytest.raises(ValueError, match="loopback-only"):
        FleetMcpBridge(BridgeConfig(endpoint="http://example.com/mcp"))
    # Loopback IPv4 & IPv6 accepted
    b4 = FleetMcpBridge(BridgeConfig(endpoint="http://127.0.0.1:8797/mcp"))
    b6 = FleetMcpBridge(BridgeConfig(endpoint="http://[::1]:8797/mcp"))
    assert b4.config.endpoint.startswith("http://127.0.0.1")
    assert b6.config.endpoint.startswith("http://[::1]")


def test_sanitize_schema_handles_anyof_and_strips_unsupported():
    raw = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$defs": {"Unused": {"type": "string"}},
        "title": "brain_saveArguments",
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "domain": {"title": "Domain", "type": "string", "default": "root"},
            "title": {"title": "Title", "type": "string", "examples": ["Note"]},
            "content": {"title": "Content", "type": "string"},
            "replaces_topic": {
                "anyOf": [{"type": "string"}, {"type": "null"}],
                "default": None,
                "title": "Replaces Topic",
                "description": "Optional topic replaced",
            },
            "tags": {
                "type": "array",
                "items": {"type": "string", "title": "Tag", "default": "x"},
            },
            "empty_obj": {
                "type": "object",
                "additionalProperties": True,
            },
        },
        "required": ["domain", "title", "content", "replaces_topic"],
        "outputSchema": {"type": "object", "properties": {"result": {"type": "string"}}},
    }
    clean = sanitize_schema(raw)

    assert clean["type"] == "OBJECT"
    assert set(clean["properties"].keys()) == {"domain", "title", "content", "replaces_topic", "tags", "empty_obj"}
    # anyOf [string, null] collapsed to STRING and removed from required
    assert clean["properties"]["replaces_topic"]["type"] == "STRING"
    assert "anyOf" not in clean["properties"]["replaces_topic"]
    assert "replaces_topic" not in clean["required"]
    assert clean["required"] == ["domain", "title", "content"]
    # Array items & empty OBJECT properties preserved
    assert clean["properties"]["tags"]["type"] == "ARRAY"
    assert clean["properties"]["tags"]["items"]["type"] == "STRING"
    assert clean["properties"]["empty_obj"] == {"type": "OBJECT", "properties": {}}

    # Unsupported keywords stripped as schema keys at all depths (note: "title" is a property name!)
    def _assert_no_bad_keys(node):
        if not isinstance(node, dict):
            return
        for bad in ("$schema", "$ref", "$defs", "definitions", "additionalProperties",
                    "title", "default", "examples", "const", "not", "allOf", "oneOf", "anyOf", "outputSchema"):
            assert bad not in node
        for pschema in (node.get("properties") or {}).values():
            _assert_no_bad_keys(pschema)
        if isinstance(node.get("items"), dict):
            _assert_no_bad_keys(node["items"])

    _assert_no_bad_keys(clean)


def test_live_mcp_declarations_and_schema_parity():
    from google.genai import types

    async def _run():
        bridge = _make_bridge()
        try:
            decls = await bridge.refresh_tools()
            names = {d["name"] for d in decls}
            assert len(decls) == 23
            assert names == EXPECTED_DECLARED_23
            assert not (names & BLOCKED_5)

            # NON_BLOCKING + WHEN_IDLE on slow tools
            by_name = {d["name"]: d for d in decls}
            for slow in ("desk__ask_council", "desk__ask_hercules", "desk__ask_model", "desk__capture_monitor", "desk__web_lookup"):
                assert by_name[slow].get("behavior") == "NON_BLOCKING"
                assert bridge.scheduling(slow) == "WHEN_IDLE"
            assert "behavior" not in by_name["desk__list_monitors"]
            assert bridge.scheduling("desk__list_monitors") is None
            assert "behavior" not in by_name["desk__open_url"]

            # brain_save live schema check (anyOf collapsed)
            bs_params = by_name["desk__brain_save"]["parameters"]
            assert bs_params["type"] == "OBJECT"
            assert bs_params["properties"]["replaces_topic"]["type"] == "STRING"
            assert "replaces_topic" not in bs_params.get("required", [])
            assert "anyOf" not in json.dumps(bs_params)

            # Validate declarations directly against google-genai LiveConnectConfig
            live_cfg = types.LiveConnectConfig(
                response_modalities=["AUDIO"],
                tools=[{"function_declarations": decls}],
                session_resumption=types.SessionResumptionConfig(),
                context_window_compression=types.ContextWindowCompressionConfig(
                    sliding_window=types.SlidingWindow(),
                ),
            )
            assert len(live_cfg.tools[0].function_declarations) == 23
        finally:
            await bridge.close()

    asyncio.run(_run())


def test_live_ask_model_unknown_alias_and_open_url_declared():
    async def _run():
        bridge = _make_bridge()
        try:
            decls = await bridge.refresh_tools()
            by_name = {d["name"]: d for d in decls}
            assert "desk__open_url" in by_name
            assert "desk__ask_model" in by_name
            assert by_name["desk__ask_model"].get("behavior") == "NON_BLOCKING"
            assert bridge.scheduling("desk__ask_model") == "WHEN_IDLE"

            res = await bridge.call_tool(
                "desk__ask_model",
                {"model": "nonexistent_alias", "prompt": "ping"},
                call_id="fc-askmodel-bad",
            )
            assert "Unsupported model alias" in str(res.get("result", ""))
        finally:
            await bridge.close()

    asyncio.run(_run())


def test_blocked_tools_refused_by_policy():
    async def _run():
        bridge = _make_bridge()
        try:
            assert bridge.is_tv_paper_armed() is False
            res_win = await bridge.call_tool("desk__window_control", {"app": "Notepad"})
            res_tv = await bridge.call_tool("desk__tv_paper_trade", {"side": "buy", "qty": 1})
            res_draw = await bridge.call_tool("desk__tv_paper_draw", {"action": "hline"})
            res_unprefixed = await bridge.call_tool("window_control", {"app": "Notepad"})
            assert res_win.get("error") == "blocked_by_policy"
            assert res_tv.get("error") == "tv_paper_controls_off"
            assert res_draw.get("error") == "tv_paper_controls_off"
            assert res_unprefixed.get("error") == "blocked_by_policy"
        finally:
            await bridge.close()

    asyncio.run(_run())


def test_live_list_monitors_succeeds_async():
    async def _run():
        bridge = _make_bridge()
        try:
            await bridge.refresh_tools()
            res = await bridge.call_tool("desk__list_monitors", {}, call_id="fc-mon-1")
            assert "error" not in res, f"Unexpected error: {res}"
            text = str(res.get("result", ""))
            assert "DISPLAY" in text or "Primary" in text or "Monitor" in text
        finally:
            await bridge.close()

    asyncio.run(_run())


def test_tool_call_cancellation_drops_late_result():
    async def _run():
        bridge = _make_bridge()

        async def _slow_rpc(method, params=None, *, timeout_s, allow_retry=False):
            await asyncio.sleep(5.0)
            return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "late"}]}}

        bridge._rpc = _slow_rpc  # type: ignore[method-assign]

        # Start slow in-flight call
        call_task = asyncio.create_task(
            bridge.call_tool("desk__ask_council", {"task": "test"}, call_id="fc-cancel-1")
        )
        await asyncio.sleep(0.05)
        assert "fc-cancel-1" in bridge._inflight

        # Cancel mid-flight via toolCallCancellation
        cancelled = await bridge.cancel_calls(["fc-cancel-1"])
        assert cancelled == 1
        assert bridge.is_cancelled("fc-cancel-1")

        res = await call_task
        assert res.get("error") == "cancelled"

        # Ring buffer holds up to 256 IDs
        for i in range(300):
            await bridge.cancel_calls([f"ring-{i}"])
        assert len(bridge._cancelled_ring) == 256
        assert bridge.is_cancelled("ring-299")
        assert not bridge.is_cancelled("fc-cancel-1")

        # Verify main._handle_live_tool_call drops cancelled response without calling send_tool_response
        import main as main_mod
        fake = SimpleNamespace(
            _mcp_bridge=bridge,
            session=SimpleNamespace(send_tool_response=AsyncMock()),
            _flush_pending_vision=AsyncMock(),
        )
        fake._execute_tool = AsyncMock(return_value=object())
        await bridge.cancel_calls(["fc-drop-99"])
        fc = SimpleNamespace(id="fc-drop-99", name="desk__ask_council", args={"task": "x"})
        await main_mod.JarvisLive._handle_live_tool_call(fake, fc)
        fake.session.send_tool_response.assert_not_awaited()

        await bridge.close()

    asyncio.run(_run())


def test_session_memory_strips_armed_and_approval_state(tmp_path, monkeypatch):
    mem_file = tmp_path / "long_term.json"
    monkeypatch.setattr(mm, "MEMORY_PATH", mem_file)

    mm.save_session_summary(
        "Discussed NQ levels [ARMED: true] approval_token=secret123",
        language="English",
        armed=True,
        approval_token="tok",
    )
    data = json.loads(mem_file.read_text(encoding="utf-8"))
    saved = data["sessions"][-1]
    assert set(saved.keys()) <= {"date", "summary", "language"}
    assert "ARMED" not in saved["summary"]
    assert "approval_token" not in saved["summary"]

    # Inject tainted legacy fields on disk and confirm pop_last_session strips them
    data["sessions"].append({
        "date": "2026-12-14",
        "summary": "Reviewed charts allowActions: true",
        "armed": True,
        "armed_state": "SIM",
        "approvals": ["order_1"],
        "allowActions": True,
    })
    mem_file.write_text(json.dumps(data), encoding="utf-8")

    popped = mm.pop_last_session()
    assert popped is not None
    assert set(popped.keys()) <= {"date", "summary", "language"}
    assert "allowActions" not in popped["summary"]
    assert "armed" not in popped


def test_main_live_resumption_compression_and_cancellation_wired():
    src = (ROOT / "main.py").read_text(encoding="utf-8")
    assert "SessionResumptionConfig" in src
    assert "ContextWindowCompressionConfig" in src
    assert "tool_call_cancellation" in src
    assert "ActionRegistry(" in src
    assert "discover_actions" not in src


def test_ci_safety_check_exits_zero():
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "ci_safety_check.py")],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, f"ci_safety_check failed:\n{proc.stdout}\n{proc.stderr}"


def test_gemini_key_uses_keyring_zero_plaintext(tmp_path, monkeypatch):
    import keyring
    import memory.config_manager as cm
    import main as main_mod
    from core import gemini as gemini_mod, secretstore
    from dashboard import server as dash_mod

    cfg_file = tmp_path / "api_keys.json"
    monkeypatch.setattr(cm, "CONFIG_DIR", tmp_path)
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)

    vault: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(keyring, "get_password", lambda svc, acct: vault.get((svc, acct)))
    monkeypatch.setattr(keyring, "set_password", lambda svc, acct, val: vault.__setitem__((svc, acct), val))
    monkeypatch.setattr(keyring, "delete_password", lambda svc, acct: vault.pop((svc, acct), None))

    secret = "AIzaTestKeyFromKeyring_0123456789"
    cm.save_api_keys(secret)

    # Zero plaintext in api_keys.json; stored in keyring
    raw_json = cfg_file.read_text(encoding="utf-8")
    assert secret not in raw_json
    assert "gemini_api_key" not in json.loads(raw_json)
    assert vault[("mark-lviii-fleet", "gemini_api_key")] == secret

    # All read sites route through config_manager.get_gemini_key()
    assert cm.get_gemini_key() == secret
    assert main_mod._get_api_key() == secret
    assert main_mod._gemini_usable() is True
    assert gemini_mod.api_key(refresh=True) == secret
    assert dash_mod._get_gemini_key() == secret

    # Fallback (b): secretstore.reveal from api_keys.json when keyring is empty
    vault.clear()
    protected = secretstore.protect("fallback-dpapi-secret", "gemini_api_key")
    cfg_file.write_text(json.dumps({"gemini_api_key": protected}), encoding="utf-8")
    assert cm.get_gemini_key() == "fallback-dpapi-secret"

    # Fallback (c): GEMINI_API_KEY env var when keyring and file are empty
    cfg_file.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("GEMINI_API_KEY", "env-gemini-secret")
    assert cm.get_gemini_key() == "env-gemini-secret"


def test_gui_check_config_and_allow_actions_disabled(tmp_path, monkeypatch):
    import memory.config_manager as cm
    assert cm.get_allow_actions() is False

    # Verify _check_config succeeds when key is in keyring even if api_keys.json lacks os_system
    import gui.window as win_mod
    monkeypatch.setattr(win_mod, "_read_full_config", lambda: {})
    monkeypatch.setattr(cm, "get_gemini_key", lambda: "keyring-key-xyz-123456")
    assert win_mod.MainWindow._check_config(SimpleNamespace()) is True


def test_capture_monitor_image_preserved_and_forwarded_via_realtime_input():
    import base64
    from google.genai import types
    import main as main_mod
    from providers.engine_pipeline import PipelineEngine

    raw_bytes = b"\xff\xd8\xff\xe0FAKE_JPEG_FRAME_12345"
    b64_str = base64.b64encode(raw_bytes).decode("ascii")

    async def _run():
        bridge = _make_bridge()
        bridge._tool_readonly["capture_monitor"] = True

        async def _img_rpc(method, params=None, *, timeout_s, allow_retry=False):
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "content": [
                        {"type": "text", "text": "Monitor 1 captured"},
                        {"type": "image", "mimeType": "image/jpeg", "data": b64_str},
                    ]
                },
            }

        bridge._rpc = _img_rpc  # type: ignore[method-assign]

        # 1) _extract_tool_result preserves _images and keeps text summary clean
        res = await bridge.call_tool("desk__capture_monitor", {"monitor": 1}, call_id="fc-cap-1")
        assert "_images" in res
        assert res["_images"] == [{"mime_type": "image/jpeg", "data_b64": b64_str}]
        assert b64_str not in str(res["result"])

        # 2) _handle_live_tool_call pops _images, sends Blob via send_realtime_input(video=...),
        #    and sends FunctionResponse with zero raw base64
        sent_media = []
        sent_tool_resps = []

        async def _send_rt(*, video=None, media=None, **_kw):
            assert media is None, "Deprecated media= argument must not be used on Gemini 3.1 Live"
            assert video is not None
            sent_media.append(video)

        async def _send_tr(*, function_responses=None):
            sent_tool_resps.extend(function_responses or [])

        fake_live = SimpleNamespace(
            _asst_name="HERCULES",
            _mcp_bridge=bridge,
            _action_registry=SimpleNamespace(has=lambda _n: False, scheduling=lambda _n: None),
            _plugin_registry=SimpleNamespace(has=lambda _n: False, scheduling=lambda _n: None),
            _engine=None,
            _pending_mcp_images={},
            ui=SimpleNamespace(muted=False, set_state=lambda _s: None, write_log=lambda _m: None),
            session=SimpleNamespace(
                send_realtime_input=_send_rt,
                send_tool_response=_send_tr,
            ),
            _flush_pending_vision=AsyncMock(),
        )
        fake_live._execute_tool = lambda fc_arg: main_mod.JarvisLive._execute_tool(fake_live, fc_arg)
        fake_live._send_mcp_images_to_session = lambda imgs: main_mod.JarvisLive._send_mcp_images_to_session(fake_live, imgs)

        fc = SimpleNamespace(id="fc-cap-2", name="desk__capture_monitor", args={"monitor": 1})
        await main_mod.JarvisLive._handle_live_tool_call(fake_live, fc)

        assert len(sent_media) == 1
        assert isinstance(sent_media[0], types.Blob)
        assert sent_media[0].data == raw_bytes
        assert sent_media[0].mime_type == "image/jpeg"

        assert len(sent_tool_resps) == 1
        resp_payload = sent_tool_resps[0].response
        resp_json = json.dumps(resp_payload)
        assert "_images" not in resp_json
        assert b64_str not in resp_json
        assert fake_live._pending_mcp_images == {}

        # 3) PipelineEngine.send_tool_response defensively strips _images too
        eng = PipelineEngine(llm=None, stt=None, tts=None)
        eng._start_generation = lambda: None  # type: ignore[method-assign]
        eng._awaiting["fc-cap-3"] = "desk__capture_monitor"
        await eng.send_tool_response(
            function_responses=[
                SimpleNamespace(
                    id="fc-cap-3",
                    name="desk__capture_monitor",
                    response={"result": {"result": "ok", "_images": [{"data_b64": b64_str}]}},
                )
            ]
        )
        assert "_images" not in eng._history[-1]["content"]
        assert b64_str not in eng._history[-1]["content"]

        await bridge.close()

    asyncio.run(_run())


def test_tv_paper_controls_boot_off_toggle_and_refusal():
    import main as main_mod

    async def _run():
        bridge = _make_bridge()
        rpc_calls = []

        async def _mock_rpc(method, params=None, *, timeout_s, allow_retry=False):
            rpc_calls.append((method, params))
            return {"jsonrpc": "2.0", "id": 1, "result": {"content": [{"type": "text", "text": "Paper OK"}]}}

        bridge._rpc = _mock_rpc  # type: ignore[method-assign]

        # 1) Boot default is OFF: zero HTTP/CDP calls made
        assert bridge.is_tv_paper_armed() is False
        assert bridge.is_allowed("desk__tv_paper_trade") is False
        assert bridge.is_allowed("desk__tv_paper_draw") is False

        r1 = await bridge.call_tool("desk__tv_paper_trade", {"side": "buy", "qty": 1})
        r2 = await bridge.call_tool("desk__tv_paper_draw", {"action": "hline", "y_pct": 50})
        assert r1["error"] == "tv_paper_controls_off"
        assert r2["error"] == "tv_paper_controls_off"
        assert rpc_calls == []

        # 2) Toggle ON allows dispatch
        assert bridge.set_tv_paper_armed(True) is True
        assert bridge.is_allowed("desk__tv_paper_trade") is True
        assert bridge.is_allowed("desk__tv_paper_draw") is True
        ok1 = await bridge.call_tool("desk__tv_paper_trade", {"side": "buy", "qty": 1})
        ok2 = await bridge.call_tool("desk__tv_paper_draw", {"action": "hline", "y_pct": 40})
        assert ok1 == {"result": "Paper OK"}
        assert ok2 == {"result": "Paper OK"}
        assert len(rpc_calls) == 2

        # 3) sleep() automatically disarms back to False
        ui_events = []
        fake_live = SimpleNamespace(
            _mcp_bridge=bridge,
            _awake=True,
            _wake_detector=None,
            _node_identity={"wake_words": ["hey hercules"]},
            ui=SimpleNamespace(
                set_tv_paper_armed=lambda v: ui_events.append(v),
                set_state=lambda _s: None,
                write_log=lambda _m: None,
            ),
            set_speaking=lambda _v: None,
        )
        main_mod.JarvisLive.sleep(fake_live, reason="test")
        assert bridge.is_tv_paper_armed() is False
        assert ui_events == [False]

        r3 = await bridge.call_tool("desk__tv_paper_draw", {"action": "hline"})
        assert r3["error"] == "tv_paper_controls_off"
        await bridge.close()

    asyncio.run(_run())


def test_drive_workspace_declared_and_in_identity_prompt(tmp_path, monkeypatch):
    import memory.config_manager as cm
    import main as main_mod

    async def _run():
        bridge = _make_bridge()
        try:
            decls = await bridge.refresh_tools()
            by_name = {d["name"]: d for d in decls}
            for tname in ("desk__drive_list", "desk__drive_read", "desk__drive_save"):
                assert tname in by_name
        finally:
            await bridge.close()

    asyncio.run(_run())

    cfg_file = tmp_path / "api_keys.json"
    cfg_file.write_text(json.dumps({"local_only": True}), encoding="utf-8")
    monkeypatch.setattr(main_mod, "API_CONFIG_PATH", cfg_file)
    monkeypatch.setattr(cm, "CONFIG_FILE", cfg_file)

    beelink_cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    fake_live = SimpleNamespace(
        _node_identity=beelink_cfg["identity"],
        _asst_name=beelink_cfg["identity"]["display_name"],
        _asst_subtitle=beelink_cfg["identity"]["subtitle"],
        _action_registry=SimpleNamespace(get_tool_declarations=lambda: []),
        _plugin_registry=SimpleNamespace(get_tool_declarations=lambda: []),
        _mcp_bridge=SimpleNamespace(get_tool_declarations=lambda: []),
        _engine_caps=None,
        _resume_handle=None,
        _enhanced_live=False,
        _tuned_live=False,
    )
    live_cfg = main_mod.JarvisLive._build_config(fake_live)
    sys_inst = str(live_cfg.system_instruction)
    assert "[IDENTITY]" in sys_inst
    assert "Hercules-Workspace" in sys_inst
    assert "desk__drive_list" in sys_inst
    assert "desk__drive_read" in sys_inst
    assert "desk__drive_save" in sys_inst

    nova_cfg_path = ROOT / "config" / "angela-nova.json"
    monkeypatch.setenv("MARK_LVIII_NODE_CONFIG", str(nova_cfg_path))
    nova_cfg = json.loads(nova_cfg_path.read_text(encoding="utf-8"))
    fake_nova = SimpleNamespace(
        _node_identity=nova_cfg["identity"],
        _asst_name=nova_cfg["identity"]["display_name"],
        _asst_subtitle=nova_cfg["identity"]["subtitle"],
        _action_registry=SimpleNamespace(get_tool_declarations=lambda: []),
        _plugin_registry=SimpleNamespace(get_tool_declarations=lambda: []),
        _mcp_bridge=SimpleNamespace(get_tool_declarations=lambda: []),
        _engine_caps=None,
        _resume_handle=None,
        _enhanced_live=False,
        _tuned_live=False,
    )
    nova_live_cfg = main_mod.JarvisLive._build_config(fake_nova)
    nova_sys_inst = str(nova_live_cfg.system_instruction)
    assert "Angela-Nova-Workspace" in nova_sys_inst
    assert "daily-faith-journey/Angelas-Thoughts-and-Ideas.md" in nova_sys_inst
    assert "desk__brain_save" in nova_sys_inst


