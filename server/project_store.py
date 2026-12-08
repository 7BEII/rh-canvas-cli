from __future__ import annotations

import copy
import json
import os
import re
import threading
import unicodedata
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

SCHEMA_VERSION = 1
DEFAULT_PROJECT_NAME = "未命名画布"
MAX_PROJECT_NAME_LENGTH = 80
DEFAULT_MAX_SNAPSHOT_BYTES = 10 * 1024 * 1024
PROJECT_ID_PATTERN = re.compile(r"^canvas-[0-9a-f]{32}$")
APP_ID_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,63}$")
SLOT_KEY_PATTERN = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}$")
VALID_SLOT_KINDS = ("image", "video", "audio", "text")
STAGE_ONLINE = "online"
STAGE_TEST = "test"
VALID_STAGES = (STAGE_ONLINE, STAGE_TEST)


def normalize_stage(raw: Any, *, default: str = STAGE_TEST, strict: bool = False) -> str:
    val = str(raw or "").strip().lower()
    if val in VALID_STAGES:
        return val
    if not val and not strict:
        return default
    if strict:
        raise ValueError("无效的画布分区，仅支持 online 或 test")
    return default


class ProjectCorruptError(ValueError):
    """Raised when a project file exists but is not valid JSON."""


class SnapshotTooLargeError(ValueError):
    """Raised when a snapshot exceeds the configured byte cap."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_name(raw: Any) -> str:
    text = unicodedata.normalize("NFKC", str(raw or "")).strip()
    text = re.sub(r"[\r\n\t]+", " ", text)
    if not text:
        return DEFAULT_PROJECT_NAME
    return text[:MAX_PROJECT_NAME_LENGTH]


def _default_snapshot() -> dict[str, Any]:
    return {
        "format": "rh-canvas",
        "version": 1,
        "exportedAt": _now_iso(),
        "schemaVersion": SCHEMA_VERSION,
        "canvas": {
            "cards": [],
            "seq": 1,
            "viewport": {"x": 0, "y": 0, "z": 1},
        },
    }


def _cards_from_snapshot(snapshot: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(snapshot, dict):
        return []
    canvas = snapshot.get("canvas")
    if isinstance(canvas, dict) and isinstance(canvas.get("cards"), list):
        return [c for c in canvas["cards"] if isinstance(c, dict)]
    if isinstance(snapshot.get("cards"), list):
        return [c for c in snapshot["cards"] if isinstance(c, dict)]
    return []


def _card_primary_kind(card: dict[str, Any]) -> str:
    ctype = str(card.get("type") or "")
    if ctype == "source":
        mk = str(card.get("mediaKind") or "").lower()
        if mk in VALID_SLOT_KINDS:
            return mk
        results = card.get("results") or []
        if isinstance(results, list) and results and isinstance(results[0], dict):
            rk = str(results[0].get("kind") or "").lower()
            if rk in VALID_SLOT_KINDS:
                return rk
        return "image"
    if ctype in ("video", "transition", "videoEdit"):
        return "video"
    if ctype in ("image",):
        return "image"
    if ctype in ("audio", "ttsIndex"):
        return "audio"
    if ctype in ("prompt", "storyboard", "shotExtract"):
        return "text"
    if ctype in ("save", "gallery"):
        refs = card.get("refs") or []
        if isinstance(refs, list) and refs and isinstance(refs[0], dict):
            rk = str(refs[0].get("kind") or "").lower()
            if rk in VALID_SLOT_KINDS:
                return rk
    return "video"


def default_app_id_for_project(project_id: str) -> str:
    suffix = project_id.removeprefix("canvas-")[:8]
    return f"app-{suffix or 'online'}"


def infer_default_app_config(record: dict[str, Any]) -> dict[str, Any]:
    """Infer a ready-to-use app_config (loadimage -> save_video) using DAG topology and semantics."""
    project_id = str(record.get("id") or "")
    cards = _cards_from_snapshot(record.get("snapshot"))
    by_id = {str(c.get("id") or ""): c for c in cards if c.get("id")}

    # Build directed adjacency (upstream -> downstream) and referenced set
    adj: dict[str, list[str]] = {}
    referenced_ids: set[str] = set()
    for c in cards:
        cid = str(c.get("id") or "")
        for r in c.get("refs") or []:
            if isinstance(r, dict) and r.get("from"):
                src = str(r["from"])
                referenced_ids.add(src)
                adj.setdefault(src, []).append(cid)

    def _can_reach(src_id: str, dst_id: str) -> bool:
        if not src_id or not dst_id:
            return False
        seen = {src_id}
        stack = [src_id]
        while stack:
            cur = stack.pop()
            if cur == dst_id:
                return True
            for nxt in adj.get(cur, []):
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        return False

    def _is_depth_video(c: dict[str, Any]) -> bool:
        mc = str(((c.get("rhtv") or {}).get("model_code")) or c.get("model") or "").lower()
        nm = str(c.get("name") or "")
        return "depth" in mc or "深度捕捉" in nm

    # 1. Pick best default output node FIRST (prefer final non-depth sink video connected to a character/image pipeline)
    chosen_out: dict[str, Any] | None = None
    out_candidates = [
        c for c in cards
        if c.get("type") in ("save", "videoEdit", "video", "transition") and not _is_depth_video(c)
    ]
    sink_video = [c for c in out_candidates if str(c.get("id") or "") not in referenced_ids]
    pool_out = sink_video or out_candidates
    if pool_out:
        def _out_score(c: dict[str, Any]) -> tuple[int, int, int, int]:
            nm = str(c.get("name") or "").lower()
            is_test = 1 if ("测试" in nm or "test" in nm) else 0
            refs = c.get("refs") or []
            has_gen_img_up = 1 if any(
                isinstance(r, dict) and (by_id.get(str(r.get("from") or "")) or {}).get("type") == "image"
                for r in refs
            ) else 0
            has_video_ref = 1 if any(isinstance(r, dict) and r.get("kind") == "video" for r in refs) else 0
            return (1 - is_test, has_gen_img_up, has_video_ref, len(refs))

        chosen_out = max(pool_out, key=_out_score)
    else:
        img_candidates = [c for c in cards if c.get("type") == "image"]
        if img_candidates:
            chosen_out = img_candidates[-1]

    out_id = str(chosen_out.get("id") or "") if chosen_out is not None else ""

    # 2. Pick best default input node (must be user portrait source image reachable to chosen_out)
    image_sources = [c for c in cards if c.get("type") == "source" and _card_primary_kind(c) == "image"]
    reachable_sources = [c for c in image_sources if out_id and _can_reach(str(c.get("id") or ""), out_id)]
    candidate_sources = reachable_sources or image_sources

    NON_PORTRAIT_WORDS = ("场景", "背景", "服装", "造型", "衣服", "道具", "配饰", "小羊", "固定角色", "裁剪")
    PORTRAIT_WORDS = ("人脸", "头像", "客户", "原头像", "人物", "主体", "face", "subject")
    SCENE_PROMPT_WORDS = ("空镜头", "空场景", "去掉场景", "环境空镜")
    CHAR_PROMPT_WORDS = ("三视图", "人物", "人像", "人脸", "女孩", "男孩", "头部", "面部")

    chosen_in: dict[str, Any] | None = None
    if candidate_sources:
        def _in_score(c: dict[str, Any]) -> tuple[int, int, int, int, int]:
            cid = str(c.get("id") or "")
            nm = str(c.get("name") or "")
            nm_low = nm.lower()
            is_non_portrait = 1 if any(w in nm for w in NON_PORTRAIT_WORDS) else 0
            is_portrait_name = 1 if any(w in nm_low for w in PORTRAIT_WORDS) else 0
            is_generic_image_name = 1 if nm_low in ("image", "image1", "image2") else 0

            # Inspect immediate downstream image generation nodes consuming this source
            feeds_char_first = 0
            feeds_scene_only = 0
            consumers = [by_id[nid] for nid in adj.get(cid, []) if nid in by_id]
            img_consumers = [cc for cc in consumers if cc.get("type") == "image"]
            if img_consumers:
                for cc in img_consumers:
                    pr = str(cc.get("prompt") or "") + " " + str(cc.get("name") or "")
                    is_scene_node = any(w in pr for w in SCENE_PROMPT_WORDS) or (
                        "场景" in str(cc.get("name") or "") and not any(w in pr for w in CHAR_PROMPT_WORDS)
                    )
                    img_refs = [
                        str(r.get("from") or "")
                        for r in (cc.get("refs") or [])
                        if isinstance(r, dict) and r.get("kind") == "image"
                    ]
                    if not is_scene_node and img_refs and img_refs[0] == cid:
                        feeds_char_first = 1
                    elif is_scene_node:
                        feeds_scene_only = 1
                if feeds_char_first:
                    feeds_scene_only = 0

            return (
                1 - feeds_scene_only,
                1 - is_non_portrait,
                feeds_char_first,
                is_portrait_name,
                1 - is_generic_image_name,
            )

        # Preserve original order on ties by picking first max
        best_score = None
        for c in candidate_sources:
            sc = _in_score(c)
            if best_score is None or sc > best_score:
                best_score = sc
                chosen_in = c

    inputs: list[dict[str, Any]] = []
    if chosen_in is not None:
        inputs.append(
            {
                "key": "loadimage",
                "label": str(chosen_in.get("name") or "输入图片"),
                "node_id": str(chosen_in.get("id") or ""),
                "kind": "image",
                "required": True,
            }
        )

    outputs: list[dict[str, Any]] = []
    if chosen_out is not None:
        out_kind = _card_primary_kind(chosen_out)
        outputs.append(
            {
                "key": "save_video" if out_kind == "video" else f"save_{out_kind}",
                "label": str(chosen_out.get("name") or ("输出视频" if out_kind == "video" else "输出产物")),
                "node_id": out_id,
                "kind": out_kind,
            }
        )

    return {
        "enabled": True,
        "app_id": default_app_id_for_project(project_id),
        "description": "",
        "inputs": inputs,
        "outputs": outputs,
    }


def normalize_app_config(raw: Any, record: dict[str, Any], *, strict: bool = False) -> dict[str, Any]:
    """Validate and normalize app_config against the project's cards."""
    inferred = infer_default_app_config(record)
    if not isinstance(raw, dict):
        return inferred

    cards = _cards_from_snapshot(record.get("snapshot"))
    card_map = {str(c.get("id") or ""): c for c in cards if c.get("id")}

    raw_app_id = str(raw.get("app_id") or "").strip()
    if not raw_app_id:
        app_id = inferred["app_id"]
    else:
        if not APP_ID_PATTERN.match(raw_app_id):
            if strict:
                raise ValueError("AppID 仅支持字母、数字、下划线和短横线，长度 2-64 位且需以字母或数字开头")
            app_id = inferred["app_id"]
        else:
            app_id = raw_app_id

    enabled = bool(raw.get("enabled", True))
    description = str(raw.get("description") or "").strip()[:300]

    def _clean_slots(items: Any, *, is_input: bool) -> list[dict[str, Any]]:
        if not isinstance(items, list):
            return inferred["inputs"] if is_input else inferred["outputs"]
        out: list[dict[str, Any]] = []
        seen_keys: set[str] = set()
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                continue
            node_id = str(item.get("node_id") or "").strip()
            if not node_id:
                continue
            if strict and card_map and node_id not in card_map:
                raise ValueError(f"映射节点不存在：{node_id}")
            raw_key = str(item.get("key") or "").strip()
            if not raw_key:
                raw_key = f"{'loadimage' if is_input else 'save_video'}_{idx + 1}" if idx > 0 else (
                    "loadimage" if is_input else "save_video"
                )
            if not SLOT_KEY_PATTERN.match(raw_key):
                if strict:
                    raise ValueError(f"映射参数名无效：{raw_key}（仅支持字母、数字、下划线和短横线）")
                continue
            key_lower = raw_key.lower()
            if key_lower in seen_keys:
                if strict:
                    raise ValueError(f"映射参数名重复：{raw_key}")
                continue
            seen_keys.add(key_lower)
            card = card_map.get(node_id)
            kind = str(item.get("kind") or "").strip().lower()
            if kind not in VALID_SLOT_KINDS:
                kind = _card_primary_kind(card) if card else ("image" if is_input else "video")
            label = str(item.get("label") or (card.get("name") if card else "") or raw_key).strip()[:60]
            slot: dict[str, Any] = {
                "key": raw_key,
                "label": label,
                "node_id": node_id,
                "kind": kind,
            }
            if is_input:
                slot["required"] = bool(item.get("required", True))
            out.append(slot)
        return out

    inputs = _clean_slots(raw.get("inputs"), is_input=True)
    outputs = _clean_slots(raw.get("outputs"), is_input=False)
    if strict and not outputs:
        raise ValueError("请至少映射一个输出节点（例如 save_video）")

    return {
        "enabled": enabled,
        "app_id": app_id,
        "description": description,
        "inputs": inputs,
        "outputs": outputs,
    }


