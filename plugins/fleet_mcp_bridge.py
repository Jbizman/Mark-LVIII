"""
Fleet MCP Bridge — async Streamable-HTTP MCP client for Mark-LVIII Phase 1.

Provides ``BridgeConfig`` and ``FleetMcpBridge`` per G0.5:
  - Single shared ``httpx.AsyncClient`` Streamable-HTTP MCP session with
    ``Mcp-Session-Id`` tracking and ``asyncio.Lock``-protected initialization.
  - Loopback-only guard (``127.0.0.1`` / ``::1``) enforced at construction.
  - Optional bearer token read from OS credential store (``keyring``).
  - Auto-reconnect on 404/410/connection reset with exponential backoff;
    retries ``readOnlyHint=True`` calls once, never auto-retries writes.
  - Per-call ``asyncio.wait_for`` timeouts + ``NON_BLOCKING`` / ``WHEN_IDLE``
    declarations for slow tools + 2s interim activity notice.
  - ``toolCallCancellation`` support: ``_inflight`` task registry + bounded
    256-ID ``_cancelled_ids`` ring buffer + ``cancel_calls(ids)`` +
    ``is_cancelled(id)``.
  - Recursive ``sanitize_schema(schema)`` converting MCP JSON Schema to the
    Gemini Live ``FunctionDeclaration.parameters`` subset.
  - ``desk__`` prefix + deny-by-default allowlist.
"""
from __future__ import annotations

import asyncio
import copy
import json
import re
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

import httpx

_NAME_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]{0,63}$")
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})
_CANCEL_RING_SIZE = 256

_TYPE_MAP = {
    "object": "OBJECT",
    "string": "STRING",
    "integer": "INTEGER",
    "number": "NUMBER",
    "boolean": "BOOLEAN",
    "array": "ARRAY",
}

_STRIP_KEYS = frozenset({
    "$schema",
    "$ref",
    "$defs",
    "definitions",
    "additionalProperties",
    "title",
    "default",
    "examples",
    "const",
    "not",
    "allOf",
    "oneOf",
    "outputSchema",
})

_ALLOWED_FORMATS = frozenset({"enum", "date-time"})


def _default_slow_timeouts() -> dict[str, float]:
    return {
        "ask_council": 90.0,
        "ask_hercules": 60.0,
        "ask_model": 60.0,
        "ask_catalyst_team": 60.0,
        "ask_nova_hermes": 60.0,
        "capture_monitor": 20.0,
        "web_lookup": 25.0,
    }


def _default_non_blocking() -> frozenset[str]:
    return frozenset({
        "ask_council",
        "ask_hercules",
        "ask_model",
        "ask_catalyst_team",
        "ask_nova_hermes",
        "capture_monitor",
        "web_lookup",
    })


def _default_tv_paper_gated() -> frozenset[str]:
    return frozenset({"tv_paper_trade", "tv_paper_draw"})


@dataclass(frozen=True)
class BridgeConfig:
    endpoint: str = "http://127.0.0.1:8797/mcp"
    bearer_token_key: str = "fleet_mcp_token"
    keyring_service: str = "mark-lviii-fleet"
    tool_prefix: str = "desk__"
    connect_timeout_s: float = 5.0
    default_call_timeout_s: float = 15.0
    slow_call_timeouts_s: dict[str, float] = field(default_factory=_default_slow_timeouts)
    non_blocking_tools: frozenset[str] = field(default_factory=_default_non_blocking)
    allowlist: frozenset[str] = field(default_factory=frozenset)  # DENY-BY-DEFAULT
    tv_paper_gated_tools: frozenset[str] = field(default_factory=_default_tv_paper_gated)
    interim_notice_delay_s: float = 2.0

    @classmethod
    def from_node_config(cls, path: str | Path) -> "BridgeConfig":
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        mcp = raw.get("mcp", raw)
        slow = {
            str(k): float(v)
            for k, v in (mcp.get("slow_call_timeouts_s") or {}).items()
        }
        if "tv_paper_gated_tools" in mcp:
            gated = frozenset(mcp.get("tv_paper_gated_tools") or ())
        else:
            gated = _default_tv_paper_gated()
        return cls(
            endpoint=str(mcp.get("endpoint", "http://127.0.0.1:8797/mcp")),
            bearer_token_key=str(mcp.get("bearer_token_key", "fleet_mcp_token")),
            keyring_service=str(mcp.get("keyring_service", "mark-lviii-fleet")),
            tool_prefix=str(mcp.get("tool_prefix", "desk__")),
            connect_timeout_s=float(mcp.get("connect_timeout_s", 5.0)),
            default_call_timeout_s=float(mcp.get("default_call_timeout_s", 15.0)),
            slow_call_timeouts_s=slow or _default_slow_timeouts(),
            non_blocking_tools=frozenset(mcp.get("non_blocking_tools") or ()),
            allowlist=frozenset(mcp.get("allowlist") or ()),
            tv_paper_gated_tools=gated,
            interim_notice_delay_s=float(mcp.get("interim_notice_delay_s", 2.0)),
        )


