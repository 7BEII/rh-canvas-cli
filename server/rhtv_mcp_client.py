from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlparse
from uuid import uuid4

import requests

OFFICIAL_NODE = r"C:\Users\GL\.runninghub-canvas\runtimes\node-v24.22.1-win-x64\node.exe"
OFFICIAL_MCP_SCRIPT = r"C:\Users\GL\.runninghub-canvas\bin\rhtv-plugin-mcp.mjs"
EXPECTED_VIKING_USER_ID = "1909412049862942722"
DEFAULT_BRIDGE_URL = ""


def resolve_mcp_runtime() -> tuple[str | None, str | None, list[str]]:
    """Cross-platform discovery for (node_bin, mcp_script, checked_paths)."""
    home = Path.home()
    rh_home = home / ".runninghub-canvas"
    checked: list[str] = []

    script_candidates: list[Path] = []
    env_script = os.environ.get("RHTV_MCP_SCRIPT", "").strip()
    if env_script:
        script_candidates.append(Path(env_script).expanduser())
    script_candidates.append(rh_home / "bin" / "rhtv-plugin-mcp.mjs")
    if os.name == "nt":
        script_candidates.append(Path(OFFICIAL_MCP_SCRIPT))

    mcp_script: str | None = None
    for p in script_candidates:
        checked.append(str(p))
        if p.exists():
            mcp_script = str(p)
            break

    node_candidates: list[Path] = []
    env_node = os.environ.get("RHTV_MCP_NODE", "").strip()
    if env_node:
        node_candidates.append(Path(env_node).expanduser())
    runtimes_dir = rh_home / "runtimes"
    if runtimes_dir.exists():
        for child in sorted(runtimes_dir.iterdir(), reverse=True):
            if not child.is_dir():
                continue
            for rel in ("node.exe", "bin/node", "node"):
                cand = child / rel
                if cand.exists():
                    node_candidates.append(cand)
    which_node = shutil.which("node")
    if which_node:
        node_candidates.append(Path(which_node))
    if os.name == "nt":
        node_candidates.append(Path(OFFICIAL_NODE))

    node_bin: str | None = None
    for p in node_candidates:
        if p.exists():
            node_bin = str(p)
            break

    return node_bin, mcp_script, checked

SUCCESS_STATUSES = {"SUCCESS", "SUCCEEDED", "FINISHED", "COMPLETED", "DONE"}
FAILED_STATUSES = {"FAILED", "ERROR", "CANCELED", "CANCELLED", "TIMEOUT"}


def extract_rhtv_canvas_id(raw: str) -> str:
    """Extract a RunningHub canvas_id from a raw ID string or a RunningHub canvas URL."""
    text = str(raw or "").strip()
    if not text:
        return ""
    if "://" in text or text.startswith("www.") or "/" in text or "?" in text:
        candidate_url = text if "://" in text else f"https://{text.lstrip('/')}"
        try:
            parsed = urlparse(candidate_url)
            qs = parse_qs(parsed.query or "")
            for key in ("canvasId", "canvas_id", "projectUuid", "projectId", "project_id", "workflowId", "id"):
                vals = qs.get(key)
                if vals and str(vals[0]).strip():
                    return str(vals[0]).strip()
            segments = [unquote(seg).strip() for seg in (parsed.path or "").split("/") if seg.strip()]
            markers = {"canvas", "ai-canvas", "project", "projects", "workflow", "workflows", "editor", "rhtv"}
            for idx, seg in enumerate(segments):
                if seg.lower() in markers and idx + 1 < len(segments):
                    nxt = segments[idx + 1]
                    if re.fullmatch(r"[A-Za-z0-9_-]{6,128}", nxt):
                        return nxt
            for seg in reversed(segments):
                if re.fullmatch(r"[A-Za-z0-9_-]{8,128}", seg) and any(ch.isdigit() for ch in seg):
                    return seg
        except Exception:
            pass
    if re.fullmatch(r"[A-Za-z0-9_-]{6,128}", text):
        return text
    return ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def uuidv7() -> str:
    """Generate an RFC 9562 UUIDv7 string."""
    now_ms = int(time.time() * 1000)
    rand = bytearray(secrets.token_bytes(16))
    rand[0] = (now_ms >> 40) & 0xFF
    rand[1] = (now_ms >> 32) & 0xFF
    rand[2] = (now_ms >> 24) & 0xFF
    rand[3] = (now_ms >> 16) & 0xFF
    rand[4] = (now_ms >> 8) & 0xFF
    rand[5] = now_ms & 0xFF
    rand[6] = (rand[6] & 0x0F) | 0x70
    rand[8] = (rand[8] & 0x3F) | 0x80
    h = rand.hex()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def map_rhtv_model_to_api(model_code: str, node_type: str) -> str:
    """Map an RHTV online canvas modelCode to its corresponding RunningHub OpenAPI v2 model id."""
    mc = str(model_code or "").strip().lower()
    if node_type == "image":
        if "g-2.6" in mc or "2.6" in mc:
            return "rh:gpt-image-2.6-flare" if "flare" in mc else "rh:gpt-image-2.6-sunburst"
        if "g-2.5" in mc or "2.5" in mc:
            return "rh:gpt-image-2.5-flare" if "flare" in mc else "rh:gpt-image-2.5-sunburst"
        if "nb21" in mc:
            return "rh:nano-banana-2.1"
        if "g31-flash-lite" in mc or "lite" in mc:
            return "rh:nano-banana-2-lite"
        if "seedream-v5.5" in mc or "seedream-5.5" in mc:
            return "rh:seedream-5.5"
        if "seedream-v5-flash" in mc:
            return "rh:seedream-5-flash"
        if "seedream-v5-pro" in mc:
            return "rh:seedream-5-pro"
        return "rh:gpt-image-2.6-sunburst"

    if node_type == "video":
        if "wan-3.0-prime" in mc or "wan-3-prime" in mc:
            return "rh:wan-3.0-prime"
        if "wan-3.0" in mc or "wan-3" in mc:
            return "rh:wan-3.0-r2v"
        if "seedance-2.5-flash" in mc:
            return "rh:seedance-2.5-flash"
        if "seedance-2.5" in mc:
            return "rh:seedance-2.5"
        if "sparkvideo-2.0-fast" in mc or "sparkvideo-2.0-fas" in mc:
            return "rh:seedance-2.0-fast"
        if "sparkvideo-2.0-mini" in mc:
            return "seedance-2.0-mini"
        if "sparkvideo-2.0" in mc:
            return "rh:seedance-2.0"
        if "hailuo-h3" in mc or "minimax-h3" in mc:
            return "hailuo-h3"
        if "magi-2" in mc or "magi2" in mc:
            return "rh:magi-2"
        return "rh:wan-3.0-r2v"

    return ""