def _count_nodes(snapshot: dict[str, Any]) -> int:
    canvas = snapshot.get("canvas") if isinstance(snapshot, dict) else None
    if isinstance(canvas, dict) and isinstance(canvas.get("cards"), list):
        return len(canvas["cards"])
    if isinstance(snapshot.get("cards"), list):
        return len(snapshot["cards"])
    return 0


def _is_placeholder_cover(url: str) -> bool:
    low = str(url or "").strip().lower()
    return not low or "default_cover.png" in low or "/default/" in low


def _extract_thumbnail(snapshot: dict[str, Any]) -> str:
    canvas = snapshot.get("canvas") if isinstance(snapshot, dict) else None
    cards = canvas.get("cards") if isinstance(canvas, dict) else []
    if not isinstance(cards, list):
        return ""
    # Prefer the latest generated video or image output from generation nodes first
    for target_types in (("video", "transition", "videoEdit"), ("image",), ("source",)):
        for card in reversed(cards):
            if not isinstance(card, dict) or str(card.get("type") or "") not in target_types:
                continue
            results = card.get("results")
            if not isinstance(results, list):
                continue
            for item in reversed(results):
                if isinstance(item, dict) and item.get("kind") in ("video", "image"):
                    url = item.get("url") or item.get("dataUrl") or ""
                    if isinstance(url, str) and url and not _is_placeholder_cover(url):
                        return url
    return ""


