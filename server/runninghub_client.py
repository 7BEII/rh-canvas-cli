from __future__ import annotations

import io
import json
import math
import mimetypes
import os
import secrets
import threading
import time
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote, urlparse
from uuid import uuid4

import requests

from .ark_client import BUILTIN_PUBLIC_URLS
from .asset_store import mime_for_suffix

DEFAULT_RH_BASE = "https://www.runninghub.cn"
UPLOAD_PATH = "/openapi/v2/media/upload/binary"
QUERY_PATH = "/openapi/v2/query"
WORKFLOW_JSON_PATH = "/api/openapi/getJsonApiFormat"
WORKFLOW_UPLOAD_PATH = "/task/openapi/upload"
WORKFLOW_CREATE_PATH = "/task/openapi/create"
WORKFLOW_STATUS_PATH = "/task/openapi/status"
WORKFLOW_OUTPUTS_PATH = "/task/openapi/outputs"
WORKFLOW_CANCEL_PATH = "/task/openapi/cancel"
H3_T2V_PATH = "/openapi/v2/minimax/hailuo-h3/text-to-video"
H3_I2V_PATH = "/openapi/v2/minimax/hailuo-h3/image-to-video"
H3_MULTIMODAL_PATH = "/openapi/v2/minimax/hailuo-h3/multimodal-to-video"
WAN3_T2V_PATH = "/openapi/v2/alibaba/wan-3.0/text-to-video"
WAN3_I2V_PATH = "/openapi/v2/alibaba/wan-3.0/image-to-video"
WAN3_R2V_PATH = "/openapi/v2/alibaba/wan-3.0/reference-to-video"
WAN3_PRIME_R2V_PATH = "/openapi/v2/alibaba/wan-3.0-prime/reference-to-video"
MAGI2_T2V_PATH = "/openapi/v2/sand-ai/magi-2/text-to-video"
MAGI2_I2V_PATH = "/openapi/v2/sand-ai/magi-2/image-to-video"
MAGI2_R2V_PATH = "/openapi/v2/sand-ai/magi-2/reference-to-video"
MAGI2_VALID_RATIOS = {"21:9", "16:9", "4:3", "1:1", "3:4", "9:16"}
RH_IMAGE_VALID_RATIOS = ("1:1", "2:3", "3:2", "4:5", "5:4", "4:3", "3:4", "16:9", "9:16", "21:9", "9:21")

RH_IMAGE_V2_SPECS: dict[str, dict[str, Any]] = {
    "seedream-5.5": {
        "t2i": "/openapi/v2/seedream-v5.5/text-to-image",
        "i2i": "/openapi/v2/seedream-v5.5/image-to-image",
        "resolutions": ("1K", "1.5K", "2K", "3K"),
        "default_resolution": "2K",
        "res_case": "upper",
        "max_images": 10,
        "area_bounds": (921600, 4624220),
        "extra_body": {
            "outputFormat": "png",
            "watermark": "false",
            "background": "auto",
            "optimizePromptMode": "standard",
        },
        "display_name": "seedream-v5.5 (RunningHub)",
    },
    "seedream-5-pro": {
        "t2i": "/openapi/v2/seedream-v5-pro/text-to-image",
        "i2i": "/openapi/v2/seedream-v5-pro/image-to-image",
        "resolutions": ("1k", "2k"),
        "default_resolution": "2k",
        "res_case": "lower",
        "max_images": 10,
        "area_bounds": (921600, 4194304),
        "extra_body": {
            "outputFormat": "png",
        },
        "display_name": "seedream-v5-pro (RunningHub)",
    },
    "seedream-5-flash": {
        "t2i": "/openapi/v2/seedream-v5-flash/text-to-image",
        "i2i": "/openapi/v2/seedream-v5-flash/image-to-image",
        "resolutions": ("1k", "1.5k", "2k"),
        "default_resolution": "2k",
        "res_case": "lower",
        "max_images": 10,
        "area_bounds": (921600, 4194304),
        "extra_body": {
            "outputFormat": "png",
        },
        "display_name": "seedream-v5-flash (RunningHub)",
    },
}

RH_IMAGE_WORKFLOW_SPECS: dict[str, dict[str, Any]] = {
    "gpt-image-2.5-flare": {
        "workflows": {
            0: "2098780477678243841",
            1: "2098772072221724673",
            2: "2098779318607499266",
            3: "2098772153113075714",
        },
        "image_nodes": ("2", "4", "6"),
        "image_model_node": "1",
        "image_save_node": "3",
        "text_model_node": "8",
        "text_save_node": "9",
        "image_class": "RH_RhartImageG25FlareImageToImage",
        "text_class": "RH_RhartImageG25FlareTextToImage",
        "resolutions": ("1k", "2k", "4k"),
        "default_resolution": "1k",
        "has_resolution": True,
        "max_images": 3,
        "display_name": "GPT Image 2.5 Flare (RunningHub)",
    },
    "gpt-image-2.5-sunburst": {
        "workflows": {
            0: "2098780688764981249",
            1: "2098780982701805569",
            2: "2098780696025325569",
            3: "2098341682923266049",
        },
        "image_nodes": ("8", "10", "11"),
        "image_model_node": "7",
        "image_save_node": "9",
        "text_model_node": "10",
        "text_save_node": "9",
        "image_class": "RH_RhartImageG25SunburstImageToImage",
        "text_class": "RH_RhartImageG25SunburstTextToImage",
        "resolutions": ("1k", "2k", "4k"),
        "default_resolution": "1k",
        "has_resolution": True,
        "max_images": 3,
        "display_name": "GPT Image 2.5 Sunburst (RunningHub)",
    },
    "nano-banana-2.1": {
        "workflows": {
            0: "2109226051082735618",
            1: "2109225523854536705",
            2: "2109226321632120834",
            3: "2109226464351711234",
        },
        "image_nodes": ("2", "4", "5"),
        "image_model_node": "1",
        "image_save_node": "3",
        "text_model_node": "1",
        "text_save_node": "3",
        "image_class": "RH_RhartImageNNb21ImageToImage",
        "text_class": "RH_RhartImageNNb21TextToImage",
        "resolutions": ("1k", "2k", "4k"),
        "default_resolution": "1k",
        "has_resolution": True,
        "max_images": 3,
        "display_name": "Nano Banana 2.1 (RunningHub)",
    },
    "nano-banana-2-lite": {
        "workflows": {
            0: "2109226735861587970",
            1: "2109226836994650114",
            2: "2109227025205653505",
            3: "2109227155447173122",
        },
        "image_nodes": ("2", "4", "5"),
        "image_model_node": "1",
        "image_save_node": "3",
        "text_model_node": "1",
        "text_save_node": "3",
        "image_class": "RH_RhartImageNG31FlashLiteImageToImage",
        "text_class": "RH_RhartImageNG31FlashLiteTextToImage",
        "resolutions": (),
        "default_resolution": "",
        "has_resolution": False,
        "max_images": 3,
        "display_name": "Nano Banana 2 Lite (RunningHub)",
    },
}

