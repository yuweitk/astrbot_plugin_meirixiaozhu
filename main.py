# -*- coding: utf-8 -*-
"""每日小猪 —— 插件入口。

只负责生命周期、指令分发与组件装配，业务逻辑都在 meirixiaozhu 包内。
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from astrbot.api import logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, StarTools, register
from astrbot.core import AstrBotConfig
from astrbot.core.message.components import At
from astrbot.core.star.filter.command import GreedyStr

_PLUGIN_DIR = Path(__file__).resolve().parent

# 使用包内相对导入（与塔罗牌 / 幻存神签插件一致）：
# 模块名形如 data.plugins.astrbot_plugin_meirixiaozhu.meirixiaozhu.*，
# AstrBot 热重载插件时才能按前缀清理 sys.modules，避免旧子模块缓存残留。
from .meirixiaozhu import reply as replies
from .meirixiaozhu.buttons import is_own_button, resolve_wake_prefix
from .meirixiaozhu.catalog import Catalog, RARITY_ORDER
from .meirixiaozhu.card import CardRenderer
from .meirixiaozhu.fonts import FontBook
from .meirixiaozhu.image_hosting import (
    CosImageHosting,
    from_plugin_config,
)
from .meirixiaozhu.ledger import Ledger
from .meirixiaozhu.qq_markdown import (
    build_keyboard_for,
    delete_qq_media,
    is_qq_official,
    send_markdown,
    upload_image_with_fallback,
)
from .meirixiaozhu.service import (
    DrawOutcome,
    DrawService,
    Exhausted,
    Refusal,
    help_lines,
    today_str,
)
from .meirixiaozhu.settings import Settings
from .meirixiaozhu.webui import WebConsole

PLUGIN_NAME = "astrbot_plugin_meirixiaozhu"

# 标准指令的主名与别名：AstrBot 指令管理可扫描、可重命名、可加别名。
COMMAND_NAME = "每日小猪"
COMMAND_ALIASES = {"今日小猪"}

# QQ 官方机器人消息按钮默认值；按钮点击走 callback，由 on_button 处理。
DEFAULT_BUTTONS = [
    {
        "__template_key": "button",
        "id": "draw",
        "label": "再抽一次",
        "action": "callback",
        "value": "draw",
        "style": "primary",
        "row": 0,
    },
    {
        "__template_key": "button",
        "id": "codex",
        "label": "图鉴",
        "action": "callback",
        "value": "codex",
        "style": "success",
        "row": 0,
    },
    {
        "__template_key": "button",
        "id": "rank",
        "label": "排行",
        "action": "callback",
        "value": "rank",
        "style": "default",
        "row": 0,
    },
    {
        "__template_key": "button",
        "id": "stats",
        "label": "池子",
        "action": "callback",
        "value": "stats",
        "style": "default",
        "row": 0,
    },
    {
        "__template_key": "button",
        "id": "view",
        "label": "看猪",
        "action": "input",
        "value": "每日小猪 @",
        "style": "default",
        "row": 1,
    },
    {
        "__template_key": "button",
        "id": "help",
        "label": "帮助",
        "action": "callback",
        "value": "help",
        "style": "default",
        "row": 1,
    },
]

BUTTON_CALLBACK_PREFIX = "mrz"


@register(PLUGIN_NAME, "wjn1121", "抽取属于自己的每日小猪，卡面按稀有度变化", "2.0.5")
class MeiRiXiaoZhuPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig):
        super().__init__(context)
        self.config = config

        self.plugin_dir = _PLUGIN_DIR
        self.res_dir = self.plugin_dir / "resource"
        self.data_dir = Path(StarTools.get_data_dir(PLUGIN_NAME))
        self.dynamic_dir = self.data_dir / "dynamic"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.dynamic_dir.mkdir(parents=True, exist_ok=True)

        self.fonts = FontBook(self.res_dir / "fonts")
        self.renderer = CardRenderer(self.fonts)
        self.catalog = Catalog(
            builtin_json=self.res_dir / "pigs.json",
            builtin_base=self.res_dir,
            dynamic_dir=self.dynamic_dir,
            weights=self._cfg().rarity_weights,
            names_path=self.data_dir / "names.json",
            texts_path=self.data_dir / "texts.json",
        )
        self.ledger = Ledger(self.data_dir / "ledger.sqlite3")
        self.service = DrawService(self.catalog, self.ledger)
        # 腾讯云 COS 图床兜底（QQ 临时素材满额/失败时使用）
        self._hosting = CosImageHosting(
            from_plugin_config(self.config), tag="meirixiaozhu"
        )

        self._sync_task: asyncio.Task | None = None

        # WebUI 视图接口（存储占用 / 外观预览）；旧版 AstrBot 没有该能力时跳过
        self.web = WebConsole(self)
        try:
            self.web.register(context)
        except Exception as exc:
            logger.warning(f"[每日小猪] WebUI 视图接口未注册：{exc}")

        logger.info(f"[每日小猪] 已载入 {self.catalog.total} 只小猪，数据目录 {self.data_dir}")

    # ── 生命周期 ────────────────────────────────────────────
    async def initialize(self) -> None:
        if not self._cfg().auto_sync:
            return
        try:
            from .meirixiaozhu.sync import SyncWorker

            worker = SyncWorker(self.context, self._cfg(), self.catalog, self.data_dir)
            self._sync_task = asyncio.create_task(worker.run_forever())
            logger.info("[每日小猪] 后台素材同步已启动")
        except Exception as exc:
            logger.warning(f"[每日小猪] 素材同步未启动：{exc}")

    async def terminate(self) -> None:
        if self._sync_task and not self._sync_task.done():
            self._sync_task.cancel()
            try:
                await self._sync_task
            except asyncio.CancelledError:
                pass
        logger.info("[每日小猪] 已卸载")

    # ── 配置 ────────────────────────────────────────────────
    def _cfg(self) -> Settings:
        return Settings.from_config(self.config)

    def apply_config(self) -> None:
        """面板保存配置后调用：同步稀有度权重、图床配置并重载猪池。"""
        if self.catalog.set_weights(self._cfg().rarity_weights):
            logger.info(f"[每日小猪] 稀有度权重已更新为 {self.catalog.weights}")
        # 图床配置（凭证路径 / 签名有效期 / 强制 COS）也支持热更新
        self._hosting = CosImageHosting(
            from_plugin_config(self.config), tag="meirixiaozhu"
        )

    def _ensure_weights(self) -> None:
        """每次抽卡前对一次权重，兼容用户在 AstrBot 原生配置页改值的情况。"""
        weights = self._cfg().rarity_weights
        if weights != self.catalog.weights:
            self.catalog.set_weights(weights)
            logger.info(f"[每日小猪] 稀有度权重已变更为 {self.catalog.weights}")

    # ── QQ 官方 Markdown / 按钮辅助 ─────────────────────────
    def _raw_buttons(self) -> list:
        raw = self.config.get("buttons")
        if isinstance(raw, list) and raw:
            return raw
        return DEFAULT_BUTTONS

    def _keyboard(self, cfg: Settings, event: AstrMessageEvent) -> dict | None:
        if not cfg.buttons_enabled:
            return None
        return build_keyboard_for(
            self._raw_buttons(),
            fallback=DEFAULT_BUTTONS,
            callback_prefix=BUTTON_CALLBACK_PREFIX,
            wake_prefix=resolve_wake_prefix(self.context, event),
        )

    async def _send_text(self, event: AstrMessageEvent, text: str) -> None:
        """文本回复：QQ 官方走 Markdown + 按钮，其他平台保持纯文本。"""
        cfg = self._cfg()
        if is_qq_official(event) and cfg.qq_markdown_enabled:
            try:
                content = replies.text_markdown(
                    text,
                    mention_id=str(event.get_sender_id() or ""),
                    in_group=bool(event.get_group_id()),
                    max_chars=cfg.qq_max_markdown_chars,
                )
                await send_markdown(event, content, self._keyboard(cfg, event))
                return
            except Exception as exc:
                logger.warning(f"[每日小猪] QQ Markdown 文本发送失败，回退纯文本：{exc}")
        await event.send(event.plain_result(text))

    # ── 指令入口 ────────────────────────────────────────────
    @filter.command(COMMAND_NAME, alias=COMMAND_ALIASES)
    @filter.event_message_type(filter.EventMessageType.GROUP_MESSAGE)
    async def on_command(self, event: AstrMessageEvent, args: GreedyStr):
        """每日小猪：抽卡；可接 帮助 / 图鉴 / 排行 / 池子 / 更新素材。"""
        cfg = self._cfg()
        if cfg.need_at and not self._is_woken(event):
            return

        self._ensure_weights()
        await self._dispatch(event, str(args or "").strip())

    async def _dispatch(self, event: AstrMessageEvent, text: str):
        """按指令后面的参数分派子功能，未命中子指令时默认抽卡。"""
        cfg = self._cfg()
        if cfg.help_keywords and cfg.hits(text, cfg.help_keywords):
            return await self._cmd_help(event)
        if cfg.codex_keywords and cfg.hits(text, cfg.codex_keywords):
            return await self._cmd_codex(event, text)
        if cfg.rank_keywords and cfg.hits(text, cfg.rank_keywords):
            return await self._cmd_rank(event, text)
        if cfg.sync_keywords and cfg.hits(text, cfg.sync_keywords):
            return await self._cmd_sync(event)
        if cfg.stats_keywords and cfg.hits(text, cfg.stats_keywords):
            return await self._cmd_stats(event)
        return await self._cmd_draw(event)

    def _is_woken(self, event: AstrMessageEvent) -> bool:
        """是否艾特了机器人本人。@全体成员 不算。"""
        me = str(event.get_self_id())
        for seg in event.get_messages():
            if isinstance(seg, At) and str(seg.qq) == me:
                return True
        return False

    # ── 帮助 ────────────────────────────────────────────────
    async def _cmd_help(self, event: AstrMessageEvent):
        await self._send_text(event, "\n".join(help_lines(self._cfg())))

    # ── 抽卡 ────────────────────────────────────────────────
    async def _cmd_draw(self, event: AstrMessageEvent):
        cfg = self._cfg()
        sender = str(event.get_sender_id())
        group_id = str(event.get_group_id() or "")
        day = today_str()

        target = self._resolve_target(event, cfg)
        if isinstance(target, Refusal):
            await self._send_text(event, target.text)
            return

        if target and target != sender:
            pig = self.service.peek_other(target, day)
            used, limit, auto = 0, cfg.daily_draw_count, False

            if pig is None:
                # 对方今天还没抽：替他抽一次，次数记在他自己头上
                name = self._target_name(event, target)
                drawn = self.service.draw(cfg, target, name, group_id, day)
                if isinstance(drawn, Refusal):
                    await self._send_text(event, drawn.text)
                    return
                if isinstance(drawn, Exhausted):
                    # 账本当天有记录却取不到最后一只，极少见，按查看处理
                    pig = drawn.pig
                    used, limit = drawn.used, drawn.limit
                else:
                    pig = drawn.pig
                    used, limit, auto = drawn.used, drawn.limit, True

            if pig is None:
                await self._send_text(event, "TA 今天的小猪没能取出来，稍后再试～")
                return

            outcome = DrawOutcome(
                pig=pig,
                used=used,
                limit=limit,
                for_user=target,
                auto_drawn=auto,
            )
            await self._deliver(event, cfg, outcome, mention_id=sender)
            return

        result = self.service.draw(cfg, sender, event.get_sender_name(), group_id, day)

        if isinstance(result, Exhausted):
            # 次数用完：把今天最后那只重发一次 + 一句说明，保证触发就有卡
            if result.pig is None:
                await self._send_text(event, result.text)
                return
            outcome = DrawOutcome(
                pig=result.pig,
                used=result.used,
                limit=result.limit,
                exhausted=True,
            )
            await self._deliver(event, cfg, outcome, mention_id=sender)
            return

        if isinstance(result, Refusal):
            await self._send_text(event, result.text)
            return
        await self._deliver(event, cfg, result, mention_id=sender)

    def _resolve_target(self, event: AstrMessageEvent, cfg: Settings):
        """解析艾特查看的目标：None 表示看自己，Refusal 表示拒绝。"""
        if not cfg.at_view_pig:
            return None

        at_ids = [
            str(seg.qq)
            for seg in event.get_messages()
            if isinstance(seg, At) and str(seg.qq) != str(event.get_self_id())
        ]
        if not at_ids:
            return None
        if len(at_ids) > 1:
            return Refusal("一次只能看一只小猪哦。")

        admins = set(self.context.get_config().get("admins_id", []) or [])
        if at_ids[0] in admins:
            return Refusal("这只猪不能随便看。")
        return at_ids[0]

    @staticmethod
    def _target_name(event: AstrMessageEvent, target: str) -> str:
        """取被艾特者的昵称，用于替抽时写进账本；At 段没带名字就退回 QQ 号。"""
        for seg in event.get_messages():
            if isinstance(seg, At) and str(seg.qq) == target:
                name = str(getattr(seg, "name", "") or "").strip()
                if name:
                    return name
        return target

    async def _deliver(
        self,
        event: AstrMessageEvent,
        cfg: Settings,
        outcome: DrawOutcome,
        mention_id: str,
    ):
        in_group = bool(event.get_group_id())
        png: bytes | None = None
        try:
            png = await asyncio.to_thread(self.renderer.render_png, outcome.pig, cfg.card_frame)
        except Exception as exc:
            logger.error(f"[每日小猪] 卡面渲染失败：{exc}")

        # QQ 官方机器人：Markdown 图文 + 内联按钮；图片走 QQ 临时素材，失败回退 COS。
        if png and is_qq_official(event) and cfg.qq_markdown_enabled:
            image_id = ""
            try:
                url, image_id = await upload_image_with_fallback(
                    event, self._hosting, png, ".png", tag="每日小猪"
                )
                content = replies.draw_markdown(
                    outcome,
                    url,
                    width=cfg.qq_image_width,
                    height=cfg.qq_image_height,
                    mention_id=mention_id,
                    in_group=in_group,
                    max_chars=cfg.qq_max_markdown_chars,
                )
                await send_markdown(event, content, self._keyboard(cfg, event))
                return
            except Exception as exc:
                logger.warning(f"[每日小猪] QQ Markdown 发送失败，回退消息链：{exc}")
            finally:
                if image_id:
                    asyncio.create_task(delete_qq_media(event, image_id))

        chain = (
            replies.draw_chain(outcome, png, mention_id, in_group)
            if png
            else replies.fallback_chain(outcome, mention_id, in_group)
        )
        try:
            await event.send(event.chain_result(chain))
        except Exception as exc:
            logger.error(f"[每日小猪] 发送失败，转纯文本：{exc}")
            await event.send(event.plain_result(self._plain_outcome(outcome)))

    @staticmethod
    def _plain_outcome(outcome: DrawOutcome) -> str:
        pig = outcome.pig
        return (
            f"【每日小猪】{pig.rarity}\n"
            f"名称：{pig.title}\n一句：{pig.tag}\n解析：{pig.persona}"
        )

    # ── 图鉴 ────────────────────────────────────────────────
    async def _cmd_codex(self, event: AstrMessageEvent, args_text: str | None = None):
        if not self._cfg().codex_enabled:
            await self._send_text(event, "图鉴功能没开，去后台面板打开吧。")
            return

        raw = event.message_str if args_text is None else args_text
        text = (raw or "").upper()
        only = next((r for r in RARITY_ORDER if r in text), None)
        lines = self.service.codex_lines(str(event.get_sender_id()), only)
        await self._send_text(event, "\n".join(lines))

    # ── 排行 ────────────────────────────────────────────────
    async def _cmd_rank(self, event: AstrMessageEvent, args_text: str | None = None):
        cfg = self._cfg()
        if not cfg.rank_enabled:
            await self._send_text(event, "排行榜没开，去后台面板打开吧。")
            return

        raw = event.message_str if args_text is None else args_text
        text = (raw or "").upper()
        by = "legend" if ("欧气" in text or "SSR" in text) else "collected"
        lines = self.service.rank_lines(
            str(event.get_group_id() or ""), str(event.get_sender_id()), by, cfg.rank_size
        )
        await self._send_text(event, "\n".join(lines))

    # ── 池子统计 ────────────────────────────────────────────
    async def _cmd_stats(self, event: AstrMessageEvent):
        counts = self.catalog.count_by_rarity()
        detail = "  ".join(f"{r} {counts.get(r, 0)}" for r in RARITY_ORDER)
        lines = [
            "🐷 当前猪圈",
            "━━━━━━━━━━━━",
            f"总数：{self.catalog.total} 只",
            detail,
        ]
        await self._send_text(event, "\n".join(lines))

    # ── 手动同步 ────────────────────────────────────────────
    async def _cmd_sync(self, event: AstrMessageEvent):
        admins = set(self.context.get_config().get("admins_id", []) or [])
        if str(event.get_sender_id()) not in admins:
            await self._send_text(event, "只有管理员能触发素材更新。")
            return
        try:
            from .meirixiaozhu.sync import SyncWorker

            worker = SyncWorker(self.context, self._cfg(), self.catalog, self.data_dir)
            added = await worker.sync_once()
            self.catalog.reload()
            await self._send_text(event, f"素材更新完成，新增 {added} 只。")
        except Exception as exc:
            logger.error(f"[每日小猪] 手动同步失败：{exc}")
            await self._send_text(event, f"素材更新失败：{exc}")

    # ── 按钮回调 ────────────────────────────────────────────
    @filter.button_action()
    async def on_button(self, event: AstrMessageEvent):
        """内联键盘点击：再抽一次 / 图鉴 / 排行 / 帮助。"""
        interaction = event.get_button_interaction()
        if interaction is None:
            return
        # 这个 handler 会收到所有按钮点击，只处理自己发出去的按钮。
        if not is_own_button(interaction.action_id, BUTTON_CALLBACK_PREFIX):
            return
        event.stop_event()

        data = interaction.data or {}
        if isinstance(data, dict):
            command = str(data.get("c") or "").strip()
        else:
            command = str(data).strip()
        if not command:
            return

        try:
            if command == "draw":
                await self._cmd_draw(event)
            elif command == "help":
                await self._cmd_help(event)
            elif command == "codex":
                await self._cmd_codex(event)
            elif command == "rank":
                await self._cmd_rank(event)
            elif command == "stats":
                await self._cmd_stats(event)
            else:
                yield event.plain_result(f"未知按钮指令：{command}")
        except Exception as exc:
            logger.error(f"[每日小猪] 按钮处理失败：{exc}")
            yield event.plain_result(f"执行失败：{exc}")