def _is_null_branch(node: Any) -> bool:
    return isinstance(node, dict) and str(node.get("type", "")).lower() == "null"


def _collapse_union(branches: list[Any], parent_desc: Any = None) -> tuple[dict[str, Any], bool]:
    """Collapse ``anyOf: [T, {"type": "null"}]`` -> ``(T, True)``.

    Returns ``(collapsed_schema, became_optional)``. Multi-branch non-null
    unions fall back to ``{"type": "STRING"}``.
    """
    non_null = [b for b in branches if not _is_null_branch(b)]
    has_null = len(non_null) < len(branches)

    if len(non_null) == 1 and isinstance(non_null[0], dict):
        chosen = copy.deepcopy(non_null[0])
        if parent_desc and "description" not in chosen:
            chosen["description"] = parent_desc
        return chosen, has_null

    fallback: dict[str, Any] = {"type": "STRING"}
    if parent_desc:
        fallback["description"] = parent_desc
    return fallback, has_null


def sanitize_schema(schema: dict[str, Any] | Any) -> dict[str, Any]:
    """Recursively convert an MCP JSON Schema into Gemini's strict subset."""
    if not isinstance(schema, dict):
        return {"type": "OBJECT", "properties": {}}

    node = copy.deepcopy(schema)
    node.pop("outputSchema", None)

    # Collapse top-level anyOf/oneOf if present
    for union_key in ("anyOf", "oneOf"):
        if union_key in node and isinstance(node[union_key], list):
            collapsed, _ = _collapse_union(node[union_key], node.get("description"))
            node = collapsed
            break

    out: dict[str, Any] = {}
    nullable_fields: set[str] = set()

    for k, v in node.items():
        if k in _STRIP_KEYS or k == "anyOf":
            continue
        if k == "format":
            if isinstance(v, str) and v in _ALLOWED_FORMATS:
                out[k] = v
            continue
        if k == "type":
            if isinstance(v, list):
                non_null = [t for t in v if str(t).lower() != "null"]
                if len(non_null) == 1:
                    out["type"] = _TYPE_MAP.get(str(non_null[0]).lower(), "STRING")
                else:
                    out["type"] = "STRING"
            elif isinstance(v, str):
                out["type"] = _TYPE_MAP.get(v.lower(), v.upper())
            continue
        if k == "properties" and isinstance(v, dict):
            props_out: dict[str, Any] = {}
            for prop_name, prop_schema in v.items():
                if isinstance(prop_schema, dict):
                    prop_copy = copy.deepcopy(prop_schema)
                    was_nullable = False
                    for uk in ("anyOf", "oneOf"):
                        if uk in prop_copy and isinstance(prop_copy[uk], list):
                            prop_copy, was_nullable = _collapse_union(
                                prop_copy[uk], prop_copy.get("description")
                            )
                            break
                    if isinstance(prop_copy.get("type"), list):
                        if any(str(t).lower() == "null" for t in prop_copy["type"]):
                            was_nullable = True
                    if was_nullable:
                        nullable_fields.add(prop_name)
                    props_out[prop_name] = sanitize_schema(prop_copy)
                else:
                    props_out[prop_name] = sanitize_schema(prop_schema)
            out["properties"] = props_out
            continue
        if k == "items":
            out["items"] = sanitize_schema(v) if isinstance(v, dict) else {"type": "STRING"}
            continue
        if k == "enum" and isinstance(v, list):
            out["enum"] = [str(item) for item in v]
            continue
        if k == "required" and isinstance(v, list):
            out["required"] = [str(r) for r in v if isinstance(r, str)]
            continue
        if k in ("description",):
            if isinstance(v, str):
                out[k] = v
            continue

    if "type" not in out:
        if "properties" in out:
            out["type"] = "OBJECT"
        elif "items" in out:
            out["type"] = "ARRAY"
        else:
            out["type"] = "STRING"

    if out.get("type") == "OBJECT":
        if "properties" not in out or not isinstance(out["properties"], dict):
            out["properties"] = {}
        if "required" in out:
            props = out["properties"]
            out["required"] = [
                r for r in out["required"]
                if r in props and r not in nullable_fields
            ]
    elif out.get("type") == "ARRAY":
        if "items" not in out:
            out["items"] = {"type": "STRING"}

    return out