def compute_card_sync_hash(card: dict[str, Any]) -> str:
    """Compute a deterministic content fingerprint for detecting local edits vs synced RH state."""
    ctype = str(card.get("type") or "")
    results = card.get("results") or []
    active_idx = card.get("activeResultIndex")
    media_url = ""
    if isinstance(results, list) and results:
        idx = active_idx if isinstance(active_idx, int) and 0 <= active_idx < len(results) else len(results) - 1
        item = results[idx]
        if isinstance(item, dict):
            media_url = str(item.get("url") or item.get("path") or "")
    payload = {
        "type": ctype,
        "prompt": str(card.get("prompt") or card.get("text") or "").strip(),
        "aspect": str(card.get("aspect") or "").strip(),
        "resolution": str(card.get("resolution") or "").strip().lower(),
        "duration": card.get("duration"),
        "generateAudio": card.get("generateAudio"),
        "media_url": media_url if ctype == "source" else "",
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _unwrap_mcp_payload(parsed: Any) -> Any:
    if isinstance(parsed, dict) and "ok" in parsed and "data" in parsed:
        return parsed.get("data")
    return parsed


def _normalize_rhtv_node(raw: dict[str, Any]) -> dict[str, Any]:
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    raw_content = data.get("content")
    if isinstance(raw_content, list):
        content_arr = raw_content
    elif isinstance(raw_content, str) and raw_content:
        content_arr = [raw_content]
    else:
        content_arr = []
    outputs_arr = data.get("outputs") if isinstance(data.get("outputs"), list) else []
    media_urls: list[str] = []
    text_items: list[str] = []
    for c in content_arr:
        if isinstance(c, str):
            if c.startswith(("http://", "https://")):
                media_urls.append(c)
            elif c.strip():
                text_items.append(c)
    for o in outputs_arr:
        u = (o.get("url") or o.get("fileUrl") or o.get("cdnUrl")) if isinstance(o, dict) else (o if isinstance(o, str) else None)
        if isinstance(u, str) and u.startswith(("http://", "https://")) and u not in media_urls:
            media_urls.append(u)

    raw_type = str(raw.get("type") or raw.get("nativeType") or "unknown").lower()
    if raw_type.startswith("rh-"):
        raw_type = raw_type[3:]
    model_obj = data.get("model")
    if not isinstance(model_obj, dict) and data.get("modelCode"):
        model_obj = {"modelCode": data.get("modelCode"), "mode": None}

    return {
        "nodeKey": str(raw.get("nodeKey") or raw.get("id") or ""),
        "name": str(raw.get("name") or data.get("title") or raw.get("nodeKey") or raw.get("id") or "节点"),
        "type": raw_type,
        "position": data.get("position") or raw.get("position") or {"x": 0, "y": 0},
        "size": data.get("size") or {"width": 320, "height": 240},
        "model": model_obj if isinstance(model_obj, dict) else None,
        "status": str(data.get("status") or "idle"),
        "params": data.get("params") if isinstance(data.get("params"), dict) else {},
        "inputs": data.get("inputs") if isinstance(data.get("inputs"), list) else [],
        "outputs": outputs_arr,
        "mediaUrls": media_urls,
        "textItems": text_items,
    }


def _normalize_rhtv_edge(raw: dict[str, Any]) -> dict[str, Any]:
    return {
        "edgeKey": str(raw.get("edgeKey") or raw.get("id") or ""),
        "sourceNodeKey": str(raw.get("sourceNodeKey") or raw.get("source") or ""),
        "targetNodeKey": str(raw.get("targetNodeKey") or raw.get("target") or ""),
    }


def _extract_prompt_from_node(node: dict[str, Any]) -> str:
    params = node.get("params") or {}
    for key in ("prompt", "text", "description"):
        val = params.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    if node.get("textItems"):
        return "\n".join(node["textItems"]).strip()
    return ""


def _extract_aspect_resolution(node: dict[str, Any], ntype: str) -> tuple[str, str]:
    params = node.get("params") or {}
    wh_sel = params.get("__whSizeSelection") if isinstance(params.get("__whSizeSelection"), dict) else {}
    aspect = str(params.get("aspectRatio") or params.get("ratio") or wh_sel.get("ratio") or "").strip()
    if not aspect:
        aspect = "9:16" if ntype == "video" else "16:9"
    res = str(params.get("resolution") or wh_sel.get("resolution") or "").strip()
    if ntype == "video":
        res_low = res.lower()
        if res_low in {"480p", "720p", "1080p"}:
            res = res_low
        else:
            res = "720p"
    else:
        res_up = res.upper()
        if res_up in {"1K", "1.5K", "2K", "3K", "4K"}:
            res = res_up
        else:
            res = "2K"
    return aspect, res


def convert_rhtv_graph_to_snapshot(
    *,
    nodes: list[dict[str, Any]],
    edges: list[dict[str, Any]],
    existing_snapshot: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], dict[str, str]]:
    """
    Convert an RHTV online canvas graph into a rh-canvas-cli CanvasSnapshot.
    Returns (snapshot, node_key_to_card_id).
    Preserves custom API model override if an existing synced card matches the same nodeKey.
    """
    existing_by_rhtv_key: dict[str, dict[str, Any]] = {}
    existing_by_type_name: dict[tuple[str, str], dict[str, Any]] = {}
    existing_prompts_by_type: dict[str, list[str]] = {"image": [], "video": []}
    if isinstance(existing_snapshot, dict):
        ex_cards = (existing_snapshot.get("canvas") or {}).get("cards") or []
        for c in ex_cards:
            if isinstance(c, dict):
                rk = str(((c.get("rhtv") or {}).get("node_key")) or "").strip()
                if rk:
                    existing_by_rhtv_key[rk] = c
                ct = str(c.get("type") or "")
                cn = str(c.get("name") or "").strip()
                if ct and cn:
                    existing_by_type_name[(ct, cn)] = c
                pr = str(c.get("prompt") or "").strip()
                if ct in existing_prompts_by_type and pr:
                    existing_prompts_by_type[ct].append(pr)

    # Normalize coordinates into clean positive canvas coordinates
    if nodes:
        min_x = min(float((n.get("position") or {}).get("x") or 0) for n in nodes)
        min_y = min(float((n.get("position") or {}).get("y") or 0) for n in nodes)
    else:
        min_x, min_y = 0.0, 0.0

    # Compress oversized RHTV world coordinates slightly while keeping relative topology readable
    scale_x = 0.52
    scale_y = 0.52

    node_by_key: dict[str, dict[str, Any]] = {n["nodeKey"]: n for n in nodes if n.get("nodeKey")}
    key_to_card_id: dict[str, str] = {}
    for n in nodes:
        nk = n["nodeKey"]
        ex = existing_by_rhtv_key.get(nk)
        key_to_card_id[nk] = str(ex["id"]) if ex and ex.get("id") else f"rh-{nk}"

    cards: list[dict[str, Any]] = []
    for n in nodes:
        nk = n["nodeKey"]
        cid = key_to_card_id[nk]
        ex = existing_by_rhtv_key.get(nk)
        ntype = n["type"]
        model_code = str((n.get("model") or {}).get("modelCode") or "").strip()
        params = n.get("params") or {}
        media_urls = n.get("mediaUrls") or []
        pos = n.get("position") or {}
        x = round(80 + (float(pos.get("x") or 0) - min_x) * scale_x)
        y = round(80 + (float(pos.get("y") or 0) - min_y) * scale_y)

        # Build ordered upstream refs preserving exact @图片1/@视频1/@音频1 order
        ordered_sources: list[str] = []
        if n.get("inputs"):
            for inp in n["inputs"]:
                src = str(inp.get("sourceNodeKey") or "") if isinstance(inp, dict) else ""
                if src and src in node_by_key and src not in ordered_sources:
                    ordered_sources.append(src)
        for e in edges:
            if e["targetNodeKey"] == nk:
                src = e["sourceNodeKey"]
                if src in node_by_key and src not in ordered_sources:
                    ordered_sources.append(src)

        refs: list[dict[str, Any]] = []
        for src_key in ordered_sources:
            src_node = node_by_key[src_key]
            src_type = src_node["type"]
            kind = src_type if src_type in ("image", "video", "audio", "text") else "image"
            refs.append({
                "kind": kind,
                "from": key_to_card_id[src_key],
                "label": src_node["name"],
            })

        # Determine local card type and fields
        if model_code and ntype in ("image", "video"):
            card_type = ntype
            api_model = map_rhtv_model_to_api(model_code, ntype)
            # Keep user's explicit local API model override if it was customized away from default
            if ex and ex.get("model") and str(ex.get("rhtv", {}).get("model_code") or "") == model_code:
                api_model = str(ex["model"])
            aspect, resolution = _extract_aspect_resolution(n, ntype)
            raw_prompt = _extract_prompt_from_node(n)
            prompt_omitted_by_mcp = not bool(raw_prompt)
            prompt = raw_prompt
            if not prompt:
                # Preserve existing non-empty local prompt if RHTV MCP server omitted params.prompt (e.g. >2KB projection cap)
                fallback_card = ex or existing_by_type_name.get((card_type, n["name"].strip()))
                if fallback_card and str(fallback_card.get("prompt") or "").strip():
                    prompt = str(fallback_card["prompt"]).strip()
                elif len(existing_prompts_by_type.get(card_type) or []) == 1:
                    prompt = existing_prompts_by_type[card_type][0]
            results: list[dict[str, Any]] = []
            for idx_u, u in enumerate(media_urls):
                results.append({
                    "kind": ntype,
                    "label": f"RH 云端产物 #{idx_u + 1}",
                    "name": Path(urlparse(u).path).name or f"rhtv-{nk}.{('mp4' if ntype == 'video' else 'png')}",
                    "url": u,
                })
            card: dict[str, Any] = {
                "id": cid,
                "type": card_type,
                "name": n["name"],
                "x": x,
                "y": y,
                "width": 250 if card_type == "video" else 280,
                "height": 290 if card_type == "video" else 240,
                "selected": False,
                "prompt": prompt,
                "model": api_model,
                "aspect": aspect,
                "resolution": resolution,
                "refs": refs,
                "results": results,
                "activeResultIndex": len(results) - 1 if results else 0,
                "status": "done" if results else "idle",
                "error": "",
            }
            if card_type == "video":
                try:
                    dur_val = int(float(params.get("duration") or 15))
                except (TypeError, ValueError):
                    dur_val = 15
                card["duration"] = max(4, min(30, dur_val))
                has_refs = bool(refs)
                card["videoMode"] = "omni" if has_refs else "t2v"
                audio_flag = params.get("audio")
                if audio_flag is None:
                    audio_flag = params.get("generateAudio", True)
                card["generateAudio"] = bool(audio_flag)
                card["quality"] = "standard"
                card["batchCount"] = 1
                card["localMedia"] = []
        elif ntype == "text":
            txt = _extract_prompt_from_node(n)
            card = {
                "id": cid,
                "type": "prompt",
                "name": n["name"],
                "x": x,
                "y": y,
                "width": 260,
                "height": 180,
                "selected": False,
                "prompt": txt,
                "text": txt,
                "refs": refs,
                "results": [{"kind": "text", "label": "文本", "text": txt}] if txt else [],
                "activeResultIndex": 0,
                "status": "done" if txt else "idle",
                "error": "",
            }
        else:
            media_kind = ntype if ntype in ("image", "video", "audio") else "image"
            results = []
            for u in media_urls:
                results.append({
                    "kind": media_kind,
                    "label": n["name"],
                    "name": Path(urlparse(u).path).name or n["name"],
                    "url": u,
                })
            card = {
                "id": cid,
                "type": "source",
                "name": n["name"],
                "mediaKind": media_kind,
                "x": x,
                "y": y,
                "width": 176,
                "height": 112 if media_kind == "audio" else 200,
                "selected": False,
                "refs": [],
                "results": results,
                "activeResultIndex": 0,
                "status": "done" if results else "idle",
                "error": "",
            }

        card["rhtv"] = {
            "node_key": nk,
            "model_code": model_code,
            "remote_status": n["status"],
            "remote_media_url": media_urls[0] if media_urls else "",
            "prompt_omitted_by_mcp": bool(card.get("type") in ("image", "video") and not _extract_prompt_from_node(n)),
            "content_hash": compute_card_sync_hash(card),
        }
        cards.append(card)

    snapshot: dict[str, Any] = {
        "format": "rh-canvas",
        "version": 1,
        "exportedAt": _now_iso(),
        "schemaVersion": 1,
        "canvas": {
            "cards": cards,
            "seq": len(cards) + 1,
            "viewport": {"x": 40, "y": 40, "z": 0.72},
        },
    }
    return snapshot, key_to_card_id


