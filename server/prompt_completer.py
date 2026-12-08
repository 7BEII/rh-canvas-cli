from __future__ import annotations

import base64
import mimetypes
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests

DEFAULT_VLM_MODELS = (
    "doubao-seed-2-1-lite-260915",
    "doubao-seed-2-1-turbo-260628",
    "doubao-seed-2-0-lite-260428",
    "doubao-seed-2-1-pro-260915",
)


def _guess_mime(url_or_path: str, fallback: str = "image/jpeg") -> str:
    clean = url_or_path.split("?", 1)[0]
    mt, _ = mimetypes.guess_type(clean)
    if mt and mt.startswith("image/"):
        return mt
    return fallback


def _resolve_image_for_vlm(url: str, data_root: Path | None = None) -> str | None:
    """Return a remote HTTP(S) URL or a data: URL for local /api/assets or /api/outputs images."""
    raw = str(url or "").strip()
    if not raw:
        return None
    if raw.startswith("data:image/"):
        return raw
    if raw.startswith(("http://", "https://")):
        return raw
    if data_root is not None:
        rel_path: Path | None = None
        if raw.startswith("/api/assets/"):
            rel_path = data_root / "assets" / raw[len("/api/assets/") :].lstrip("/")
        elif raw.startswith("/api/outputs/"):
            rel_path = data_root / "outputs" / raw[len("/api/outputs/") :].lstrip("/")
        if rel_path and rel_path.exists() and rel_path.is_file():
            try:
                blob = rel_path.read_bytes()
                if len(blob) <= 10 * 1024 * 1024:
                    mime = _guess_mime(rel_path.name)
                    b64 = base64.b64encode(blob).decode("ascii")
                    return f"data:{mime};base64,{b64}"
            except Exception:
                return None
    return None


def _card_primary_media_url(card: dict[str, Any]) -> tuple[str, str]:
    """Return (kind, url) for the active result of a card."""
    results = card.get("results") if isinstance(card.get("results"), list) else []
    if results:
        idx = int(card.get("activeResultIndex") or 0)
        if idx < 0 or idx >= len(results):
            idx = len(results) - 1
        item = results[idx]
        if isinstance(item, dict) and str(item.get("url") or "").strip():
            kind = str(item.get("kind") or card.get("mediaKind") or card.get("type") or "image")
            return kind, str(item["url"]).strip()
    rhtv = card.get("rhtv") if isinstance(card.get("rhtv"), dict) else {}
    remote_url = str(rhtv.get("remote_media_url") or "").strip()
    if remote_url:
        kind = str(card.get("mediaKind") or card.get("type") or "image")
        return kind, remote_url
    return "", ""


