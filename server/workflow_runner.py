from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import textwrap
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import requests
from PIL import Image, ImageDraw, ImageFont

from .ark_client import ArkClient, resolve_ark_base_url, resolve_ark_key
from .rhtv_mcp_client import DEFAULT_BRIDGE_URL, RhtvMcpClient, compute_card_sync_hash
from .runninghub_client import (
    RunningHubVideoClient,
    is_runninghub_image_model,
    is_runninghub_model,
    resolve_rh_base_url,
    resolve_rh_key,
)
from .settings_store import SettingsStore
from .tensor_client import TensorCanvasClient, is_tensor_model, resolve_tensor_base_url, resolve_tensor_key
from .volc_assets import VolcAssetManager, resolve_volc_ak_sk


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _aspect_to_size(aspect: str) -> tuple[int, int]:
    mapping = {
        "1:1": (1024, 1024),
        "16:9": (1280, 720),
        "9:16": (720, 1280),
        "3:2": (1200, 800),
        "2:3": (800, 1200),
        "4:3": (1024, 768),
    }
    return mapping.get(aspect or "16:9", (1280, 720))


class WorkflowRunner:
    """Executes individual canvas nodes using real configured APIs or local preview fallbacks."""

    def __init__(self, settings: SettingsStore, mcp_client: RhtvMcpClient | None = None) -> None:
        self.settings = settings
        self.mcp_client = mcp_client
        self._lock = threading.RLock()
        self._tasks_path = Path(__file__).resolve().parent.parent / "data" / "tasks.json"
        self._tasks: list[dict[str, Any]] = self._load_tasks()
        self._active_runs: dict[str, dict[str, Any]] = {}
        self._async_runs: dict[str, dict[str, Any]] = {}
        self._canvas_runs: dict[str, dict[str, Any]] = {}
        self._canvas_cancel_events: dict[str, threading.Event] = {}

    def _load_tasks(self) -> list[dict[str, Any]]:
        if self._tasks_path.exists():
            try:
                data = json.loads(self._tasks_path.read_text(encoding="utf-8"))
                if isinstance(data, list):
                    return data[-200:]
            except Exception:
                pass
        return []

    def _save_tasks(self) -> None:
        try:
            self._tasks_path.parent.mkdir(parents=True, exist_ok=True)
            self._tasks_path.write_text(json.dumps(self._tasks[-200:], ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def cancel_node(self, node_id: str) -> dict[str, Any]:
        with self._lock:
            run = self._active_runs.get(node_id)
        if not run:
            return {"success": True, "cancelled": False, "message": "当前节点没有正在运行的任务"}
        ev: threading.Event | None = run.get("cancel_event")
        if ev:
            ev.set()
        remote_id = str(run.get("ark_task_id") or "").strip()
        tensor_canvas_id = str(run.get("tensor_canvas_id") or "").strip()
        tensor_session_id = str(run.get("tensor_session_id") or "").strip()
        remote_cancelled = False
        if remote_id:
            cfg = self.settings.load()
            ark_key = resolve_ark_key(cfg)
            if ark_key:
                remote_cancelled = ArkClient(ark_key, resolve_ark_base_url(cfg)).cancel_task(remote_id)
        elif tensor_canvas_id and tensor_session_id:
            cfg = self.settings.load()
            tensor_key = resolve_tensor_key(cfg)
            if tensor_key:
                remote_cancelled = TensorCanvasClient(tensor_key, resolve_tensor_base_url(cfg)).cancel_chat(
                    tensor_canvas_id, tensor_session_id
                )
        return {
            "success": True,
            "cancelled": True,
            "ark_task_id": remote_id or tensor_session_id or None,
            "remote_cancelled": remote_cancelled,
            "message": f"已发送中断指令" + (f"（已同步取消云端任务 {remote_id or tensor_session_id}）" if remote_cancelled else ""),
        }

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            return list(reversed(self._tasks[-limit:]))

    def start_node_async(self, card: dict[str, Any], upstream: list[dict[str, Any]]) -> str:
        """Start run_node in a daemon thread so long cloud video renders never hit browser/proxy HTTP timeouts."""
        run_id = f"run-{uuid4().hex[:12]}"
        node_id = str(card.get("id") or "node")
        entry: dict[str, Any] = {
            "run_id": run_id,
            "node_id": node_id,
            "status": "running",
            "created_at": _now_iso(),
            "finished_at": None,
            "result": None,
            "error": None,
        }
        with self._lock:
            self._async_runs[run_id] = entry
            if len(self._async_runs) > 120:
                oldest = list(self._async_runs.keys())[:-120]
                for k in oldest:
                    if self._async_runs[k].get("status") != "running":
                        self._async_runs.pop(k, None)

        def _worker() -> None:
            try:
                res = self.run_node(card, upstream)
                with self._lock:
                    entry["status"] = "done"
                    entry["result"] = res
                    entry["finished_at"] = _now_iso()
            except Exception as exc:
                with self._lock:
                    entry["status"] = "error"
                    entry["error"] = str(exc)
                    entry["finished_at"] = _now_iso()

        threading.Thread(target=_worker, daemon=True).start()
        return run_id

    def get_async_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._async_runs.get(run_id)
            return dict(entry) if entry is not None else None

    @staticmethod
    def _topological_runnable_cards(cards: list[dict[str, Any]]) -> list[dict[str, Any]]:
        by_id = {str(c.get("id") or ""): c for c in cards if isinstance(c, dict) and c.get("id")}
        ordered: list[dict[str, Any]] = []
        visited: set[str] = set()

        def visit(cid: str) -> None:
            if cid in visited or cid not in by_id:
                return
            visited.add(cid)
            card = by_id[cid]
            for ref in card.get("refs") or []:
                if isinstance(ref, dict) and ref.get("from"):
                    visit(str(ref["from"]))
            ordered.append(card)

        for cid in by_id:
            visit(cid)
        return [c for c in ordered if str(c.get("type") or "") != "source"]

    def get_canvas_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._canvas_runs.get(run_id)
            return json.loads(json.dumps(entry, ensure_ascii=False)) if entry is not None else None

    def list_canvas_runs(self, project_id: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
        pid = str(project_id or "").strip()
        items: list[dict[str, Any]] = []
        with self._lock:
            for entry in self._canvas_runs.values():
                if pid and str(entry.get("project_id") or "") != pid:
                    continue
                items.append(json.loads(json.dumps(entry, ensure_ascii=False)))
            # Also surface active single-node API runs in the unified queue
            for nid, n_entry in self._async_runs.items():
                if n_entry.get("status") != "running":
                    continue
                if pid:
                    continue
                items.append({
                    "run_id": f"node-{nid}",
                    "project_id": "",
                    "project_name": "单节点任务",
                    "canvas_id": "",
                    "mode": "api",
                    "active_channel": "api",
                    "fallback_triggered": False,
                    "fallback_reason": "",
                    "status": "running",
                    "current_step_index": 0,
                    "current_card_id": str(n_entry.get("node_id") or ""),
                    "current_card_name": str(n_entry.get("node_name") or "节点生成中"),
                    "steps": [{
                        "index": 0,
                        "card_id": str(n_entry.get("node_id") or ""),
                        "card_name": str(n_entry.get("node_name") or "节点"),
                        "card_type": str(n_entry.get("node_type") or ""),
                        "node_key": "",
                        "status": "running",
                        "channel": "api",
                        "task_id": "",
                        "message": "",
                        "results": [],
                    }],
                    "card_updates": {},
                    "created_at": n_entry.get("created_at") or _now_iso(),
                    "finished_at": None,
                    "error": None,
                })
        items.sort(key=lambda x: (0 if x.get("status") == "running" else 1, str(x.get("created_at") or "")), reverse=False)
        running_items = [x for x in items if x.get("status") == "running"]
        done_items = sorted(
            [x for x in items if x.get("status") != "running"],
            key=lambda x: str(x.get("created_at") or ""),
            reverse=True,
        )
        return (running_items + done_items)[: max(1, limit)]

    def cancel_canvas_run(self, run_id: str) -> dict[str, Any]:
        with self._lock:
            ev = self._canvas_cancel_events.get(run_id)
            entry = self._canvas_runs.get(run_id)
        if ev is not None:
            ev.set()
        if entry is not None:
            cur_card_id = str(entry.get("current_card_id") or "")
            if cur_card_id:
                self.cancel_node(cur_card_id)
        return {"success": True, "cancelled": ev is not None, "message": "已发送整画布中止指令"}

    def start_canvas_run_async(
        self,
        *,
        record: dict[str, Any],
        project_store: Any,
        data_root: Path,
        mode: str | None = None,
        target_node_key: str | None = None,
    ) -> str:
        """
        Execute an entire canvas with dual-channel orchestration:
        - mcp_first (default): Run bound RHTV online canvas via MCP; if MCP is unavailable or
          fails on step K, seamlessly resume from step K using local multi-channel APIs without
          re-running already succeeded steps 0..K-1.
        - mcp_only: Run strictly via RHTV MCP.
        - api_only: Run strictly via local multi-channel APIs (RunningHub / Tensor / Ark).
        """
        cfg = self.settings.load()
        raw_mode = str(mode or cfg.get("canvas_run_mode") or "mcp").strip().lower()
        # Normalize to clean 2-choice: 'mcp' (canvas-level RH MCP) or 'api' (local multi-channel API)
        eff_mode = "api" if raw_mode in {"api", "api_only"} else "mcp"
        mcp_enabled = bool(cfg.get("rhtv_mcp_enabled", True))

        snapshot = json.loads(json.dumps(record.get("snapshot") or {}, ensure_ascii=False))
        cards = (snapshot.get("canvas") or {}).get("cards") or []
        runnable = self._topological_runnable_cards(cards)

        binding = record.get("rhtv_binding") if isinstance(record.get("rhtv_binding"), dict) else None
        rhtv_canvas_id = str((binding or {}).get("canvas_id") or "").strip()

        if eff_mode == "mcp":
            if not mcp_enabled:
                raise ValueError("设置中未启用 RHTV MCP 渠道")
            if not rhtv_canvas_id:
                raise ValueError("当前画布尚未绑定 RunningHub 线上画布，请先切换为 API 模式或从 RH 同步绑定")
        elif not runnable:
            raise ValueError("当前画布没有可执行的生成节点")

        # Prevent duplicate MCP submission on the EXACT same RH canvas while it's running
        # (different canvases or API mode can run concurrently up to the account's concurrency limit!)
        if eff_mode == "mcp" and rhtv_canvas_id:
            with self._lock:
                for existing_id, existing_entry in self._canvas_runs.items():
                    if (
                        existing_entry.get("status") == "running"
                        and existing_entry.get("mode") == "mcp"
                        and str(existing_entry.get("canvas_id") or "") == rhtv_canvas_id
                    ):
                        return existing_id

        run_id = f"crun-{uuid4().hex[:12]}"
        cancel_ev = threading.Event()
        steps_state = [
            {
                "index": idx,
                "card_id": str(c.get("id") or ""),
                "card_name": str(c.get("name") or c.get("type") or f"Step {idx + 1}"),
                "card_type": str(c.get("type") or ""),
                "node_key": str(((c.get("rhtv") or {}).get("node_key")) or ""),
                "status": "pending",
                "channel": "rhtv-mcp" if eff_mode == "mcp" else "api",
                "task_id": "",
                "message": "",
                "results": [],
            }
            for idx, c in enumerate(runnable)
        ]

        entry: dict[str, Any] = {
            "run_id": run_id,
            "project_id": str(record.get("id") or ""),
            "project_name": str(record.get("name") or ""),
            "canvas_id": rhtv_canvas_id,
            "mode": eff_mode,
            "active_channel": "rhtv-mcp" if eff_mode == "mcp" else "api",
            "fallback_triggered": False,
            "fallback_reason": "",
            "status": "running",
            "current_step_index": 0,
            "current_card_id": steps_state[0]["card_id"] if steps_state else "",
            "current_card_name": steps_state[0]["card_name"] if steps_state else "",
            "steps": steps_state,
            "card_updates": {},
            "created_at": _now_iso(),
            "finished_at": None,
            "error": None,
        }
        with self._lock:
            self._canvas_runs[run_id] = entry
            self._canvas_cancel_events[run_id] = cancel_ev
            if len(self._canvas_runs) > 80:
                oldest = list(self._canvas_runs.keys())[:-80]
                for k in oldest:
                    if self._canvas_runs[k].get("status") != "running":
                        self._canvas_runs.pop(k, None)
                        self._canvas_cancel_events.pop(k, None)

        def _persist_card_result(card: dict[str, Any], new_results: list[dict[str, Any]], provider_name: str) -> None:
            card["results"] = [*(card.get("results") or []), *new_results]
            card["activeResultIndex"] = len(card["results"]) - 1
            card["status"] = "done"
            card["error"] = ""
            card["needsUpdate"] = False
            with self._lock:
                entry["card_updates"][card["id"]] = {
                    "results": card["results"],
                    "activeResultIndex": card["activeResultIndex"],
                    "status": "done",
                    "provider": provider_name,
                }
            try:
                latest_rec = project_store.get(record["id"])
                latest_snap = latest_rec.get("snapshot") if isinstance(latest_rec.get("snapshot"), dict) else snapshot
                latest_cards = (latest_snap.get("canvas") or {}).get("cards") or []
                for lc in latest_cards:
                    if isinstance(lc, dict) and str(lc.get("id") or "") == str(card.get("id") or ""):
                        existing_urls = {str(r.get("url") or "") for r in (lc.get("results") or []) if isinstance(r, dict)}
                        merged = list(lc.get("results") or [])
                        for nr in new_results:
                            if str(nr.get("url") or "") not in existing_urls:
                                merged.append(nr)
                        lc["results"] = merged
                        lc["activeResultIndex"] = max(0, len(merged) - 1)
                        lc["status"] = "done"
                        lc["error"] = ""
                        lc["needsUpdate"] = False
                        break
                project_store.update(record["id"], snapshot=latest_snap)
            except Exception:
                try:
                    project_store.update(record["id"], snapshot=snapshot)
                except Exception:
                    pass

        def _match_local_card_for_remote(nk: str, ntype: str, step_idx: int) -> dict[str, Any] | None:
            for c in runnable:
                if str(((c.get("rhtv") or {}).get("node_key")) or "") == nk:
                    return c
            same_type = [c for c in runnable if str(c.get("type") or "") == ntype]
            if same_type:
                return same_type[min(step_idx, len(same_type) - 1)]
            return runnable[min(step_idx, len(runnable) - 1)] if runnable else None

        def _worker() -> None:
            card_by_id = {str(c.get("id") or ""): c for c in cards if isinstance(c, dict) and c.get("id")}
            last_output_url = ""
            run_started_t = time.perf_counter()
            active_mcp_step: dict[str, Any] = {}

            try:
                if eff_mode == "mcp":
                    mcp = self.mcp_client or RhtvMcpClient(
                        bridge_url=str(cfg.get("rhtv_mcp_bridge_url") or DEFAULT_BRIDGE_URL)
                    )
                    mcp.test_connection()

                    # Sync ONLY locally replaced source input media (e.g. dragged test photo) to RH;
                    # NEVER touches prompts, models, or layout of image/video nodes on RH.
                    mcp.sync_replaced_source_media_only(
                        record={**record, "snapshot": snapshot},
                        project_store=project_store,
                        data_root=data_root,
                    )

                    # Pure canvas-level correspondence: call the bound RH online canvas directly,
                    # completely independent of local canvas layout/node edits.
                    remote_steps = mcp.get_remote_topological_runnable_nodes(rhtv_canvas_id)
                    if not remote_steps:
                        raise RuntimeError(f"RH 线上画布 {rhtv_canvas_id} 中没有可运行的生成节点")
                    if target_node_key:
                        filtered = [n for n in remote_steps if str(n.get("nodeKey") or "") == str(target_node_key)]
                        if filtered:
                            remote_steps = filtered

                    live_steps_state = []
                    for idx, rn in enumerate(remote_steps):
                        nk = rn["nodeKey"]
                        ntype = str(rn.get("type") or "video")
                        local_c = _match_local_card_for_remote(nk, ntype, idx)
                        live_steps_state.append({
                            "index": idx,
                            "card_id": str(local_c["id"]) if local_c else f"rh-{nk}",
                            "card_name": str(rn.get("name") or (local_c.get("name") if local_c else f"Step {idx + 1}")),
                            "card_type": ntype,
                            "node_key": nk,
                            "status": "pending",
                            "channel": "rhtv-mcp",
                            "task_id": "",
                            "message": "",
                            "results": [],
                        })
                    with self._lock:
                        entry["steps"] = live_steps_state

                    for idx, rn in enumerate(remote_steps):
                        if cancel_ev.is_set():
                            raise InterruptedError("用户已取消画布运行")
                        st_item = entry["steps"][idx]
                        nk = rn["nodeKey"]
                        ctype = str(rn.get("type") or "video")
                        model_code = str((rn.get("model") or {}).get("modelCode") or "").strip()
                        local_card = card_by_id.get(st_item["card_id"])
                        started_t = time.perf_counter()
                        started_iso = _now_iso()
                        active_mcp_step = {
                            "st_item": st_item,
                            "idx": idx,
                            "total": len(remote_steps),
                            "card_id": st_item["card_id"],
                            "card_name": st_item["card_name"],
                            "card_type": ctype,
                            "provider": f"rhtv-mcp:{model_code or nk}",
                            "started_t": started_t,
                            "started_iso": started_iso,
                            "recorded": False,
                        }
                        with self._lock:
                            entry["current_step_index"] = idx
                            entry["current_card_id"] = st_item["card_id"]
                            entry["current_card_name"] = st_item["card_name"]
                            st_item["status"] = "running"
                            st_item["channel"] = "rhtv-mcp"

                        def _on_tid(tid: str, item=st_item) -> None:
                            with self._lock:
                                item["task_id"] = tid

                        out = mcp.run_single_bound_step(
                            canvas_id=rhtv_canvas_id,
                            node_key=nk,
                            node_type=ctype,
                            node_name=st_item["card_name"],
                            step_index=idx + 1,
                            total_steps=len(remote_steps),
                            model_code=model_code,
                            input_names=list(rn.get("inputNames") or []),
                            output_dir=self.settings.output_dir(),
                            cancel_event=cancel_ev,
                            on_task_created=_on_tid,
                            fallback_prompt=str((local_card or {}).get("prompt") or ""),
                            timeout_sec=1800.0 if ctype == "video" else 900.0,
                        )
                        dur_ms = int((time.perf_counter() - started_t) * 1000)
                        prov = f"rhtv-mcp:{out.get('model_code') or model_code or nk}"
                        out_url = self._output_url(out["path"])
                        last_output_url = out_url
                        res_item = {
                            "kind": "video" if ctype == "video" else "image",
                            "label": f"RH MCP · {st_item['card_name']}",
                            "name": out["filename"],
                            "path": str(out["path"]),
                            "url": out_url,
                        }
                        self._save_output_meta(
                            out["path"],
                            local_card or {"type": ctype, "name": st_item["card_name"], "model": out.get("model_code") or ""},
                            prov,
                            str((local_card or {}).get("prompt") or ""),
                            duration_ms=dur_ms,
                            started_at=started_iso,
                        )
                        self._record_task(
                            {
                                "id": f"task-{uuid4().hex[:10]}",
                                "node_id": st_item["card_id"],
                                "node_name": st_item["card_name"],
                                "node_type": ctype,
                                "status": "done",
                                "message": f"RH MCP 整画布步骤 {idx + 1}/{len(remote_steps)} 成功 (taskId: {out['task_id']})",
                                "provider": prov,
                                "created_at": started_iso,
                                "finished_at": _now_iso(),
                                "duration_ms": dur_ms,
                            }
                        )
                        active_mcp_step["recorded"] = True
                        if local_card is not None:
                            _persist_card_result(local_card, [res_item], prov)
                        with self._lock:
                            st_item["status"] = "done"
                            st_item["results"] = [res_item]
                            st_item["message"] = f"MCP 成功 ({out['task_id']})"
                else:
                    # API mode: execute local canvas nodes in topological order via configured multi-channel APIs
                    for idx, card in enumerate(runnable):
                        if cancel_ev.is_set():
                            raise InterruptedError("用户已取消画布运行")
                        st_item = entry["steps"][idx]
                        with self._lock:
                            entry["current_step_index"] = idx
                            entry["current_card_id"] = card["id"]
                            entry["current_card_name"] = st_item["card_name"]
                            st_item["status"] = "running"
                            st_item["channel"] = "api"

                        upstream_payload = []
                        for ref in card.get("refs") or []:
                            if isinstance(ref, dict) and ref.get("from"):
                                up_card = card_by_id.get(str(ref["from"]))
                                if up_card is not None:
                                    upstream_payload.append({"ref": ref, "card": up_card})

                        res = self.run_node(card, upstream_payload)
                        prov = str(res.get("provider") or "api")
                        res_list = res.get("results") or []
                        for item in reversed(res_list):
                            if isinstance(item, dict) and item.get("kind") in ("video", "image") and item.get("url"):
                                last_output_url = str(item["url"])
                                break
                        _persist_card_result(card, res_list, prov)
                        with self._lock:
                            st_item["status"] = "done"
                            st_item["channel"] = prov
                            st_item["results"] = res_list
                            st_item["message"] = str(res.get("message") or "API 执行成功")

                # Update project cover to the final output URL automatically (unless user uploaded a custom local asset cover)
                try:
                    existing_cover = str(record.get("cover") or "")
                    if last_output_url and not existing_cover.startswith("/api/assets/input/"):
                        project_store.update(record["id"], cover=last_output_url)
                except Exception:
                    pass

                with self._lock:
                    entry["status"] = "done"
                    entry["finished_at"] = _now_iso()
            except InterruptedError as exc:
                err_msg = str(exc) or "用户已取消画布运行"
                with self._lock:
                    st_fail = active_mcp_step.get("st_item")
                    if isinstance(st_fail, dict) and st_fail.get("status") == "running":
                        st_fail["status"] = "error"
                        st_fail["message"] = err_msg
                    entry["status"] = "canceled"
                    entry["error"] = err_msg
                    entry["finished_at"] = _now_iso()
                if eff_mode == "mcp" and not active_mcp_step.get("recorded"):
                    dur_ms = int((time.perf_counter() - (active_mcp_step.get("started_t") or run_started_t)) * 1000)
                    self._record_task(
                        {
                            "id": f"task-{uuid4().hex[:10]}",
                            "node_id": active_mcp_step.get("card_id") or record["id"],
                            "node_name": active_mcp_step.get("card_name") or record.get("name") or "RH 画布",
                            "node_type": active_mcp_step.get("card_type") or "canvas",
                            "status": "error",
                            "message": err_msg,
                            "provider": active_mcp_step.get("provider") or f"rhtv-mcp:{rhtv_canvas_id or 'canvas'}",
                            "created_at": active_mcp_step.get("started_iso") or entry["created_at"],
                            "finished_at": _now_iso(),
                            "duration_ms": dur_ms,
                        }
                    )
            except Exception as exc:
                err_msg = str(exc) or "整画布运行失败"
                with self._lock:
                    st_fail = active_mcp_step.get("st_item")
                    if isinstance(st_fail, dict) and st_fail.get("status") == "running":
                        st_fail["status"] = "error"
                        st_fail["message"] = err_msg
                    entry["status"] = "error"
                    entry["error"] = err_msg
                    entry["finished_at"] = _now_iso()
                if eff_mode == "mcp" and not active_mcp_step.get("recorded"):
                    dur_ms = int((time.perf_counter() - (active_mcp_step.get("started_t") or run_started_t)) * 1000)
                    step_prefix = (
                        f"RH MCP 整画布步骤 {active_mcp_step['idx'] + 1}/{active_mcp_step['total']} 失败："
                        if "idx" in active_mcp_step and "total" in active_mcp_step
                        else "RH MCP 整画布失败："
                    )
                    self._record_task(
                        {
                            "id": f"task-{uuid4().hex[:10]}",
                            "node_id": active_mcp_step.get("card_id") or record["id"],
                            "node_name": active_mcp_step.get("card_name") or record.get("name") or "RH 画布",
                            "node_type": active_mcp_step.get("card_type") or "canvas",
                            "status": "error",
                            "message": (
                                err_msg
                                if err_msg.startswith(("RH MCP", "步骤 ", "节点「"))
                                else f"{step_prefix}{err_msg}"
                            ),
                            "provider": active_mcp_step.get("provider") or f"rhtv-mcp:{rhtv_canvas_id or 'canvas'}",
                            "created_at": active_mcp_step.get("started_iso") or entry["created_at"],
                            "finished_at": _now_iso(),
                            "duration_ms": dur_ms,
                        }
                    )

        threading.Thread(target=_worker, daemon=True).start()
        return run_id

    def _record_task(self, entry: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._tasks.append(entry)
            if len(self._tasks) > 200:
                self._tasks = self._tasks[-200:]
            self._save_tasks()
        return entry

    def _output_url(self, file_path: Path) -> str:
        root = self.settings.output_dir()
        rel = file_path.resolve().relative_to(root).as_posix()
        return f"/api/outputs/{quote(rel)}"

    def _save_output_meta(
        self,
        file_path: Path,
        card: dict[str, Any],
        provider: str,
        combined_prompt: str,
        duration_ms: int | None = None,
        started_at: str | None = None,
    ) -> None:
        """Persist generation config snapshot for an output file so dragging it back onto canvas restores settings."""
        try:
            root = self.settings.output_dir()
            rel = file_path.resolve().relative_to(root).as_posix()
            meta_path = root / ".meta.json"
            with self._lock:
                store: dict[str, Any] = {}
                if meta_path.exists():
                    try:
                        raw = json.loads(meta_path.read_text(encoding="utf-8"))
                        if isinstance(raw, dict):
                            store = raw
                    except Exception:
                        store = {}
                store[rel] = {
                    "node_type": str(card.get("type") or "image"),
                    "name": str(card.get("name") or ""),
                    "model": str(card.get("model") or ""),
                    "prompt": str(card.get("prompt") or combined_prompt or ""),
                    "aspect": str(card.get("aspect") or ""),
                    "resolution": str(card.get("resolution") or ""),
                    "duration": card.get("duration"),
                    "videoMode": str(card.get("videoMode") or ""),
                    "stylePreset": str(card.get("stylePreset") or ""),
                    "generateAudio": card.get("generateAudio", True),
                    "provider": provider,
                    "duration_ms": duration_ms,
                    "started_at": started_at or _now_iso(),
                    "created_at": _now_iso(),
                }
                # Keep most recent 400 entries
                if len(store) > 400:
                    keys = list(store.keys())[-400:]
                    store = {k: store[k] for k in keys}
                meta_path.write_text(json.dumps(store, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _collect_upstream(self, upstream: list[dict[str, Any]]) -> tuple[list[str], list[dict[str, Any]]]:
        texts: list[str] = []
        assets: list[dict[str, Any]] = []
        for item in upstream:
            ref = item.get("ref") or {}
            card = item.get("card") or {}
            results = card.get("results") or []
            active_idx = card.get("activeResultIndex")
            selected = None
            want_text = ref.get("kind") == "text"
            if isinstance(results, list) and results:
                if want_text:
                    if isinstance(active_idx, int) and 0 <= active_idx < len(results):
                        selected = results[active_idx]
                    else:
                        selected = results[-1]
                else:
                    if isinstance(active_idx, int) and 0 <= active_idx < len(results):
                        cand = results[active_idx]
                        if isinstance(cand, dict) and cand.get("kind") != "text":
                            selected = cand
                    if selected is None:
                        for cand in reversed(results):
                            if isinstance(cand, dict) and cand.get("kind") != "text":
                                selected = cand
                                break
                    if selected is None:
                        selected = results[-1]

            if want_text:
                txt = (selected or {}).get("text") or card.get("prompt") or card.get("text") or ""
                if str(txt).strip():
                    texts.append(str(txt).strip())
            else:
                if selected:
                    assets.append(selected)
        return texts, assets

    def _call_llm(self, config: dict[str, Any], system_prompt: str, user_prompt: str) -> str:
        base_url = str(config.get("llm_base_url") or "https://api.deepseek.com/v1").rstrip("/")
        api_key = str(config.get("llm_api_key") or "").strip()
        model = str(config.get("llm_model") or "deepseek-chat").strip()
        if not api_key:
            raise ValueError("未配置 LLM API Key")
        resp = requests.post(
            f"{base_url}/chat/completions",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.7,
            },
            timeout=60,
        )
        resp.raise_for_status()
        data = resp.json()
        return data["choices"][0]["message"]["content"].strip()

    def _render_preview_image(self, title: str, prompt: str, aspect: str, model: str) -> dict[str, Any]:
        w, h = _aspect_to_size(aspect)
        img = Image.new("RGB", (w, h), (15, 15, 17))
        draw = ImageDraw.Draw(img)

        # Subtle RHTV obsidian gradient
        for y in range(0, h, 4):
            ratio = y / max(h, 1)
            r = int(15 + 8 * math.sin(ratio * math.pi))
            g = int(16 + 10 * (1 - abs(ratio - 0.35)))
            b = int(18 + 8 * ratio)
            draw.line([(0, y), (w, y)], fill=(r, g, b), width=4)

        draw.rounded_rectangle(
            [(32, 32), (w - 32, h - 32)],
            radius=24,
            outline=(204, 255, 0),
            width=3,
            fill=(23, 23, 25),
        )

        font_title = ImageFont.load_default()
        draw.text((64, 68), f"RHTV CANVAS PREVIEW  |  {model}", fill=(204, 255, 0), font=font_title)
        draw.text((64, 102), f"NODE: {title}   ({w}x{h})", fill=(245, 245, 247), font=font_title)

        wrapped = textwrap.wrap(prompt or "No prompt provided", width=52)[:12]
        cy = 152
        for line in wrapped:
            draw.text((64, cy), line, fill=(186, 192, 202), font=font_title)
            cy += 22

        draw.text(
            (64, h - 72),
            "Configure RunningHub API Key in Settings for cloud Seedance video generation.",
            fill=(136, 140, 148),
            font=font_title,
        )

        out_dir = self.settings.output_dir() / "images"
        out_dir.mkdir(parents=True, exist_ok=True)
        filename = f"canvas-{uuid4().hex[:10]}.png"
        target = out_dir / filename
        img.save(target, format="PNG")

        return {
            "kind": "image",
            "label": f"{model} · 预览",
            "name": filename,
            "dims": f"{w}x{h}",
            "path": str(target),
            "url": self._output_url(target),
        }

    def _collect_omni_slots(
        self,
        card: dict[str, Any],
        upstream: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Build ordered @图片N / @视频N / @音频N slots matching frontend OmniVideoPanel."""
        buckets: dict[str, list[dict[str, Any]]] = {"image": [], "video": [], "audio": []}
        prefix_map = {"image": "图片", "video": "视频", "audio": "音频"}

        def push(kind: str, info: dict[str, Any]) -> None:
            if kind not in buckets:
                return
            idx = len(buckets[kind]) + 1
            tag = f"@{prefix_map[kind]}{idx}"
            buckets[kind].append({"tag": tag, "kind": kind, "index": idx, **info})

        for item in upstream:
            ref = item.get("ref") or {}
            kind = str(ref.get("kind") or "")
            if kind not in buckets:
                continue
            up_card = item.get("card") or {}
            results = up_card.get("results") or []
            active_idx = up_card.get("activeResultIndex")
            selected = None
            if isinstance(results, list) and results:
                if isinstance(active_idx, int) and 0 <= active_idx < len(results):
                    cand = results[active_idx]
                    if isinstance(cand, dict) and cand.get("kind") != "text":
                        selected = cand
                if selected is None:
                    for cand in reversed(results):
                        if isinstance(cand, dict) and cand.get("kind") != "text":
                            selected = cand
                            break
                if selected is None:
                    selected = results[-1]
            push(
                kind,
                {
                    "source": "upstream",
                    "name": str(up_card.get("name") or ref.get("label") or "上游素材"),
                    "url": (selected or {}).get("url") or (selected or {}).get("dataUrl") or "",
                    "path": (selected or {}).get("path") or "",
                    "arkAssetId": str(up_card.get("arkAssetId") or "").strip(),
                    "ready": bool(selected),
                },
            )

        for local in card.get("localMedia") or []:
            if not isinstance(local, dict):
                continue
            kind = str(local.get("kind") or "")
            if kind not in buckets:
                continue
            push(
                kind,
                {
                    "source": "local",
                    "name": str(local.get("name") or "本地素材"),
                    "url": str(local.get("url") or ""),
                    "path": str(local.get("path") or ""),
                    "ready": bool(local.get("url") or local.get("path")),
                },
            )

        return [*buckets["image"], *buckets["video"], *buckets["audio"]]

    def _render_omni_video_mp4(
        self,
        title: str,
        prompt: str,
        aspect: str,
        model: str,
        mode: str,
        resolution: str,
        duration: int,
        slots: list[dict[str, Any]],
        matched_tags: list[str],
        generate_audio: bool = True,
    ) -> dict[str, Any] | None:
        """Synthesize a real playable H.264 MP4 from bound @image slides + @audio via imageio_ffmpeg."""
        try:
            import imageio_ffmpeg
            import numpy as np
        except Exception:
            return None

        ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
        if not ffmpeg_exe:
            return None

        # Choose snappy output dimensions matching aspect ratio (even numbers for H.264)
        aspect_map = {
            "9:16": (432, 768),
            "16:9": (768, 432),
            "1:1": (576, 576),
            "4:3": (640, 480),
            "3:4": (480, 640),
            "21:9": (840, 360),
        }
        w, h = aspect_map.get(aspect, (432, 768))

        # Collect real image files in @mention order first, then remaining image slots
        slot_by_tag = {s["tag"]: s for s in slots}
        ordered_img_slots: list[dict[str, Any]] = []
        seen_tags: set[str] = set()
        for t in matched_tags:
            s = slot_by_tag.get(t)
            if s and s.get("kind") == "image" and s.get("path"):
                ordered_img_slots.append(s)
                seen_tags.add(t)
        for s in slots:
            if s.get("kind") == "image" and s.get("path") and s["tag"] not in seen_tags:
                ordered_img_slots.append(s)
                seen_tags.add(s["tag"])

        slides: list[tuple[str, Image.Image]] = []
        for s in ordered_img_slots[:8]:
            raw_path = str(s.get("path") or "").strip()
            p = Path(raw_path) if raw_path else None
            if (p is None or not p.exists()) and str(s.get("url") or "").startswith("/api/assets/input/"):
                from urllib.parse import unquote
                fname = unquote(str(s["url"]).removeprefix("/api/assets/input/"))
                cand = Path(__file__).resolve().parent.parent / "data" / "assets" / fname
                if cand.exists() and cand.is_file():
                    p = cand
            if p is not None and p.exists() and p.is_file():
                try:
                    with Image.open(p) as im:
                        rgb = im.convert("RGB")
                        # Cover-crop to target aspect
                        src_ratio = rgb.width / max(rgb.height, 1)
                        dst_ratio = w / max(h, 1)
                        if src_ratio > dst_ratio:
                            new_w = int(rgb.height * dst_ratio)
                            left = (rgb.width - new_w) // 2
                            rgb = rgb.crop((left, 0, left + new_w, rgb.height))
                        else:
                            new_h = int(rgb.width / dst_ratio)
                            top = (rgb.height - new_h) // 2
                            rgb = rgb.crop((0, top, rgb.width, top + new_h))
                        slides.append((f"{s['tag']} · {s['name']}", rgb.resize((int(w * 1.12), int(h * 1.12)), Image.Resampling.LANCZOS)))
                except Exception:
                    pass

        if not slides:
            # Synthesize a sleek obsidian title slide if no local image files exist
            base = Image.new("RGB", (int(w * 1.12), int(h * 1.12)), (18, 20, 24))
            d = ImageDraw.Draw(base)
            d.rounded_rectangle([(24, 24), (base.width - 24, base.height - 24)], radius=20, outline=(204, 255, 0), width=3)
            d.text((48, 60), f"{model} | {mode}", fill=(204, 255, 0))
            d.text((48, 96), title[:40], fill=(245, 245, 247))
            slides.append((title, base))

        # Find first real audio file if generate_audio is enabled
        audio_path: Path | None = None
        if generate_audio:
            for s in slots:
                if s.get("kind") == "audio":
                    raw_path = str(s.get("path") or "").strip()
                    cand = Path(raw_path) if raw_path else None
                    if (cand is None or not cand.exists()) and str(s.get("url") or "").startswith("/api/assets/input/"):
                        from urllib.parse import unquote
                        fname = unquote(str(s["url"]).removeprefix("/api/assets/input/"))
                        alt = Path(__file__).resolve().parent.parent / "data" / "assets" / fname
                        if alt.exists() and alt.is_file():
                            cand = alt
                    if cand is not None and cand.exists() and cand.is_file():
                        audio_path = cand
                        break

        fps = 24
        # Keep local preview snappy (max 6 seconds) while displaying requested duration in metadata
        render_secs = max(3, min(6, int(duration or 5)))
        total_frames = fps * render_secs
        frames_per_slide = max(1, total_frames // len(slides))
        fade_frames = min(10, max(4, frames_per_slide // 5))

        out_dir = self.settings.output_dir() / "videos"
        out_dir.mkdir(parents=True, exist_ok=True)
        filename = f"omni-video-{uuid4().hex[:10]}.mp4"
        target = out_dir / filename

        cmd = [
            ffmpeg_exe,
            "-y",
            "-f", "rawvideo",
            "-vcodec", "rawvideo",
            "-s", f"{w}x{h}",
            "-pix_fmt", "rgb24",
            "-r", str(fps),
            "-i", "-",
        ]
        if audio_path is not None:
            cmd.extend(["-i", str(audio_path), "-map", "0:v:0", "-map", "1:a:0", "-c:a", "aac", "-b:a", "128k", "-shortest"])
        cmd.extend([
            "-c:v", "libx264",
            "-pix_fmt", "yuv420p",
            "-preset", "ultrafast",
            "-movflags", "+faststart",
            str(target),
        ])

        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert proc.stdin is not None

        def render_slide_frame(im_large: Image.Image, progress: float, slide_idx: int) -> np.ndarray:
            # Smooth Ken Burns pan/zoom inside the 1.12x oversized image
            lw, lh = im_large.size
            max_dx = max(1, lw - w)
            max_dy = max(1, lh - h)
            if slide_idx % 2 == 0:
                x0 = int(max_dx * progress)
                y0 = int(max_dy * 0.5 * (1 - progress))
            else:
                x0 = int(max_dx * (1 - progress))
                y0 = int(max_dy * 0.5 * progress)
            crop = im_large.crop((x0, y0, x0 + w, y0 + h))
            return np.asarray(crop, dtype=np.uint8)

        try:
            for f_idx in range(total_frames):
                s_idx = min(len(slides) - 1, f_idx // frames_per_slide)
                local_f = f_idx - s_idx * frames_per_slide
                prog = min(1.0, local_f / max(frames_per_slide - 1, 1))
                frame = render_slide_frame(slides[s_idx][1], prog, s_idx)

                # Crossfade into next slide near the end of current slide
                if s_idx + 1 < len(slides) and local_f >= frames_per_slide - fade_frames:
                    alpha = (local_f - (frames_per_slide - fade_frames)) / max(fade_frames, 1)
                    next_frame = render_slide_frame(slides[s_idx + 1][1], 0.0, s_idx + 1)
                    frame = (frame.astype(np.float32) * (1.0 - alpha) + next_frame.astype(np.float32) * alpha).astype(np.uint8)

                proc.stdin.write(frame.tobytes())
            proc.stdin.close()
            ret = proc.wait(timeout=45)
        except Exception:
            proc.kill()
            target.unlink(missing_ok=True)
            return None

        if ret != 0 or not target.exists():
            target.unlink(missing_ok=True)
            return None

        return {
            "kind": "video",
            "label": f"{model} · {resolution} {duration}s" + (" · 含配乐" if audio_path else ""),
            "name": filename,
            "dims": f"{w}x{h}",
            "path": str(target),
            "url": self._output_url(target),
        }

    def _render_omni_preview(
        self,
        title: str,
        prompt: str,
        aspect: str,
        model: str,
        mode: str,
        resolution: str,
        duration: int,
        slots: list[dict[str, Any]],
        matched_tags: list[str],
    ) -> dict[str, Any]:
        w, h = _aspect_to_size(aspect)
        img = Image.new("RGB", (w, h), (16, 19, 24))
        draw = ImageDraw.Draw(img)

        for y in range(0, h, 4):
            ratio = y / max(h, 1)
            r = int(20 + 18 * math.sin(ratio * math.pi))
            g = int(18 + 16 * (1 - abs(ratio - 0.4)))
            b = int(32 + 28 * ratio)
            draw.line([(0, y), (w, y)], fill=(r, g, b), width=4)

        draw.rounded_rectangle(
            [(32, 32), (w - 32, h - 32)],
            radius=24,
            outline=(189, 140, 255),
            width=3,
            fill=(22, 25, 32),
        )

        font = ImageFont.load_default()
        draw.text(
            (64, 62),
            f"OMNI VIDEO PREVIEW  |  {model}  |  mode={mode}  |  {resolution} / {duration}s / {aspect}",
            fill=(244, 224, 77),
            font=font,
        )
        draw.text(
            (64, 92),
            f"NODE: {title}   |   Refs: {len(slots)} attached, {len(matched_tags)} @mentioned",
            fill=(240, 244, 248),
            font=font,
        )

        # Composite up to 4 real local reference image thumbnails if present
        thumb_x = 64
        thumb_y = 128
        thumb_size = 120
        shown_thumbs = 0
        for s in slots:
            if s.get("kind") == "image" and s.get("path") and shown_thumbs < 4:
                p = Path(str(s["path"]))
                if p.exists() and p.is_file():
                    try:
                        with Image.open(p) as ref_im:
                            ref_rgb = ref_im.convert("RGB")
                            ref_rgb.thumbnail((thumb_size, thumb_size))
                            img.paste(ref_rgb, (thumb_x, thumb_y))
                            draw.rectangle(
                                [(thumb_x, thumb_y), (thumb_x + ref_rgb.width, thumb_y + ref_rgb.height)],
                                outline=(244, 224, 77),
                                width=2,
                            )
                            thumb_x += thumb_size + 16
                            shown_thumbs += 1
                    except Exception:
                        pass

        cy = thumb_y + (thumb_size + 24 if shown_thumbs else 10)
        tag_line = "Tags: " + (", ".join(matched_tags) if matched_tags else "(no @tags)")
        draw.text((64, cy), tag_line[:96], fill=(189, 140, 255), font=font)
        cy += 26

        ascii_preview = prompt.encode("ascii", "replace").decode("ascii")
        for line in textwrap.wrap(ascii_preview or "Omni-reference video storyboard frame", width=72)[:8]:
            draw.text((64, cy), line, fill=(196, 206, 218), font=font)
            cy += 20

        draw.text(
            (64, h - 68),
            "Ready for RunningHub / Seedance cloud API. Check Result 2 for full @reference manifest.",
            fill=(136, 148, 165),
            font=font,
        )

        out_dir = self.settings.output_dir() / "images"
        out_dir.mkdir(parents=True, exist_ok=True)
        filename = f"omni-video-{uuid4().hex[:10]}.png"
        target = out_dir / filename
        img.save(target, format="PNG")

        return {
            "kind": "image",
            "label": f"{model} · 全能参考预览 ({resolution}/{duration}s)",
            "name": filename,
            "dims": f"{w}x{h}",
            "path": str(target),
            "url": self._output_url(target),
        }

    def run_node(self, card: dict[str, Any], upstream: list[dict[str, Any]]) -> dict[str, Any]:
        started = time.perf_counter()
        started_at = _now_iso()
        node_id = str(card.get("id") or "node")
        node_name = str(card.get("name") or card.get("type") or "节点")
        node_type = str(card.get("type") or "prompt")
        config = self.settings.load()
        allow_mock = bool(config.get("allow_mock_fallback", True))

        texts, assets = self._collect_upstream(upstream)
        own_prompt = str(card.get("prompt") or card.get("text") or "").strip()
        combined_prompt = "\n".join([t for t in [*texts, own_prompt] if t]).strip()

        provider = "local"
        results: list[dict[str, Any]] = []
        message = "执行完成"

        try:
            if node_type == "prompt":
                results = [{"kind": "text", "label": "文本输出", "text": combined_prompt or "(空文本)"}]
                message = "文本已就绪"

            elif node_type == "source":
                existing = card.get("results") or []
                if not existing:
                    raise ValueError("请先在素材节点上传图片、视频或音频")
                results = existing
                message = "素材已就绪"

            elif node_type == "storyboard":
                shot_count = max(2, min(8, int(card.get("shotCount") or 4)))
                if config.get("llm_api_key") and card.get("model") != "local-template":
                    provider = f"llm:{config.get('llm_model') or 'deepseek-chat'}"
                    sys_prompt = (
                        f"你是专业分镜导演。请根据用户需求输出 JSON，格式为 "
                        f'{{"shots":[{{"id":1,"title":"镜头标题","prompt":"画面提示词","motion":"动作与运镜"}}]}}，'
                        f"共 {shot_count} 个镜头，只输出合法 JSON。"
                    )
                    content = self._call_llm(config, sys_prompt, combined_prompt or "创作一个品牌 IP 宣传片")
                    results = [{"kind": "text", "label": f"AI 分镜 ({shot_count} 镜头)", "text": content}]
                    message = f"已通过 {provider} 生成 {shot_count} 镜头分镜"
                else:
                    provider = "local-storyboard"
                    theme = combined_prompt or "品牌 IP 宣传片"
                    shots = [
                        {
                            "id": idx + 1,
                            "title": f"镜头 {idx + 1}",
                            "prompt": f"【{theme[:40]}】第 {idx + 1}/{shot_count} 镜：电影级光影构图，主体清晰，细节精致，无字幕水印。",
                            "motion": "缓慢推镜，主体自然呼吸与眼神交流" if idx % 2 == 0 else "平滑横移镜头，光影动态过渡",
                        }
                        for idx in range(shot_count)
                    ]
                    results = [
                        {
                            "kind": "text",
                            "label": f"结构化分镜 ({shot_count} 镜头)",
                            "text": json.dumps({"shots": shots}, ensure_ascii=False, indent=2),
                        }
                    ]
                    message = f"已生成 {shot_count} 镜头结构化分镜（本地模式）"

            elif node_type == "shotExtract":
                raw = texts[0] if texts else own_prompt
                extracted = raw
                try:
                    parsed = json.loads(raw)
                    shots = parsed.get("shots") if isinstance(parsed, dict) else None
                    if isinstance(shots, list) and shots:
                        idx = max(0, int((card.get("params") or {}).get("shotIndex") or 0))
                        shot = shots[min(idx, len(shots) - 1)]
                        extracted = f"{shot.get('prompt', '')}\n运镜：{shot.get('motion', '')}".strip()
                except Exception:
                    pass
                results = [{"kind": "text", "label": "单镜头提示词", "text": extracted or "(未解析到分镜)"}]
                message = "已提取单镜头提示词"

            elif node_type == "image":
                model = str(card.get("model") or "rh:seedream-5.5")
                aspect = str(card.get("aspect") or "16:9")
                resolution = str(card.get("resolution") or "").strip()
                ark_key = resolve_ark_key(config)
                rh_key = resolve_rh_key(config)
                tensor_key = resolve_tensor_key(config)
                preferred = str(config.get("video_provider") or "runninghub").strip().lower()

                # Collect upstream image assets plus any localMedia images attached directly to the image node
                image_refs: list[dict[str, Any]] = [a for a in assets if str(a.get("kind") or "image") == "image"]
                for lm in card.get("localMedia") or []:
                    if str(lm.get("kind") or "") == "image":
                        image_refs.append({
                            "kind": "image",
                            "label": lm.get("name") or "本地参考图",
                            "name": lm.get("name") or "",
                            "url": lm.get("url") or "",
                            "path": lm.get("path") or "",
                        })

                use_rh_img = False
                use_tensor_img = False
                use_ark_img = False
                if model == "local-preview":
                    pass
                elif is_runninghub_image_model(model):
                    if not rh_key:
                        raise ValueError(f"模型 {model} 需要 RunningHub 渠道，请先在右上角「设置」中填写 RunningHub API Key")
                    use_rh_img = True
                elif is_tensor_model(model):
                    if not tensor_key:
                        raise ValueError(f"模型 {model} 需要 Tensor (Forge) 渠道，请先在右上角「设置」中填写 Tensor Access Key")
                    use_tensor_img = True
                elif preferred == "runninghub" and rh_key:
                    use_rh_img = True
                elif preferred == "tensor" and tensor_key:
                    use_tensor_img = True
                elif rh_key:
                    use_rh_img = True
                elif tensor_key:
                    use_tensor_img = True
                elif ark_key:
                    use_ark_img = True

                if use_rh_img:
                    rh = RunningHubVideoClient(api_key=rh_key, base_url=resolve_rh_base_url(config))
                    cancel_ev = threading.Event()
                    run_state: dict[str, Any] = {"cancel_event": cancel_ev}
                    with self._lock:
                        self._active_runs[node_id] = run_state
                    try:
                        out = rh.generate_image(
                            model=model,
                            prompt=combined_prompt,
                            aspect=aspect,
                            resolution=resolution,
                            ref_assets=image_refs,
                            output_dir=self.settings.output_dir(),
                            cancel_event=cancel_ev,
                        )
                    finally:
                        with self._lock:
                            if self._active_runs.get(node_id) is run_state:
                                self._active_runs.pop(node_id, None)

                    provider = f"runninghub:{out['model']}"
                    usage = out.get("usage") or {}
                    from decimal import Decimal, InvalidOperation
                    total_cost = Decimal("0")
                    for cost_key in ("thirdPartyConsumeMoney", "consumeMoney"):
                        raw_c = usage.get(cost_key)
                        if raw_c not in (None, "", 0, "0"):
                            try:
                                total_cost += Decimal(str(raw_c))
                            except InvalidOperation:
                                pass
                    cost_norm = f"{total_cost.normalize():f}" if total_cost > 0 else ""
                    cost_str = f" · 实扣 ¥{cost_norm}" if cost_norm else ""
                    ref_str = f" · {out['ref_count']} 参考图" if out.get("ref_count") else ""
                    results = [
                        {
                            "kind": "image",
                            "label": f"{out['model']} · {out['size']}",
                            "name": out["filename"],
                            "dims": out["size"],
                            "path": str(out["path"]),
                            "url": self._output_url(out["path"]),
                        }
                    ]
                    message = f"RunningHub 生图成功（{out['model']}{ref_str} · 任务 {out['task_id']}{cost_str}）"
                elif use_tensor_img:
                    provider = f"tensor:{model.removeprefix('tensor:')}"
                    tc = TensorCanvasClient(api_key=tensor_key, base_url=resolve_tensor_base_url(config))
                    cancel_ev = threading.Event()
                    run_state: dict[str, Any] = {"cancel_event": cancel_ev, "tensor_canvas_id": "", "tensor_session_id": ""}
                    with self._lock:
                        self._active_runs[node_id] = run_state

                    def _on_tensor_session(cid: str, sid: str) -> None:
                        with self._lock:
                            run_state["tensor_canvas_id"] = cid
                            run_state["tensor_session_id"] = sid

                    try:
                        out = tc.generate_image(
                            model=model,
                            prompt=combined_prompt,
                            aspect=aspect,
                            ref_assets=image_refs,
                            output_dir=self.settings.output_dir(),
                            cancel_event=cancel_ev,
                            on_session_created=_on_tensor_session,
                        )
                    finally:
                        with self._lock:
                            if self._active_runs.get(node_id) is run_state:
                                self._active_runs.pop(node_id, None)

                    provider = f"tensor:{out['model']}"
                    results = [
                        {
                            "kind": "image",
                            "label": f"{out['model']} · Tensor",
                            "name": out["filename"],
                            "dims": out["size"],
                            "path": str(out["path"]),
                            "url": self._output_url(out["path"]),
                        }
                    ]
                    message = f"Tensor 生图成功（{out['model']}）"
                elif use_ark_img:
                    target_model = str(config.get("ark_image_model") or "").strip() or model
                    ark = ArkClient(api_key=ark_key, base_url=resolve_ark_base_url(config))
                    out = ark.generate_image(
                        model=target_model,
                        prompt=combined_prompt,
                        aspect=aspect,
                        output_dir=self.settings.output_dir(),
                    )
                    provider = f"ark:{out['model']}"
                    results = [
                        {
                            "kind": "image",
                            "label": f"{out['model']} · 火山方舟",
                            "name": out["filename"],
                            "dims": out["size"],
                            "path": str(out["path"]),
                            "url": self._output_url(out["path"]),
                        }
                    ]
                    message = f"火山方舟生图成功（{out['model']}）"
                else:
                    if not allow_mock:
                        raise ValueError("未配置生图 API Key，请在右上角「设置」中填写 RunningHub 或 Tensor API Key")
                    provider = f"preview:{model}"
                    results = [self._render_preview_image(node_name, combined_prompt, aspect, model)]
                    message = f"已生成本地预览图（{model}，填写 RunningHub 或 Tensor API Key 后将调用云端模型）"

            elif node_type == "video":
                model = str(card.get("model") or "seedance-2.0-mini")
                video_mode = str(card.get("videoMode") or "omni")
                resolution = str(card.get("resolution") or "720p")
                duration = int(card.get("duration") or 15)
                aspect = str(card.get("aspect") or "9:16")
                style_preset = str(card.get("stylePreset") or "")
                generate_audio = card.get("generateAudio", True) is not False

                slots = self._collect_omni_slots(card, upstream)
                slot_map = {s["tag"]: s for s in slots}
                mentioned = list(dict.fromkeys(re.findall(r"@(?:图片|视频|音频)\d+", combined_prompt)))
                matched_tags = [t for t in mentioned if t in slot_map]
                missing_tags = [t for t in mentioned if t not in slot_map]

                ark_key = resolve_ark_key(config)
                rh_key = resolve_rh_key(config)
                tensor_key = resolve_tensor_key(config)
                preferred = str(config.get("video_provider") or "tensor").strip().lower()

                if is_runninghub_model(model):
                    if not rh_key:
                        raise ValueError(f"模型 {model} 需要 RunningHub 渠道，请先在右上角「设置」中填写 RunningHub API Key")
                    use_tensor, use_rh, use_ark = False, True, False
                elif is_tensor_model(model):
                    if not tensor_key:
                        raise ValueError(f"模型 {model} 需要 Tensor (Forge) 渠道，请先在右上角「设置」中填写 Tensor Access Key")
                    use_tensor, use_rh, use_ark = True, False, False
                elif preferred == "tensor":
                    if not tensor_key:
                        raise ValueError("当前渠道为 Tensor (Forge)，请先在右上角「设置」中填写 Tensor Access Key")
                    use_tensor, use_rh, use_ark = True, False, False
                elif preferred == "runninghub":
                    if not rh_key:
                        raise ValueError("当前渠道为 RunningHub，请先在右上角「设置」中填写 RunningHub API Key")
                    use_tensor, use_rh, use_ark = False, True, False
                elif preferred == "ark":
                    if not ark_key:
                        raise ValueError("当前渠道为火山方舟，请先在右上角「设置」中填写火山方舟 API Key")
                    use_tensor, use_rh, use_ark = False, False, True
                else:
                    use_tensor = bool(tensor_key)
                    use_rh = (not use_tensor) and bool(rh_key)
                    use_ark = (not use_tensor) and (not use_rh) and bool(ark_key)

                if use_tensor:
                    provider = f"tensor:{model.removeprefix('tensor:')}"
                    full_prompt = combined_prompt
                    if style_preset and style_preset != "无" and style_preset not in full_prompt:
                        full_prompt = f"{full_prompt}\n画面风格：{style_preset}".strip()

                    tc = TensorCanvasClient(api_key=tensor_key, base_url=resolve_tensor_base_url(config))
                    cancel_ev = threading.Event()
                    run_state: dict[str, Any] = {"cancel_event": cancel_ev, "tensor_canvas_id": "", "tensor_session_id": ""}
                    with self._lock:
                        self._active_runs[node_id] = run_state

                    def _on_tensor_video_session(cid: str, sid: str) -> None:
                        with self._lock:
                            run_state["tensor_canvas_id"] = cid
                            run_state["tensor_session_id"] = sid

                    try:
                        out = tc.generate_video(
                            model=model,
                            prompt=full_prompt,
                            mode=video_mode,
                            resolution=resolution,
                            duration=duration,
                            aspect=aspect,
                            generate_audio=generate_audio,
                            slots=slots,
                            output_dir=self.settings.output_dir(),
                            cancel_event=cancel_ev,
                            on_session_created=_on_tensor_video_session,
                        )
                    finally:
                        with self._lock:
                            if self._active_runs.get(node_id) is run_state:
                                self._active_runs.pop(node_id, None)

                    provider = f"tensor:{out['model']}"
                    resolution = out.get("resolution") or resolution
                    duration = out.get("duration") or duration
                    param_notes = out.get("param_notes") or []
                    video_res = {
                        "kind": "video",
                        "label": f"{out['model']} · {resolution} {duration}s · Tensor",
                        "name": out["filename"],
                        "path": str(out["path"]),
                        "url": self._output_url(out["path"]),
                    }
                    manifest_result = {
                        "kind": "text",
                        "label": f"Tensor 任务 {out['task_id']}",
                        "text": json.dumps(
                            {
                                "provider": "tensor",
                                "canvas_id": out["canvas_id"],
                                "session_id": out["task_id"],
                                "model": out["model"],
                                "mode": video_mode,
                                "resolution": resolution,
                                "duration": duration,
                                "aspect": aspect,
                                "remote_url": out["remote_url"],
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                    }
                    results = [manifest_result, video_res]
                    message = f"Tensor 生成成功（{out['model']} · 任务 {out['task_id']}）"
                    if param_notes:
                        message += "；" + "；".join(param_notes)

                elif use_rh:
                    full_prompt = combined_prompt
                    if style_preset and style_preset != "无" and style_preset not in full_prompt:
                        full_prompt = f"{full_prompt}\n画面风格：{style_preset}".strip()

                    rh = RunningHubVideoClient(api_key=rh_key, base_url=resolve_rh_base_url(config))
                    cancel_ev = threading.Event()
                    run_state: dict[str, Any] = {"cancel_event": cancel_ev, "ark_task_id": ""}
                    with self._lock:
                        self._active_runs[node_id] = run_state

                    try:
                        out = rh.generate_video(
                            model=model,
                            prompt=full_prompt,
                            mode=video_mode,
                            resolution=resolution,
                            duration=duration,
                            aspect=aspect,
                            generate_audio=generate_audio,
                            slots=slots,
                            output_dir=self.settings.output_dir(),
                            seed=card.get("seed"),
                            cancel_event=cancel_ev,
                        )
                    finally:
                        with self._lock:
                            if self._active_runs.get(node_id) is run_state:
                                self._active_runs.pop(node_id, None)

                    eff_res = str(out.get("resolution") or resolution)
                    eff_dur = int(out.get("duration") or duration)
                    provider = f"runninghub:{out['model']}"
                    video_res = {
                        "kind": "video",
                        "label": f"{out['model']} · {eff_res} {eff_dur}s",
                        "name": out["filename"],
                        "path": str(out["path"]),
                        "url": self._output_url(out["path"]),
                    }
                    manifest_payload: dict[str, Any] = {
                        "provider": "runninghub",
                        "task_id": out["task_id"],
                        "model": out["model"],
                        "mode": video_mode,
                        "resolution": eff_res,
                        "duration": eff_dur,
                        "aspect": aspect,
                        "generateAudio": generate_audio,
                        "remote_url": out["remote_url"],
                    }
                    if "magi-2" not in out["model"].lower():
                        manifest_payload["realPersonMode"] = True
                    manifest_result = {
                        "kind": "text",
                        "label": f"RunningHub 任务 {out['task_id']}",
                        "text": json.dumps(
                            manifest_payload,
                            ensure_ascii=False,
                            indent=2,
                        ),
                    }
                    usage = out.get("usage") or {}
                    cost_val = usage.get("thirdPartyConsumeMoney") or usage.get("consumeMoney")
                    cost_note = f" · 实扣 ¥{cost_val}" if cost_val else ""
                    results = [manifest_result, video_res]
                    message = f"RunningHub 生成成功（{out['model']} · 任务 {out['task_id']}{cost_note}）"

                elif use_ark:
                    target_model = str(config.get("ark_video_model") or "").strip() or model
                    full_prompt = combined_prompt
                    if style_preset and style_preset != "无" and style_preset not in full_prompt:
                        full_prompt = f"{full_prompt}\n画面风格：{style_preset}".strip()

                    ark = ArkClient(api_key=ark_key, base_url=resolve_ark_base_url(config))
                    volc_ak, volc_sk = resolve_volc_ak_sk(config)
                    asset_mgr = VolcAssetManager(ak=volc_ak, sk=volc_sk) if (volc_ak and volc_sk) else None
                    cancel_ev = threading.Event()
                    run_state: dict[str, Any] = {"cancel_event": cancel_ev, "ark_task_id": ""}
                    with self._lock:
                        self._active_runs[node_id] = run_state

                    def _on_task_created(tid: str) -> None:
                        with self._lock:
                            run_state["ark_task_id"] = tid

                    try:
                        out = ark.generate_video(
                            model=target_model,
                            prompt=full_prompt,
                            mode=video_mode,
                            resolution=resolution,
                            duration=duration,
                            aspect=aspect,
                            generate_audio=generate_audio,
                            slots=slots,
                            output_dir=self.settings.output_dir(),
                            cancel_event=cancel_ev,
                            on_task_created=_on_task_created,
                            asset_manager=asset_mgr,
                        )
                    finally:
                        with self._lock:
                            if self._active_runs.get(node_id) is run_state:
                                self._active_runs.pop(node_id, None)
                    provider = f"ark:{out['model']}"
                    video_res = {
                        "kind": "video",
                        "label": f"{out['model']} · {resolution} {duration}s · 火山方舟",
                        "name": out["filename"],
                        "path": str(out["path"]),
                        "url": self._output_url(out["path"]),
                    }
                    manifest_result = {
                        "kind": "text",
                        "label": f"火山方舟任务 {out['task_id']}",
                        "text": json.dumps(
                            {
                                "provider": "volcengine-ark",
                                "task_id": out["task_id"],
                                "model": out["model"],
                                "mode": video_mode,
                                "resolution": resolution,
                                "duration": duration,
                                "aspect": aspect,
                                "mentionedTags": mentioned,
                                "remote_url": out["remote_url"],
                            },
                            ensure_ascii=False,
                            indent=2,
                        ),
                    }
                    results = [manifest_result, video_res]
                    message = f"火山方舟生成成功（{out['model']} · 任务 {out['task_id']}）"
                else:
                    if not allow_mock:
                        raise ValueError("未配置火山方舟 API Key，请在右上角「设置」中填入 ARK API Key")

                    provider = f"omni-local:{model}"
                    video_res = self._render_omni_video_mp4(
                        node_name,
                        combined_prompt,
                        aspect if aspect != "自适应" else "9:16",
                        model,
                        video_mode,
                        resolution,
                        duration,
                        slots,
                        matched_tags,
                        generate_audio=generate_audio,
                    )
                    if video_res is None:
                        video_res = self._render_omni_preview(
                            node_name,
                            combined_prompt,
                            aspect if aspect != "自适应" else "9:16",
                            model,
                            video_mode,
                            resolution,
                            duration,
                            slots,
                            matched_tags,
                        )
                    manifest = {
                        "mode": video_mode,
                        "model": model,
                        "resolution": resolution,
                        "duration": duration,
                        "aspect": aspect,
                        "style": style_preset or None,
                        "batchCount": int(card.get("batchCount") or 1),
                        "mentionedTags": mentioned,
                        "missingTags": missing_tags,
                        "boundRefs": [
                            {
                                "tag": s["tag"],
                                "kind": s["kind"],
                                "source": s["source"],
                                "name": s["name"],
                                "ready": s["ready"],
                                "url": s["url"],
                            }
                            for s in slots
                        ],
                        "prompt": combined_prompt,
                    }
                    manifest_result = {
                        "kind": "text",
                        "label": f"全能参考清单 ({len(slots)} 素材 / {len(matched_tags)} 引用)",
                        "text": json.dumps(manifest, ensure_ascii=False, indent=2),
                    }
                    results = [manifest_result, video_res]
                    message = (
                        f"本地预览成片已生成：{len(slots)} 个素材，解析 {len(matched_tags)} 个 @引用（填火山方舟 Key 后自动切换云端）"
                        + (f"（未绑定：{', '.join(missing_tags)}）" if missing_tags else "")
                    )

            elif node_type == "transition":
                model = str(card.get("model") or "rh:magi-2-flf")
                rh_key = resolve_rh_key(config)
                if rh_key:
                    slots = self._collect_omni_slots(card, upstream)
                    img_slots = [s for s in slots if s.get("kind") == "image"]
                    if not img_slots:
                        raise ValueError("首尾帧转场节点请至少连接 1 张首帧图片（最多 2 张首尾帧）")
                    tr_mode = "firstLastFrame" if len(img_slots) >= 2 else "firstFrame"
                    tr_duration = int(card.get("duration") or 5)
                    tr_resolution = str(card.get("resolution") or ("1080p" if "magi" in model.lower() else "720p"))
                    tr_aspect = str(card.get("aspect") or "自适应")
                    tr_audio = card.get("generateAudio", True) is not False

                    rh = RunningHubVideoClient(api_key=rh_key, base_url=resolve_rh_base_url(config))
                    cancel_ev = threading.Event()
                    run_state: dict[str, Any] = {"cancel_event": cancel_ev, "ark_task_id": ""}
                    with self._lock:
                        self._active_runs[node_id] = run_state
                    try:
                        out = rh.generate_video(
                            model=model,
                            prompt=combined_prompt,
                            mode=tr_mode,
                            resolution=tr_resolution,
                            duration=tr_duration,
                            aspect=tr_aspect,
                            generate_audio=tr_audio,
                            slots=img_slots[:2],
                            output_dir=self.settings.output_dir(),
                            seed=card.get("seed"),
                            cancel_event=cancel_ev,
                        )
                    finally:
                        with self._lock:
                            if self._active_runs.get(node_id) is run_state:
                                self._active_runs.pop(node_id, None)

                    eff_res = str(out.get("resolution") or tr_resolution)
                    eff_dur = int(out.get("duration") or tr_duration)
                    provider = f"runninghub:{out['model']}"
                    usage = out.get("usage") or {}
                    cost_val = usage.get("thirdPartyConsumeMoney") or usage.get("consumeMoney")
                    cost_note = f" · 实扣 ¥{cost_val}" if cost_val else ""
                    results = [
                        {
                            "kind": "video",
                            "label": f"{out['model']} · {eff_res} {eff_dur}s",
                            "name": out["filename"],
                            "path": str(out["path"]),
                            "url": self._output_url(out["path"]),
                        }
                    ]
                    message = f"RunningHub 图生/首尾帧生成成功（{out['model']} · 任务 {out['task_id']}{cost_note}）"
                else:
                    if not allow_mock:
                        raise ValueError("未配置 RunningHub API Key，无法发起云端视频生成")
                    provider = f"preview:{model}"
                    preview = self._render_preview_image(
                        f"{node_name} (Transition Preview)",
                        combined_prompt or "First-last frame transition preview",
                        str(card.get("aspect") or "16:9"),
                        model,
                    )
                    preview["label"] = f"{model} · 转场预览帧"
                    results = [preview]
                    message = "已完成转场占位预览（配置 RunningHub API Key 后可接入云端视频）"

            elif node_type in {"audio", "ttsIndex"}:
                model = str(card.get("model") or "h3-audio")
                if not allow_mock and not config.get("runninghub_api_key"):
                    raise ValueError("未配置 RunningHub API Key，无法发起音频/TTS 生成")
                provider = f"preview:{model}"
                results = [
                    {
                        "kind": "text",
                        "label": f"{model} · 音频任务回执",
                        "text": f"[模拟音频回执] 模型: {model}\n内容: {combined_prompt or '(未提供台词/描述)'}",
                    }
                ]
                message = "已生成音频占位回执"

            elif node_type in {"videoEdit", "gallery", "save"}:
                if not assets and not texts:
                    raise ValueError("请先连接至少一个已运行的上游节点")
                if node_type == "save":
                    archive_dir = self.settings.output_dir() / "archived"
                    archive_dir.mkdir(parents=True, exist_ok=True)
                    archived: list[dict[str, Any]] = []
                    for item in assets:
                        src_path = Path(str(item.get("path") or ""))
                        if src_path.exists() and src_path.is_file():
                            dst = archive_dir / f"{uuid4().hex[:6]}-{src_path.name}"
                            shutil.copy2(src_path, dst)
                            archived.append({**item, "path": str(dst), "url": self._output_url(dst), "label": f"已归档 · {src_path.name}"})
                        else:
                            archived.append(item)
                    results = archived or [{"kind": "text", "label": "已归档文本", "text": combined_prompt}]
                    message = f"已归档 {len(results)} 项产物到输出目录"
                else:
                    results = assets if assets else [{"kind": "text", "label": "汇总内容", "text": combined_prompt}]
                    message = f"已汇总 {len(results)} 项上游产物"
            else:
                results = [{"kind": "text", "label": "输出", "text": combined_prompt or "OK"}]

            duration_ms = int((time.perf_counter() - started) * 1000)
            for item in results:
                p_str = str(item.get("path") or "").strip()
                if p_str and item.get("kind") in ("image", "video"):
                    p_obj = Path(p_str)
                    if p_obj.exists() and p_obj.is_file():
                        self._save_output_meta(
                            p_obj,
                            card,
                            provider,
                            combined_prompt,
                            duration_ms=duration_ms,
                            started_at=started_at,
                        )
            task = self._record_task(
                {
                    "id": f"task-{uuid4().hex[:10]}",
                    "node_id": node_id,
                    "node_name": node_name,
                    "node_type": node_type,
                    "status": "done",
                    "message": message,
                    "provider": provider,
                    "created_at": started_at,
                    "finished_at": _now_iso(),
                    "duration_ms": duration_ms,
                }
            )
            return {"success": True, "results": results, "provider": provider, "message": message, "task": task}
        except Exception as exc:
            duration_ms = int((time.perf_counter() - started) * 1000)
            self._record_task(
                {
                    "id": f"task-{uuid4().hex[:10]}",
                    "node_id": node_id,
                    "node_name": node_name,
                    "node_type": node_type,
                    "status": "error",
                    "message": str(exc),
                    "provider": provider,
                    "created_at": started_at,
                    "finished_at": _now_iso(),
                    "duration_ms": duration_ms,
                }
            )
            raise
