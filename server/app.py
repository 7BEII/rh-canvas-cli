from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from flask import Flask, jsonify, request, send_file, send_from_directory

from .ark_client import ArkClient, resolve_ark_base_url, resolve_ark_key
from .asset_store import AssetStore, kind_for_suffix, mime_for_suffix
from .project_store import ProjectCorruptError, ProjectStore, SnapshotTooLargeError
from .prompt_completer import complete_missing_prompts_in_snapshot
from .rhtv_mcp_client import DEFAULT_BRIDGE_URL, RhtvMcpClient, compute_card_sync_hash, extract_rhtv_canvas_id
from .runninghub_client import RunningHubVideoClient, resolve_rh_base_url, resolve_rh_key
from .settings_store import SettingsStore
from .tensor_client import TensorCanvasClient, resolve_tensor_base_url, resolve_tensor_key
from .workflow_runner import WorkflowRunner
from .zip_bundle import (
    export_project_zip,
    export_selected_projects_zip,
    export_workspace_zip,
    import_canvas_zip,
    import_project_zip,
    import_workspace_zip,
)

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
DIST_DIR = ROOT_DIR / "dist"
SERVER_BOOT_ID = uuid4().hex[:10]


def _spawn_relauncher(host: str, port: int) -> None:
    """Spawn a detached helper that waits for the port to close, then starts a fresh server."""
    relauncher_code = (
        "import os, socket, subprocess, sys, time\n"
        f"host = {host!r}\n"
        f"port = {int(port)}\n"
        f"root = {str(ROOT_DIR)!r}\n"
        "deadline = time.monotonic() + 8.0\n"
        "while time.monotonic() < deadline:\n"
        "    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)\n"
        "    try:\n"
        "        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)\n"
        "        s.bind((host, port))\n"
        "        s.close()\n"
        "        break\n"
        "    except OSError:\n"
        "        s.close()\n"
        "        time.sleep(0.15)\n"
        "kwargs = {'cwd': root, 'env': os.environ.copy()}\n"
        "if os.name == 'nt':\n"
        "    kwargs['creationflags'] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW\n"
        "else:\n"
        "    kwargs['start_new_session'] = True\n"
        "subprocess.Popen([sys.executable, '-m', 'server.app'], **kwargs)\n"
    )
    kwargs: dict[str, Any] = {"cwd": str(ROOT_DIR), "env": os.environ.copy()}
    if os.name == "nt":
        kwargs["creationflags"] = (
            subprocess.DETACHED_PROCESS
            | subprocess.CREATE_NEW_PROCESS_GROUP
            | subprocess.CREATE_NO_WINDOW
        )
    else:
        kwargs["start_new_session"] = True
    subprocess.Popen([sys.executable, "-c", relauncher_code], **kwargs)


def _json_error(error: Exception | str, status: int = 400):
    return jsonify({"success": False, "error": str(error)}), status


