"""Shared helpers: admin checks, mentions, group guard, DM-redirect & self-deleting notes."""
import html
import re
import time
from datetime import datetime, timezone

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update, User
from telegram.constants import ParseMode
from telegram.ext import ContextTypes

import config
import db

TZ_LABELS = {
    "Asia/Singapore": "SGT", "Asia/Kuala_Lumpur": "MYT", "Asia/Jakarta": "WIB",
    "Asia/Manila": "PHT", "Asia/Bangkok": "ICT", "Asia/Tokyo": "JST",
    "Asia/Hong_Kong": "HKT", "UTC": "UTC",
}


def local_time_label(utc_str: str) -> str:
    """Timestamps are stored in UTC by SQLite — show them in the group's timezone."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            dt = datetime.strptime(utc_str, fmt).replace(tzinfo=timezone.utc)
        except (TypeError, ValueError):
            continue
        local = dt.astimezone(config.TZ)
        label = TZ_LABELS.get(
            str(config.CONFIG.get("timezone", "")), local.strftime("%Z")
        )
        return f"{local.strftime('%d %b %Y, %I:%M %p')} {label}".strip()
    return utc_str or ""

# One way to read an amount, used for prices, carts and offers alike:
# 110 · 110.50 · 1,200 · 12,000.50 · 1.2k
AMOUNT = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?:k\b)?"
_CURRENCY_AMOUNT_RE = re.compile(r"(?:s?\$|sgd)\s*(" + AMOUNT + ")", re.I)
_BARE_AMOUNT_RE = re.compile("(" + AMOUNT + ")", re.I)
# what may NOT follow a number we just read: more digits ("1,2000"), a
# stray separator ("1.234", "1,2") or a spaced group ("1 200")
_RUNS_ON_RE = re.compile(r"\d|[.,]\d| \d{3}(?!\d)")


def amount_value(token: str) -> float:
    """'1,200' -> 1200.0, '1.2k' -> 1200.0"""
    token = token.replace(",", "")
    return float(token[:-1]) * 1000 if token[-1] in "kK" else float(token)


def read_amount(text: str, bare_ok: bool = False):
    """The dollar amount in a piece of text, or None if there isn't one that
    can be read with certainty. Prefers a number marked $ / S$ / SGD; with
    bare_ok (the text IS a price field) a plain number counts too.

    A number that runs on in a way this can't parse returns None instead of
    its first few digits — "S$1,200" used to be charged as $1.00."""
    text = text or ""
    m = _CURRENCY_AMOUNT_RE.search(text)
    if m is None and bare_ok:
        m = _BARE_AMOUNT_RE.search(text)
    if m is None or _RUNS_ON_RE.match(text, m.end()):
        return None
    value = amount_value(m.group(1))
    return value if value > 0 else None


# plain-text "Offer 90" / "offer $90.50" / "Offer 1,200" replies, optionally
# "Offer 90 #12" to pick one card out of a multi-card post
OFFER_TEXT_RE = re.compile(
    r"^offers?\s+s?\$?\s*(" + AMOUNT + r")\s*(?:#\s*\d+)?\s*$", re.I
)


def start_link(context, payload: str = "go") -> str:
    """t.me link that opens the bot's DM; pressing Start sends /start <payload>."""
    return f"https://t.me/{context.bot.username}?start={payload}"


def start_chat_markup(context, payload: str = "go") -> InlineKeyboardMarkup:
    """Deep-link button that opens the bot's DM with a Start prompt."""
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("💬 Start Chat with Bot", url=start_link(context, payload))
    ]])

_admin_cache = {"ts": 0.0, "ids": frozenset()}
ADMIN_CACHE_SECONDS = 60


def mention(user_id: int, name: str) -> str:
    """HTML mention link that works even if the user has no @username."""
    return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'


def esc(text: str) -> str:
    return html.escape(text or "")


def member_listings_on() -> bool:
    """Member WTS/WTB/trade listings — /memberlistings off makes it claim sales only."""
    return db.get_setting("memberlistings", "on") == "on"


def invite_contest_on() -> bool:
    """The invite contest — /invitecontest off retires it (joins keep being recorded)."""
    return db.get_setting("invitecontest", "on") == "on"


def claim_release_hours():
    """Hours a claim-sales buyer has to send payment proof before the card goes
    back on sale (default 24). None when /claimhours off."""
    val = db.get_setting("claim_release_hours", "24")
    if val == "off":
        return None
    try:
        return max(2, int(val))
    except ValueError:
        return 24