class RhtvMcpClient:
    """
    RunningHub RHTV Canvas MCP client for rh-canvas-cli.

    Transport strategy (zero lock contention):
    1. If the local RHTV MCP studio bridge (default http://127.0.0.1:3789) is already running,
       forwards tools/call over HTTP so both apps share one official rhtv-plugin-mcp process
       and never collide on ~/.runninghub-canvas/locks/cn.lock.
    2. Otherwise, spawns and manages a single persistent stdio child process of the verified
       official rhtv-plugin-mcp.mjs entrypoint directly.
    """

    def __init__(self, bridge_url: str = DEFAULT_BRIDGE_URL) -> None:
        self.bridge_url = str(bridge_url or DEFAULT_BRIDGE_URL).strip().rstrip("/")
        self._lock = threading.RLock()
        self._proc: subprocess.Popen[str] | None = None
        self._next_id = 1
        self._initialized = False

    def _bridge_is_alive(self) -> bool:
        if not self.bridge_url:
            return False
        try:
            resp = requests.get(f"{self.bridge_url}/api/mcp/logs", timeout=1.5)
            return resp.ok
        except Exception:
            return False

    def _call_via_bridge(self, tool: str, arguments: dict[str, Any], timeout_sec: float) -> dict[str, Any]:
        resp = requests.post(
            f"{self.bridge_url}/api/mcp/call",
            json={"tool": tool, "arguments": arguments},
            timeout=timeout_sec,
        )
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"RHTV MCP 桥接响应异常 (HTTP {resp.status_code})") from exc
        if not resp.ok:
            raise RuntimeError(payload.get("error") or f"RHTV MCP 桥接请求失败 (HTTP {resp.status_code})")
        parsed = payload.get("data")
        is_err = bool(payload.get("isError")) or (isinstance(parsed, dict) and parsed.get("ok") is False)
        return {"is_error": is_err, "parsed": parsed, "transport": "bridge"}

    def _ensure_stdio_started(self) -> None:
        if self._proc is not None and self._proc.poll() is None and self._initialized:
            return
        self._close_stdio()
        node_bin, mcp_script, checked = resolve_mcp_runtime()
        if not node_bin or not mcp_script:
            raise RuntimeError(
                f"未找到官方 RHTV MCP 运行时（HOME={Path.home()}，已检查：{', '.join(checked)}；node={node_bin or '未找到'}）。"
                f"请确认运行后端的用户已安装 ~/.runninghub-canvas/bin/rhtv-plugin-mcp.mjs，或通过环境变量配置 RHTV_MCP_SCRIPT / RHTV_MCP_NODE。"
            )
        env = os.environ.copy()
        for k in ("NODE_OPTIONS", "NODE_PATH", "NODE_DEBUG", "NODE_DEBUG_NATIVE"):
            env[k] = ""
        kwargs: dict[str, Any] = {
            "stdin": subprocess.PIPE,
            "stdout": subprocess.PIPE,
            "stderr": subprocess.DEVNULL,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "env": env,
            "bufsize": 1,
        }
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
        self._proc = subprocess.Popen([node_bin, mcp_script], **kwargs)
        self._initialized = False
        self._send_stdio_rpc(
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "rh-canvas-cli", "version": "1.0.0"},
            },
            timeout_sec=25.0,
        )
        self._send_stdio_notify("notifications/initialized")
        self._initialized = True

    def _close_stdio(self) -> None:
        if self._proc is not None:
            try:
                self._proc.terminate()
            except Exception:
                pass
            self._proc = None
        self._initialized = False

    def _send_stdio_notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        if self._proc is None or self._proc.stdin is None:
            return
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self._proc.stdin.write(json.dumps(msg, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

    def _send_stdio_rpc(self, method: str, params: dict[str, Any], timeout_sec: float = 120.0) -> Any:
        if self._proc is None or self._proc.stdin is None or self._proc.stdout is None:
            raise RuntimeError("RHTV MCP stdio 进程未启动")
        req_id = self._next_id
        self._next_id += 1
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        self._proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        self._proc.stdin.flush()

        result_box: dict[str, Any] = {}
        err_box: list[Exception] = []

        def _reader() -> None:
            assert self._proc is not None and self._proc.stdout is not None
            try:
                while True:
                    line = self._proc.stdout.readline()
                    if not line:
                        err_box.append(RuntimeError("RHTV MCP 进程意外退出"))
                        return
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        msg = json.loads(text)
                    except Exception:
                        continue
                    if msg.get("id") == req_id:
                        if "error" in msg and msg["error"]:
                            e = msg["error"]
                            err_box.append(RuntimeError(e.get("message") if isinstance(e, dict) else str(e)))
                        else:
                            result_box["result"] = msg.get("result")
                        return
            except Exception as exc:
                err_box.append(exc)

        t = threading.Thread(target=_reader, daemon=True)
        t.start()
        t.join(timeout=timeout_sec)
        if t.is_alive():
            raise TimeoutError(f"RHTV MCP 调用超时 ({method}, {int(timeout_sec)}s)")
        if err_box:
            raise err_box[0]
        return result_box.get("result")

    def call_tool(self, tool: str, arguments: dict[str, Any] | None = None, timeout_sec: float = 120.0) -> dict[str, Any]:
        args = arguments or {}
        with self._lock:
            if self._bridge_is_alive():
                return self._call_via_bridge(tool, args, timeout_sec)
            self._ensure_stdio_started()
            res = self._send_stdio_rpc("tools/call", {"name": tool, "arguments": args}, timeout_sec=timeout_sec)
            text = ""
            for item in (res or {}).get("content") or []:
                if isinstance(item, dict) and item.get("type") == "text":
                    text = str(item.get("text") or "")
                    break
            try:
                parsed = json.loads(text) if text else res
            except Exception:
                parsed = {"rawText": text, "rawResult": res}
            is_err = bool((res or {}).get("isError")) or (isinstance(parsed, dict) and parsed.get("ok") is False)
            return {"is_error": is_err, "parsed": parsed, "transport": "stdio"}

    def _error_msg(self, res: dict[str, Any], default_msg: str) -> str:
        parsed = res.get("parsed")
        if isinstance(parsed, dict):
            err = parsed.get("error")
            if isinstance(err, dict):
                code = err.get("code") or ""
                msg = err.get("message") or ""
                if code and msg:
                    return f"[{code}] {msg}"
                if code or msg:
                    return str(code or msg)
            if parsed.get("errorMessage"):
                return str(parsed["errorMessage"])
        return default_msg

    # ------------------------------------------------------------ Account / Health

    def get_account(self) -> dict[str, Any]:
        node_bin, mcp_script, _ = resolve_mcp_runtime()
        runtime_ready = bool(node_bin and mcp_script) or self._bridge_is_alive()
        if not runtime_ready:
            return {
                "success": True,
                "runtime_ready": False,
                "logged_in": False,
                "user_id": "",
                "site": "cn",
                "message": "当前服务端未安装官方 RHTV MCP 运行时（~/.runninghub-canvas/bin/rhtv-plugin-mcp.mjs）",
            }
        res = self.call_tool("canvas_account", {}, timeout_sec=20.0)
        if res["is_error"]:
            return {
                "success": True,
                "runtime_ready": True,
                "logged_in": False,
                "user_id": "",
                "site": "cn",
                "message": self._error_msg(res, "尚未登录 RunningHub 账号"),
            }
        data = _unwrap_mcp_payload(res["parsed"]) or {}
        actor = data.get("actor") if isinstance(data, dict) else {}
        uid = str((actor or {}).get("userId") or "")
        site = str(data.get("site") or "cn")
        return {
            "success": True,
            "runtime_ready": True,
            "logged_in": bool(uid),
            "transport": res["transport"],
            "user_id": uid,
            "site": site,
            "account": data,
            "message": f"已登录 RunningHub（UID: {uid} · 站点 {site}）" if uid else "尚未登录 RunningHub 账号",
        }

    def start_auth(self, *, force_switch: bool = False) -> dict[str, Any]:
        if force_switch:
            try:
                self.logout()
            except Exception:
                pass
        res = self.call_tool("canvas_auth_start", {}, timeout_sec=25.0)
        if res["is_error"]:
            msg = self._error_msg(res, "发起授权失败")
            if "LOGOUT_REQUIRED" in msg.upper() or "已有授权" in msg:
                self.logout()
                res = self.call_tool("canvas_auth_start", {}, timeout_sec=25.0)
        if res["is_error"]:
            raise RuntimeError(self._error_msg(res, "发起 RunningHub 授权失败"))
        data = _unwrap_mcp_payload(res["parsed"]) or {}
        auth_id = str(data.get("authorizationId") or data.get("authorization_id") or "").strip()
        uri = str(
            data.get("verificationUriComplete")
            or data.get("verificationUri")
            or data.get("authorizationUrl")
            or data.get("url")
            or ""
        ).strip()
        interval_sec = int(data.get("intervalSeconds") or data.get("interval") or 3)
        return {
            "success": True,
            "authorization_id": auth_id,
            "verification_uri": uri,
            "interval_sec": max(3, interval_sec),
            "expires_at": data.get("expiresAt"),
            "raw": data,
        }

    def check_auth_status(self, authorization_id: str) -> dict[str, Any]:
        aid = str(authorization_id or "").strip()
        if not aid:
            raise ValueError("缺少 authorization_id")
        res = self.call_tool("canvas_auth_status", {"authorizationId": aid}, timeout_sec=20.0)
        if res["is_error"]:
            raise RuntimeError(self._error_msg(res, "查询授权状态失败"))
        data = _unwrap_mcp_payload(res["parsed"]) or {}
        raw_status = str(data.get("status") or data.get("state") or "PENDING").upper()
        approved = raw_status in ("APPROVED", "AUTHORIZED", "SUCCEEDED", "SUCCESS", "COMPLETED", "DONE")
        expired = raw_status in ("EXPIRED", "TIMEOUT", "DENIED", "REJECTED", "CANCELED", "CANCELLED", "FAILED")
        account_info: dict[str, Any] | None = None
        if approved:
            try:
                account_info = self.get_account()
            except Exception:
                account_info = None
        return {
            "success": True,
            "status": "APPROVED" if approved else ("EXPIRED" if expired else "PENDING"),
            "raw_status": raw_status,
            "account": account_info,
            "raw": data,
        }

    def logout(self) -> dict[str, Any]:
        res = self.call_tool("canvas_logout", {}, timeout_sec=20.0)
        self._close_stdio()
        if res["is_error"]:
            msg = self._error_msg(res, "")
            if "AUTH_REQUIRED" not in msg.upper() and "未登录" not in msg:
                raise RuntimeError(f"退出登录失败：{msg}")
        return {"success": True, "logged_in": False, "message": "已退出 RunningHub 登录"}

    def test_connection(self) -> dict[str, Any]:
        res = self.call_tool("canvas_account", {}, timeout_sec=20.0)
        if res["is_error"]:
            raise RuntimeError(f"RHTV MCP 未登录或会话失效：{self._error_msg(res, '请先点击登录 RunningHub 账号')}")
        data = _unwrap_mcp_payload(res["parsed"]) or {}
        actor = data.get("actor") if isinstance(data, dict) else {}
        uid = str((actor or {}).get("userId") or "")
        site = str(data.get("site") or "cn")
        return {
            "success": True,
            "transport": res["transport"],
            "user_id": uid,
            "site": site,
            "account": data,
            "message": f"RHTV MCP 已就绪（UID: {uid} · 站点 {site} · 直连 {res['transport']}）",
        }

    # ------------------------------------------------------------ List & Fetch Graphs

    def list_remote_canvases(self, *, space: str = "personal", team_id: str | None = None) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        page = 1
        while page <= 20:
            args: dict[str, Any] = {
                "space": space,
                "page": page,
                "size": 50,
                "querySortBy": "UPDATE_TIME",
                "querySortOrder": "DESC",
            }
            if space == "team" and team_id:
                args["teamId"] = str(team_id)
            res = self.call_tool("canvas_project_list", args, timeout_sec=30.0)
            if res["is_error"]:
                raise RuntimeError(f"获取 RH 画布列表失败：{self._error_msg(res, '未知错误')}")
            data = _unwrap_mcp_payload(res["parsed"]) or {}
            items = data.get("projectMetaList") or data.get("items") or []
            all_items.extend(items)
            pagination = data.get("pagination") or {}
            next_page = pagination.get("nextPage")
            if not next_page or not items:
                break
            page = int(next_page)
        return all_items

    def fetch_remote_graph(self, canvas_id: str) -> dict[str, Any]:
        cid = str(canvas_id).strip()
        n_res = self.call_tool(
            "canvas_node_list",
            {
                "canvasId": cid,
                "input": {
                    "entity": "node",
                    "include": ["params", "inputs", "outputs", "content"],
                    "limit": 200,
                },
            },
            timeout_sec=45.0,
        )
        if n_res["is_error"]:
            raise RuntimeError(f"读取 RH 画布节点失败 ({cid})：{self._error_msg(n_res, '读取失败')}")
        e_res = self.call_tool(
            "canvas_edge_list",
            {
                "canvasId": cid,
                "input": {"entity": "edge", "limit": 500},
            },
            timeout_sec=45.0,
        )
        if e_res["is_error"]:
            raise RuntimeError(f"读取 RH 画布连线失败 ({cid})：{self._error_msg(e_res, '读取失败')}")

        n_data = _unwrap_mcp_payload(n_res["parsed"]) or {}
        e_data = _unwrap_mcp_payload(e_res["parsed"]) or {}
        raw_nodes = n_data.get("items") or n_data.get("nodes") or []
        raw_edges = e_data.get("items") or e_data.get("edges") or []
        return {
            "canvas_id": cid,
            "view_version": n_data.get("viewVersion") or e_data.get("viewVersion") or "",
            "nodes": [_normalize_rhtv_node(n) for n in raw_nodes if isinstance(n, dict)],
            "edges": [_normalize_rhtv_edge(e) for e in raw_edges if isinstance(e, dict)],
        }

    # ------------------------------------------------------------ Pull Sync (RH -> Local)

    def pull_single_canvas(
        self,
        *,
        canvas_id: str,
        project_store: Any,
        meta: dict[str, Any] | None = None,
        target_project_id: str | None = None,
        default_stage: str = "test",
        match_stage: str | None = None,
        preserve_local_meta: bool = False,
    ) -> dict[str, Any]:
        cid = extract_rhtv_canvas_id(canvas_id) or str(canvas_id).strip()
        if not cid:
            raise ValueError("请提供有效的 RunningHub 画布 ID 或画布 URL")
        graph = self.fetch_remote_graph(cid)
        raw_meta_name = str((meta or {}).get("name") or "").strip()
        canvas_name = raw_meta_name or f"RH画布-{cid}"
        raw_cover = str((meta or {}).get("thumbnail") or (meta or {}).get("coverUrl") or "").strip()
        cover = "" if ("default_cover.png" in raw_cover.lower() or "/default/" in raw_cover.lower()) else raw_cover
        remote_updated = (meta or {}).get("updatedTime")
        remote_order = (meta or {}).get("_remote_order")
        remote_updated_iso: str | None = None
        if remote_updated not in (None, ""):
            try:
                ts_num = float(remote_updated)
                if ts_num > 1e12:
                    ts_num /= 1000.0
                remote_updated_iso = datetime.fromtimestamp(ts_num, tz=timezone.utc).isoformat()
            except Exception:
                remote_updated_iso = None

        existing = None
        matched_by = "none"
        search_stage = match_stage or default_stage
        if target_project_id:
            try:
                existing = project_store.get(target_project_id)
                matched_by = "target_project_id"
            except Exception:
                existing = None
        if existing is None:
            existing = project_store.find_by_rhtv_canvas_id(cid, stage=search_stage)
            if existing is not None:
                matched_by = "canvas_id"
        if existing is None and raw_meta_name:
            existing = project_store.find_by_exact_name(raw_meta_name, skip_bound_other_cid=cid, stage=search_stage)
            if existing is not None:
                matched_by = "exact_name"
        if existing is None and raw_meta_name and hasattr(project_store, "find_by_normalized_name"):
            existing = project_store.find_by_normalized_name(
                raw_meta_name,
                skip_bound=True,
                skip_bound_other_cid=cid,
                stage=search_stage,
            )
            if existing is not None:
                matched_by = "normalized_name"

        snapshot, node_map = convert_rhtv_graph_to_snapshot(
            nodes=graph["nodes"],
            edges=graph["edges"],
            existing_snapshot=existing.get("snapshot") if existing else None,
        )

        old_binding = (existing.get("rhtv_binding") if isinstance(existing, dict) else None) or {}
        if not isinstance(old_binding, dict):
            old_binding = {}

        binding = {
            "canvas_id": cid,
            "canvas_name": raw_meta_name or old_binding.get("canvas_name") or (existing.get("name") if existing else canvas_name),
            "space": "personal",
            "remote_view_version": graph["view_version"],
            "remote_updated_at": str(remote_updated or old_binding.get("remote_updated_at") or ""),
            "remote_order": remote_order if isinstance(remote_order, int) else old_binding.get("remote_order"),
            "local_synced_at": _now_iso(),
            "sync_status": "synced",
            "node_count": len(graph["nodes"]),
            "edge_count": len(graph["edges"]),
            "node_map": node_map,
        }

        if existing is not None:
            existing_name = str(existing.get("name") or "").strip()
            prev_remote_name = str(old_binding.get("canvas_name") or "").strip()
            has_custom_local_name = bool(
                existing_name
                and existing_name != "未命名画布"
                and (
                    preserve_local_meta
                    or matched_by == "target_project_id"
                    or (prev_remote_name and existing_name != prev_remote_name)
                )
            )
            final_name = existing_name if has_custom_local_name else (raw_meta_name or existing_name or canvas_name)
            # Preserve existing custom cover when present; only fill remote cover if local has none
            final_cover = existing.get("cover") or cover
            record = project_store.update(
                existing["id"],
                name=final_name,
                snapshot=snapshot,
                cover=final_cover if final_cover else None,
                rhtv_binding=binding,
                updated_at=remote_updated_iso if not preserve_local_meta else None,
            )
            action = "updated"
        else:
            record = project_store.create(
                name=canvas_name,
                snapshot=snapshot,
                stage=default_stage,
                cover=cover,
                rhtv_binding=binding,
                updated_at=remote_updated_iso,
            )
            action = "created"

        return {
            "action": action,
            "matched_by": matched_by,
            "project_id": record["id"],
            "canvas_id": cid,
            "name": record["name"],
            "stage": record.get("stage", default_stage),
            "node_count": len(graph["nodes"]),
            "edge_count": len(graph["edges"]),
            "project": record,
        }

    def pull_all_canvases(
        self,
        project_store: Any,
        *,
        default_stage: str = "test",
        skip_untitled: bool = True,
        max_nodes: int = 120,
    ) -> dict[str, Any]:
        remote_items = self.list_remote_canvases(space="personal")
        created: list[dict[str, Any]] = []
        updated: list[dict[str, Any]] = []
        skipped: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []

        for idx, item in enumerate(remote_items):
            cid = str(item.get("id") or item.get("projectUuid") or item.get("uuid") or "").strip()
            name = str(item.get("name") or "").strip()
            ncount = int(item.get("nodesCount") or 0)
            if not cid:
                continue
            if skip_untitled and (name.lower() == "untitled" or name == "未命名项目") and ncount <= 4:
                skipped.append({"canvas_id": cid, "name": name or "未命名", "reason": "临时/空画布"})
                continue
            if max_nodes > 0 and ncount > max_nodes:
                skipped.append({"canvas_id": cid, "name": name, "reason": f"节点数 {ncount} 超过单次同步上限 {max_nodes}"})
                continue

            try:
                res = self.pull_single_canvas(
                    canvas_id=cid,
                    project_store=project_store,
                    meta={**item, "_remote_order": idx},
                    default_stage=default_stage,
                    match_stage=default_stage,
                )
                brief = {
                    "project_id": res["project_id"],
                    "canvas_id": cid,
                    "name": res["name"],
                    "stage": res["stage"],
                    "node_count": res["node_count"],
                }
                if res["action"] == "created":
                    created.append(brief)
                else:
                    updated.append(brief)
            except Exception as exc:
                errors.append({"canvas_id": cid, "name": name, "error": str(exc)})

        return {
            "success": True,
            "remote_total": len(remote_items),
            "created_count": len(created),
            "updated_count": len(updated),
            "skipped_count": len(skipped),
            "error_count": len(errors),
            "created": created,
            "updated": updated,
            "skipped": skipped,
            "errors": errors,
        }

    # ------------------------------------------------------------ Push Sync (Local -> RH)

    def _resolve_local_file_path(self, card: dict[str, Any], data_root: Path) -> Path | None:
        results = card.get("results") or []
        if not isinstance(results, list) or not results:
            return None
        idx = card.get("activeResultIndex")
        item = results[idx] if isinstance(idx, int) and 0 <= idx < len(results) else results[-1]
        if not isinstance(item, dict):
            return None
        raw_path = str(item.get("path") or "").strip()
        if raw_path:
            p = Path(raw_path)
            if p.exists() and p.is_file():
                return p
        url = str(item.get("url") or "").strip()
        if url.startswith("/api/assets/input/"):
            fname = unquote(url.removeprefix("/api/assets/input/"))
            cand = data_root / "assets" / fname
            if cand.exists() and cand.is_file():
                return cand
        if url.startswith("/api/outputs/"):
            rel = unquote(url.removeprefix("/api/outputs/"))
            cand = data_root / "outputs" / rel
            if cand.exists() and cand.is_file():
                return cand
        return None

    def _upload_and_replace_node_media(
        self,
        canvas_id: str,
        target_node_key: str,
        local_path: Path,
        media_kind: str,
        graph_before: dict[str, Any],
    ) -> dict[str, Any]:
        target_node = next((n for n in graph_before["nodes"] if n["nodeKey"] == target_node_key), None)
        pos = (target_node or {}).get("position") or {"x": 0, "y": 0}
        size = (target_node or {}).get("size") or {"width": 320, "height": 400}

        existing_names = {
            str(n.get("name") or "").strip()
            for n in (graph_before.get("nodes") or [])
            if isinstance(n, dict)
        }
        stem = re.sub(r"[^\w\-. \u4e00-\u9fff]+", "_", local_path.stem).strip("._ ")[:28] or "media"
        suffix = local_path.suffix[:10]
        upload_name = f"sync_{stem}_{int(time.time()) % 100000:05d}_{uuid4().hex[:4]}{suffix}"
        while upload_name in existing_names:
            upload_name = f"sync_{stem}_{uuid4().hex[:8]}{suffix}"

        op_id = uuidv7()
        u_res = self.call_tool(
            "canvas_media_upload",
            {
                "canvasId": canvas_id,
                "path": str(local_path.resolve()),
                "name": upload_name,
                "type": media_kind if media_kind in ("image", "video", "audio") else "image",
                "position": {
                    "x": round(float(pos.get("x") or 0)),
                    "y": round(float(pos.get("y") or 0) + float(size.get("height") or 400) + 60),
                },
                "operationId": op_id,
            },
            timeout_sec=180.0,
        )
        if u_res["is_error"]:
            raise RuntimeError(
                f"上传替换素材失败 · 文件「{local_path.name}」→ 目标节点 {target_node_key}\n"
                f"失败原文：{self._error_msg(u_res, '上传失败')}"
            )
        u_data = _unwrap_mcp_payload(u_res["parsed"]) or {}
        upload_id = u_data.get("uploadId") or (u_data.get("upload") or {}).get("uploadId") or (u_data.get("media") or {}).get("uploadId")
        new_node_key = u_data.get("newNodeKey") or u_data.get("nodeKey") or (u_data.get("node") or {}).get("nodeKey")

        if upload_id:
            cmd_id = uuidv7()
            upd = self.call_tool(
                "canvas_node_update",
                {
                    "canvasId": canvas_id,
                    "commandId": cmd_id,
                    "input": {
                        "selector": {"id": target_node_key},
                        "properties": {"uploadId": upload_id},
                    },
                },
                timeout_sec=45.0,
            )
            if not upd["is_error"]:
                return {"strategy": "in_place_uploadId", "active_node_key": target_node_key, "command_id": cmd_id}

        if not new_node_key:
            raise RuntimeError("上传完成但未返回 uploadId 或 newNodeKey，无法替换线上素材节点")

        # Fallback strategy: rewire downstream nodes preserving exact @图片N / @视频N input order
        downstream_targets = list(
            dict.fromkeys(e["targetNodeKey"] for e in graph_before["edges"] if e["sourceNodeKey"] == target_node_key)
        )
        for dst_key in downstream_targets:
            dst_node = next((n for n in graph_before["nodes"] if n["nodeKey"] == dst_key), None)
            if dst_node and dst_node.get("inputs"):
                current_sources = [str(inp.get("sourceNodeKey") or "") for inp in dst_node["inputs"] if isinstance(inp, dict)]
            else:
                current_sources = [e["sourceNodeKey"] for e in graph_before["edges"] if e["targetNodeKey"] == dst_key]
            replaced = [new_node_key if s == target_node_key else s for s in current_sources if s]
            cmd_id = uuidv7()
            rew = self.call_tool(
                "canvas_node_update",
                {
                    "canvasId": canvas_id,
                    "commandId": cmd_id,
                    "input": {
                        "selector": {"id": dst_key},
                        "inputs": {"replace": [{"id": s} for s in replaced]},
                    },
                },
                timeout_sec=45.0,
            )
            if rew["is_error"]:
                raise RuntimeError(f"重连线上节点 {dst_key} 失败：{self._error_msg(rew, '重连失败')}")
        return {"strategy": "rewire_downstream", "active_node_key": new_node_key}

    def push_canvas_changes(
        self,
        *,
        record: dict[str, Any],
        project_store: Any,
        data_root: Path,
        auto_before_run: bool = False,
    ) -> dict[str, Any]:
        binding = record.get("rhtv_binding")
        if not isinstance(binding, dict) or not binding.get("canvas_id"):
            raise ValueError("该画布尚未绑定 RunningHub 线上画布，请先从 RH 拉取或绑定后再推送")
        canvas_id = str(binding["canvas_id"]).strip()
        snapshot = record.get("snapshot") or {}
        cards = (snapshot.get("canvas") or {}).get("cards") or []

        graph_before = self.fetch_remote_graph(canvas_id)
        remote_node_map = {n["nodeKey"]: n for n in graph_before["nodes"]}

        pushed_actions: list[dict[str, Any]] = []
        for card in cards:
            if not isinstance(card, dict):
                continue
            rhtv = card.get("rhtv")
            if not isinstance(rhtv, dict) or not rhtv.get("node_key"):
                continue
            cur_hash = compute_card_sync_hash(card)
            if cur_hash == rhtv.get("content_hash"):
                continue

            nk = str(rhtv["node_key"])
            if nk not in remote_node_map:
                continue

            ctype = str(card.get("type") or "")
            if ctype == "source":
                local_file = self._resolve_local_file_path(card, data_root)
                if local_file is not None:
                    rep = self._upload_and_replace_node_media(
                        canvas_id,
                        nk,
                        local_file,
                        str(card.get("mediaKind") or "image"),
                        graph_before,
                    )
                    rhtv["node_key"] = rep["active_node_key"]
                    rhtv["content_hash"] = cur_hash
                    pushed_actions.append({"card_id": card["id"], "node_key": rep["active_node_key"], "action": "media_replace"})
                    graph_before = self.fetch_remote_graph(canvas_id)
                    remote_node_map = {n["nodeKey"]: n for n in graph_before["nodes"]}
            elif ctype in ("image", "video"):
                r_node = remote_node_map[nk]
                if auto_before_run and (rhtv.get("prompt_omitted_by_mcp") or not _extract_prompt_from_node(r_node)):
                    # Prompt was omitted by RH MCP server on pull (>2KB cap) and pasted locally for API fallback;
                    # RH online already holds the native full prompt, so don't overwrite it during auto-push.
                    continue
                # Read-before-write: fetch real model schema before updating params
                r_model = r_node.get("model") if isinstance(r_node.get("model"), dict) else {}
                model_code = str(r_model.get("modelCode") or rhtv.get("model_code") or "").strip()
                model_mode = str(r_model.get("mode") or "").strip()
                mc_low = model_code.lower()
                if mc_low.startswith("image-image-"):
                    model_mode = "image-image"
                elif mc_low.startswith("text-image-"):
                    model_mode = "text-image"
                elif mc_low.startswith("multimodal-"):
                    model_mode = "multimodal-video"
                elif mc_low.startswith("text-video-"):
                    model_mode = "text-video"
                elif mc_low.startswith("image-video-"):
                    model_mode = "image-video"

                allowed_props: set[str] = set()
                if model_code:
                    m_res = self.call_tool("canvas_model_get", {"selector": model_code}, timeout_sec=25.0)
                    if not m_res["is_error"]:
                        m_data = _unwrap_mcp_payload(m_res["parsed"]) or {}
                        if not model_mode and isinstance(m_data, dict) and m_data.get("mode"):
                            model_mode = str(m_data["mode"])
                        schema = m_data.get("schema") if isinstance(m_data, dict) else {}
                        props = (schema or {}).get("properties") if isinstance(schema, dict) else {}
                        if isinstance(props, dict):
                            allowed_props = set(props.keys())

                param_updates: dict[str, Any] = {}
                prompt_val = str(card.get("prompt") or "").strip()
                if prompt_val and (not allowed_props or "prompt" in allowed_props):
                    param_updates["prompt"] = prompt_val
                if ctype == "video":
                    if card.get("duration") and (not allowed_props or "duration" in allowed_props):
                        param_updates["duration"] = str(int(card["duration"]))
                    if card.get("aspect") and (not allowed_props or "aspectRatio" in allowed_props):
                        param_updates["aspectRatio"] = str(card["aspect"])

                if param_updates:
                    cmd_id = uuidv7()
                    gen_payload: dict[str, Any] = {"params": param_updates}
                    if model_code:
                        gen_payload["model"] = model_code
                    if model_mode:
                        gen_payload["mode"] = model_mode
                    u_res = self.call_tool(
                        "canvas_node_update",
                        {
                            "canvasId": canvas_id,
                            "commandId": cmd_id,
                            "input": {
                                "selector": {"id": nk},
                                "generator": gen_payload,
                            },
                        },
                        timeout_sec=45.0,
                    )
                    if u_res["is_error"]:
                        raise RuntimeError(f"推送节点 {card.get('name')} 参数失败：{self._error_msg(u_res, '更新失败')}")
                    rhtv["content_hash"] = cur_hash
                    pushed_actions.append({"card_id": card["id"], "node_key": nk, "action": "params_update", "fields": list(param_updates.keys())})

        refreshed = self.fetch_remote_graph(canvas_id)
        new_binding = {
            **binding,
            "remote_view_version": refreshed["view_version"],
            "local_synced_at": _now_iso(),
            "sync_status": "synced",
        }
        updated_record = project_store.update(record["id"], snapshot=snapshot, rhtv_binding=new_binding)
        return {
            "success": True,
            "canvas_id": canvas_id,
            "pushed_count": len(pushed_actions),
            "actions": pushed_actions,
            "project": updated_record,
        }

    def sync_replaced_source_media_only(
        self,
        *,
        record: dict[str, Any],
        project_store: Any,
        data_root: Path,
    ) -> int:
        """Upload ONLY locally replaced source input media (e.g. dragged test photo) to RH before MCP run.
        NEVER touches prompts, models, or layout of image/video nodes on RH."""
        binding = record.get("rhtv_binding")
        if not isinstance(binding, dict) or not binding.get("canvas_id"):
            return 0
        canvas_id = str(binding["canvas_id"]).strip()
        snapshot = record.get("snapshot") or {}
        cards = (snapshot.get("canvas") or {}).get("cards") or []
        synced_hashes: dict[str, Any] = dict(binding.get("synced_source_hashes") or {})

        dirty_sources: list[tuple[dict[str, Any], Path, str, str]] = []
        hash_only_updates = False
        for card in cards:
            if not isinstance(card, dict) or str(card.get("type") or "") != "source":
                continue
            rhtv = card.get("rhtv")
            if not isinstance(rhtv, dict) or not rhtv.get("node_key"):
                continue
            cur_hash = compute_card_sync_hash(card)
            if cur_hash == rhtv.get("content_hash"):
                continue
            local_file = self._resolve_local_file_path(card, data_root)
            if local_file is None:
                continue
            try:
                file_sha = hashlib.sha256(local_file.read_bytes()).hexdigest()[:16]
            except Exception:
                file_sha = f"size:{local_file.stat().st_size}:{int(local_file.stat().st_mtime)}"
            nk = str(rhtv["node_key"])
            prev_sync = synced_hashes.get(nk) or synced_hashes.get(str(card.get("id") or ""))
            if isinstance(prev_sync, dict) and prev_sync.get("sha") == file_sha:
                # Already synced these exact bytes to RH; update local hash to prevent stale frontend snapshots from re-uploading
                rhtv["content_hash"] = cur_hash
                if prev_sync.get("active_node_key"):
                    rhtv["node_key"] = prev_sync["active_node_key"]
                hash_only_updates = True
                continue
            dirty_sources.append((card, local_file, cur_hash, file_sha))

        if not dirty_sources:
            if hash_only_updates:
                project_store.update(record["id"], snapshot=snapshot)
            return 0

        graph = self.fetch_remote_graph(canvas_id)
        remote_node_map = {n["nodeKey"]: n for n in graph["nodes"]}
        replaced = 0
        for card, local_file, cur_hash, file_sha in dirty_sources:
            rhtv = card["rhtv"]
            nk = str(rhtv["node_key"])
            if nk not in remote_node_map:
                continue
            rep = self._upload_and_replace_node_media(
                canvas_id,
                nk,
                local_file,
                str(card.get("mediaKind") or "image"),
                graph,
            )
            active_nk = rep["active_node_key"]
            rhtv["node_key"] = active_nk
            rhtv["content_hash"] = cur_hash
            sync_entry = {
                "sha": file_sha,
                "filename": local_file.name,
                "active_node_key": active_nk,
                "synced_at": _now_iso(),
            }
            synced_hashes[nk] = sync_entry
            synced_hashes[active_nk] = sync_entry
            if card.get("id"):
                synced_hashes[str(card["id"])] = sync_entry
            replaced += 1
            graph = self.fetch_remote_graph(canvas_id)
            remote_node_map = {n["nodeKey"]: n for n in graph["nodes"]}

        if replaced > 0 or hash_only_updates:
            new_binding = {**binding, "synced_source_hashes": synced_hashes}
            project_store.update(record["id"], snapshot=snapshot, rhtv_binding=new_binding)
        return replaced

    # ------------------------------------------------------------ Whole-Canvas MCP Run

    def _download_output_to_local(self, url: str, kind: str, output_dir: Path, task_id: str) -> Path:
        sub = "videos" if kind == "video" else "images"
        target_dir = output_dir / sub
        target_dir.mkdir(parents=True, exist_ok=True)
        suffix = Path(urlparse(url).path).suffix.lower()
        if kind == "video":
            if suffix not in {".mp4", ".mov", ".webm"}:
                suffix = ".mp4"
        else:
            if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
                suffix = ".png"
        fname = f"rhtv-mcp-{task_id[-10:] if task_id else uuid4().hex[:8]}-{uuid4().hex[:6]}{suffix}"
        target = target_dir / fname
        with requests.get(url, stream=True, timeout=300) as resp:
            resp.raise_for_status()
            with target.open("wb") as fh:
                for chunk in resp.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        fh.write(chunk)
        return target

    def _repair_node_mode_if_needed(self, canvas_id: str, node_key: str, fallback_prompt: str = "") -> bool:
        """Auto-fix mismatched model.mode on an RH node ONLY when a non-empty prompt is available so we never wipe params."""
        n_res = self.call_tool(
            "canvas_node_get",
            {
                "canvasId": str(canvas_id),
                "input": {
                    "entity": "node",
                    "selector": {"id": str(node_key)},
                    "include": ["params", "inputs", "content"],
                },
            },
            timeout_sec=30.0,
        )
        if n_res["is_error"]:
            return False
        n_data = _unwrap_mcp_payload(n_res["parsed"]) or {}
        raw_item = (n_data.get("items") or [n_data])[0] if isinstance(n_data, dict) else {}
        norm = _normalize_rhtv_node(raw_item if isinstance(raw_item, dict) else {})
        m_obj = norm.get("model") or {}
        mc = str(m_obj.get("modelCode") or "").strip()
        cur_mode = str(m_obj.get("mode") or "").strip()
        if not mc:
            return False
        low = mc.lower()
        desired_mode = cur_mode
        if low.startswith("image-image-"):
            desired_mode = "image-image"
        elif low.startswith("text-image-"):
            desired_mode = "text-image"
        elif low.startswith("multimodal-"):
            desired_mode = "multimodal-video"
        elif low.startswith("text-video-"):
            desired_mode = "text-video"
        elif low.startswith("image-video-"):
            desired_mode = "image-video"
        elif low.startswith("start-end-video-"):
            desired_mode = "start-end-video"
        elif low.startswith("start-video-"):
            desired_mode = "start-video"
        if not desired_mode or desired_mode == cur_mode:
            return False
        remote_params = norm.get("params") if isinstance(norm.get("params"), dict) else {}
        eff_prompt = str(remote_params.get("prompt") or fallback_prompt or "").strip()
        if not eff_prompt:
            # Never call canvas_node_update without prompt — RH resets params on generator update!
            return False
        upd = self.call_tool(
            "canvas_node_update",
            {
                "canvasId": str(canvas_id),
                "commandId": uuidv7(),
                "input": {
                    "selector": {"id": str(node_key)},
                    "generator": {
                        "model": mc,
                        "mode": desired_mode,
                        "params": {"prompt": eff_prompt},
                    },
                },
            },
            timeout_sec=45.0,
        )
        return not upd["is_error"]

    def get_remote_topological_runnable_nodes(self, canvas_id: str) -> list[dict[str, Any]]:
        """Read the LIVE remote RH canvas graph and return runnable model nodes in topological order."""
        graph = self.fetch_remote_graph(canvas_id)
        nodes = graph["nodes"]
        edges = graph["edges"]
        by_key = {n["nodeKey"]: n for n in nodes if n.get("nodeKey")}
        upstream_map: dict[str, list[str]] = {}
        for e in edges:
            tgt = e.get("targetNodeKey")
            src = e.get("sourceNodeKey")
            if tgt and src and src in by_key:
                src_name = str(by_key[src].get("name") or src).strip()
                upstream_map.setdefault(tgt, [])
                if src_name not in upstream_map[tgt]:
                    upstream_map[tgt].append(src_name)
        ordered: list[dict[str, Any]] = []
        visited: set[str] = set()

        def visit(nk: str) -> None:
            if nk in visited or nk not in by_key:
                return
            visited.add(nk)
            for e in edges:
                if e["targetNodeKey"] == nk and e["sourceNodeKey"] in by_key:
                    visit(e["sourceNodeKey"])
            ordered.append(by_key[nk])

        for nk in by_key:
            visit(nk)

        result: list[dict[str, Any]] = []
        for n in ordered:
            if n.get("type") in ("image", "video") and str((n.get("model") or {}).get("modelCode") or "").strip():
                item = dict(n)
                item["inputNames"] = upstream_map.get(n["nodeKey"], [])
                result.append(item)
        return result

    def _fetch_task_failure_detail(self, task_id: str, t_data: dict[str, Any]) -> dict[str, Any]:
        """Fetch canvas_results once on terminal failure to obtain numeric code, modelCode, jobId, and verbatim errorMessage."""
        detail: dict[str, Any] = {
            "error_message": str(t_data.get("errorMessage") or (t_data.get("error") or {}).get("message") or "").strip(),
            "code": t_data.get("code") if t_data.get("code") not in (None, "", 0) else (t_data.get("errorCode") or ""),
            "model_code": "",
            "job_id": "",
            "plan_node_id": "",
        }
        r_res = self.call_tool("canvas_results", {"taskId": task_id, "limit": 20}, timeout_sec=30.0)
        if not r_res["is_error"]:
            r_data = _unwrap_mcp_payload(r_res["parsed"]) or {}
            if not detail["error_message"]:
                detail["error_message"] = str(r_data.get("errorMessage") or "").strip()
            if not detail["code"] and r_data.get("code") not in (None, "", 0):
                detail["code"] = r_data.get("code")
            plans = r_data.get("plans") or []
            for p in plans:
                if not isinstance(p, dict):
                    continue
                if not detail["plan_node_id"] and p.get("nodeId"):
                    detail["plan_node_id"] = str(p.get("nodeId"))
                if not detail["error_message"] and p.get("errorMessage"):
                    detail["error_message"] = str(p.get("errorMessage")).strip()
                for out in p.get("outputs") or []:
                    if not isinstance(out, dict):
                        continue
                    if not detail["code"] and out.get("code") not in (None, "", 0):
                        detail["code"] = out.get("code")
                    if not detail["model_code"] and out.get("modelCode"):
                        detail["model_code"] = str(out.get("modelCode")).strip()
                    if not detail["job_id"] and out.get("jobId"):
                        detail["job_id"] = str(out.get("jobId")).strip()
                    if not detail["error_message"] and out.get("errorMessage"):
                        detail["error_message"] = str(out.get("errorMessage")).strip()
        return detail

    @staticmethod
    def _format_step_error(
        *,
        action: str,
        node_key: str,
        node_type: str,
        node_name: str = "",
        step_index: int | None = None,
        total_steps: int | None = None,
        model_code: str = "",
        input_names: list[str] | None = None,
        code: Any = "",
        error_message: str = "",
        task_id: str = "",
        job_id: str = "",
    ) -> str:
        type_cn = "生图" if node_type == "image" else ("视频" if node_type == "video" else node_type)
        step_tag = f"步骤 {step_index}/{total_steps} " if step_index and total_steps else ""
        label = f"节点「{node_name}」（{type_cn} / {node_key}）" if node_name else f"节点 {node_key}（{type_cn}）"
        lines = [f"{step_tag}{action} · {label}"]
        if model_code:
            lines.append(f"模型：{model_code}")
        if input_names:
            lines.append(f"上游输入：{'、'.join(input_names)}")
        if code not in (None, "", 0):
            lines.append(f"失败码：{code}")
        if error_message:
            lines.append(f"失败原文：{error_message}")
        id_parts = []
        if task_id:
            id_parts.append(f"taskId={task_id}")
        if job_id:
            id_parts.append(f"jobId={job_id}")
        if id_parts:
            lines.append(f"任务 ID：{' · '.join(id_parts)}")
        return "\n".join(lines)

    def run_single_bound_step(
        self,
        *,
        canvas_id: str,
        node_key: str,
        node_type: str,
        output_dir: Path,
        node_name: str = "",
        step_index: int | None = None,
        total_steps: int | None = None,
        model_code: str = "",
        input_names: list[str] | None = None,
        billing_scope: dict[str, Any] | None = None,
        cancel_event: threading.Event | None = None,
        on_task_created: Callable[[str], None] | None = None,
        fallback_prompt: str = "",
        timeout_sec: float = 900.0,
    ) -> dict[str, Any]:
        """Run one bound node inside an RHTV online canvas via MCP and download its output locally."""
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("用户已中止画布运行")

        run_req_id = uuidv7()
        run_res = self.call_tool(
            "canvas_node_run",
            {
                "canvasId": str(canvas_id),
                "selector": {"id": str(node_key)},
                "billingScope": billing_scope or {"type": "personal"},
                "runRequestId": run_req_id,
            },
            timeout_sec=120.0,
        )
        # Brief backoff retry if RH online canvas still holds a transient run lock
        for _retry in range(2):
            if not run_res["is_error"] or "RUN_REQUEST_IN_PROGRESS" not in self._error_msg(run_res, ""):
                break
            for _ in range(12):
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("用户已中止画布运行")
                time.sleep(0.5)
            run_req_id = uuidv7()
            run_res = self.call_tool(
                "canvas_node_run",
                {
                    "canvasId": str(canvas_id),
                    "selector": {"id": str(node_key)},
                    "billingScope": billing_scope or {"type": "personal"},
                    "runRequestId": run_req_id,
                },
                timeout_sec=120.0,
            )
        if run_res["is_error"] and "MODEL_UNAVAILABLE" in self._error_msg(run_res, ""):
            if self._repair_node_mode_if_needed(canvas_id, node_key, fallback_prompt=fallback_prompt):
                run_req_id = uuidv7()
                run_res = self.call_tool(
                    "canvas_node_run",
                    {
                        "canvasId": str(canvas_id),
                        "selector": {"id": str(node_key)},
                        "billingScope": billing_scope or {"type": "personal"},
                        "runRequestId": run_req_id,
                    },
                    timeout_sec=120.0,
                )
        if run_res["is_error"]:
            raw_submit_err = self._error_msg(run_res, "提交失败")
            if "RUN_REQUEST_IN_PROGRESS" in raw_submit_err:
                raw_submit_err = "RUN_REQUEST_IN_PROGRESS（RH 线上该画布/节点仍有上一笔任务未释放，请稍候 10–30 秒后重试）"
            raise RuntimeError(
                self._format_step_error(
                    action="提交失败",
                    node_key=node_key,
                    node_type=node_type,
                    node_name=node_name,
                    step_index=step_index,
                    total_steps=total_steps,
                    model_code=model_code,
                    input_names=input_names,
                    error_message=raw_submit_err,
                )
            )

        run_data = _unwrap_mcp_payload(run_res["parsed"]) or {}
        task_id = str(run_data.get("taskId") or (run_data.get("task") or {}).get("taskId") or "").strip()
        if on_task_created and task_id:
            on_task_created(task_id)

        if task_id:
            deadline = time.monotonic() + timeout_sec
            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        self.call_tool("canvas_cancel", {"taskId": task_id, "input": {"operationId": uuidv7()}}, timeout_sec=15.0)
                    except Exception:
                        pass
                    raise InterruptedError(f"已发送取消请求（RHTV taskId: {task_id}）")
                time.sleep(4.0)
                t_res = self.call_tool("canvas_task_get", {"taskId": task_id}, timeout_sec=30.0)
                if t_res["is_error"]:
                    continue
                t_data = _unwrap_mcp_payload(t_res["parsed"]) or {}
                st = str(t_data.get("status") or t_data.get("taskStatus") or t_data.get("state") or "").upper()
                if st in SUCCESS_STATUSES:
                    break
                if st in FAILED_STATUSES:
                    detail = self._fetch_task_failure_detail(task_id, t_data)
                    raise RuntimeError(
                        self._format_step_error(
                            action="执行失败",
                            node_key=detail.get("plan_node_id") or node_key,
                            node_type=node_type,
                            node_name=node_name,
                            step_index=step_index,
                            total_steps=total_steps,
                            model_code=detail.get("model_code") or model_code,
                            input_names=input_names,
                            code=detail.get("code"),
                            error_message=detail.get("error_message") or f"任务失败 ({st})",
                            task_id=task_id,
                            job_id=detail.get("job_id") or "",
                        )
                    )
            else:
                raise TimeoutError(
                    self._format_step_error(
                        action="等待超时",
                        node_key=node_key,
                        node_type=node_type,
                        node_name=node_name,
                        step_index=step_index,
                        total_steps=total_steps,
                        model_code=model_code,
                        input_names=input_names,
                        error_message=f"超过 {int(timeout_sec)} 秒未返回终态",
                        task_id=task_id,
                    )
                )

        # Fetch latest node media URL from RH canvas
        n_res = self.call_tool(
            "canvas_node_get",
            {
                "canvasId": str(canvas_id),
                "input": {
                    "entity": "node",
                    "selector": {"id": str(node_key)},
                    "include": ["content", "outputs", "params"],
                },
            },
            timeout_sec=30.0,
        )
        if n_res["is_error"]:
            raise RuntimeError(f"读取 MCP 节点产物失败：{self._error_msg(n_res, '读取失败')}")
        n_data = _unwrap_mcp_payload(n_res["parsed"]) or {}
        raw_item = (n_data.get("items") or [n_data])[0] if isinstance(n_data, dict) else {}
        norm = _normalize_rhtv_node(raw_item if isinstance(raw_item, dict) else {})
        media_url = norm["mediaUrls"][0] if norm["mediaUrls"] else ""
        if not media_url:
            raise RuntimeError(f"MCP 节点 {node_key} 执行完成但未返回有效产物 URL")

        local_path = self._download_output_to_local(media_url, node_type, output_dir, task_id)
        return {
            "task_id": task_id,
            "run_request_id": run_req_id,
            "node_key": node_key,
            "remote_url": media_url,
            "path": local_path,
            "filename": local_path.name,
            "model_code": str((norm.get("model") or {}).get("modelCode") or ""),
        }