def create_app() -> Flask:
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024

    @app.errorhandler(413)
    def handle_too_large(_err):
        return _json_error("上传文件超过服务器 512MB 限制", 413)

    projects = ProjectStore(DATA_DIR / "projects")
    assets = AssetStore(DATA_DIR / "assets")
    settings = SettingsStore(DATA_DIR / "settings.json", DATA_DIR / "outputs")
    mcp_client = RhtvMcpClient(bridge_url="")
    runner = WorkflowRunner(settings, mcp_client=mcp_client)

    @app.get("/api/health")
    def health():
        cfg = settings.load()
        return jsonify(
            {
                "success": True,
                "service": "rh-canvas-cli",
                "version": "1.1.0",
                "boot_id": SERVER_BOOT_ID,
                "output_dir": str(settings.output_dir()),
                "has_ark_key": bool(resolve_ark_key(cfg)),
                "has_runninghub_key": bool(str(cfg.get("runninghub_api_key") or "").strip()),
                "has_tensor_key": bool(resolve_tensor_key(cfg)),
                "has_llm_key": bool(str(cfg.get("llm_api_key") or "").strip()),
                "rhtv_mcp_enabled": bool(cfg.get("rhtv_mcp_enabled", True)),
                "canvas_run_mode": str(cfg.get("canvas_run_mode") or "mcp_first"),
                "mcp_fallback_to_api": bool(cfg.get("mcp_fallback_to_api", True)),
            }
        )

    @app.post("/api/server/restart")
    def restart_server():
        global SERVER_BOOT_ID
        old_boot_id = SERVER_BOOT_ID
        # Clean in-process soft restart so Windows job-object hosted processes never die permanently.
        try:
            new_cfg = settings.load()
            mcp_client.bridge_url = str(new_cfg.get("rhtv_mcp_bridge_url") or DEFAULT_BRIDGE_URL).rstrip("/")
            if getattr(mcp_client, "_proc", None) is not None:
                try:
                    mcp_client._proc.terminate()
                except Exception:
                    pass
                mcp_client._proc = None
        except Exception:
            pass
        SERVER_BOOT_ID = uuid4().hex[:10]
        return jsonify({
            "success": True,
            "restarting": True,
            "soft_restart": True,
            "boot_id": old_boot_id,
            "next_boot_id": SERVER_BOOT_ID,
        })

    @app.post("/api/ark/test")
    def test_ark_connection():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        cfg = settings.load()
        api_key = str(payload.get("ark_api_key") or resolve_ark_key(cfg)).strip()
        base_url = str(payload.get("ark_base_url") or resolve_ark_base_url(cfg)).strip()
        try:
            res = ArkClient(api_key=api_key, base_url=base_url).test_connection()
            return jsonify(res)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/runninghub/test")
    def test_runninghub_connection():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        cfg = settings.load()
        api_key = str(payload.get("runninghub_api_key") or resolve_rh_key(cfg)).strip()
        base_url = str(payload.get("runninghub_base_url") or resolve_rh_base_url(cfg)).strip()
        try:
            res = RunningHubVideoClient(api_key=api_key, base_url=base_url).test_connection()
            return jsonify(res)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/tensor/test")
    def test_tensor_connection():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        cfg = settings.load()
        api_key = str(payload.get("tensor_api_key") or resolve_tensor_key(cfg)).strip()
        base_url = str(payload.get("tensor_base_url") or resolve_tensor_base_url(cfg)).strip()
        try:
            res = TensorCanvasClient(api_key=api_key, base_url=base_url).test_connection()
            return jsonify(res)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/rhtv/test")
    def test_rhtv_mcp_connection():
        try:
            res = mcp_client.test_connection()
            return jsonify(res)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.get("/api/rhtv/auth/account")
    def rhtv_auth_account():
        try:
            return jsonify(mcp_client.get_account())
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/rhtv/auth/start")
    def rhtv_auth_start():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        force_switch = bool(payload.get("force_switch", False))
        try:
            return jsonify(mcp_client.start_auth(force_switch=force_switch))
        except Exception as exc:
            return _json_error(exc, 400)

    @app.get("/api/rhtv/auth/status")
    def rhtv_auth_status():
        auth_id = str(request.args.get("authorization_id") or "").strip()
        try:
            return jsonify(mcp_client.check_auth_status(auth_id))
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/rhtv/auth/logout")
    def rhtv_auth_logout():
        try:
            return jsonify(mcp_client.logout())
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/rhtv/sync/pull-all")
    def rhtv_sync_pull_all():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        # RH 同步拉取统一落入测试版本，与上线版本数据严格隔离
        default_stage = "test"
        skip_untitled = bool(payload.get("skip_untitled", True))
        max_nodes = int(payload.get("max_nodes", 120))
        try:
            res = mcp_client.pull_all_canvases(
                projects,
                default_stage=default_stage,
                skip_untitled=skip_untitled,
                max_nodes=max_nodes,
            )
            return jsonify(res)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/rhtv/sync/pull-item")
    def rhtv_sync_pull_item():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        cid = str(payload.get("canvas_id") or "").strip()
        if not cid:
            return _json_error("缺少 canvas_id", 400)
        # RH 同步拉取统一落入测试版本，只匹配/更新 test 分区，绝不覆盖 online
        default_stage = "test"
        skip_untitled = bool(payload.get("skip_untitled", True))
        skip_unchanged = bool(payload.get("skip_unchanged", True))
        max_nodes = int(payload.get("max_nodes", 120))
        name = str(payload.get("name") or "").strip()
        ncount = int(payload.get("node_count") or 0)
        remote_updated = str(payload.get("updated_time") or "").strip()
        if skip_untitled and (name.lower() == "untitled" or name == "未命名项目") and ncount <= 4:
            return jsonify({"success": True, "action": "skipped", "canvas_id": cid, "name": name or "未命名", "reason": "临时/空画布"})
        if max_nodes > 0 and ncount > max_nodes:
            return jsonify({"success": True, "action": "skipped", "canvas_id": cid, "name": name, "reason": f"节点数 {ncount} 超过单次同步上限 {max_nodes}"})
        if skip_unchanged and remote_updated:
            existing = projects.find_by_rhtv_canvas_id(cid, stage=default_stage)
            if existing is not None:
                rb = existing.get("rhtv_binding") if isinstance(existing.get("rhtv_binding"), dict) else {}
                prev_updated = str(rb.get("remote_updated_at") or "").strip()
                prev_nodes = int(rb.get("node_count") or 0)
                if prev_updated and prev_updated == remote_updated and (ncount <= 0 or prev_nodes == ncount):
                    return jsonify({
                        "success": True,
                        "action": "skipped",
                        "canvas_id": cid,
                        "project_id": str(existing.get("id") or ""),
                        "name": str(existing.get("name") or name or cid),
                        "reason": "远端未更新，已跳过",
                    })
        meta: dict[str, Any] = {
            "id": cid,
            "name": name,
            "thumbnail": str(payload.get("thumbnail") or "").strip(),
            "updatedTime": str(payload.get("updated_time") or "").strip(),
        }
        if isinstance(payload.get("remote_order"), int):
            meta["_remote_order"] = payload.get("remote_order")
        try:
            res = mcp_client.pull_single_canvas(
                canvas_id=cid,
                project_store=projects,
                meta=meta,
                default_stage=default_stage,
                match_stage=default_stage,
            )
            return jsonify({"success": True, **res})
        except Exception as exc:
            return _json_error(exc, 400)

    @app.get("/api/rhtv/canvases")
    def rhtv_list_remote_canvases():
        space = str(request.args.get("space") or "personal").strip() or "personal"
        try:
            remote_items = mcp_client.list_remote_canvases(space=space)
            local_projects = projects.list()
            bound_by_cid: dict[str, dict[str, Any]] = {}
            for lp in local_projects:
                rb = lp.get("rhtv_binding") if isinstance(lp.get("rhtv_binding"), dict) else {}
                bcid = str(rb.get("canvas_id") or "").strip()
                if bcid:
                    lp_stage = str(lp.get("stage") or "test")
                    prev = bound_by_cid.get(bcid)
                    if prev is None or (prev.get("stage") != "test" and lp_stage == "test"):
                        bound_by_cid[bcid] = {
                            "project_id": str(lp.get("id") or ""),
                            "project_name": str(lp.get("name") or ""),
                            "stage": lp_stage,
                            "remote_updated_at": str(rb.get("remote_updated_at") or "").strip(),
                            "node_count": int(rb.get("node_count") or 0),
                        }
            canvases: list[dict[str, Any]] = []
            for idx, item in enumerate(remote_items):
                cid = str(item.get("id") or item.get("projectUuid") or item.get("uuid") or "").strip()
                if not cid:
                    continue
                raw_cover = str(item.get("thumbnail") or item.get("coverUrl") or "").strip()
                cover = "" if ("default_cover.png" in raw_cover.lower() or "/default/" in raw_cover.lower()) else raw_cover
                bound_info = bound_by_cid.get(cid)
                canvases.append(
                    {
                        "canvas_id": cid,
                        "name": str(item.get("name") or f"RH画布-{cid}").strip(),
                        "node_count": int(item.get("nodesCount") or 0),
                        "thumbnail": cover,
                        "updated_time": str(item.get("updatedTime") or ""),
                        "remote_order": idx,
                        "url": f"https://www.runninghub.cn/canvas/{cid}",
                        "bound_project_id": bound_info["project_id"] if bound_info else "",
                        "bound_project_name": bound_info["project_name"] if bound_info else "",
                        "bound_stage": bound_info["stage"] if bound_info else "",
                        "bound_remote_updated_at": bound_info["remote_updated_at"] if bound_info else "",
                        "bound_node_count": bound_info["node_count"] if bound_info else 0,
                    }
                )
            return jsonify({"success": True, "total": len(canvases), "canvases": canvases})
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/rhtv/bind")
    def rhtv_bind_project(project_id: str):
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        raw_input = str(payload.get("canvas_url") or payload.get("url") or payload.get("canvas_id") or "").strip()
        canvas_id = extract_rhtv_canvas_id(raw_input)
        if not canvas_id:
            return _json_error("请输入有效的 RunningHub 线上画布 URL 或 canvas_id", 400)
        preserve_name = bool(payload.get("preserve_name", True))
        try:
            rec = projects.get(project_id)
            meta: dict[str, Any] = {}
            if payload.get("canvas_name"):
                meta["name"] = str(payload.get("canvas_name")).strip()
            if payload.get("thumbnail"):
                meta["thumbnail"] = str(payload.get("thumbnail")).strip()
            if payload.get("updated_time"):
                meta["updatedTime"] = str(payload.get("updated_time")).strip()
            if isinstance(payload.get("remote_order"), int):
                meta["_remote_order"] = payload.get("remote_order")
            if not meta.get("name"):
                try:
                    remote_items = mcp_client.list_remote_canvases(space="personal")
                    for idx, item in enumerate(remote_items):
                        item_cid = str(item.get("id") or item.get("projectUuid") or item.get("uuid") or "").strip()
                        if item_cid == canvas_id:
                            meta = {**item, "_remote_order": idx}
                            break
                except Exception:
                    pass
            res = mcp_client.pull_single_canvas(
                canvas_id=canvas_id,
                project_store=projects,
                meta=meta or None,
                target_project_id=project_id,
                default_stage=str(rec.get("stage") or "test"),
                preserve_local_meta=preserve_name,
            )
            return jsonify({"success": True, **res})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/rhtv/pull")
    def rhtv_sync_pull_one(project_id: str):
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            rec = projects.get(project_id)
            if rec.get("stage") == "online":
                return _json_error("上线版本不支持直接拉取 RH 同步，请在测试版本拉取并测试保存后再发布上线", 400)
            rb = rec.get("rhtv_binding") if isinstance(rec.get("rhtv_binding"), dict) else {}
            raw_cid = str(payload.get("canvas_url") or payload.get("canvas_id") or rb.get("canvas_id") or "").strip()
            canvas_id = extract_rhtv_canvas_id(raw_cid) or raw_cid
            if not canvas_id:
                return _json_error("当前画布尚未绑定 RunningHub 线上画布，请先绑定或同步", 400)
            res = mcp_client.pull_single_canvas(
                canvas_id=canvas_id,
                project_store=projects,
                meta={"name": rb.get("canvas_name") or rec.get("name")},
                target_project_id=project_id,
                default_stage=str(rec.get("stage") or "test"),
                preserve_local_meta=True,
            )
            return jsonify({"success": True, **res})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/rhtv/push")
    def rhtv_sync_push_one(project_id: str):
        try:
            rec = projects.get(project_id)
            res = mcp_client.push_canvas_changes(record=rec, project_store=projects, data_root=DATA_DIR)
            return jsonify(res)
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/ai-complete-prompts")
    def ai_complete_project_prompts(project_id: str):
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        card_id = str(payload.get("card_id") or "").strip() or None
        overwrite = bool(payload.get("overwrite", False))
        vlm_model = str(payload.get("model") or "").strip() or None
        incoming_snapshot = payload.get("snapshot")
        try:
            rec = projects.get(project_id)
            snapshot = incoming_snapshot if isinstance(incoming_snapshot, dict) else rec.get("snapshot")
            if not isinstance(snapshot, dict):
                return _json_error("画布快照数据无效", 400)
            cfg = settings.load()
            result = complete_missing_prompts_in_snapshot(
                snapshot=snapshot,
                project_name=str(rec.get("name") or ""),
                config=cfg,
                data_root=DATA_DIR,
                card_id=card_id,
                overwrite=overwrite,
                vlm_model=vlm_model,
            )
            if result["updated_count"] > 0:
                updated_rec = projects.update(project_id, snapshot=snapshot)
            else:
                updated_rec = rec
            return jsonify({"success": True, **result, "project": updated_rec})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/run-canvas")
    def run_project_canvas(project_id: str):
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        mode = payload.get("mode")
        snapshot = payload.get("snapshot")
        target_node_key = str(payload.get("target_node_key") or "").strip() or None
        try:
            if isinstance(snapshot, dict):
                projects.update(project_id, snapshot=snapshot)
            rec = projects.get(project_id)
            run_id = runner.start_canvas_run_async(
                record=rec,
                project_store=projects,
                data_root=DATA_DIR,
                mode=str(mode) if mode else None,
                target_node_key=target_node_key,
            )
            return jsonify({"success": True, "run_id": run_id, "status": "running"}), 202
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.get("/api/canvas-runs")
    def list_canvas_runs_route():
        project_id = str(request.args.get("project_id") or "").strip() or None
        return jsonify({"success": True, "runs": runner.list_canvas_runs(project_id=project_id)})

    @app.get("/api/canvas-runs/<run_id>")
    def get_canvas_run_status(run_id: str):
        entry = runner.get_canvas_run(run_id)
        if entry is None:
            return _json_error("整画布运行任务不存在或服务已重启", 404)
        return jsonify({"success": True, **entry})

    @app.post("/api/canvas-runs/<run_id>/cancel")
    def cancel_canvas_run_route(run_id: str):
        return jsonify(runner.cancel_canvas_run(run_id))

    @app.get("/api/projects")
    def list_projects():
        stage = request.args.get("stage")
        try:
            items = projects.list(stage=stage)
        except ValueError as exc:
            return _json_error(exc, 400)
        return jsonify(
            {
                "success": True,
                "projects": items,
                "dirs": {
                    "online": str(projects.online_dir),
                    "test": str(projects.test_dir),
                },
            }
        )

    @app.post("/api/projects")
    def create_project():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            record = projects.create(
                name=str(payload.get("name") or "未命名画布"),
                snapshot=payload.get("snapshot"),
                stage=str(payload.get("stage") or "test"),
            )
            return jsonify({"success": True, "project": record}), 201
        except (ValueError, SnapshotTooLargeError) as exc:
            return _json_error(exc, 400)

    @app.get("/api/projects/<project_id>")
    def get_project(project_id: str):
        try:
            return jsonify({"success": True, "project": projects.get(project_id)})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except (ValueError, ProjectCorruptError) as exc:
            return _json_error(exc, 400)

    @app.put("/api/projects/<project_id>")
    def update_project(project_id: str):
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            existing = projects.get(project_id)
            next_binding = None
            rb = existing.get("rhtv_binding")
            snap = payload.get("snapshot")
            # Protect active/recent backend canvas-run results from being erased by stale browser autosaves
            if isinstance(snap, dict):
                active_runs = runner.list_canvas_runs(project_id=project_id, limit=3)
                run_updates: dict[str, Any] = {}
                for ar in active_runs:
                    if ar.get("status") == "running" and isinstance(ar.get("card_updates"), dict):
                        run_updates.update(ar["card_updates"])
                if run_updates:
                    for c in (snap.get("canvas") or {}).get("cards") or []:
                        if not isinstance(c, dict):
                            continue
                        upd = run_updates.get(str(c.get("id") or ""))
                        if not isinstance(upd, dict):
                            continue
                        existing_urls = {str(r.get("url") or "") for r in (c.get("results") or []) if isinstance(r, dict)}
                        merged = list(c.get("results") or [])
                        added = False
                        for nr in upd.get("results") or []:
                            if isinstance(nr, dict) and str(nr.get("url") or "") not in existing_urls:
                                merged.append(nr)
                                added = True
                        if added:
                            c["results"] = merged
                            c["activeResultIndex"] = len(merged) - 1
                            c["status"] = "done"
            if isinstance(rb, dict) and rb.get("canvas_id") and isinstance(snap, dict):
                cards = (snap.get("canvas") or {}).get("cards") or []
                is_dirty = any(
                    isinstance(c, dict)
                    and isinstance(c.get("rhtv"), dict)
                    and c["rhtv"].get("node_key")
                    and compute_card_sync_hash(c) != c["rhtv"].get("content_hash")
                    for c in cards
                )
                next_binding = {**rb, "sync_status": "local_dirty" if is_dirty else "synced"}
            record = projects.update(
                project_id,
                name=payload.get("name"),
                snapshot=snap,
                cover=payload.get("cover"),
                preview_video=payload.get("preview_video"),
                rhtv_binding=next_binding,
                app_config=payload.get("app_config"),
            )
            return jsonify({"success": True, "project": record})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except (ValueError, SnapshotTooLargeError, ProjectCorruptError) as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/stage")
    def move_project_stage(project_id: str):
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        target_stage = payload.get("stage")
        try:
            record = projects.move_stage(project_id, str(target_stage or ""))
            return jsonify({"success": True, "project": record})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except (ValueError, SnapshotTooLargeError, ProjectCorruptError) as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/<project_id>/duplicate")
    def duplicate_project(project_id: str):
        try:
            record = projects.duplicate(project_id)
            return jsonify({"success": True, "project": record}), 201
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except (ValueError, SnapshotTooLargeError) as exc:
            return _json_error(exc, 400)

    @app.delete("/api/projects/<project_id>")
    def delete_project(project_id: str):
        try:
            projects.delete(project_id)
            return jsonify({"success": True})
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except ValueError as exc:
            return _json_error(exc, 400)

    @app.route("/api/projects/export-zip", methods=["GET", "POST"])
    def export_selected_as_zip():
        if request.method == "GET":
            raw_ids = str(request.args.get("ids") or "").strip()
            project_ids = [x.strip() for x in raw_ids.split(",") if x.strip()]
        else:
            payload: dict[str, Any] = request.get_json(silent=True) or {}
            raw = payload.get("project_ids")
            project_ids = [str(pid).strip() for pid in raw if str(pid).strip()] if isinstance(raw, list) else []
        if not project_ids:
            return _json_error("请至少选择一个画布", 400)
        try:
            buf, download_name = export_selected_projects_zip(
                project_ids,
                projects=projects,
                assets=assets,
                settings=settings,
            )
            return send_file(
                buf,
                mimetype="application/zip",
                as_attachment=True,
                download_name=download_name,
            )
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(f"批量导出失败：{exc}", 400)

    @app.get("/api/projects/<project_id>/export-zip")
    def export_project_as_zip(project_id: str):
        try:
            buf, download_name = export_project_zip(
                project_id,
                projects=projects,
                assets=assets,
                settings=settings,
            )
            return send_file(
                buf,
                mimetype="application/zip",
                as_attachment=True,
                download_name=download_name,
            )
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/projects/import-zip")
    def import_project_from_zip():
        file = request.files.get("file")
        if file is None:
            return _json_error("缺少上传文件字段 file", 400)
        try:
            res = import_canvas_zip(
                file.stream,
                filename=str(file.filename or "canvas.zip"),
                projects=projects,
                assets=assets,
            )
            return jsonify(res), 201
        except (ValueError, SnapshotTooLargeError) as exc:
            return _json_error(exc, 400)
        except Exception as exc:
            return _json_error(f"导入 ZIP 失败：{exc}", 400)

    @app.get("/api/workspace/export-zip")
    def export_workspace_as_zip():
        raw_inc = str(request.args.get("include_secrets", "1")).strip().lower()
        include_secrets = raw_inc not in ("0", "false", "no")
        try:
            buf, download_name = export_workspace_zip(
                projects=projects,
                assets=assets,
                settings=settings,
                include_secrets=include_secrets,
            )
            return send_file(
                buf,
                mimetype="application/zip",
                as_attachment=True,
                download_name=download_name,
            )
        except Exception as exc:
            return _json_error(f"导出全量迁移包失败：{exc}", 400)

    @app.post("/api/workspace/import-zip")
    def import_workspace_from_zip():
        file = request.files.get("file")
        if file is None:
            return _json_error("缺少上传文件字段 file", 400)
        try:
            res = import_workspace_zip(
                file.stream,
                filename=str(file.filename or "migration.zip"),
                projects=projects,
                assets=assets,
                settings=settings,
            )
            return jsonify(res), 201
        except (ValueError, SnapshotTooLargeError) as exc:
            return _json_error(exc, 400)
        except Exception as exc:
            return _json_error(f"导入迁移包失败：{exc}", 400)

    @app.post("/api/assets/input")
    def upload_input_asset():
        file = request.files.get("file")
        if file is None:
            return _json_error("缺少上传文件字段 file", 400)
        try:
            asset = assets.save_upload(file)
            return jsonify({"success": True, "asset": asset}), 201
        except ValueError as exc:
            return _json_error(exc, 400)

    @app.get("/api/assets/input/<path:asset_name>")
    def serve_input_asset(asset_name: str):
        try:
            target = assets.resolve_input(asset_name)
            mime = mime_for_suffix(target.suffix, kind_for_suffix(target.suffix))
            return send_file(target, mimetype=mime, conditional=True)
        except FileNotFoundError as exc:
            return _json_error(exc, 404)
        except ValueError as exc:
            return _json_error(exc, 400)

    @app.get("/api/outputs")
    def list_outputs():
        import json
        from urllib.parse import quote
        from datetime import datetime, timezone

        root = settings.output_dir()
        meta_map: dict[str, Any] = {}
        meta_path = root / ".meta.json"
        if meta_path.exists():
            try:
                raw_meta = json.loads(meta_path.read_text(encoding="utf-8"))
                if isinstance(raw_meta, dict):
                    meta_map = raw_meta
            except Exception:
                meta_map = {}

        items: list[dict[str, Any]] = []
        for sub, kind, exts in [
            ("videos", "video", {".mp4", ".mov", ".webm"}),
            ("images", "image", {".png", ".jpg", ".jpeg", ".webp"}),
        ]:
            folder = root / sub
            if not folder.exists():
                continue
            for p in folder.iterdir():
                if not p.is_file() or p.suffix.lower() not in exts:
                    continue
                st = p.stat()
                rel = f"{sub}/{p.name}"
                items.append(
                    {
                        "name": p.name,
                        "rel_path": rel,
                        "kind": kind,
                        "url": f"/api/outputs/{quote(rel)}",
                        "size": st.st_size,
                        "mtime": st.st_mtime,
                        "created_at": datetime.fromtimestamp(st.st_mtime, tz=timezone.utc).isoformat(),
                        "meta": meta_map.get(rel),
                    }
                )
        items.sort(key=lambda x: x["mtime"], reverse=True)
        return jsonify({"success": True, "outputs": items[:150]})

    @app.delete("/api/outputs/<path:rel_path>")
    def delete_output_asset(rel_path: str):
        root = settings.output_dir()
        target = (root / rel_path).resolve()
        if root not in target.parents and target != root:
            return _json_error("非法输出路径", 400)
        if not target.exists() or not target.is_file():
            return _json_error("文件不存在", 404)
        target.unlink()
        return jsonify({"success": True})

    @app.get("/api/outputs/<path:rel_path>")
    def serve_output_asset(rel_path: str):
        root = settings.output_dir()
        target = (root / rel_path).resolve()
        if root not in target.parents and target != root:
            return _json_error("非法输出路径", 400)
        if not target.exists() or not target.is_file():
            return _json_error("输出文件不存在", 404)
        mime = mime_for_suffix(target.suffix, kind_for_suffix(target.suffix))
        return send_file(target, mimetype=mime, conditional=True)

    @app.get("/api/config")
    def get_config():
        return jsonify({"success": True, "config": settings.load()})

    @app.post("/api/config")
    def save_config():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        try:
            updated = settings.save(payload)
            return jsonify({"success": True, "config": updated})
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/nodes/run")
    def run_node():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        card = payload.get("card")
        upstream = payload.get("upstream") or []
        if not isinstance(card, dict):
            return _json_error("缺少节点数据 card", 400)
        try:
            result = runner.run_node(card, upstream if isinstance(upstream, list) else [])
            return jsonify(result)
        except Exception as exc:
            return _json_error(exc, 400)

    @app.post("/api/nodes/run-async")
    def run_node_async():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        card = payload.get("card")
        upstream = payload.get("upstream") or []
        if not isinstance(card, dict):
            return _json_error("缺少节点数据 card", 400)
        run_id = runner.start_node_async(card, upstream if isinstance(upstream, list) else [])
        return jsonify({"success": True, "run_id": run_id, "status": "running"}), 202

    @app.get("/api/nodes/runs/<run_id>")
    def get_node_run(run_id: str):
        entry = runner.get_async_run(run_id)
        if entry is None:
            return _json_error("运行任务不存在或已重启丢失", 404)
        return jsonify({"success": True, **entry})

    @app.post("/api/nodes/cancel")
    def cancel_node():
        payload: dict[str, Any] = request.get_json(silent=True) or {}
        node_id = str(payload.get("node_id") or "").strip()
        if not node_id:
            return _json_error("缺少 node_id", 400)
        return jsonify(runner.cancel_node(node_id))

    @app.get("/api/tasks")
    def list_tasks():
        limit = min(200, max(1, int(request.args.get("limit", "50"))))
        return jsonify({"success": True, "tasks": runner.list_tasks(limit=limit)})

    # Serve built Vue SPA when dist/ exists (single-command production mode)
    @app.get("/")
    def spa_index():
        if (DIST_DIR / "index.html").exists():
            return send_from_directory(DIST_DIR, "index.html")
        return jsonify(
            {
                "success": True,
                "message": "RH Canvas Studio backend is running. Run `pnpm dev` for dev UI or `pnpm build` for bundled UI.",
            }
        )

    @app.get("/<path:asset_path>")
    def spa_static(asset_path: str):
        if asset_path.startswith("api/"):
            return _json_error("API route not found", 404)
        candidate = DIST_DIR / asset_path
        if candidate.exists() and candidate.is_file():
            return send_from_directory(DIST_DIR, asset_path)
        if (DIST_DIR / "index.html").exists():
            return send_from_directory(DIST_DIR, "index.html")
        return _json_error("Not found", 404)

    return app


def main() -> None:
    host = os.environ.get("RH_CANVAS_HOST", "127.0.0.1")
    port = int(os.environ.get("RH_CANVAS_PORT", "5188"))
    app = create_app()
    print(f"RH Canvas Studio Backend running at http://{host}:{port}")
    app.run(host=host, port=port, debug=False, threaded=True)


if __name__ == "__main__":
    main()