def _build_ref_slots(card: dict[str, Any], cards_by_id: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Build ordered @图片1 / @视频1 / @音频1 / @文本1 ref slots matching OmniVideoPanel."""
    refs = card.get("refs") if isinstance(card.get("refs"), list) else []
    counters = {"image": 0, "video": 0, "audio": 0, "text": 0}
    label_prefix = {"image": "图片", "video": "视频", "audio": "音频", "text": "文本"}
    slots: list[dict[str, Any]] = []
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        src_id = str(ref.get("from") or "").strip()
        src_card = cards_by_id.get(src_id)
        kind = str(ref.get("kind") or (src_card.get("mediaKind") if src_card else "") or (src_card.get("type") if src_card else "") or "image")
        if kind not in counters:
            kind = "image"
        counters[kind] += 1
        mention = f"@{label_prefix[kind]}{counters[kind]}"
        media_kind, media_url = _card_primary_media_url(src_card) if src_card else ("", "")
        src_name = str((src_card.get("name") if src_card else "") or ref.get("label") or mention).strip()
        src_prompt = str((src_card.get("prompt") if src_card else "") or "").strip()
        src_text = str((src_card.get("text") if src_card else "") or "").strip()
        slots.append(
            {
                "mention": mention,
                "kind": kind,
                "name": src_name,
                "media_url": media_url,
                "media_kind": media_kind or kind,
                "src_type": str(src_card.get("type") or "") if src_card else "",
                "src_prompt": src_prompt,
                "src_text": src_text,
            }
        )
    return slots


def _call_ark_vlm(
    *,
    api_key: str,
    base_url: str,
    messages: list[dict[str, Any]],
    model: str | None = None,
    timeout_sec: float = 45.0,
) -> tuple[str, str]:
    base = (base_url or "https://ark.cn-beijing.volces.com/api/v3").rstrip("/")
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    candidates = [model] if model else list(DEFAULT_VLM_MODELS)
    last_err = ""
    for m in candidates:
        if not m:
            continue
        payload: dict[str, Any] = {
            "model": m,
            "messages": messages,
            "max_tokens": 900,
            "temperature": 0.35,
            "thinking": {"type": "disabled"},
        }
        try:
            resp = requests.post(f"{base}/chat/completions", headers=headers, json=payload, timeout=timeout_sec)
            if resp.status_code == 400 and "thinking" in resp.text:
                payload.pop("thinking", None)
                resp = requests.post(f"{base}/chat/completions", headers=headers, json=payload, timeout=timeout_sec)
            if resp.status_code == 200:
                data = resp.json()
                choices = data.get("choices") or []
                if choices:
                    content = str(((choices[0].get("message") or {}).get("content")) or "").strip()
                    if content:
                        return content, m
            last_err = f"{m} HTTP {resp.status_code}: {resp.text[:240]}"
        except Exception as exc:
            last_err = f"{m} error: {exc}"
    raise RuntimeError(f"Ark 多模态模型调用失败：{last_err or '无可用模型'}")


def _clean_generated_prompt(text: str) -> str:
    cleaned = str(text or "").strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        if len(lines) >= 2 and lines[-1].strip().startswith("```"):
            cleaned = "\n".join(lines[1:-1]).strip()
    for prefix in ("提示词：", "提示词:", "生成提示词：", "最终提示词："):
        if cleaned.startswith(prefix):
            cleaned = cleaned[len(prefix) :].strip()
    return cleaned.strip()


def generate_prompt_for_card(
    *,
    card: dict[str, Any],
    cards_by_id: dict[str, dict[str, Any]],
    project_name: str,
    config: dict[str, Any],
    data_root: Path | None = None,
    vlm_model: str | None = None,
) -> tuple[str, str]:
    """Use Ark VLM to infer a high-quality Chinese prompt for an image or video card."""
    api_key = str(config.get("ark_api_key") or "").strip()
    base_url = str(config.get("ark_base_url") or "https://ark.cn-beijing.volces.com/api/v3").strip()
    if not api_key:
        raise ValueError("未配置火山方舟 Ark API Key，无法执行 AI 提示词补全")

    ctype = str(card.get("type") or "")
    slots = _build_ref_slots(card, cards_by_id)
    mention_list = [s["mention"] for s in slots]

    user_parts: list[dict[str, Any]] = []
    info_lines: list[str] = [
        f"画布名称：{project_name or '未命名画布'}",
        f"当前节点类型：{'AI 生图节点 (image)' if ctype == 'image' else 'AI 视频生成节点 (video)'}",
        f"当前节点名称：{card.get('name') or '节点'}",
        f"目标模型：{card.get('model') or ''}",
        f"画幅比例：{card.get('aspect') or 'auto'}，分辨率：{card.get('resolution') or ''}",
    ]
    if ctype == "video":
        info_lines.append(f"视频时长：{card.get('duration') or 15}秒，带音频：{'是' if card.get('generateAudio', True) else '否'}")
    if mention_list:
        info_lines.append(f"已连接的参考素材槽位（必须严格使用这些精确编号，严禁编造其他编号）：{', '.join(mention_list)}")
    else:
        info_lines.append("当前节点无上游参考连线（纯文生图/文生视频）。")

    for s in slots:
        desc = f"- {s['mention']}（类型:{s['kind']}，名称:{s['name']}）"
        if s["src_text"]:
            desc += f" 文本内容：{s['src_text'][:300]}"
        elif s["src_prompt"]:
            desc += f" 上游生图提示词摘要：{s['src_prompt'][:320]}"
        info_lines.append(desc)

    user_parts.append({"type": "text", "text": "\n".join(info_lines)})

    # Attach upstream reference images (up to 5)
    attached_images = 0
    for s in slots:
        if s["kind"] == "image" and s["media_url"] and attached_images < 5:
            resolved = _resolve_image_for_vlm(s["media_url"], data_root=data_root)
            if resolved:
                user_parts.append({"type": "text", "text": f"以下是上游参考图 {s['mention']}（{s['name']}）："})
                user_parts.append({"type": "image_url", "image_url": {"url": resolved}})
                attached_images += 1

    # If the card itself already has a generated image output, attach it as ground-truth visual target
    out_kind, out_url = _card_primary_media_url(card)
    has_target_image = False
    if ctype == "image" and out_kind == "image" and out_url:
        resolved_out = _resolve_image_for_vlm(out_url, data_root=data_root)
        if resolved_out:
            user_parts.append({"type": "text", "text": "以下是该生图节点最终生成的目标成图（请重点观察它的构图、排版、人物面部、服饰、背景与打光，反推出能稳定生成该效果图的生图提示词）："})
            user_parts.append({"type": "image_url", "image_url": {"url": resolved_out}})
            has_target_image = True

    if ctype == "image":
        sys_prompt = (
            "你是资深 AI 商业视觉与 RunningHub 无限画布提示词专家。"
            "你的任务是根据提供的上游参考图（以及可能提供的目标成图），反向补全精准、可直接用于生产生图的中文提示词。\n"
            "严格要求：\n"
            "1. 只能使用用户给出的真实参考槽位编号（如 @图片1、@图片2），严禁编造不存在的编号。\n"
            "2. 若有目标成图，精准描述其版式（如人物三视图/五宫格/单人特写）、纯色或实景背景、面部还原规则（明确指出人脸参考哪张图）、服饰发型道具细节（明确指出服装/场景参考哪张图）、打光与画质。\n"
            "3. 若其中一张图是用户人脸照、另一张是服饰/人物三视图模板，要清晰写明：保持人脸参考图的真实五官与神态，完整替换/融合另一张参考图的服装、发型、妆造与三视图构图，自然融合无贴图感。\n"
            "4. 直接输出最终中文提示词正文，不要输出任何解释、前言、标题前缀或 Markdown 代码块，字数控制在 160–420 字。"
        )
        task_text = (
            "请结合以上上游参考图与目标成图，输出该生图节点的完整中文提示词。"
            if has_target_image
            else "请结合以上上游参考图与画布主题，输出该生图节点的完整中文提示词。"
        )
    else:
        sys_prompt = (
            "你是资深 AI 视频导演与 RunningHub 全能参考视频（Seedance / Wan 3.0 R2V）提示词专家。"
            "你的任务是根据画布主题、上游参考图（人物设定/场景/道具）、参考视频（如动作捕捉/运镜参考）和参考音频，补全一条可直接用于高质量 AI 视频生成的中文提示词。\n"
            "严格要求：\n"
            "1. 严格使用用户提供的真实槽位编号（如 @图片1、@图片2、@视频1、@音频1），每个有意义的参考槽位都应在提示词中明确其作用，严禁编造不存在的编号。\n"
            "2. 常见分工规律：人物三视图/设定图用于锁定主角外观与服饰；空景/道具/背景图用于锁定场景环境与氛围道具；含“动作捕捉/舞蹈/参考”字样的 @视频1 用于驱动人物肢体动作、表情节奏与镜头运动；@音频1 用于配乐/人声口型与节奏卡点。\n"
            "3. 写清主体外观一致性、场景氛围与光影、镜头景别与运镜节奏、动作连贯性与画面质感（电影感、自然皮肤纹理、布料物理飘动、无畸变无闪烁）。\n"
            "4. 直接输出最终中文提示词正文，不要输出任何解释、前言或 Markdown 代码块，字数控制在 200–450 字。"
        )
        task_text = "请结合以上所有参考素材与画布主题，输出该视频节点的完整中文全能参考提示词。"

    user_parts.append({"type": "text", "text": task_text})
    messages = [
        {"role": "system", "content": sys_prompt},
        {"role": "user", "content": user_parts},
    ]

    raw_text, used_model = _call_ark_vlm(
        api_key=api_key,
        base_url=base_url,
        messages=messages,
        model=vlm_model,
    )
    return _clean_generated_prompt(raw_text), used_model


def complete_missing_prompts_in_snapshot(
    *,
    snapshot: dict[str, Any],
    project_name: str,
    config: dict[str, Any],
    data_root: Path | None = None,
    card_id: str | None = None,
    overwrite: bool = False,
    vlm_model: str | None = None,
) -> dict[str, Any]:
    """
    Fill missing (or targeted) prompts in a canvas snapshot in-place.
    Runs image nodes first, then video nodes so video nodes can see upstream image prompts.
    """
    canvas = snapshot.get("canvas") if isinstance(snapshot.get("canvas"), dict) else {}
    cards = canvas.get("cards") if isinstance(canvas.get("cards"), list) else []
    cards_by_id = {str(c.get("id") or ""): c for c in cards if isinstance(c, dict) and c.get("id")}

    targets: list[dict[str, Any]] = []
    for c in cards:
        if not isinstance(c, dict):
            continue
        ctype = str(c.get("type") or "")
        if ctype not in ("image", "video"):
            continue
        if card_id:
            if str(c.get("id") or "") != str(card_id):
                continue
            if not overwrite and str(c.get("prompt") or "").strip():
                continue
        else:
            if not overwrite and str(c.get("prompt") or "").strip():
                continue
        targets.append(c)

    # Process image cards before video cards so downstream video nodes inherit upstream image context
    targets.sort(key=lambda item: (0 if item.get("type") == "image" else 1))

    updated: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for card in targets:
        cid = str(card.get("id") or "")
        try:
            prompt_text, used_model = generate_prompt_for_card(
                card=card,
                cards_by_id=cards_by_id,
                project_name=project_name,
                config=config,
                data_root=data_root,
                vlm_model=vlm_model,
            )
            if prompt_text:
                card["prompt"] = prompt_text
                rhtv = card.get("rhtv")
                if isinstance(rhtv, dict):
                    rhtv["ai_prompt_completed"] = True
                updated.append(
                    {
                        "card_id": cid,
                        "name": card.get("name") or cid,
                        "type": card.get("type"),
                        "model": used_model,
                        "prompt": prompt_text,
                        "length": len(prompt_text),
                    }
                )
        except Exception as exc:
            errors.append(
                {
                    "card_id": cid,
                    "name": card.get("name") or cid,
                    "type": card.get("type"),
                    "error": str(exc),
                }
            )

    return {
        "updated_count": len(updated),
        "error_count": len(errors),
        "updated": updated,
        "errors": errors,
    }