SEEDANCE_MODEL_SPECS: dict[str, dict[str, Any]] = {
    "seedance-2.5": {
        "t2v": "/openapi/v2/bytedance/seedance-2.5-token/text-to-video",
        "i2v": "/openapi/v2/bytedance/seedance-2.5-token/image-to-video",
        "multimodal": "/openapi/v2/bytedance/seedance-2.5-token/multimodal-video",
        "max_duration": 30,
        "resolutions": {"480p", "720p", "1080p"},
        "max_images": 30,
        "max_videos": 10,
        "max_audios": 10,
        "is_v25": True,
        "display_name": "bytedance/seedance-2.5 (RunningHub)",
    },
    "seedance-2.5-flash": {
        "t2v": "/openapi/v2/bytedance/seedance-2.5-flash-token/text-to-video",
        "i2v": "/openapi/v2/bytedance/seedance-2.5-flash-token/image-to-video",
        "multimodal": "/openapi/v2/bytedance/seedance-2.5-flash-token/multimodal-video",
        "max_duration": 30,
        "resolutions": {"480p", "720p"},
        "max_images": 10,
        "max_videos": 5,
        "max_audios": 5,
        "is_v25": True,
        "display_name": "bytedance/seedance-2.5-flash (RunningHub)",
    },
    "seedance-2.0": {
        "t2v": "/openapi/v2/rhart-video/sparkvideo-2.0/text-to-video",
        "i2v": "/openapi/v2/rhart-video/sparkvideo-2.0/image-to-video",
        "multimodal": "/openapi/v2/rhart-video/sparkvideo-2.0/multimodal-video",
        "max_duration": 15,
        "resolutions": {"480p", "720p", "1080p"},
        "max_images": 9,
        "max_videos": 3,
        "max_audios": 3,
        "is_v25": False,
        "display_name": "rhart-video/sparkvideo-2.0 (RunningHub)",
    },
    "seedance-2.0-fast": {
        "t2v": "/openapi/v2/rhart-video/sparkvideo-2.0-fast/text-to-video",
        "i2v": "/openapi/v2/rhart-video/sparkvideo-2.0-fast/image-to-video",
        "multimodal": "/openapi/v2/rhart-video/sparkvideo-2.0-fast/multimodal-video",
        "max_duration": 15,
        "resolutions": {"480p", "720p", "1080p"},
        "max_images": 9,
        "max_videos": 3,
        "max_audios": 3,
        "is_v25": False,
        "display_name": "rhart-video/sparkvideo-2.0-fast (RunningHub)",
    },
    "seedance-2.0-mini": {
        "t2v": "/openapi/v2/rhart-video/sparkvideo-2.0-mini/text-to-video",
        "i2v": "/openapi/v2/rhart-video/sparkvideo-2.0-mini/image-to-video",
        "multimodal": "/openapi/v2/rhart-video/sparkvideo-2.0-mini/multimodal-video",
        "max_duration": 15,
        "resolutions": {"480p", "720p", "1080p"},
        "max_images": 9,
        "max_videos": 3,
        "max_audios": 3,
        "is_v25": False,
        "display_name": "seedance-2.0-mini (RunningHub)",
    },
}