def _validate_loopback_endpoint(endpoint: str) -> None:
    parsed = urlparse(endpoint)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"Unsupported MCP endpoint scheme: {parsed.scheme!r}")
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError(
            f"MCP endpoint must be loopback-only (127.0.0.1 or ::1), got {host!r}"
        )


def _read_keyring_token(service: str, key: str) -> str | None:
    if not key:
        return None
    try:
        import keyring
        token = keyring.get_password(service, key)
        return token.strip() if isinstance(token, str) and token.strip() else None
    except Exception:
        return None


class FleetMcpBridge:
    """Async Streamable-HTTP MCP bridge with allowlist, timeouts, and barge-in cancellation."""

    def __init__(
        self,
        config: BridgeConfig,
        *,
        logger: Callable[[str], None] = print,
        notify: Callable[[str], None] | None = None,
    ) -> None:
        _validate_loopback_endpoint(config.endpoint)
        self._cfg = config
        self._logger = logger
        self._notify = notify or (lambda _msg: None)

        self._client: httpx.AsyncClient | None = None
        self._session_id: str | None = None
        self._initialized = False
        self._init_lock = asyncio.Lock()
        self._rpc_seq = 0

        self._declarations: list[dict[str, Any]] = []
        self._tool_readonly: dict[str, bool] = {}
        # Boot-default-OFF runtime arming gate for TradingView Paper CDP controls (9223).
        # Never persisted as True on disk; resets to False on dismiss/sleep.
        self._tv_paper_armed: bool = False
        self._inflight: dict[str, asyncio.Task[Any]] = {}
        self._cancelled_ring: deque[str] = deque(maxlen=_CANCEL_RING_SIZE)
        self._cancelled_set: set[str] = set()
        self._loop: asyncio.AbstractEventLoop | None = None

    @property
    def config(self) -> BridgeConfig:
        return self._cfg

    def _next_id(self) -> int:
        self._rpc_seq += 1
        return self._rpc_seq

    def _timeout_for(self, raw_name: str) -> float:
        return float(
            self._cfg.slow_call_timeouts_s.get(raw_name, self._cfg.default_call_timeout_s)
        )

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            max_read = max(
                [self._cfg.default_call_timeout_s, *self._cfg.slow_call_timeouts_s.values()]
            ) + 5.0
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=self._cfg.connect_timeout_s,
                    read=max_read,
                    write=10.0,
                    pool=5.0,
                )
            )
        return self._client

    def _headers(self, include_session: bool = True) -> dict[str, str]:
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        token = _read_keyring_token(self._cfg.keyring_service, self._cfg.bearer_token_key)
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        if include_session and self._session_id:
            hdrs["Mcp-Session-Id"] = self._session_id
        return hdrs

    @staticmethod
    def _parse_rpc_response(resp: httpx.Response, expected_id: int | None = None) -> dict[str, Any]:
        ct = (resp.headers.get("content-type") or "").lower()
        if "text/event-stream" in ct:
            last_obj: dict[str, Any] = {}
            for line in resp.text.splitlines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                payload_str = line[5:].strip()
                if not payload_str or payload_str == "[DONE]":
                    continue
                obj = json.loads(payload_str)
                if isinstance(obj, dict):
                    last_obj = obj
                    if expected_id is not None and obj.get("id") == expected_id:
                        return obj
            return last_obj
        if not resp.text.strip():
            return {}
        data = resp.json()
        return data if isinstance(data, dict) else {"result": data}

    async def _ensure_session(self, force_reinit: bool = False) -> None:
        async with self._init_lock:
            if self._initialized and not force_reinit:
                return
            if force_reinit:
                self._session_id = None
                self._initialized = False

            client = self._get_client()
            init_id = self._next_id()
            init_payload = {
                "jsonrpc": "2.0",
                "id": init_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {},
                    "clientInfo": {"name": "mark-lviii-fleet", "version": "1.0"},
                },
            }
            resp = await client.post(
                self._cfg.endpoint,
                json=init_payload,
                headers=self._headers(include_session=False),
            )
            resp.raise_for_status()
            sid = resp.headers.get("mcp-session-id")
            if sid:
                self._session_id = sid.strip()
            rpc_res = self._parse_rpc_response(resp, expected_id=init_id)
            if "error" in rpc_res:
                raise RuntimeError(f"MCP initialize failed: {rpc_res['error']}")

            # Send notifications/initialized (best-effort)
            notif_payload = {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            }
            n_resp = await client.post(
                self._cfg.endpoint,
                json=notif_payload,
                headers=self._headers(include_session=True),
            )
            if n_resp.status_code >= 400 and n_resp.status_code not in (202, 204):
                n_resp.raise_for_status()
            self._initialized = True

    async def _rpc(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        timeout_s: float,
        allow_retry: bool = False,
    ) -> dict[str, Any]:
        attempts = 2 if allow_retry else 1
        last_exc: Exception | None = None
        backoffs = (0.5, 1.5)

        for attempt in range(attempts):
            try:
                await self._ensure_session(force_reinit=(attempt > 0))
                client = self._get_client()
                req_id = self._next_id()
                payload: dict[str, Any] = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "method": method,
                }
                if params is not None:
                    payload["params"] = params

                resp = await asyncio.wait_for(
                    client.post(
                        self._cfg.endpoint,
                        json=payload,
                        headers=self._headers(include_session=True),
                    ),
                    timeout=timeout_s,
                )
                if resp.status_code in (404, 410):
                    # Session expired -> drop session ID and reconnect
                    self._session_id = None
                    self._initialized = False
                    if attempt + 1 < attempts:
                        await asyncio.sleep(backoffs[min(attempt, len(backoffs) - 1)])
                        continue
                    resp.raise_for_status()
                resp.raise_for_status()
                return self._parse_rpc_response(resp, expected_id=req_id)

            except (httpx.TransportError, ConnectionResetError, BrokenPipeError) as exc:
                last_exc = exc
                self._session_id = None
                self._initialized = False
                if attempt + 1 < attempts:
                    await asyncio.sleep(backoffs[min(attempt, len(backoffs) - 1)])
                    continue
                raise

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"MCP RPC {method} failed")

    async def refresh_tools(self) -> list[dict[str, Any]]:
        """Fetch tools/list from the MCP server, apply allowlist & schema sanitizer."""
        self._loop = asyncio.get_running_loop()
        rpc = await self._rpc(
            "tools/list",
            timeout_s=self._cfg.default_call_timeout_s,
            allow_retry=True,
        )
        if "error" in rpc:
            raise RuntimeError(f"tools/list error: {rpc['error']}")

        raw_tools = (rpc.get("result") or {}).get("tools") or []
        decls: list[dict[str, Any]] = []
        readonly_map: dict[str, bool] = {}

        for tool in raw_tools:
            if not isinstance(tool, dict):
                continue
            raw_name = str(tool.get("name") or "").strip()
            if not raw_name or (
                raw_name not in self._cfg.allowlist
                and raw_name not in self._cfg.tv_paper_gated_tools
            ):
                continue

            prefixed = f"{self._cfg.tool_prefix}{raw_name}"
            if not _NAME_RE.match(prefixed):
                self._logger(f"[Bridge] Skipping invalid tool name: {prefixed!r}")
                continue

            annotations = tool.get("annotations") or {}
            readonly_map[raw_name] = bool(annotations.get("readOnlyHint", False))

            params = sanitize_schema(tool.get("inputSchema") or {})
            decl: dict[str, Any] = {
                "name": prefixed,
                "description": str(tool.get("description") or "").strip(),
                "parameters": params,
            }
            if raw_name in self._cfg.non_blocking_tools:
                decl["behavior"] = "NON_BLOCKING"
            decls.append(decl)

        self._declarations = decls
        self._tool_readonly = readonly_map
        return self.get_tool_declarations()

    def get_tool_declarations(self) -> list[dict[str, Any]]:
        return copy.deepcopy(self._declarations)

    def _strip_prefix(self, prefixed_name: str) -> str | None:
        prefix = self._cfg.tool_prefix
        if not prefixed_name.startswith(prefix):
            return None
        return prefixed_name[len(prefix):]

    def set_tv_paper_armed(self, enabled: bool) -> bool:
        """Arm or disarm CDP-only TradingView Paper controls (always False on boot)."""
        self._tv_paper_armed = bool(enabled)
        return self._tv_paper_armed

    def is_tv_paper_armed(self) -> bool:
        return bool(self._tv_paper_armed)

    def is_allowed(self, prefixed_name: str) -> bool:
        raw_name = self._strip_prefix(prefixed_name)
        if raw_name is None:
            return False
        if raw_name in self._cfg.tv_paper_gated_tools:
            return bool(self._tv_paper_armed)
        return raw_name in self._cfg.allowlist

    def scheduling(self, prefixed_name: str) -> str | None:
        raw_name = self._strip_prefix(prefixed_name)
        if raw_name and raw_name in self._cfg.allowlist and raw_name in self._cfg.non_blocking_tools:
            return "WHEN_IDLE"
        return None

    def _record_cancelled(self, call_id: str) -> None:
        if not call_id or call_id in self._cancelled_set:
            return
        if len(self._cancelled_ring) >= _CANCEL_RING_SIZE:
            evicted = self._cancelled_ring.popleft()
            self._cancelled_set.discard(evicted)
        self._cancelled_ring.append(call_id)
        self._cancelled_set.add(call_id)

    def is_cancelled(self, call_id: str | None) -> bool:
        return bool(call_id and call_id in self._cancelled_set)

    async def cancel_calls(self, ids: Iterable[str]) -> int:
        """Cancel matching in-flight tasks and record all IDs in the ring buffer."""
        cancelled_count = 0
        for cid in ids or ():
            if not cid:
                continue
            cid_str = str(cid)
            self._record_cancelled(cid_str)
            task = self._inflight.get(cid_str)
            if task is not None and not task.done():
                task.cancel()
                cancelled_count += 1
        return cancelled_count

    @staticmethod
    def _extract_tool_result(rpc: dict[str, Any]) -> dict[str, Any]:
        if "error" in rpc:
            err = rpc["error"]
            msg = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            return {"error": "mcp_error", "message": msg}
        res = rpc.get("result") or {}
        is_error = bool(res.get("isError", False))
        content = res.get("content") or []
        texts: list[str] = []
        images: list[dict[str, str]] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "text" and "text" in item:
                    texts.append(str(item["text"]))
                elif item.get("type") == "image":
                    mime = str(item.get("mimeType") or "image/png")
                    data_b64 = str(item.get("data") or "")
                    if data_b64:
                        images.append({"mime_type": mime, "data_b64": data_b64})
                        texts.append(
                            f"Captured monitor screenshot ({mime}, image attached to visual context)."
                        )
                    else:
                        texts.append(f"[image:{mime}, 0 b64 chars]")
        structured = res.get("structuredContent")
        if texts:
            joined = "\n".join(texts)
            out: dict[str, Any] = {"error": "tool_error", "message": joined} if is_error else {"result": joined}
        elif structured is not None:
            out = {"error": "tool_error", "detail": structured} if is_error else {"result": structured}
        else:
            out = {"result": res}
        if images:
            out["_images"] = images
        return out

    async def call_tool(
        self,
        prefixed_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        call_id: str | None = None,
        on_interim: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        """Execute an allowlisted MCP tool with timeout, interim notice, and cancellation."""
        raw_name = self._strip_prefix(prefixed_name)
        if raw_name is not None and raw_name in self._cfg.tv_paper_gated_tools:
            if not self._tv_paper_armed:
                return {
                    "error": "tv_paper_controls_off",
                    "message": "TV Paper Controls are OFF. Enable TV PAPER in the Control Panel or Orb menu first.",
                }
        elif raw_name is None or raw_name not in self._cfg.allowlist:
            return {"error": "blocked_by_policy", "tool": prefixed_name}

        cid = str(call_id) if call_id else f"call-{self._next_id()}"
        if self.is_cancelled(cid):
            return {"error": "cancelled", "call_id": cid}

        self._loop = asyncio.get_running_loop()
        timeout_s = self._timeout_for(raw_name)
        is_readonly = self._tool_readonly.get(raw_name, False)

        async def _interim_watcher() -> None:
            try:
                await asyncio.sleep(self._cfg.interim_notice_delay_s)
                if on_interim is not None and not self.is_cancelled(cid):
                    on_interim(raw_name)
            except asyncio.CancelledError:
                return

        async def _run_rpc() -> dict[str, Any]:
            return await self._rpc(
                "tools/call",
                {"name": raw_name, "arguments": dict(arguments or {})},
                timeout_s=timeout_s,
                allow_retry=is_readonly,
            )

        rpc_task = asyncio.create_task(_run_rpc())
        self._inflight[cid] = rpc_task
        interim_task: asyncio.Task[None] | None = None
        if raw_name in self._cfg.non_blocking_tools and on_interim is not None:
            interim_task = asyncio.create_task(_interim_watcher())

        try:
            rpc_res = await asyncio.wait_for(rpc_task, timeout=timeout_s)
            if self.is_cancelled(cid):
                return {"error": "cancelled", "call_id": cid}
            return self._extract_tool_result(rpc_res)
        except asyncio.TimeoutError:
            if not rpc_task.done():
                rpc_task.cancel()
            return {
                "error": "timeout",
                "message": f"Tool '{raw_name}' timed out after {timeout_s:.0f}s.",
            }
        except asyncio.CancelledError:
            if not rpc_task.done():
                rpc_task.cancel()
            return {"error": "cancelled", "call_id": cid}
        except Exception as exc:
            return {"error": "bridge_error", "message": str(exc)}
        finally:
            self._inflight.pop(cid, None)
            if interim_task is not None and not interim_task.done():
                interim_task.cancel()

    def call_tool_sync(
        self,
        prefixed_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        call_id: str | None = None,
    ) -> str:
        """Synchronous bridge entry point for worker threads / PipelineEngine fallback."""
        raw_chk = self._strip_prefix(prefixed_name)
        if raw_chk is not None and raw_chk in self._cfg.tv_paper_gated_tools and not self._tv_paper_armed:
            return json.dumps({
                "error": "tv_paper_controls_off",
                "message": "TV Paper Controls are OFF. Enable TV PAPER in the Control Panel or Orb menu first.",
            })
        if not self.is_allowed(prefixed_name):
            return json.dumps({"error": "blocked_by_policy", "tool": prefixed_name})

        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is not loop:
                raw_name = self._strip_prefix(prefixed_name) or ""
                fut = asyncio.run_coroutine_threadsafe(
                    self.call_tool(prefixed_name, arguments, call_id=call_id),
                    loop,
                )
                res = fut.result(timeout=self._timeout_for(raw_name) + 5.0)
                if isinstance(res, dict):
                    res = {k: v for k, v in res.items() if k != "_images"}
                return json.dumps(res, ensure_ascii=False)

        async def _oneshot() -> dict[str, Any]:
            try:
                return await self.call_tool(prefixed_name, arguments, call_id=call_id)
            finally:
                await self.close()

        res = asyncio.run(_oneshot())
        if isinstance(res, dict):
            res = {k: v for k, v in res.items() if k != "_images"}
        return json.dumps(res, ensure_ascii=False)

    async def close(self) -> None:
        for cid, task in list(self._inflight.items()):
            if not task.done():
                task.cancel()
        self._inflight.clear()
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._session_id = None
        self._initialized = False
