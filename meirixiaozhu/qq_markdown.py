# -*- coding: utf-8 -*-
"""QQ 官方机器人 Markdown 图文发送。

参考塔罗牌插件（astrbot_plugin_tarot_md）的做法：

1. 先把卡面 PNG 上传到 QQ 临时素材库（``/v2/media-images``），拿到
   ``qqbot-media://...`` 链接；
2. 临时素材满额（40035007）或上传失败时，回退到腾讯云 COS 签名链接；
3. 用 botpy 直接发 markdown 消息，带 ``force_verify_image_resource``，
   否则 QQ 不会转存素材，群里看到的是裂图；
4. 可选附带内联键盘（按钮），按钮点击由插件的 ``button_action`` 处理。

QQ 临时素材库每个机器人只有 100 张，发送后应尽快删除本次素材。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import uuid
from typing import Any

import aiohttp

from astrbot.api import logger

from .buttons import build_keyboard
from .image_hosting import CosImageHosting, upload_with_fallback

SUPPORTED_PLATFORMS = {"qq_official", "qq_official_webhook"}

IMAGE_TYPES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
}
MAX_IMAGE_BYTES = 10 * 1024 * 1024


def is_qq_official(event: Any) -> bool:
    """当前事件是否来自 QQ 官方机器人适配器。"""
    try:
        return event.get_platform_name() in SUPPORTED_PLATFORMS
    except Exception:
        return False


def _bot_api(event: Any) -> Any:
    bot = getattr(event, "bot", None)
    api = getattr(bot, "api", None)
    if api is None:
        raise RuntimeError("QQ 官方 Bot API 未就绪")
    return api


def _media_route(method: str, path: str, **params: Any) -> Any:
    from botpy.http import Route

    class MediaRoute(Route):
        # 素材管理接口按官方文档走 api.bot.qq.com，而不是默认的 sgroup 域名。
        DOMAIN = "api.bot.qq.com"

    return MediaRoute(method, path, **params)


def _unwrap(payload: Any) -> dict:
    """botpy 在部分响应里会把 JSON 返回成字符串，这里统一成 dict。"""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return {}
    if not isinstance(payload, dict):
        return {}
    if "url" not in payload and isinstance(payload.get("data"), dict):
        return payload["data"]
    return payload


def _error_text(payload: dict) -> str:
    code = str(payload.get("code") or payload.get("err_code") or "")
    message = str(payload.get("message") or payload.get("err_msg") or "")
    if code and code != "0":
        return f"code={code} {message}".strip()
    return message


async def upload_qq_media(
    api: Any, data: bytes, filename: str, suffix: str
) -> tuple[str, str]:
    """把 PNG 字节上传到 QQ 临时素材库，返回 (markdown 链接, image_id)。"""
    content_type = IMAGE_TYPES.get(suffix.lower())
    if content_type is None:
        raise RuntimeError(f"不支持的图片格式：{suffix}")
    if len(data) > MAX_IMAGE_BYTES:
        raise RuntimeError("图片超过 10MB")

    md5 = hashlib.md5(data).hexdigest()
    sha1 = hashlib.sha1(data).hexdigest()
    prepare_raw = await api._http.request(
        _media_route("POST", "/v2/media-images/prepare"),
        json={
            "file_name": filename,
            "file_size": len(data),
            "content_type": content_type,
            "md5": md5,
            "sha1": sha1,
        },
    )
    prepare = _unwrap(prepare_raw)
    presigned_url = str(prepare.get("presigned_url") or "")
    upload_id = str(prepare.get("upload_id") or "")
    if not presigned_url or not upload_id:
        raise RuntimeError(
            f"QQ 临时素材预上传失败：{_error_text(prepare) or '返回缺少上传地址'}"
        )

    # 直传预签名地址：不要附加 botpy 的鉴权头，也不要跟随重定向。
    # 用 URL(encoded=True) 保留签名串里的原始转义，避免 aiohttp 重编码导致签名失效。
    from yarl import URL

    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout, trust_env=False) as session:
        async with session.put(
            URL(presigned_url, encoded=True),
            data=data,
            headers={"Content-Type": content_type},
            allow_redirects=False,
        ) as response:
            if not 200 <= response.status < 300:
                raise RuntimeError(f"图片直传失败：HTTP {response.status}")
            etag = str(response.headers.get("ETag") or "").strip('"') or md5

    done_raw = await api._http.request(
        _media_route("POST", "/v2/media-images/complete"),
        json={"upload_id": upload_id, "md5": etag},
    )
    done = _unwrap(done_raw)
    url = str(done.get("url") or "")
    image_id = str(done.get("image_id") or "")
    if not url:
        raise RuntimeError(
            f"QQ 临时素材完成上传失败：{_error_text(done) or '返回缺少图片链接'}"
        )
    return url, image_id


async def delete_qq_media(event: Any, image_id: str) -> None:
    """删除本次发送用过的临时素材，避免占满 100 张上限。"""
    if not image_id:
        return
    try:
        api = _bot_api(event)
        await api._http.request(
            _media_route(
                "DELETE",
                "/v2/media-images/{image_id}/delete",
                image_id=image_id,
            )
        )
    except Exception as exc:
        logger.warning(f"[每日小猪] 临时素材 {image_id} 清理失败：{exc}")


async def upload_image_with_fallback(
    event: Any,
    hosting: CosImageHosting,
    data: bytes,
    suffix: str = ".png",
    tag: str = "每日小猪",
) -> tuple[str, str]:
    """QQ 临时素材优先，失败/满额时回退到 COS 签名链接。"""

    async def _upload_qq() -> tuple[str, str]:
        api = _bot_api(event)
        filename = f"meirixiaozhu_{uuid.uuid4().hex[:12]}{suffix}"
        return await upload_qq_media(api, data, filename, suffix)

    return await upload_with_fallback(hosting, _upload_qq, data, suffix, tag=tag)


def _raw_message(event: Any) -> Any:
    return getattr(getattr(event, "message_obj", None), "raw_message", None)


def _is_interaction(raw: Any) -> bool:
    try:
        from botpy.interaction import Interaction

        return isinstance(raw, Interaction)
    except Exception:
        return hasattr(raw, "event_id") and hasattr(raw, "scene")


async def _post_with_fallback(send_func: Any, **payload: Any) -> None:
    """被动回复被拒（event_id/msg_id 过期）时，降级为主动消息重试。"""
    try:
        await send_func(**payload)
        return
    except Exception as exc:
        text = str(exc)
        retryable = (
            "40034027" in text
            or "不能回复消息" in text
            or "msg_id" in text
            or "事件不能回复" in text
        )
        if not retryable:
            raise
        logger.warning(
            f"[每日小猪] 被动回复被拒（{text[:80]}），降级为主动消息重试"
        )

    retry_payload = dict(payload)
    retry_payload.pop("event_id", None)
    retry_payload.pop("msg_id", None)
    retry_payload["msg_seq"] = random.randint(1, 10000)
    await send_func(**retry_payload)


async def send_markdown(
    event: Any,
    content: str,
    keyboard: dict | None = None,
) -> None:
    """通过 botpy 发送一条 QQ Markdown 消息（可选内联键盘）。"""
    raw = _raw_message(event)
    if raw is None:
        raise RuntimeError("无法读取 QQ 消息上下文")
    api = _bot_api(event)

    group_openid = getattr(raw, "group_openid", None)
    author = getattr(raw, "author", None)
    user_openid = getattr(raw, "user_openid", None) or getattr(
        author, "user_openid", None
    )

    payload: dict[str, Any] = {
        "markdown": {
            "content": content,
            # 没有这个参数，qqbot-media:// 不会被转存，群里看到的就是裂图。
            "force_verify_image_resource": True,
        },
        "msg_type": 2,
        "msg_seq": random.randint(1, 10000),
    }

    if _is_interaction(raw):
        # 交互事件只认 event_id，传 msg_id 会被 QQ 拒绝。
        event_id = str(getattr(raw, "event_id", None) or "")
        if event_id:
            payload["event_id"] = event_id
    else:
        # 被动回复优先用 msg_id（5 分钟内有效）。
        message_id = str(
            getattr(getattr(event, "message_obj", None), "message_id", None)
            or getattr(raw, "id", None)
            or ""
        )
        if message_id:
            payload["msg_id"] = message_id
        else:
            event_id = str(getattr(raw, "event_id", None) or "")
            if event_id:
                payload["event_id"] = event_id

    if keyboard and keyboard.get("content", {}).get("rows"):
        payload["keyboard"] = keyboard

    if group_openid:
        await _post_with_fallback(
            api.post_group_message, group_openid=group_openid, **payload
        )
    elif user_openid:
        await _post_with_fallback(
            api.post_c2c_message, openid=user_openid, **payload
        )
    else:
        raise RuntimeError("无法识别 QQ 会话场景（既不是群聊也不是私聊）")

    try:
        event._has_send_oper = True
    except Exception:
        pass


def build_keyboard_for(
    raw_buttons: Any,
    fallback: Any = None,
    callback_prefix: str = "mrz",
    wake_prefix: str | None = None,
) -> dict | None:
    """构造键盘；无可用按钮时返回 None。"""
    try:
        keyboard = build_keyboard(
            raw_buttons,
            callback_prefix=callback_prefix,
            fallback=fallback,
            wake_prefix=wake_prefix,
        )
    except Exception as exc:
        logger.warning(f"[每日小猪] 按钮构造失败：{exc}")
        return None
    if keyboard.get("content", {}).get("rows"):
        return keyboard
    return None