class ProjectStore:
    """Thread-safe, file-backed canvas project storage with separate online/test folders."""

    def __init__(self, directory: str | Path, *, max_snapshot_bytes: int = DEFAULT_MAX_SNAPSHOT_BYTES) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self.online_dir = self.directory / STAGE_ONLINE
        self.test_dir = self.directory / STAGE_TEST
        self.max_snapshot_bytes = int(max_snapshot_bytes)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.online_dir.mkdir(parents=True, exist_ok=True)
        self.test_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._migrate_legacy_files()

    def _migrate_legacy_files(self) -> None:
        """Move any legacy root-level canvas-*.json files into the test/ folder."""
        with self._lock:
            for legacy in self.directory.glob("canvas-*.json"):
                if not legacy.is_file():
                    continue
                if not PROJECT_ID_PATTERN.match(legacy.stem):
                    continue
                if (self.online_dir / legacy.name).exists() or (self.test_dir / legacy.name).exists():
                    continue
                try:
                    os.replace(legacy, self.test_dir / legacy.name)
                except OSError:
                    continue

    def _dir_for_stage(self, stage: str) -> Path:
        norm = normalize_stage(stage, strict=True)
        return self.online_dir if norm == STAGE_ONLINE else self.test_dir

    def _path_for_stage(self, project_id: str, stage: str) -> Path:
        if not PROJECT_ID_PATTERN.match(project_id):
            raise ValueError("无效的画布项目 ID")
        return self._dir_for_stage(stage) / f"{project_id}.json"

    def _locate(self, project_id: str) -> tuple[str, Path]:
        if not PROJECT_ID_PATTERN.match(project_id):
            raise ValueError("无效的画布项目 ID")
        online_path = self.online_dir / f"{project_id}.json"
        if online_path.exists():
            return STAGE_ONLINE, online_path
        test_path = self.test_dir / f"{project_id}.json"
        if test_path.exists():
            return STAGE_TEST, test_path
        raise FileNotFoundError("画布项目不存在")

    def _atomic_write(self, path: Path, payload: dict[str, Any]) -> None:
        encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        if len(encoded) > self.max_snapshot_bytes + 65536:
            raise SnapshotTooLargeError("画布快照体积超过限制")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(f".json.{uuid4().hex}.tmp")
        tmp.write_bytes(encoded)
        os.replace(tmp, path)

    def _read_record(self, path: Path, *, stage: str | None = None) -> dict[str, Any]:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            raise ProjectCorruptError(f"项目文件损坏: {path.name}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("snapshot"), dict):
            raise ProjectCorruptError(f"项目结构无效: {path.name}")
        if stage in VALID_STAGES:
            data["stage"] = stage
        if data.get("stage") == STAGE_ONLINE:
            data["app_config"] = normalize_app_config(data.get("app_config"), data, strict=False)
        return data

    def _summary(self, record: dict[str, Any], *, stage: str) -> dict[str, Any]:
        snapshot = record.get("snapshot") or {}
        raw_cover = str(record.get("cover") or "").strip()
        cover = "" if _is_placeholder_cover(raw_cover) else raw_cover
        preview_video = str(record.get("preview_video") or "").strip()
        summary: dict[str, Any] = {
            "schema_version": record.get("schema_version", SCHEMA_VERSION),
            "id": record["id"],
            "name": record.get("name") or DEFAULT_PROJECT_NAME,
            "stage": stage,
            "created_at": record.get("created_at") or "",
            "updated_at": record.get("updated_at") or "",
            "node_count": _count_nodes(snapshot),
            "cover": cover,
            "thumbnail": cover or _extract_thumbnail(snapshot),
            "has_custom_cover": bool(cover),
            "preview_video": preview_video,
        }
        if stage == STAGE_ONLINE:
            summary["app_config"] = normalize_app_config(record.get("app_config"), record, strict=False)
        if isinstance(record.get("source_test_id"), str) and record.get("source_test_id"):
            summary["source_test_id"] = record["source_test_id"]
        if isinstance(record.get("published_online_id"), str) and record.get("published_online_id"):
            summary["published_online_id"] = record["published_online_id"]
        if isinstance(record.get("rhtv_binding"), dict):
            rb = record["rhtv_binding"]
            summary["rhtv_binding"] = {
                "canvas_id": rb.get("canvas_id") or "",
                "canvas_name": rb.get("canvas_name") or "",
                "space": rb.get("space") or "personal",
                "remote_view_version": rb.get("remote_view_version") or "",
                "remote_updated_at": rb.get("remote_updated_at") or "",
                "remote_order": rb.get("remote_order"),
                "local_synced_at": rb.get("local_synced_at") or "",
                "sync_status": rb.get("sync_status") or "synced",
            }
        return summary

    def list(self, *, stage: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            stages = (normalize_stage(stage, strict=True),) if stage else VALID_STAGES
            items: list[dict[str, Any]] = []
            for st in stages:
                folder = self._dir_for_stage(st)
                if not folder.exists():
                    continue
                for path in folder.glob("canvas-*.json"):
                    try:
                        record = self._read_record(path, stage=st)
                    except ProjectCorruptError:
                        continue
                    items.append(self._summary(record, stage=st))
            items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
            return items

    def get(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            stage, path = self._locate(project_id)
            record = self._read_record(path, stage=stage)
            record["app_config"] = normalize_app_config(record.get("app_config"), record, strict=False)
            return record

    def create(
        self,
        *,
        name: str = DEFAULT_PROJECT_NAME,
        snapshot: dict[str, Any] | None = None,
        stage: str = STAGE_TEST,
        cover: str = "",
        preview_video: str = "",
        rhtv_binding: dict[str, Any] | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            norm_stage = normalize_stage(stage, default=STAGE_TEST)
            project_id = f"canvas-{uuid4().hex}"
            now = _now_iso()
            snap = snapshot if isinstance(snapshot, dict) else _default_snapshot()
            record: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "id": project_id,
                "name": _sanitize_name(name),
                "stage": norm_stage,
                "created_at": now,
                "updated_at": str(updated_at or now),
                "node_count": _count_nodes(snap),
                "snapshot": snap,
            }
            clean_cover = str(cover or "").strip()
            if clean_cover:
                record["cover"] = clean_cover
            clean_preview_video = str(preview_video or "").strip()
            if clean_preview_video:
                record["preview_video"] = clean_preview_video
            if isinstance(rhtv_binding, dict):
                record["rhtv_binding"] = rhtv_binding
            if norm_stage == STAGE_ONLINE:
                record["app_config"] = normalize_app_config(record.get("app_config"), record, strict=False)
            self._atomic_write(self._path_for_stage(project_id, norm_stage), record)
            return record

    def update(
        self,
        project_id: str,
        *,
        name: str | None = None,
        snapshot: dict[str, Any] | None = None,
        cover: str | None = None,
        preview_video: str | None = None,
        rhtv_binding: dict[str, Any] | None = None,
        app_config: dict[str, Any] | None = None,
        updated_at: str | None = None,
    ) -> dict[str, Any]:
        with self._lock:
            stage, path = self._locate(project_id)
            record = self._read_record(path, stage=stage)
            if name is not None:
                record["name"] = _sanitize_name(name)
            if snapshot is not None:
                if not isinstance(snapshot, dict):
                    raise ValueError("snapshot 必须是对象")
                record["snapshot"] = snapshot
                record["node_count"] = _count_nodes(snapshot)
            if cover is not None:
                clean_cover = str(cover).strip()
                if clean_cover:
                    record["cover"] = clean_cover
                else:
                    record.pop("cover", None)
            if preview_video is not None:
                clean_preview_video = str(preview_video).strip()
                if clean_preview_video:
                    record["preview_video"] = clean_preview_video
                else:
                    record.pop("preview_video", None)
            if rhtv_binding is not None:
                if isinstance(rhtv_binding, dict) and rhtv_binding.get("canvas_id"):
                    record["rhtv_binding"] = rhtv_binding
                else:
                    record.pop("rhtv_binding", None)
            if app_config is not None:
                record["app_config"] = normalize_app_config(app_config, record, strict=False)
            elif stage == STAGE_ONLINE or isinstance(record.get("app_config"), dict):
                record["app_config"] = normalize_app_config(record.get("app_config"), record, strict=False)
            record["stage"] = stage
            record["updated_at"] = str(updated_at or _now_iso())
            self._atomic_write(path, record)
            return record

    def find_by_rhtv_canvas_id(self, canvas_id: str, *, stage: str | None = None) -> dict[str, Any] | None:
        target = str(canvas_id or "").strip()
        if not target:
            return None
        stages = (normalize_stage(stage, strict=True),) if stage else VALID_STAGES
        with self._lock:
            for st in stages:
                folder = self._dir_for_stage(st)
                if not folder.exists():
                    continue
                for path in folder.glob("canvas-*.json"):
                    try:
                        rec = self._read_record(path, stage=st)
                    except ProjectCorruptError:
                        continue
                    rb = rec.get("rhtv_binding")
                    if isinstance(rb, dict) and str(rb.get("canvas_id") or "").strip() == target:
                        return rec
        return None

    def find_by_exact_name(
        self,
        name: str,
        *,
        skip_bound_other_cid: str | None = None,
        stage: str | None = None,
    ) -> dict[str, Any] | None:
        target = _sanitize_name(name)
        if not target or target == DEFAULT_PROJECT_NAME:
            return None
        other_cid = str(skip_bound_other_cid or "").strip()
        stages = (normalize_stage(stage, strict=True),) if stage else VALID_STAGES
        fallback: dict[str, Any] | None = None
        with self._lock:
            for st in stages:
                folder = self._dir_for_stage(st)
                if not folder.exists():
                    continue
                for path in folder.glob("canvas-*.json"):
                    try:
                        rec = self._read_record(path, stage=st)
                    except ProjectCorruptError:
                        continue
                    if _sanitize_name(rec.get("name") or "") != target:
                        continue
                    rb = rec.get("rhtv_binding") if isinstance(rec.get("rhtv_binding"), dict) else {}
                    bound_cid = str(rb.get("canvas_id") or "").strip()
                    if not bound_cid:
                        return rec
                    if other_cid and bound_cid == other_cid:
                        return rec
                    if not other_cid and fallback is None:
                        fallback = rec
        return fallback

    @staticmethod
    def normalize_match_name(name: str) -> str:
        raw = unicodedata.normalize("NFKC", str(name or "")).strip().lower()
        if not raw:
            return ""
        raw = raw.replace("模版", "模板")
        return re.sub(r"[\s:：\-_/\\·.,，。、()（）\[\]【】'\"`~!?！？+]+", "", raw)

    def find_by_normalized_name(
        self,
        name: str,
        *,
        skip_bound: bool = True,
        skip_bound_other_cid: str | None = None,
        stage: str | None = None,
    ) -> dict[str, Any] | None:
        target_exact = _sanitize_name(name)
        if not target_exact or target_exact == DEFAULT_PROJECT_NAME:
            return None
        target_norm = self.normalize_match_name(target_exact)
        if not target_norm:
            return None
        other_cid = str(skip_bound_other_cid or "").strip()
        stages = (normalize_stage(stage, strict=True),) if stage else VALID_STAGES
        fallback: dict[str, Any] | None = None
        with self._lock:
            for st in stages:
                folder = self._dir_for_stage(st)
                if not folder.exists():
                    continue
                for path in folder.glob("canvas-*.json"):
                    try:
                        rec = self._read_record(path, stage=st)
                    except ProjectCorruptError:
                        continue
                    rec_name = _sanitize_name(rec.get("name") or "")
                    if not rec_name or rec_name == DEFAULT_PROJECT_NAME:
                        continue
                    if self.normalize_match_name(rec_name) != target_norm:
                        continue
                    rb = rec.get("rhtv_binding") if isinstance(rec.get("rhtv_binding"), dict) else {}
                    bound_cid = str(rb.get("canvas_id") or "").strip()
                    if not bound_cid:
                        return rec
                    if other_cid and bound_cid == other_cid:
                        return rec
                    if not skip_bound and not other_cid and fallback is None:
                        fallback = rec
        return fallback

    def _find_published_online_for_test(self, test_record: dict[str, Any]) -> tuple[dict[str, Any], Path] | None:
        test_id = str(test_record.get("id") or "").strip()
        linked_id = str(test_record.get("published_online_id") or "").strip()
        if linked_id and PROJECT_ID_PATTERN.match(linked_id):
            linked_path = self.online_dir / f"{linked_id}.json"
            if linked_path.exists():
                try:
                    return self._read_record(linked_path, stage=STAGE_ONLINE), linked_path
                except ProjectCorruptError:
                    pass
        if not test_id or not self.online_dir.exists():
            return None
        for path in self.online_dir.glob("canvas-*.json"):
            try:
                rec = self._read_record(path, stage=STAGE_ONLINE)
            except ProjectCorruptError:
                continue
            if str(rec.get("source_test_id") or "").strip() == test_id:
                return rec, path
        return None

    def publish_to_online(self, test_project_id: str) -> dict[str, Any]:
        """Publish an independent snapshot from test/ into online/ while keeping test/ intact."""
        with self._lock:
            current_stage, src_path = self._locate(test_project_id)
            test_record = self._read_record(src_path, stage=current_stage)
            if current_stage == STAGE_ONLINE:
                return test_record

            now = _now_iso()
            existing_match = self._find_published_online_for_test(test_record)
            existing_online = existing_match[0] if existing_match else None

            online_id = str(existing_online["id"]) if existing_online else f"canvas-{uuid4().hex}"
            online_path = self._path_for_stage(online_id, STAGE_ONLINE)

            snap_copy = copy.deepcopy(test_record.get("snapshot") or _default_snapshot())
            online_record: dict[str, Any] = {
                "schema_version": test_record.get("schema_version", SCHEMA_VERSION),
                "id": online_id,
                "name": _sanitize_name(test_record.get("name") or DEFAULT_PROJECT_NAME),
                "stage": STAGE_ONLINE,
                "source_test_id": test_record["id"],
                "created_at": str((existing_online or {}).get("created_at") or now),
                "updated_at": now,
                "node_count": _count_nodes(snap_copy),
                "snapshot": snap_copy,
            }
            clean_cover = str(test_record.get("cover") or "").strip()
            if clean_cover:
                online_record["cover"] = clean_cover
            clean_preview_video = str(test_record.get("preview_video") or "").strip()
            if clean_preview_video:
                online_record["preview_video"] = clean_preview_video
            if isinstance(test_record.get("rhtv_binding"), dict):
                online_record["rhtv_binding"] = copy.deepcopy(test_record["rhtv_binding"])

            # Merge app_config: keep stable online app_id if already published, update inputs/outputs/desc from test
            raw_cfg: dict[str, Any] = {}
            if isinstance(test_record.get("app_config"), dict):
                raw_cfg = copy.deepcopy(test_record["app_config"])
            elif existing_online and isinstance(existing_online.get("app_config"), dict):
                raw_cfg = copy.deepcopy(existing_online["app_config"])
            if existing_online and isinstance(existing_online.get("app_config"), dict):
                prev_app_id = str(existing_online["app_config"].get("app_id") or "").strip()
                if prev_app_id:
                    raw_cfg["app_id"] = prev_app_id

            cfg = normalize_app_config(raw_cfg, online_record, strict=False)
            existing_ids = {
                str(p.get("app_config", {}).get("app_id") or "").lower()
                for p in self.list(stage=STAGE_ONLINE)
                if p.get("id") != online_id
            }
            if cfg["app_id"].lower() in existing_ids:
                cfg["app_id"] = default_app_id_for_project(online_id)
            online_record["app_config"] = cfg

            self._atomic_write(online_path, online_record)

            # Record link on the test copy without touching its snapshot/content
            test_record["published_online_id"] = online_id
            test_record["published_at"] = now
            self._atomic_write(src_path, test_record)
            return online_record

    def move_stage(self, project_id: str, target_stage: str) -> dict[str, Any]:
        with self._lock:
            norm_target = normalize_stage(target_stage, strict=True)
            current_stage, src_path = self._locate(project_id)
            record = self._read_record(src_path, stage=current_stage)
            if current_stage == norm_target:
                return record
            if current_stage == STAGE_TEST and norm_target == STAGE_ONLINE:
                return self.publish_to_online(project_id)

            # Unpublishing from online -> test:
            # If the linked source test project still exists, remove the online copy and keep test intact.
            source_test_id = str(record.get("source_test_id") or "").strip()
            if source_test_id and PROJECT_ID_PATTERN.match(source_test_id):
                test_path = self.test_dir / f"{source_test_id}.json"
                if test_path.exists():
                    try:
                        test_rec = self._read_record(test_path, stage=STAGE_TEST)
                        if test_rec.get("published_online_id") == project_id:
                            test_rec.pop("published_online_id", None)
                            self._atomic_write(test_path, test_rec)
                        if src_path.exists():
                            src_path.unlink()
                        return test_rec
                    except ProjectCorruptError:
                        pass

            # Legacy standalone online project without a test twin: move it to test/ so data is preserved.
            record["stage"] = norm_target
            record.pop("source_test_id", None)
            record["updated_at"] = _now_iso()
            dst_path = self._path_for_stage(project_id, norm_target)
            self._atomic_write(dst_path, record)
            if src_path.exists() and src_path != dst_path:
                src_path.unlink()
            return record

    def update_app_config(self, project_id: str, raw_config: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            stage, path = self._locate(project_id)
            record = self._read_record(path, stage=stage)
            cfg = normalize_app_config(raw_config, record, strict=True)
            # Check app_id uniqueness across online projects
            target_id_lower = cfg["app_id"].lower()
            for other_path in self.online_dir.glob("canvas-*.json"):
                if other_path.stem == project_id:
                    continue
                try:
                    other = self._read_record(other_path, stage=STAGE_ONLINE)
                except ProjectCorruptError:
                    continue
                other_id = str((other.get("app_config") or {}).get("app_id") or "").strip().lower()
                if other_id and other_id == target_id_lower:
                    raise ValueError(f"AppID「{cfg['app_id']}」已被其他上线画布占用，请更换一个名称")
            record["app_config"] = cfg
            record["updated_at"] = _now_iso()
            self._atomic_write(path, record)
            return record

    def get_by_app_id(self, app_id: str) -> dict[str, Any]:
        target = str(app_id or "").strip()
        if not target:
            raise ValueError("缺少 app_id")
        target_lower = target.lower()
        with self._lock:
            for path in self.online_dir.glob("canvas-*.json"):
                try:
                    record = self._read_record(path, stage=STAGE_ONLINE)
                except ProjectCorruptError:
                    continue
                cfg = record.get("app_config") or {}
                aid = str(cfg.get("app_id") or "").strip()
                if aid.lower() == target_lower or str(record.get("id") or "").lower() == target_lower:
                    return record
        raise FileNotFoundError(f"未找到上线应用：{target}")

    def list_online_apps(self) -> list[dict[str, Any]]:
        with self._lock:
            apps: list[dict[str, Any]] = []
            for path in self.online_dir.glob("canvas-*.json"):
                try:
                    record = self._read_record(path, stage=STAGE_ONLINE)
                except ProjectCorruptError:
                    continue
                cfg = normalize_app_config(record.get("app_config"), record, strict=False)
                apps.append(
                    {
                        "app_id": cfg["app_id"],
                        "enabled": cfg["enabled"],
                        "project_id": record["id"],
                        "name": record.get("name") or DEFAULT_PROJECT_NAME,
                        "description": cfg.get("description") or "",
                        "thumbnail": str(record.get("cover") or "").strip() or _extract_thumbnail(record.get("snapshot") or {}),
                        "preview_video": str(record.get("preview_video") or "").strip(),
                        "inputs": cfg["inputs"],
                        "outputs": cfg["outputs"],
                        "updated_at": record.get("updated_at") or "",
                    }
                )
            apps.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
            return apps

    def duplicate(self, project_id: str) -> dict[str, Any]:
        with self._lock:
            source = self.get(project_id)
            copy_name = f"{source.get('name') or DEFAULT_PROJECT_NAME} 副本"
            return self.create(
                name=copy_name,
                snapshot=source.get("snapshot"),
                stage=STAGE_TEST,
                cover=str(source.get("cover") or ""),
                preview_video=str(source.get("preview_video") or ""),
            )

    def delete(self, project_id: str) -> None:
        with self._lock:
            _, path = self._locate(project_id)
            path.unlink()
