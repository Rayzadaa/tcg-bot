"""Shared helpers: admin checks, mentions, group guard."""
import html
import time

from telegram import Update, User
from telegram.ext import ContextTypes

import db

_admin_cache = {"ts": 0.0, "ids": frozenset()}
ADMIN_CACHE_SECONDS = 60


def mention(user_id: int, name: str) -> str:
    """HTML mention link that works even if the user has no @username."""
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'


def esc(text: str) -> str:
    return html.escape(text or "")


async def get_admin_ids(context: ContextTypes.DEFAULT_TYPE) -> frozenset:
    group_id = db.get_group_id()
    if group_id is None:
        return frozenset()
    if time.time() - _admin_cache["ts"] > ADMIN_CACHE_SECONDS:
        admins = await context.bot.get_chat_administrators(group_id)
        _admin_cache["ids"] = frozenset(a.user.id for a in admins)
        _admin_cache["ts"] = time.time()
    return _admin_cache["ids"]


async def is_group_admin(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    owner = db.get_setting("owner_id")
    if owner and int(owner) == user_id:
        return True
    return user_id in await get_admin_ids(context)


async def require_setup(update: Update) -> int | None:
    """Returns the group id, or replies with setup instructions and returns None."""
    group_id = db.get_group_id()
    if group_id is None:
        await update.effective_message.reply_text(
            "The bot isn't linked to a group yet. An admin needs to add me to the "
            "group and send /setup there first."
        )
    return group_id


def display_name(user: User) -> str:
    return user.full_name or user.first_name or str(user.id)


HINT_DELETE_SECONDS = 60


async def _delete_message_job(context: ContextTypes.DEFAULT_TYPE):
    chat_id, message_id = context.job.data
    try:
        await context.bot.delete_message(chat_id, message_id)
    except Exception:
        pass  # already deleted, or the bot lacks delete rights


def schedule_delete(context, message, delay: int = HINT_DELETE_SECONDS):
    """Make a bot message self-destruct after `delay` seconds (keeps topics clean)."""
    if message is not None and context.job_queue:
        context.job_queue.run_once(
            _delete_message_job, delay, data=(message.chat_id, message.message_id)
        )


def topic_kwargs(key: str) -> dict:
    """send_* kwargs to route a message into the topic assigned via /settopic <key>."""
    val = db.get_setting(f"topic_{key}")
    if not val and key in ("sell", "trade"):
        val = db.get_setting("marketplace_topic")  # legacy /setmarketplace fallback
    return {"message_thread_id": int(val)} if val else {}
