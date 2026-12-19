# -*- coding: utf-8 -*-
"""消息组装：把抽卡结果拼成 AstrBot 消息链 / QQ Markdown 正文。"""

from __future__ import annotations

import re

from astrbot.api.message_components import At, Image, Plain

from .service import DrawOutcome

# 与塔罗牌插件保持一致，QQ markdown 正文按 4500 字符控制，留余量防止被拒。
MAX_MARKDOWN_CHARS = 4500
TRUNCATE_SUFFIX = "\n\n*（内容较长，已省略部分内容）*"

_ALT_BAD_CHARS = re.compile(r"[\[\]()\r\n]")


def draw_chain(outcome: DrawOutcome, png: bytes | None, mention_id: str, in_group: bool) -> list:
    """抽卡结果消息链：@ + 一句提示 + 卡面。"""
    parts: list = []
    if in_group and mention_id:
        parts.append(At(qq=mention_id))

    parts.append(Plain(_headline(outcome)))
    if png:
        parts.append(Image.fromBytes(png))
    return parts


def fallback_chain(outcome: DrawOutcome, mention_id: str, in_group: bool) -> list:
    """卡面合成失败时的纯文本降级。"""
    pig = outcome.pig
    parts: list = []
    if in_group and mention_id:
        parts.append(At(qq=mention_id))
    parts.append(
        Plain(
            f"{_headline(outcome)}\n"
            f"名称：{pig.title}\n"
            f"稀有度：{pig.rarity}\n"
            f"一句：{pig.tag}\n"
            f"解析：{pig.persona}"
        )
    )
    return parts


def _headline(outcome: DrawOutcome) -> str:
    pig = outcome.pig
    if outcome.exhausted:
        # 次数用完时重发今天的最后一只，前缀直接说明原因，避免「只回一句没有卡」
        return f" 今日抽取次数已用完（{outcome.used}/{outcome.limit}），这是你今天抽到的小猪："
    if outcome.for_user and outcome.auto_drawn:
        # 艾特的人今天还没抽，替他抽了一只，次数记在他头上
        return f" TA 今天还没抽，帮着抽了一只（{pig.rarity}）："
    if outcome.for_user:
        base = f" TA 今天抽到的是（{pig.rarity}）："
    elif pig.rarity == "SSR":
        base = " 🎉 欧皇降世！这是你的每日小猪："
    elif pig.rarity == "SR":
        base = " 手气不错～这是你的每日小猪："
    else:
        base = " 这是你的每日小猪："

    tail = f"（{outcome.used}/{outcome.limit}）"
    if outcome.pity_fired:
        tail += " · 保底触发"
    return base + tail


def _escape_alt(text: str) -> str:
    """图片 alt 里不能出现方括号/圆括号/换行，避免把 markdown 图片语法切坏。"""
    cleaned = _ALT_BAD_CHARS.sub(" ", str(text or ""))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:40] or "每日小猪"


def _truncate(head: str, body: str, max_chars: int) -> str:
    """只截断正文，保证图片语法和标题始终完整。"""
    limit = max(500, int(max_chars or MAX_MARKDOWN_CHARS))
    if len(head) >= limit:
        return head
    budget = limit - len(head)
    if len(body) <= budget:
        return head + body
    keep = budget - len(TRUNCATE_SUFFIX)
    if keep <= 0:
        return head
    return head + body[:keep].rstrip() + TRUNCATE_SUFFIX


def draw_markdown(
    outcome: DrawOutcome,
    image_url: str,
    width: int = 300,
    height: int = 375,
    mention_id: str = "",
    in_group: bool = True,
    max_chars: int = MAX_MARKDOWN_CHARS,
) -> str:
    """QQ 官方机器人抽卡消息：Markdown 图文 + 名称/一句/解析。"""
    pig = outcome.pig
    lines: list[str] = []
    if in_group and mention_id:
        lines.append(f"<@{mention_id}>")
    lines.append(f"### 每日小猪 · {pig.rarity}")
    lines.append("")
    lines.append(_headline(outcome).strip())

    alt = _escape_alt(pig.title)
    head = (
        "\n".join(lines)
        + f"\n\n![{alt} #{int(width)}px #{int(height)}px]({image_url})\n\n"
    )
    body = (
        f"**名称**：{pig.title}\n\n"
        f"**一句**：{pig.tag}\n\n"
        f"**解析**：{pig.persona}\n"
    )
    return _truncate(head, body, max_chars)


def text_markdown(
    text: str,
    mention_id: str = "",
    in_group: bool = True,
    max_chars: int = MAX_MARKDOWN_CHARS,
) -> str:
    """QQ 官方机器人文本回复（帮助/图鉴/排行等），附带按钮时也走 markdown。"""
    prefix = f"<@{mention_id}>\n" if (in_group and mention_id) else ""
    head = prefix
    body = str(text or "")
    limit = max(500, int(max_chars or MAX_MARKDOWN_CHARS))
    if len(head) + len(body) <= limit:
        return head + body
    keep = limit - len(head) - len(TRUNCATE_SUFFIX)
    if keep <= 0:
        return head
    return head + body[:keep].rstrip() + TRUNCATE_SUFFIX