LISTINGS_CLOSED = (
    "🃏 <b>Member listings are closed</b> — WTS, WTB and trades have been retired, "
    "and the group is claim sales only now.\n\n"
    "To buy, tap <b>🛒 Claim</b> on a card in the Claim Sales topic. Hunting for "
    "something? /want &lt;card&gt; and I'll DM you when one is posted."
)
CONTEST_ENDED = (
    "🏁 <b>The invite contest has ended</b> — thank you to everyone who brought "
    "friends into the group! 🙌"
)


def posted_as_channel(msg, group_id) -> bool:
    """A member speaking 'as' one of their channels. Telegram sends those from
    its Channel_Bot account, so anything that skips bot senders let them
    through. Not the group's own anonymous admins (sender_chat is the group),
    and not the linked channel's automatic forwards."""
    chat = msg.sender_chat
    return (chat is not None and chat.id != group_id
            and not getattr(msg, "is_automatic_forward", False))


async def get_admin_ids(context: ContextTypes.DEFAULT_TYPE) -> frozenset:
    group_id = db.get_group_id()
    if group_id is None:
        return frozenset()
    if time.time() - _admin_cache["ts"] > ADMIN_CACHE_SECONDS:
        try:
            admins = await context.bot.get_chat_administrators(group_id)
        except Exception:
            # a transient Telegram error must not break every admin check —
            # keep serving the last known list until the next refresh
            return _admin_cache["ids"]
        _admin_cache["ids"] = frozenset(a.user.id for a in admins if not a.user.is_bot)
        _admin_cache["ts"] = time.time()
    return _admin_cache["ids"]


async def is_group_admin(context: ContextTypes.DEFAULT_TYPE, user_id: int) -> bool:
    """Telegram's admin list is the source of truth. The stored owner is only a
    bootstrap fallback for when that list can't be read (before the bot is an
    admin) — otherwise leaving or being demoted would never remove their rights."""
    admins = await get_admin_ids(context)
    if admins:
        return user_id in admins
    owner = db.get_setting("owner_id")
    return bool(owner) and int(owner) == user_id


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


def message_link(group_id: int, message_id: int) -> str | None:
    """Deep link to a supergroup message (t.me/c/<internal id>/<message id>)."""
    gid = str(group_id)
    if not gid.startswith("-100"):
        return None
    return f"https://t.me/c/{gid[4:]}/{message_id}"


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


async def group_cleanup_note(update: Update, context, note_text: str, reply_markup=None):
    """Posts a self-deleting note in the same group/topic, then deletes the command."""
    msg = update.effective_message
    thread = {"message_thread_id": msg.message_thread_id} if msg.message_thread_id else {}
    note = await context.bot.send_message(
        msg.chat_id, note_text, parse_mode=ParseMode.HTML, reply_markup=reply_markup,
        **thread,
    )
    schedule_delete(context, note)
    try:
        await msg.delete()
    except Exception:
        pass  # needs delete permission


async def admin_only_notice(update: Update, context, action: str = "That command"):
    """A member used an admin command: tell them, then tidy the group up."""
    user = update.effective_user
    if update.effective_chat.type == "private":
        await update.effective_message.reply_text(
            f"🔒 {action} is for admins only. Send /help to see everything you can use 🙂"
        )
        return
    await group_cleanup_note(
        update, context,
        f"🔒 {mention(user.id, display_name(user))} — {action.lower()} is for admins "
        f"only. Send /help to see everything you can use 🙂",
    )


async def dm_or_redirect(update: Update, context, text: str, parse_mode=None) -> bool:
    """Answers in DM. Used from a group, it DMs the user, deletes their command and
    leaves a self-deleting note. Returns False if the user never started the bot."""
    user = update.effective_user
    if update.effective_chat.type == "private":
        await update.effective_message.reply_text(text, parse_mode=parse_mode)
        return True
    try:
        await context.bot.send_message(user.id, text, parse_mode=parse_mode)
        delivered = True
        note = f"📬 {mention(user.id, display_name(user))} — answered in your DM!"
    except Exception:  # bots can't DM users who never pressed Start
        delivered = False
        note = (
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username}, "
            f"press <b>Start</b>, then send that command there."
        )
    await group_cleanup_note(update, context, note)
    return delivered


def topic_kwargs(key: str) -> dict:
    """send_* kwargs to route a message into the topic assigned via /settopic <key>."""
    val = db.get_setting(f"topic_{key}")
    if not val and key in ("sell", "trade"):
        val = db.get_setting("marketplace_topic")  # legacy /setmarketplace fallback
    if not val and key == "invites":
        val = db.get_setting("topic_giveaway")  # until a dedicated topic is assigned
    return {"message_thread_id": int(val)} if val else {}