def resolve_seedance_spec(model: str) -> dict[str, Any]:
    raw = (model or "").strip().lower()
    for prefix in ("rh:", "runninghub:", "tensor:"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
    norm = raw.replace("_", "-")
    if norm in SEEDANCE_MODEL_SPECS:
        return SEEDANCE_MODEL_SPECS[norm]
    if "2.5" in norm or "2-5" in norm:
        if "flash" in norm or "fast" in norm:
            return SEEDANCE_MODEL_SPECS["seedance-2.5-flash"]
        return SEEDANCE_MODEL_SPECS["seedance-2.5"]
    if "2.0" in norm or "2-0" in norm:
        if "mini" in norm:
            return SEEDANCE_MODEL_SPECS["seedance-2.0-mini"]
        if "fast" in norm or "flash" in norm:
            return SEEDANCE_MODEL_SPECS["seedance-2.0-fast"]
        return SEEDANCE_MODEL_SPECS["seedance-2.0"]
    return SEEDANCE_MODEL_SPECS["seedance-2.0-mini"]

PENDING_STATUSES = {"QUEUED", "RUNNING", "PENDING", "PROCESSING"}
SUCCESS_STATUSES = {"SUCCESS", "COMPLETED", "SUCCEEDED"}
FAILED_STATUSES = {"FAILED", "FAILURE", "ERROR", "CANCELLED", "CANCELED"}
VALID_RATIOS = {"adaptive", "16:9", "4:3", "1:1", "3:4", "9:16", "21:9"}


def is_runninghub_model(model: str) -> bool:
    raw = str(model or "").strip().lower()
    if raw.startswith(("rh:", "runninghub:")):
        return True
    return raw in {
        "wan-3.0",
        "wan-3.0-r2v",
        "wan-3.0-prime",
        "hailuo-h3",
        "seedance-2.0-mini",
        "magi-2",
        "magi2",
    }


def resolve_rh_image_spec(model: str) -> tuple[str, str, dict[str, Any]]:
    """Resolve an image model id to ('v2'|'workflow', canonical_id, spec)."""
    raw = str(model or "").strip().lower()
    for prefix in ("rh:", "runninghub:"):
        if raw.startswith(prefix):
            raw = raw[len(prefix):]
    norm = raw.replace("_", "-")
    if norm in RH_IMAGE_V2_SPECS:
        return "v2", norm, RH_IMAGE_V2_SPECS[norm]
    if norm in RH_IMAGE_WORKFLOW_SPECS:
        return "workflow", norm, RH_IMAGE_WORKFLOW_SPECS[norm]
    if "2.6" in norm or "2-6" in norm or "g-2.6" in norm:
        if "flare" in norm:
            return "workflow", "gpt-image-2.5-flare", RH_IMAGE_WORKFLOW_SPECS["gpt-image-2.5-flare"]
        return "workflow", "gpt-image-2.5-sunburst", RH_IMAGE_WORKFLOW_SPECS["gpt-image-2.5-sunburst"]
    if "sunburst" in norm:
        return "workflow", "gpt-image-2.5-sunburst", RH_IMAGE_WORKFLOW_SPECS["gpt-image-2.5-sunburst"]
    if "flare" in norm or "gpt-image-2.5" in norm or "gpt-image-2-5" in norm:
        return "workflow", "gpt-image-2.5-flare", RH_IMAGE_WORKFLOW_SPECS["gpt-image-2.5-flare"]
    if "banana" in norm and "lite" in norm:
        return "workflow", "nano-banana-2-lite", RH_IMAGE_WORKFLOW_SPECS["nano-banana-2-lite"]
    if "banana" in norm:
        return "workflow", "nano-banana-2.1", RH_IMAGE_WORKFLOW_SPECS["nano-banana-2.1"]
    if "seedream" in norm:
        if "flash" in norm or "fast" in norm:
            return "v2", "seedream-5-flash", RH_IMAGE_V2_SPECS["seedream-5-flash"]
        if "pro" in norm or "5.0" in norm or "5-0" in norm:
            return "v2", "seedream-5-pro", RH_IMAGE_V2_SPECS["seedream-5-pro"]
        return "v2", "seedream-5.5", RH_IMAGE_V2_SPECS["seedream-5.5"]
    return "v2", "seedream-5.5", RH_IMAGE_V2_SPECS["seedream-5.5"]


def is_runninghub_image_model(model: str) -> bool:
    raw = str(model or "").strip().lower()
    if raw.startswith(("rh:", "runninghub:")):
        return True
    norm = raw.replace("_", "-")
    return norm in RH_IMAGE_V2_SPECS or norm in RH_IMAGE_WORKFLOW_SPECS


def _seedream_ratio_dimensions(aspect: str, resolution: str, area_bounds: tuple[int, int]) -> tuple[int, int] | None:
    """Compute valid (width, height) for RunningHub Seedream v2 APIs from aspect ratio + resolution tier."""
    ratio = str(aspect or "").strip()
    if not ratio or ratio in {"自适应", "auto", "adaptive"} or ":" not in ratio:
        return None
    parts = ratio.split(":", 1)
    try:
        a, b = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if a <= 0 or b <= 0:
        return None
    res_up = str(resolution or "2K").strip().upper()
    if res_up == "3K":
        # 3K exceeds custom width*height upper bound (4.62M px); caller should pass resolution='3K' instead
        return None
    divisor = math.gcd(a, b)
    a //= divisor
    b //= divisor
    target_area = {"1K": 1024**2, "1.5K": 1536**2, "2K": 2048**2}.get(res_up, 2048**2)
    min_area, max_area = area_bounds
    area = max(min_area, min(max_area, target_area))
    scale = math.isqrt(area // (a * b))
    w, h = a * scale, b * scale
    if w * h < min_area:
        scale += 1
        w, h = a * scale, b * scale
    if w < 240 or h < 240 or w > 8192 or h > 8192 or w * h > max_area:
        return None
    return w, h


def _nearest_rh_ratio(width: int, height: int) -> str:
    if width <= 0 or height <= 0:
        return "16:9"
    target = width / height
    return min(
        RH_IMAGE_VALID_RATIOS,
        key=lambda r: abs(math.log((int(r.split(":")[0]) / int(r.split(":")[1])) / target)),
    )


def resolve_rh_key(config: dict[str, Any]) -> str:
    return str(config.get("runninghub_api_key") or os.environ.get("RUNNINGHUB_API_KEY") or "").strip()


def resolve_rh_base_url(config: dict[str, Any]) -> str:
    raw = str(config.get("runninghub_base_url") or DEFAULT_RH_BASE).strip().rstrip("/")
    return raw or DEFAULT_RH_BASE


class RunningHubVideoClient:
    """RunningHub OpenAPI v2 client for MAGI-2, Seedance 2.0/2.5 series, Alibaba Wan 3.0 & Hailuo H3."""

    def __init__(self, api_key: str, base_url: str = DEFAULT_RH_BASE) -> None:
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")

    def _headers(self, json_content: bool = False) -> dict[str, str]:
        if not self.api_key:
            raise ValueError("请先在设置中填写 RunningHub API Key")
        h = {"Authorization": f"Bearer {self.api_key}"}
        if json_content:
            h["Content-Type"] = "application/json"
        return h

    def test_connection(self) -> dict[str, Any]:
        if not self.api_key:
            raise ValueError("请先填写 RunningHub API Key")
        resp = requests.post(
            f"{self.base_url}/uc/openapi/accountStatus",
            headers={"Content-Type": "application/json"},
            json={"apikey": self.api_key},
            timeout=15,
        )
        try:
            payload = resp.json()
        except Exception as exc:
            raise ValueError(f"RunningHub 响应异常 (HTTP {resp.status_code})") from exc
        if not resp.ok or payload.get("code") not in (0, 200):
            msg = payload.get("msg") or payload.get("message") or payload.get("errorMessage") or f"HTTP {resp.status_code}"
            raise ValueError(f"鉴权或连接失败：{msg}")
        data = payload.get("data") or {}
        money = data.get("remainMoney")
        currency = data.get("currency") or "CNY"
        points = data.get("remainPoint")
        coins = data.get("remainCoins")
        extras: list[str] = []
        if money is not None:
            extras.append(f"余额 {money} {currency}")
        if points is not None:
            extras.append(f"积分 {int(float(points))}")
        elif coins is not None:
            extras.append(f"RH币 {coins}")
        detail = f"（{' · '.join(extras)}）" if extras else ""
        return {
            "success": True,
            "status_code": resp.status_code,
            "message": f"RunningHub API Key 验证通过{detail}",
            "account": data,
        }

    @staticmethod
    def _unwrap(payload: Any) -> dict[str, Any]:
        if not isinstance(payload, dict):
            raise RuntimeError("RunningHub 接口响应格式异常")
        data = payload.get("data")
        if isinstance(data, dict) and any(k in data for k in ("taskId", "status", "results")):
            return data
        return payload

    def upload_local_file(self, path: Path, kind: str) -> str:
        mime = mime_for_suffix(path.suffix, kind)
        last_exc: Exception | None = None
        resp: requests.Response | None = None
        for attempt in range(3):
            try:
                with path.open("rb") as fh:
                    resp = requests.post(
                        f"{self.base_url}{UPLOAD_PATH}",
                        headers=self._headers(),
                        files={"file": (path.name, fh, mime)},
                        timeout=180,
                    )
                if resp.status_code >= 500 and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"RunningHub 素材上传网络异常：{exc}") from exc
        if resp is None:
            raise RuntimeError(f"RunningHub 素材上传失败：{last_exc}")
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"RunningHub 素材上传响应异常 (HTTP {resp.status_code})") from exc
        if not resp.ok or payload.get("code") not in (0, 200, None):
            msg = payload.get("message") or payload.get("msg") or resp.text[:200]
            raise RuntimeError(f"RunningHub 素材上传失败：{msg}")
        data = payload.get("data") or {}
        val = (
            data.get("download_url") or data.get("downloadUrl") or data.get("fileUrl") or data.get("url")
            if isinstance(data, dict)
            else data
        )
        val = str(val or "").strip()
        if not val.startswith(("http://", "https://")):
            raise RuntimeError("RunningHub 上传成功但未返回有效 download_url")
        return val

    def _slot_to_rh_url(self, slot: dict[str, Any]) -> str | None:
        url = str(slot.get("url") or "").strip()
        if url.startswith(("http://", "https://")):
            return url
        if url.startswith("/api/assets/input/"):
            fname = unquote(url.removeprefix("/api/assets/input/"))
            if fname in BUILTIN_PUBLIC_URLS:
                return BUILTIN_PUBLIC_URLS[fname]
            local_cand = Path(__file__).resolve().parent.parent / "data" / "assets" / fname
            if local_cand.exists() and local_cand.is_file():
                return self.upload_local_file(local_cand, str(slot.get("kind") or "image"))
        if url.startswith("/api/outputs/"):
            rel = unquote(url.removeprefix("/api/outputs/"))
            local_out = Path(__file__).resolve().parent.parent / "data" / "outputs" / rel
            if local_out.exists() and local_out.is_file():
                return self.upload_local_file(local_out, str(slot.get("kind") or "image"))
        raw_path = str(slot.get("path") or "").strip()
        if raw_path:
            p = Path(raw_path)
            if p.exists() and p.is_file():
                if p.name in BUILTIN_PUBLIC_URLS:
                    return BUILTIN_PUBLIC_URLS[p.name]
                return self.upload_local_file(p, str(slot.get("kind") or "image"))
        return None

    def _query_task(self, task_id: str) -> dict[str, Any]:
        last_exc: Exception | None = None
        resp: requests.Response | None = None
        for attempt in range(4):
            try:
                resp = requests.post(
                    f"{self.base_url}{QUERY_PATH}",
                    headers=self._headers(json_content=True),
                    json={"taskId": task_id},
                    timeout=(15, 60),
                )
                if resp.status_code >= 500 and attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 3:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"RunningHub 查询任务网络异常 (taskId: {task_id})：{exc}") from exc
        if resp is None:
            raise RuntimeError(f"RunningHub 查询任务失败 (taskId: {task_id})：{last_exc}")
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"RunningHub 查询任务异常 (HTTP {resp.status_code})") from exc
        result = self._unwrap(payload)
        if not resp.ok:
            msg = result.get("errorMessage") or payload.get("message") or payload.get("msg") or resp.text[:200]
            raise RuntimeError(f"RunningHub 任务查询失败：{msg}")
        return result

    def _finish_in_background(
        self,
        task_id: str,
        output_dir: Path,
        poll_interval: float,
        timeout_seconds: float,
    ) -> None:
        """Keep polling a paid RunningHub task in background so the finished MP4 is still saved locally."""
        deadline = time.monotonic() + timeout_seconds
        try:
            while time.monotonic() < deadline:
                time.sleep(poll_interval)
                result = self._query_task(task_id)
                status = str(result.get("status") or "").upper()
                if status in SUCCESS_STATUSES:
                    items = result.get("results") or []
                    video_url = ""
                    for item in items:
                        if isinstance(item, dict) and (item.get("url") or item.get("fileUrl")):
                            video_url = str(item.get("url") or item.get("fileUrl")).strip()
                            break
                    if video_url:
                        videos_dir = output_dir / "videos"
                        videos_dir.mkdir(parents=True, exist_ok=True)
                        filename = f"rh-{task_id[-10:]}-{uuid4().hex[:6]}.mp4"
                        target = videos_dir / filename
                        with requests.get(video_url, stream=True, timeout=300) as dl:
                            dl.raise_for_status()
                            with target.open("wb") as fh:
                                for chunk in dl.iter_content(chunk_size=1024 * 256):
                                    if chunk:
                                        fh.write(chunk)
                    return
                if status in FAILED_STATUSES:
                    return
        except Exception:
            return

    def generate_video(
        self,
        *,
        model: str,
        prompt: str,
        mode: str,
        resolution: str,
        duration: int,
        aspect: str,
        generate_audio: bool,
        slots: list[dict[str, Any]],
        output_dir: Path,
        seed: int | None = None,
        poll_interval: float = 3.0,
        timeout_seconds: float = 1200.0,
        cancel_event: threading.Event | None = None,
        on_task_created: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        m_low = (model or "").lower()
        is_magi2 = "magi-2" in m_low or "magi2" in m_low
        is_wan3 = (not is_magi2) and ("wan-3" in m_low or "wan3" in m_low)
        is_wan3_prime = is_wan3 and ("prime" in m_low)
        is_h3 = (not is_magi2) and ("h3" in m_low or "hailuo" in m_low)
        sd_spec = None if (is_magi2 or is_wan3 or is_h3) else resolve_seedance_spec(model)

        res_clean = str(resolution or "720p").strip().lower()
        if is_magi2:
            res_clean = "1080p"
        elif res_clean not in {"480p", "720p", "1080p"}:
            res_clean = "720p"
        if sd_spec is not None and res_clean not in sd_spec["resolutions"]:
            res_clean = "720p"

        max_dur = 30 if (is_magi2 or is_wan3) else (sd_spec["max_duration"] if sd_spec is not None else 15)
        dur_int = max(4, min(max_dur, int(duration or 5)))
        dur_str = str(dur_int)
        ratio = "adaptive" if aspect in ("", "自适应", "adaptive") else (aspect if aspect in VALID_RATIOS else "adaptive")

        is_i2v_mode = mode in {"firstFrame", "firstLastFrame"}
        max_imgs = (
            (1 if mode == "firstFrame" else 2)
            if is_i2v_mode
            else (10 if (is_magi2 or is_wan3) else (sd_spec["max_images"] if sd_spec is not None else 9))
        )
        max_vids = 0 if is_i2v_mode else (5 if (is_magi2 or is_wan3) else (sd_spec["max_videos"] if sd_spec is not None else 3))
        max_auds = 0 if is_i2v_mode else (5 if (is_magi2 or is_wan3) else (sd_spec["max_audios"] if sd_spec is not None else 3))

        img_urls: list[str] = []
        vid_urls: list[str] = []
        aud_urls: list[str] = []

        if mode != "t2v":
            for s in slots:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("已中止 RunningHub 视频生成")
                k = str(s.get("kind") or "image")
                if k == "image" and len(img_urls) >= max_imgs:
                    continue
                if k == "video" and len(vid_urls) >= max_vids:
                    continue
                if k == "audio" and len(aud_urls) >= max_auds:
                    continue
                if k not in ("image", "video", "audio"):
                    continue
                u = self._slot_to_rh_url(s)
                if not u:
                    continue
                if k == "image":
                    img_urls.append(u)
                elif k == "video":
                    vid_urls.append(u)
                elif k == "audio":
                    aud_urls.append(u)

        if is_magi2:
            clean_prompt = prompt.strip()[:15000]
            magi_ratio = aspect if aspect in MAGI2_VALID_RATIOS else None
            if is_i2v_mode and not img_urls:
                raise ValueError("MAGI-2 图生视频（首帧 / 首尾帧模式）请至少连接或上传一张首帧图片")
            use_t2v = mode == "t2v" or (not img_urls and not vid_urls and not aud_urls)
            use_i2v = (not use_t2v) and is_i2v_mode and bool(img_urls)

            if use_t2v:
                api_url = f"{self.base_url}{MAGI2_T2V_PATH}"
                body: dict[str, Any] = {
                    "prompt": clean_prompt or "生成一段高质量电影感视频",
                    "duration": dur_int,
                    "aspectRatio": magi_ratio or "16:9",
                    "resolution": "1080p",
                    "generateAudio": bool(generate_audio),
                }
            elif use_i2v:
                api_url = f"{self.base_url}{MAGI2_I2V_PATH}"
                body = {
                    "imageUrl": img_urls[0],
                    "duration": dur_int,
                    "resolution": "1080p",
                    "generateAudio": bool(generate_audio),
                }
                if mode == "firstLastFrame" and len(img_urls) >= 2:
                    body["endImageUrl"] = img_urls[1]
                if clean_prompt:
                    body["prompt"] = clean_prompt
                if magi_ratio:
                    body["aspectRatio"] = magi_ratio
            else:
                api_url = f"{self.base_url}{MAGI2_R2V_PATH}"
                body = {
                    "prompt": clean_prompt or "结合参考素材生成一段高质量电影感视频",
                    "imageUrls": img_urls,
                    "videoUrls": vid_urls,
                    "audioUrls": aud_urls,
                    "duration": dur_int,
                    "aspectRatio": magi_ratio or "16:9",
                    "resolution": "1080p",
                    "generateAudio": bool(generate_audio),
                }

            if seed is not None:
                try:
                    seed_int = int(seed)
                    if 0 <= seed_int <= 4294967295:
                        body["seed"] = seed_int
                except (TypeError, ValueError):
                    pass
        elif is_wan3:
            wan_res = res_clean.upper()  # 480P / 720P / 1080P
            has_any_ref = bool(img_urls or vid_urls or aud_urls)
            use_r2v = has_any_ref and (
                mode == "omni"
                or is_wan3_prime
                or "r2v" in m_low
                or bool(vid_urls)
                or bool(aud_urls)
                or len(img_urls) > 2
            )
            if mode == "t2v" or not has_any_ref:
                api_url = f"{self.base_url}{WAN3_T2V_PATH}"
                body: dict[str, Any] = {
                    "prompt": prompt.strip() or "生成一段高质量电影感视频",
                    "resolution": wan_res,
                    "aspectRatio": ratio,
                    "duration": dur_str,
                    "audio": bool(generate_audio),
                    "promptExtend": True,
                    "watermark": False,
                }
            elif use_r2v:
                r2v_path = WAN3_PRIME_R2V_PATH if is_wan3_prime else WAN3_R2V_PATH
                api_url = f"{self.base_url}{r2v_path}"
                body = {
                    "prompt": prompt.strip() or "结合参考素材生成一段高质量电影感视频",
                    "resolution": wan_res,
                    "aspectRatio": ratio,
                    "duration": dur_str,
                    "audio": bool(generate_audio),
                    "promptExtend": True,
                    "watermark": False,
                }
                if img_urls:
                    body["imageUrls"] = img_urls
                if vid_urls:
                    body["videoUrls"] = vid_urls
                if aud_urls:
                    body["audioUrls"] = aud_urls
            else:
                api_url = f"{self.base_url}{WAN3_I2V_PATH}"
                body = {
                    "prompt": prompt.strip() or "生成一段高质量视频",
                    "firstFrameUrl": img_urls[0],
                    "resolution": wan_res,
                    "duration": dur_str,
                    "audio": bool(generate_audio),
                    "promptExtend": True,
                    "watermark": False,
                }
                if mode == "firstLastFrame" and len(img_urls) >= 2:
                    body["lastFrameUrl"] = img_urls[1]
            if seed is not None:
                try:
                    seed_int = int(seed)
                    if 0 <= seed_int <= 2147483647:
                        body["seed"] = seed_int
                except (TypeError, ValueError):
                    pass
        elif is_h3:
            h3_res = "2K" if res_clean == "1080p" else "768p"
            if mode == "t2v" or (not img_urls and not vid_urls):
                api_url = f"{self.base_url}{H3_T2V_PATH}"
                body = {
                    "prompt": prompt.strip() or "生成一段高质量视频",
                    "resolution": h3_res,
                    "duration": dur_str,
                    "aspectRatio": ratio,
                }
            elif mode in {"firstFrame", "firstLastFrame"} and img_urls:
                api_url = f"{self.base_url}{H3_I2V_PATH}"
                body = {
                    "prompt": prompt.strip() or None,
                    "resolution": h3_res,
                    "duration": dur_str,
                    "firstFrameUrl": img_urls[0],
                    "lastFrameUrl": img_urls[1] if (mode == "firstLastFrame" and len(img_urls) >= 2) else None,
                }
            else:
                api_url = f"{self.base_url}{H3_MULTIMODAL_PATH}"
                body = {
                    "prompt": prompt.strip() or "生成一段高质量视频",
                    "resolution": h3_res,
                    "duration": dur_str,
                    "imageUrls": img_urls,
                    "videoUrls": vid_urls,
                    "audioUrls": aud_urls,
                    "ratio": ratio,
                }
        else:
            assert sd_spec is not None
            is_v25 = bool(sd_spec["is_v25"])
            use_t2v = mode == "t2v" or (not img_urls and not vid_urls)
            use_i2v = (not use_t2v) and mode in {"firstFrame", "firstLastFrame"} and bool(img_urls)
            if use_t2v:
                api_url = f"{self.base_url}{sd_spec['t2v']}"
                body = {
                    "prompt": prompt.strip() or "生成一段高质量视频",
                    "resolution": res_clean,
                    "duration": dur_str,
                    "generateAudio": bool(generate_audio),
                    "ratio": ratio,
                    "webSearch": False,
                    "returnLastFrame": False,
                    "seed": -1,
                }
            elif use_i2v:
                api_url = f"{self.base_url}{sd_spec['i2v']}"
                body = {
                    "prompt": prompt.strip() or None,
                    "resolution": res_clean,
                    "duration": dur_str,
                    "firstFrameUrl": img_urls[0],
                    "lastFrameUrl": img_urls[1] if (mode == "firstLastFrame" and len(img_urls) >= 2) else None,
                    "generateAudio": bool(generate_audio),
                    "ratio": ratio,
                    "realPersonMode": True,
                    "conversionSlots": ["all"],
                    "returnLastFrame": False,
                    "seed": -1,
                }
            else:
                api_url = f"{self.base_url}{sd_spec['multimodal']}"
                body = {
                    "prompt": prompt.strip() or "生成一段高质量视频",
                    "resolution": res_clean,
                    "duration": dur_str,
                    "imageUrls": img_urls,
                    "videoUrls": vid_urls,
                    "audioUrls": aud_urls,
                    "ratio": ratio,
                    "generateAudio": bool(generate_audio),
                    "realPersonMode": True,
                    "conversionSlots": ["all"],
                    "returnLastFrame": False,
                    "seed": -1,
                }
            if is_v25:
                body["watermark"] = False
                body["bitrateMode"] = "standard"
                body["outputFormat"] = "mp4"
                if not use_i2v:
                    body["webSearch"] = False

        max_upstream_attempts = 3
        deadline = time.monotonic() + timeout_seconds
        task_id = ""
        result: dict[str, Any] = {}

        for attempt in range(1, max_upstream_attempts + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已中止 RunningHub 视频生成")

            resp: requests.Response | None = None
            for sub_try in range(3):
                try:
                    resp = requests.post(api_url, headers=self._headers(json_content=True), json=body, timeout=180)
                    if resp.status_code >= 500 and sub_try < 2:
                        time.sleep(1.5 * (sub_try + 1))
                        continue
                    break
                except requests.RequestException as exc:
                    if sub_try < 2:
                        time.sleep(1.5 * (sub_try + 1))
                        continue
                    raise RuntimeError(f"RunningHub 提交任务网络异常：{exc}") from exc
            assert resp is not None
            try:
                payload = resp.json()
            except Exception as exc:
                raise RuntimeError(f"RunningHub 提交任务响应异常 (HTTP {resp.status_code}): {resp.text[:240]}") from exc
            result = self._unwrap(payload)
            if not resp.ok or payload.get("code") not in (0, 200, None) or result.get("errorCode") or result.get("errorMessage"):
                msg = result.get("errorMessage") or result.get("failedReason") or payload.get("message") or payload.get("msg") or resp.text[:240]
                code = result.get("errorCode") or payload.get("code") or ""
                raise RuntimeError(f"RunningHub 提交失败{f' [{code}]' if code else ''}：{msg}")

            task_id = str(result.get("taskId") or "").strip()
            if on_task_created and task_id:
                on_task_created(task_id)

            status = str(result.get("status") or "").upper()
            retry_upstream_1012 = False
            while status not in SUCCESS_STATUSES:
                if status in FAILED_STATUSES:
                    msg = result.get("errorMessage") or result.get("failedReason") or f"状态 {status}"
                    code = str(result.get("errorCode") or "").strip()
                    usage = result.get("usage") or {}
                    charged = usage.get("consumeMoney") or usage.get("thirdPartyConsumeMoney")
                    if code == "1012" and not charged and attempt < max_upstream_attempts and time.monotonic() + 6.0 < deadline:
                        retry_upstream_1012 = True
                        break
                    code_part = f" [{code}]" if code else ""
                    tid_part = f" (taskId: {task_id})" if task_id else ""
                    retry_hint = f"（已自动重试 {attempt - 1} 次仍为上游异常，未扣费）" if (code == "1012" and attempt > 1) else ""
                    raise RuntimeError(f"RunningHub 视频生成失败{code_part}：{msg}{retry_hint}{tid_part}")
                if status and status not in PENDING_STATUSES:
                    raise RuntimeError(f"RunningHub 返回异常状态：{status}")
                if not task_id:
                    raise RuntimeError(f"RunningHub 未返回 taskId：{payload}")
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"RunningHub 视频任务超时 (taskId: {task_id})")

                slept = 0.0
                while slept < poll_interval:
                    if cancel_event is not None and cancel_event.is_set():
                        # RunningHub cloud tasks cannot be cancelled; keep downloading in background so paid video isn't lost
                        threading.Thread(
                            target=self._finish_in_background,
                            args=(task_id, output_dir, poll_interval, max(60.0, deadline - time.monotonic())),
                            daemon=True,
                        ).start()
                        raise InterruptedError(f"已转入后台继续接收（RunningHub 任务 {task_id} 完成后将自动存入「历史视频」）")
                    step = min(0.5, poll_interval - slept)
                    time.sleep(step)
                    slept += step

                result = self._query_task(task_id)
                status = str(result.get("status") or "").upper()

            if not retry_upstream_1012:
                break

            backoff = 0.0
            while backoff < 3.0:
                if cancel_event is not None and cancel_event.is_set():
                    raise InterruptedError("已中止 RunningHub 视频生成")
                time.sleep(0.5)
                backoff += 0.5

        items = result.get("results") or []
        video_url = ""
        for item in items:
            if isinstance(item, dict) and (item.get("url") or item.get("fileUrl")):
                video_url = str(item.get("url") or item.get("fileUrl")).strip()
                break
        if not video_url:
            raise RuntimeError(f"RunningHub 任务 {task_id} 成功但未返回视频地址")

        videos_dir = output_dir / "videos"
        videos_dir.mkdir(parents=True, exist_ok=True)
        filename = f"rh-{task_id[-10:]}-{uuid4().hex[:6]}.mp4"
        target = videos_dir / filename
        with requests.get(video_url, stream=True, timeout=300) as dl:
            dl.raise_for_status()
            with target.open("wb") as fh:
                for chunk in dl.iter_content(chunk_size=1024 * 256):
                    if chunk:
                        fh.write(chunk)

        return {
            "task_id": task_id,
            "model": (
                "sand-ai/magi-2 (RunningHub)"
                if is_magi2
                else (
                    ("alibaba/wan-3.0-prime (RunningHub)" if is_wan3_prime else "alibaba/wan-3.0 (RunningHub)")
                    if is_wan3
                    else (
                        "minimax/hailuo-h3 (RunningHub)"
                        if is_h3
                        else (sd_spec["display_name"] if sd_spec is not None else "seedance-2.0-mini (RunningHub)")
                    )
                )
            ),
            "resolution": res_clean,
            "duration": dur_int,
            "remote_url": video_url,
            "path": target,
            "filename": filename,
            "usage": result.get("usage") or {},
        }

    # ------------------------------------------------------------ image generation (v2 + workflows)

    @staticmethod
    def _inspect_image_dims(path: Path) -> str:
        try:
            from PIL import Image

            with Image.open(path) as im:
                return f"{im.width}x{im.height}"
        except Exception:
            return ""

    def _resolve_image_bytes(self, slot: dict[str, Any]) -> tuple[bytes, str] | None:
        raw_path = str(slot.get("path") or "").strip()
        if raw_path:
            p = Path(raw_path)
            if p.exists() and p.is_file():
                return p.read_bytes(), p.name
        url = str(slot.get("url") or "").strip()
        if url.startswith("/api/assets/input/"):
            fname = unquote(url.removeprefix("/api/assets/input/"))
            p = Path(__file__).resolve().parent.parent / "data" / "assets" / fname
            if p.exists() and p.is_file():
                return p.read_bytes(), p.name
        if url.startswith("/api/outputs/"):
            rel = unquote(url.removeprefix("/api/outputs/"))
            p = Path(__file__).resolve().parent.parent / "data" / "outputs" / rel
            if p.exists() and p.is_file():
                return p.read_bytes(), p.name
        if url.startswith(("http://", "https://")):
            resp = requests.get(url, timeout=60)
            resp.raise_for_status()
            name = Path(urlparse(url).path).name or "ref.png"
            return resp.content, name
        return None

    def _upload_workflow_image(self, content: bytes, filename: str) -> str:
        safe_name = Path(filename or "input.png").name or "input.png"
        mime = mimetypes.guess_type(safe_name)[0] or "image/png"
        last_exc: Exception | None = None
        resp: requests.Response | None = None
        for attempt in range(3):
            try:
                resp = requests.post(
                    f"{self.base_url}{WORKFLOW_UPLOAD_PATH}",
                    headers=self._headers(),
                    files={"file": (safe_name, content, mime)},
                    data={"apiKey": self.api_key, "fileType": "image"},
                    timeout=180,
                )
                if resp.status_code >= 500 and attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                break
            except requests.RequestException as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"RunningHub 工作流图片上传网络异常：{exc}") from exc
        if resp is None:
            raise RuntimeError(f"RunningHub 工作流图片上传失败：{last_exc}")
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"RunningHub 工作流图片上传响应异常 (HTTP {resp.status_code})") from exc
        if not resp.ok or payload.get("code") not in (0, 200):
            msg = payload.get("msg") or payload.get("message") or resp.text[:200]
            raise RuntimeError(f"RunningHub 工作流图片上传失败：{msg}")
        data = payload.get("data") or {}
        name = data.get("fileName") or data.get("fileUrl") or data.get("url") if isinstance(data, dict) else data
        name = str(name or "").strip()
        if not name:
            raise RuntimeError("RunningHub 工作流图片上传未返回 fileName")
        return name

    def _validate_workflow_graph(self, workflow_id: str, spec: dict[str, Any], count: int) -> None:
        resp = requests.post(
            f"{self.base_url}{WORKFLOW_JSON_PATH}",
            headers=self._headers(json_content=True),
            json={"apiKey": self.api_key, "workflowId": workflow_id},
            timeout=30,
        )
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"RunningHub 读取工作流失败 (HTTP {resp.status_code})") from exc
        if not resp.ok or payload.get("code") not in (0, 200):
            msg = payload.get("msg") or payload.get("message") or resp.text[:200]
            raise RuntimeError(f"RunningHub 读取工作流失败：{msg}")
        raw_prompt = (payload.get("data") or {}).get("prompt")
        graph = json.loads(raw_prompt) if isinstance(raw_prompt, str) else raw_prompt
        if not isinstance(graph, dict):
            raise RuntimeError("RunningHub 云端工作流格式异常")

        model_node = spec["text_model_node"] if count == 0 else spec["image_model_node"]
        save_node = spec["text_save_node"] if count == 0 else spec["image_save_node"]
        expected_class = spec["text_class"] if count == 0 else spec["image_class"]
        expected_images = spec["image_nodes"][:count]
        expected_ids = {model_node, save_node, *expected_images}
        if set(graph) != expected_ids or graph.get(model_node, {}).get("class_type") != expected_class:
            raise RuntimeError(f"{spec['display_name']} 云端工作流节点结构已变更，已中止提交")
        if graph.get(save_node, {}).get("class_type") != "SaveImage":
            raise RuntimeError(f"{spec['display_name']} 云端输出节点异常，已中止提交")

    def _cancel_workflow_task(self, task_id: str) -> None:
        if not task_id:
            return
        try:
            requests.post(
                f"{self.base_url}{WORKFLOW_CANCEL_PATH}",
                headers=self._headers(json_content=True),
                json={"apiKey": self.api_key, "taskId": str(task_id)},
                timeout=15,
            )
        except Exception:
            pass

    def _generate_image_v2(
        self,
        *,
        spec: dict[str, Any],
        prompt: str,
        aspect: str,
        resolution: str,
        ref_assets: list[dict[str, Any]],
        output_dir: Path,
        poll_interval: float,
        timeout_seconds: float,
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        max_images = int(spec.get("max_images") or 10)
        img_urls: list[str] = []
        for asset in ref_assets:
            if str(asset.get("kind") or "image") != "image":
                continue
            if len(img_urls) >= max_images:
                break
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已中止 RunningHub 生图")
            u = self._slot_to_rh_url(asset)
            if u:
                img_urls.append(u)

        allowed_res = list(spec.get("resolutions") or ("2K",))
        raw_res = str(resolution or spec.get("default_resolution") or allowed_res[0]).strip()
        res_case = spec.get("res_case") or "upper"
        norm_res = raw_res.upper() if res_case == "upper" else raw_res.lower()
        if norm_res not in allowed_res:
            norm_res = spec.get("default_resolution") or allowed_res[0]

        use_i2i = bool(img_urls)
        api_url = f"{self.base_url}{spec['i2i'] if use_i2i else spec['t2i']}"
        body: dict[str, Any] = {
            "prompt": prompt.strip() or "高质感商业摄影画面，构图精致，光影自然",
            **(spec.get("extra_body") or {}),
        }
        if use_i2i:
            body["imageUrls"] = img_urls

        if spec.get("sizing_mode") == "aspect_resolution":
            ratio = str(aspect or "").strip()
            if ratio not in RH_IMAGE_VALID_RATIOS:
                ratio = "16:9"
            body["aspectRatio"] = ratio
            body["resolution"] = norm_res
            dims = None
        else:
            dims = _seedream_ratio_dimensions(aspect, norm_res, spec.get("area_bounds") or (921600, 4194304))
            if dims is not None:
                body["width"], body["height"] = dims
            else:
                body["resolution"] = norm_res

        max_upstream_attempts = 3
        deadline = time.monotonic() + timeout_seconds
        task_id = ""
        result: dict[str, Any] = {}

        for attempt in range(1, max_upstream_attempts + 1):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已中止 RunningHub 生图")

            resp: requests.Response | None = None
            for sub_try in range(3):
                try:
                    resp = requests.post(api_url, headers=self._headers(json_content=True), json=body, timeout=120)
                    if resp.status_code >= 500 and sub_try < 2:
                        time.sleep(1.5 * (sub_try + 1))
                        continue
                    break
                except requests.RequestException as exc:
                    if sub_try < 2:
                        time.sleep(1.5 * (sub_try + 1))
                        continue
                    raise RuntimeError(f"RunningHub 生图提交网络异常：{exc}") from exc
            assert resp is not None
            try:
                payload = resp.json()
            except Exception as exc:
                raise RuntimeError(f"RunningHub 生图提交响应异常 (HTTP {resp.status_code}): {resp.text[:240]}") from exc
            result = self._unwrap(payload)
            if not resp.ok or payload.get("code") not in (0, 200, None) or result.get("errorCode") or result.get("errorMessage"):
                msg = result.get("errorMessage") or result.get("failedReason") or payload.get("message") or payload.get("msg") or resp.text[:240]
                code = result.get("errorCode") or payload.get("code") or ""
                raise RuntimeError(f"RunningHub 生图提交失败{f' [{code}]' if code else ''}：{msg}")

            task_id = str(result.get("taskId") or "").strip()
            status = str(result.get("status") or "").upper()
            retry_1012 = False
            while status not in SUCCESS_STATUSES:
                if status in FAILED_STATUSES:
                    msg = result.get("errorMessage") or result.get("failedReason") or f"状态 {status}"
                    code = str(result.get("errorCode") or "").strip()
                    usage = result.get("usage") or {}
                    charged = usage.get("consumeMoney") or usage.get("thirdPartyConsumeMoney")
                    if code == "1012" and not charged and attempt < max_upstream_attempts and time.monotonic() + 6.0 < deadline:
                        retry_1012 = True
                        break
                    raise RuntimeError(f"RunningHub 生图失败{f' [{code}]' if code else ''}：{msg}{f' (taskId: {task_id})' if task_id else ''}")
                if status and status not in PENDING_STATUSES:
                    raise RuntimeError(f"RunningHub 生图返回异常状态：{status}")
                if not task_id:
                    raise RuntimeError(f"RunningHub 生图未返回 taskId：{payload}")
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"RunningHub 生图任务超时 (taskId: {task_id})")

                slept = 0.0
                while slept < poll_interval:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError(f"已中止 RunningHub 生图（taskId: {task_id}）")
                    step = min(0.5, poll_interval - slept)
                    time.sleep(step)
                    slept += step

                result = self._query_task(task_id)
                status = str(result.get("status") or "").upper()

            if not retry_1012:
                break
            time.sleep(2.5)

        items = result.get("results") or []
        img_url = ""
        for item in items:
            if isinstance(item, dict) and (item.get("url") or item.get("fileUrl")):
                img_url = str(item.get("url") or item.get("fileUrl")).strip()
                break
        if not img_url:
            raise RuntimeError(f"RunningHub 生图任务 {task_id} 成功但未返回图片地址")

        suffix = Path(urlparse(img_url).path).suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            suffix = ".png"
        images_dir = output_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        filename = f"rh-img-{task_id[-10:]}-{uuid4().hex[:6]}{suffix}"
        target = images_dir / filename
        with requests.get(img_url, stream=True, timeout=180) as dl:
            dl.raise_for_status()
            with target.open("wb") as fh:
                for chunk in dl.iter_content(chunk_size=1024 * 128):
                    if chunk:
                        fh.write(chunk)

        actual_size = self._inspect_image_dims(target) or (f"{dims[0]}x{dims[1]}" if dims else norm_res)
        return {
            "task_id": task_id,
            "model": spec["display_name"],
            "mode": "i2i" if use_i2i else "t2i",
            "ref_count": len(img_urls),
            "resolution": norm_res,
            "size": actual_size,
            "remote_url": img_url,
            "path": target,
            "filename": filename,
            "usage": result.get("usage") or {},
        }

    def _generate_image_workflow(
        self,
        *,
        spec: dict[str, Any],
        prompt: str,
        aspect: str,
        resolution: str,
        ref_assets: list[dict[str, Any]],
        output_dir: Path,
        poll_interval: float,
        timeout_seconds: float,
        cancel_event: threading.Event | None,
    ) -> dict[str, Any]:
        image_inputs: list[tuple[bytes, str]] = []
        for asset in ref_assets:
            if str(asset.get("kind") or "image") != "image":
                continue
            loaded = self._resolve_image_bytes(asset)
            if loaded is not None:
                image_inputs.append(loaded)

        count = len(image_inputs)
        max_images = int(spec.get("max_images") or 3)
        if count > max_images:
            raise ValueError(
                f"{spec['display_name']} 最多支持 {max_images} 张参考图（当前连接了 {count} 张）；"
                "如需 4–10 张多图参考，请切换为即梦 Seedream 5.5 / 5.0 Flash"
            )

        workflow_id = spec["workflows"][count]
        self._validate_workflow_graph(workflow_id, spec, count)

        ratio = str(aspect or "").strip()
        if ratio in {"", "自适应", "auto", "adaptive"}:
            if count >= 1:
                try:
                    from PIL import Image, ImageOps

                    with Image.open(io.BytesIO(image_inputs[0][0])) as src_im:
                        w0, h0 = ImageOps.exif_transpose(src_im).size
                    ratio = _nearest_rh_ratio(w0, h0)
                except Exception:
                    ratio = "16:9"
            else:
                ratio = "16:9"
        elif ratio not in RH_IMAGE_VALID_RATIOS:
            ratio = "16:9"

        model_node = spec["text_model_node"] if count == 0 else spec["image_model_node"]
        save_node = spec["text_save_node"] if count == 0 else spec["image_save_node"]

        values: dict[str, Any] = {
            "prompt": prompt.strip() or "高质感商业摄影画面，构图精致，光影自然",
            "seed": secrets.randbelow(2**31),
            "skip_error": False,
            "aspectRatio": ratio,
        }
        chosen_res = ""
        if spec.get("has_resolution"):
            raw_res = str(resolution or spec.get("default_resolution") or "1k").strip().lower()
            if raw_res == "1.5k":
                raw_res = "2k"
            elif raw_res == "3k":
                raw_res = "4k"
            if raw_res not in (spec.get("resolutions") or ("1k", "2k", "4k")):
                raw_res = spec.get("default_resolution") or "1k"
            values["resolution"] = raw_res
            chosen_res = raw_res

        node_info_list: list[dict[str, Any]] = []
        for idx, (content, fname) in enumerate(image_inputs):
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("已中止 RunningHub 生图")
            uploaded = self._upload_workflow_image(content, fname)
            node_info_list.append({
                "nodeId": spec["image_nodes"][idx],
                "fieldName": "image",
                "fieldValue": uploaded,
            })

        for key, val in values.items():
            node_info_list.append({"nodeId": model_node, "fieldName": key, "fieldValue": val})
        node_info_list.append({"nodeId": save_node, "fieldName": "filename_prefix", "fieldValue": "ComfyUI"})

        resp: requests.Response | None = None
        for sub_try in range(3):
            try:
                resp = requests.post(
                    f"{self.base_url}{WORKFLOW_CREATE_PATH}",
                    headers=self._headers(json_content=True),
                    json={"apiKey": self.api_key, "workflowId": workflow_id, "nodeInfoList": node_info_list},
                    timeout=120,
                )
                if resp.status_code >= 500 and sub_try < 2:
                    time.sleep(1.5 * (sub_try + 1))
                    continue
                break
            except requests.RequestException as exc:
                if sub_try < 2:
                    time.sleep(1.5 * (sub_try + 1))
                    continue
                raise RuntimeError(f"RunningHub 工作流提交网络异常：{exc}") from exc
        assert resp is not None
        try:
            payload = resp.json()
        except Exception as exc:
            raise RuntimeError(f"RunningHub 工作流提交响应异常 (HTTP {resp.status_code})") from exc
        if not resp.ok or payload.get("code") not in (0, 200):
            msg = payload.get("msg") or payload.get("message") or resp.text[:240]
            raise RuntimeError(f"RunningHub 工作流提交失败：{msg}")
        task_id = str((payload.get("data") or {}).get("taskId") or "").strip()
        if not task_id:
            raise RuntimeError("RunningHub 工作流提交成功但未返回 taskId")

        deadline = time.monotonic() + timeout_seconds
        status = "PENDING"
        while status not in SUCCESS_STATUSES:
            if status in FAILED_STATUSES:
                raise RuntimeError(f"RunningHub 工作流生图失败（状态 {status}，taskId: {task_id}）")
            if time.monotonic() >= deadline:
                raise TimeoutError(f"RunningHub 工作流生图超时 (taskId: {task_id})")

            slept = 0.0
            while slept < poll_interval:
                if cancel_event is not None and cancel_event.is_set():
                    self._cancel_workflow_task(task_id)
                    raise InterruptedError(f"已取消 RunningHub 生图（taskId: {task_id}）")
                step = min(0.5, poll_interval - slept)
                time.sleep(step)
                slept += step

            s_resp: requests.Response | None = None
            for q_try in range(4):
                try:
                    s_resp = requests.post(
                        f"{self.base_url}{WORKFLOW_STATUS_PATH}",
                        headers=self._headers(json_content=True),
                        json={"apiKey": self.api_key, "taskId": task_id},
                        timeout=45,
                    )
                    if s_resp.status_code >= 500 and q_try < 3:
                        time.sleep(1.5 * (q_try + 1))
                        continue
                    break
                except requests.RequestException:
                    if q_try < 3:
                        time.sleep(1.5 * (q_try + 1))
                        continue
                    raise
            if s_resp is not None and s_resp.ok:
                s_data = s_resp.json().get("data")
                raw_st = s_data.get("status") if isinstance(s_data, dict) else s_data
                status = str(raw_st or "PENDING").upper()

        o_resp = requests.post(
            f"{self.base_url}{WORKFLOW_OUTPUTS_PATH}",
            headers=self._headers(json_content=True),
            json={"apiKey": self.api_key, "taskId": task_id},
            timeout=120,
        )
        o_payload = o_resp.json()
        if not o_resp.ok or o_payload.get("code") not in (0, 200):
            msg = o_payload.get("msg") or o_payload.get("message") or o_resp.text[:240]
            raise RuntimeError(f"RunningHub 获取工作流输出失败：{msg}")
        outputs = [it for it in (o_payload.get("data") or []) if isinstance(it, dict)]

        consume_money = Decimal("0")
        has_money = False
        img_url = ""
        for item in outputs:
            for money_key in ("thirdPartyConsumeMoney", "consumeMoney"):
                raw_m = item.get(money_key)
                if raw_m is not None:
                    try:
                        amt = Decimal(str(raw_m))
                        if amt.is_finite() and amt >= 0:
                            consume_money += amt
                            has_money = True
                            break
                    except (InvalidOperation, ValueError, TypeError):
                        pass
            if not img_url:
                u = item.get("fileUrl") or item.get("url")
                if u:
                    u_str = str(u).strip()
                    img_url = u_str if u_str.lower().startswith("http") else f"{self.base_url}/{u_str.lstrip('/')}"

        if not img_url:
            raise RuntimeError(f"RunningHub 工作流 {task_id} 完成但未返回结果图片")

        suffix = Path(urlparse(img_url).path).suffix.lower()
        if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
            suffix = ".png"
        images_dir = output_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        filename = f"rh-img-{task_id[-10:]}-{uuid4().hex[:6]}{suffix}"
        target = images_dir / filename
        with requests.get(img_url, stream=True, timeout=180) as dl:
            dl.raise_for_status()
            with target.open("wb") as fh:
                for chunk in dl.iter_content(chunk_size=1024 * 128):
                    if chunk:
                        fh.write(chunk)

        usage: dict[str, Any] = {}
        if has_money:
            usage["consumeMoney"] = float(consume_money)

        return {
            "task_id": task_id,
            "model": spec["display_name"],
            "mode": "i2i" if count else "t2i",
            "ref_count": count,
            "resolution": chosen_res or "1k",
            "size": self._inspect_image_dims(target) or ratio,
            "remote_url": img_url,
            "path": target,
            "filename": filename,
            "usage": usage,
        }

    def generate_image(
        self,
        *,
        model: str,
        prompt: str,
        aspect: str = "16:9",
        resolution: str = "",
        ref_assets: list[dict[str, Any]] | None = None,
        output_dir: Path,
        poll_interval: float = 2.0,
        timeout_seconds: float = 480.0,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Generate or edit an image via RunningHub OpenAPI v2 (Seedream 5.5/5-Pro/5-Flash) or RH Workflows (GPT Image 2.5 / Nano Banana 2.1)."""
        if not self.api_key:
            raise ValueError("请先在右上角「设置」中填写 RunningHub API Key")
        kind, _canonical, spec = resolve_rh_image_spec(model)
        refs = list(ref_assets or [])
        if kind == "workflow" and len([a for a in refs if str(a.get("kind") or "image") == "image"]) > int(spec.get("max_images") or 3):
            # Auto-upgrade to Seedream 5.5 OpenAPI v2 when >3 reference images are connected
            kind, spec = "v2", RH_IMAGE_V2_SPECS["seedream-5.5"]
        if kind == "workflow":
            return self._generate_image_workflow(
                spec=spec,
                prompt=prompt,
                aspect=aspect,
                resolution=resolution,
                ref_assets=refs,
                output_dir=output_dir,
                poll_interval=max(2.5, poll_interval),
                timeout_seconds=timeout_seconds,
                cancel_event=cancel_event,
            )
        return self._generate_image_v2(
            spec=spec,
            prompt=prompt,
            aspect=aspect,
            resolution=resolution,
            ref_assets=refs,
            output_dir=output_dir,
            poll_interval=poll_interval,
            timeout_seconds=timeout_seconds,
            cancel_event=cancel_event,
        )
