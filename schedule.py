"""Scheduled claim sales: an admin prepares the cards in DM, picks a time, and
the bot posts them to the Claim Sales topic when it comes round.

/schedulesale  — send the cards (photo + the usual template), /done, a time
/scheduled     — what's queued, with Post now / Cancel
/reschedule 3 fri 8pm — move one (or revive a cancelled one)
/saleinterval 20 — seconds between cards, so a sale doesn't flood the topic

Everything lives in the database, so a restart or deploy loses nothing: a sale
that's due is picked up within seconds, and one interrupted half way carries on
with the cards that hadn't gone out. A card is never posted twice.
"""
import asyncio
import logging
import time
from datetime import datetime, timedelta, timezone

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    ReplyParameters,
    Update,
)
from telegram.constants import ParseMode
from telegram.error import RetryAfter
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import config
import db
import events
import trading
import wants
from helpers import (
    admin_only_notice,
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    local_time_label,
    mention,
    read_amount,
    topic_kwargs,
)

CARDS, WHEN, CONFIRM = range(30, 33)

MAX_CARDS = 30
ALBUM_WAIT_SECONDS = 1.5     # for the rest of an album's photos to arrive
MAX_DAYS_AHEAD = 90
CHECK_EVERY_SECONDS = 15
DEFAULT_INTERVAL = 10        # seconds between cards (/saleinterval)
MIN_INTERVAL, MAX_INTERVAL = 4, 600   # Telegram allows ~20 messages a minute per group
LATE_LIMIT = timedelta(hours=2)   # later than this (bot was down): ask, don't post

_posting = set()             # sales this process is posting right now
_post_lock = asyncio.Lock()  # one at a time: they share the group's rate limit
_last_post = [0.0]           # when a card last went up, across all sales


# ---------- small helpers ----------

def parse_time(text: str):
    """'fri 8pm', '25/12 8pm', 'today 9pm' as for events — or just '8pm', the
    next time it's 8pm."""
    when = events.parse_when(text)
    if when is not None:
        return when
    bare = events._parse_time(events._clean(text))
    if bare is None:
        return None
    now = datetime.now(config.TZ)
    when = now.replace(hour=bare.hour, minute=bare.minute, second=0, microsecond=0)
    return when if when > now else when + timedelta(days=1)


def interval() -> int:
    try:
        value = int(db.get_setting("sale_interval", DEFAULT_INTERVAL))
    except ValueError:
        return DEFAULT_INTERVAL
    return min(MAX_INTERVAL, max(MIN_INTERVAL, value))


async def _wait_turn():
    """Holds the next card until the interval since the last one has passed —
    also between two sales that are due together."""
    wait = _last_post[0] + interval() - time.monotonic()
    if _last_post[0] and wait > 0:
        await asyncio.sleep(wait)


def time_problem(when) -> str | None:
    if when is None:
        return ("I couldn't read that time 😅 Try: 8pm · tomorrow 7:30pm · fri 8pm · "
                "25/12 8pm")
    now = datetime.now(config.TZ)
    if when <= now:
        return "That time has already passed — try another."
    if when > now + timedelta(days=MAX_DAYS_AHEAD):
        return (f"That's {when:%d %b %Y} — more than {MAX_DAYS_AHEAD} days away. Check the "
                f"date and try again.")
    return None


def to_utc(when) -> str:
    return when.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def money(price_text: str) -> str:
    return f"S${read_amount(price_text, bare_ok=True):,.2f}"


def card_lines(cards) -> str:
    return "\n".join(f"{i}. {esc(c['card'])} — <b>{money(c['price'])}</b>"
                     for i, c in enumerate(cards, 1))


def _minutes(n_cards: int) -> str:
    seconds = (n_cards - 1) * interval()
    return "a few seconds" if seconds < 15 else (
        "under a minute" if seconds < 60 else f"about {seconds / 60:.0f} min")


# ---------- /schedulesale: collecting the cards ----------

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    user = update.effective_user
    if not await is_group_admin(context, user.id):
        await admin_only_notice(update, context, "Scheduling a claim sale")
        return ConversationHandler.END
    if update.effective_chat.type != "private":
        # the cards stay secret until the sale, so they're never collected in the group
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username} "
            f"and send /schedulesale there.",
        )
        return ConversationHandler.END
    if not topic_kwargs("claimsales"):
        await update.message.reply_text(
            "I don't know which topic is Claim Sales yet. Send /settopic claimsales "
            "inside that topic, then /schedulesale here."
        )
        return ConversationHandler.END
    context.user_data["sale_cards"] = []
    context.user_data["sale_albums"] = {}
    await update.message.reply_text(
        "🗓 <b>Schedule a claim sale</b>\n\n"
        "Send me the cards one by one. For front and back, pick both photos and send "
        "them together. Use this as the caption:\n\n"
        f"<pre>{esc(trading.CLAIM_TEMPLATE)}</pre>\n"
        f"Up to {MAX_CARDS} cards. Nobody sees them until the sale.\n\n"
        "/undo removes the last card · /done when that's all of them · /cancel to stop",
        parse_mode=ParseMode.HTML,
    )
    return CARDS


# Telegram delivers an album (front + back) as separate messages, in any order,
# with the caption on just one of them. They're put back together by album id.

def _photos_of(context, album) -> dict:
    """{message id: file id} of one album in this draft, shared by its photos."""
    return context.user_data.setdefault("sale_albums", {}).setdefault(
        album, {"photos": {}, "captioned": False})


async def got_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # returns None throughout (= stay in this step): a slow album photo that
    # finishes after /done mustn't drag the conversation back here
    msg = update.message
    text = (msg.caption or msg.text or "").strip()
    if msg.document or (not msg.photo and not msg.text):
        await msg.reply_text("Please send the card as a normal photo, not as a file.")
        return
    if msg.media_group_id:
        album = _photos_of(context, msg.media_group_id)
        album["photos"][msg.message_id] = msg.photo[-1].file_id
        if not text:
            first = len(album["photos"]) == 1
            await asyncio.sleep(ALBUM_WAIT_SECONDS)  # its captioned photo may follow
            if album["captioned"] or not first:
                return
    if not text:
        await msg.reply_text(
            "There's no caption, so I don't know the card or its price — it isn't added. "
            "Send it again with the caption filled in.\n\n"
            "For front and back, pick both photos at once and send them together with one "
            "caption."
        )
        return
    await _add_card(msg, context, text)


def _read_card(text: str):
    """(card, details, price) from a caption, or the reason it can't be used."""
    if trading.looks_like_address(text):
        return None, "that looks like someone's address."
    parsed = trading.parse_listing_fields(text)
    if parsed is None:
        return None, "there's no Card line."
    if not parsed[2]:
        return None, "there's no Price line."
    if read_amount(parsed[2], bare_ok=True) is None:
        return None, f"I couldn't read the price «{esc(parsed[2][:40])}»."
    return (parsed[0], parsed[1], parsed[2][:60]), None


async def _add_card(msg, context, text: str):
    cards = context.user_data.setdefault("sale_cards", [])
    album = _photos_of(context, msg.media_group_id) if msg.media_group_id else None
    if album:
        album["captioned"] = True
    fields, problem = _read_card(text)
    if problem:
        await msg.reply_text(
            f"⚠️ Not added: {problem} Edit the caption, or send it again, like this:\n\n"
            f"<pre>Card: Pikachu V\nPrice: S$110\nGrade: PSA 10\nDetails: 25th Anniv</pre>",
            parse_mode=ParseMode.HTML,
        )
        return
    if len(cards) >= MAX_CARDS:
        await msg.reply_text(
            f"That's the limit of {MAX_CARDS} cards for one sale. Send /done, then start "
            f"another with /schedulesale for the rest."
        )
        return
    card, details, price = fields
    photos = album["photos"] if album else (
        {msg.message_id: msg.photo[-1].file_id} if msg.photo else {})
    cards.append({"card": card, "details": details, "price": price,
                  "photos": photos, "order": msg.message_id})
    number = len(cards)
    if album:
        await asyncio.sleep(ALBUM_WAIT_SECONDS)  # so the count below is right
    note = " · no photo" if not photos else (
        f" · {len(photos)} photos" if len(photos) > 1 else "")
    await msg.reply_text(
        f"✅ Card {number}: <b>{esc(card)}</b> — {money(price)}{note}\n"
        f"Send the next one, or /done.",
        parse_mode=ParseMode.HTML,
    )


async def edited_card(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A caption corrected in the DM while the sale is being prepared — ignoring
    it would put the old price on sale."""
    cards = context.user_data.get("sale_cards")
    msg = update.edited_message
    text = (msg.caption or msg.text or "").strip()
    if cards is None or not text or text.startswith("/"):
        return
    number, mine = next(((i, c) for i, c in enumerate(cards, 1)
                         if c["order"] == msg.message_id), (0, None))
    if mine is None:
        # one that wasn't added because of its caption; anything else they edit
        # (a time, a chat message) has no Card line and is left alone
        if trading.parse_listing_fields(text):
            await _add_card(msg, context, text)
        return
    if msg.photo:
        mine["photos"][msg.message_id] = msg.photo[-1].file_id
    fields, problem = _read_card(text)
    if problem:
        await msg.reply_text(
            f"⚠️ Card {number} is unchanged — {problem} It's still "
            f"<b>{esc(mine['card'])}</b> at {money(mine['price'])}.", parse_mode=ParseMode.HTML)
        return
    if fields == (mine["card"], mine["details"], mine["price"]):
        return
    mine["card"], mine["details"], mine["price"] = fields
    await msg.reply_text(
        f"✏️ Card {number} is now <b>{esc(mine['card'])}</b> — {money(mine['price'])}",
        parse_mode=ParseMode.HTML)


async def undo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    cards = context.user_data.get("sale_cards") or []
    if not cards:
        await update.message.reply_text("There's nothing to remove yet.")
        return
    gone = cards.pop()
    await update.message.reply_text(f"↩️ Removed {gone['card']}. {len(cards)} card(s) left.")


async def done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    cards = context.user_data.get("sale_cards") or []
    if not cards:
        await update.message.reply_text("Send at least one card first, or /cancel.")
        return CARDS
    # an album arrives all at once and can be handled out of order
    cards.sort(key=lambda c: c["order"])
    await update.message.reply_text(
        f"👍 {len(cards)} card(s). <b>When should they go up?</b>\n"
        f"Try: now · 8pm · tomorrow 7:30pm · fri 8pm · 25/12 8pm",
        parse_mode=ParseMode.HTML,
    )
    return WHEN


# ---------- the time, and confirming ----------

async def got_when(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    now = update.message.text.strip().lower() in ("now", "right now", "immediately")
    when = None if now else parse_time(update.message.text)
    problem = None if now else time_problem(when)
    if problem:
        await update.message.reply_text(problem)
        return WHEN
    cards = context.user_data.get("sale_cards") or []
    if not cards:
        return await _lost_draft(update)
    context.user_data["sale_when"] = "now" if now else to_utc(when)
    title = ("▶️ <b>Straight away</b>" if now else
             f"🗓 <b>{local_time_label(to_utc(when))}</b> ({when:%A})")
    spacing = (f"They go up {interval()} seconds apart ({_minutes(len(cards))} in all) — "
               f"/saleinterval changes that. " if len(cards) > 1 else "")
    await update.message.reply_text(
        f"{title}\n\n{card_lines(cards)}\n\n"
        f"These are the prices buyers will be charged. {spacing}",
        parse_mode=ParseMode.HTML,
        reply_markup=InlineKeyboardMarkup([
            [InlineKeyboardButton("✅ Post now" if now else "✅ Schedule it",
                                  callback_data="sale:go")],
            [InlineKeyboardButton("🕒 Change time", callback_data="sale:time"),
             InlineKeyboardButton("❌ Discard", callback_data="sale:drop")],
        ]),
    )
    return CONFIRM


async def _lost_draft(update) -> int:
    await update.effective_message.reply_text(
        "I no longer have those cards — please start again with /schedulesale."
    )
    return ConversationHandler.END


async def confirm(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    action = query.data.split(":")[1]
    if action == "time":
        await query.answer()
        await query.edit_message_text("🕒 Send the new time, e.g. fri 8pm")
        return WHEN
    cards = context.user_data.pop("sale_cards", None)
    when = context.user_data.pop("sale_when", None)
    if not cards:
        # a second tap: the first already scheduled or discarded it, and its
        # message must not be overwritten with the opposite
        await query.answer("Already done — see the message above.")
        return ConversationHandler.END
    if action == "drop" or not when:
        await query.answer("Discarded")
        await query.edit_message_text("🗑 Discarded — nothing was scheduled.")
        return ConversationHandler.END
    if not await is_group_admin(context, query.from_user.id):
        await query.answer("Admins only.", show_alert=True)
        return ConversationHandler.END
    now = when == "now"
    if now:
        when = to_utc(datetime.now(config.TZ))
    elif when <= to_utc(datetime.now(config.TZ)):  # they left the menu open too long
        context.user_data.update(sale_cards=cards, sale_when=None)
        await query.answer("That time has passed")
        await query.edit_message_text("⏰ That time has just passed. Send a new one, e.g. 9pm")
        return WHEN
    for card in cards:  # in the order they were in the album
        card["photo"] = ",".join(card["photos"][i] for i in sorted(card["photos"])) or None
    sale_id = db.add_sale(when, query.from_user.id, display_name(query.from_user), cards)
    if now:
        await query.answer("Posting…")
        await query.edit_message_text(
            f"📤 <b>Sale #{sale_id}</b> is going up now — {len(cards)} card(s), "
            f"{interval()} seconds apart. I'll DM you when they're all up. "
            f"/scheduled → Cancel stops the rest.", parse_mode=ParseMode.HTML)
        if db.set_sale_status(sale_id, "posting", ("scheduled",)):
            launch(context, sale_id)
        return ConversationHandler.END
    await query.answer("Scheduled ✅")
    await query.edit_message_text(
        f"✅ <b>Sale #{sale_id} scheduled</b> — {len(cards)} card(s) on "
        f"<b>{local_time_label(when)}</b>.\n\n"
        f"I'll DM you when they're up. /scheduled shows, cancels or posts it early · "
        f"/reschedule {sale_id} fri 9pm moves it.",
        parse_mode=ParseMode.HTML,
    )
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("sale_cards", None)
    context.user_data.pop("sale_when", None)
    await update.message.reply_text("Stopped — nothing was scheduled.")
    return ConversationHandler.END


async def other_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Another command mid-draft doesn't throw away the cards already sent."""
    n = len(context.user_data.get("sale_cards") or [])
    await update.message.reply_text(
        f"You're in the middle of scheduling a sale ({n} card(s) so far). Send /done to "
        f"carry on or /cancel to stop, then use that command."
    )


async def timed_out(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if context.user_data.pop("sale_cards", None):
        await context.bot.send_message(
            update.effective_user.id,
            "⌛ The sale you were preparing timed out after an hour, so it wasn't "
            "scheduled. Start again with /schedulesale.",
        )


# ---------- /scheduled, /reschedule ----------

STATE_LABEL = {"scheduled": "🗓", "held": "⏸ Missed its time —", "posting": "📤 Posting now —"}


async def scheduled_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "The scheduled sales")
        return
    sales = db.queued_sales()
    if not sales:
        await dm_or_redirect(update, context,
                             "🗓 Nothing scheduled. /schedulesale to set one up.")
        return
    # always by DM: the cards are a secret until the sale
    if not await dm_or_redirect(
        update, context, f"🗓 <b>{len(sales)} sale(s) queued</b>", parse_mode=ParseMode.HTML
    ):
        return
    for sale in sales:
        cards = db.sale_cards(sale["id"], ("pending",))
        await context.bot.send_message(
            update.effective_user.id,
            f"{STATE_LABEL[sale['status']]} <b>Sale #{sale['id']}</b> · "
            f"{local_time_label(sale['post_at'])}\n"
            f"by {esc(sale['created_by_name'])}\n\n{card_lines(cards)}",
            parse_mode=ParseMode.HTML,
            reply_markup=InlineKeyboardMarkup([[
                InlineKeyboardButton("▶️ Post now", callback_data=f"drop:{sale['id']}:now"),
                InlineKeyboardButton("❌ Cancel", callback_data=f"drop:{sale['id']}:del"),
            ]]),
        )


async def sale_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, sale_id, action = query.data.split(":")
    sale_id = int(sale_id)
    if not await is_group_admin(context, query.from_user.id):
        await query.answer("Admins only.", show_alert=True)
        return
    if action == "del":
        if not db.set_sale_status(sale_id, "cancelled", ("scheduled", "held", "posting")):
            await query.answer("That sale has already gone out or been cancelled.",
                               show_alert=True)
            return
        await query.answer("Cancelled")
        await query.edit_message_text(
            f"❌ Sale #{sale_id} cancelled — cards already in the topic stay up.\n"
            f"Changed your mind? /reschedule {sale_id} fri 8pm"
        )
        return
    if not db.set_sale_status(sale_id, "posting", ("scheduled", "held")):
        await query.answer("That sale has already gone out or been cancelled.",
                           show_alert=True)
        return
    await query.answer("Posting…")
    await query.edit_message_text(f"📤 Sale #{sale_id} is going up now.")
    launch(context, sale_id)


async def reschedule_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Rescheduling a sale")
        return
    args = context.args or []
    if len(args) < 2 or not args[0].lstrip("#").isdigit():
        await dm_or_redirect(update, context,
                             "Usage: /reschedule 3 fri 8pm (see /scheduled for numbers)")
        return
    sale_id = int(args[0].lstrip("#"))
    when = parse_time(" ".join(args[1:]))
    problem = time_problem(when)
    if problem:
        await dm_or_redirect(update, context, problem)
        return
    if not db.sale_cards(sale_id, ("pending",)) or not db.move_sale(sale_id, to_utc(when)):
        await dm_or_redirect(update, context,
                             f"There's no sale #{sale_id} left to move (see /scheduled).")
        return
    await dm_or_redirect(update, context,
                         f"🗓 Sale #{sale_id} now goes up on {local_time_label(to_utc(when))}.")


async def interval_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/saleinterval 20 — seconds between the cards of a sale."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Changing the sale interval")
        return
    arg = context.args[0].lower().rstrip("s") if context.args else ""
    if not (arg.isascii() and arg.isdigit()
            and MIN_INTERVAL <= int(arg) <= MAX_INTERVAL):
        await dm_or_redirect(
            update, context,
            f"Cards in a sale go up {interval()} seconds apart.\n"
            f"To change it: /saleinterval 20 ({MIN_INTERVAL}–{MAX_INTERVAL} seconds)")
        return
    db.set_setting("sale_interval", arg)
    await dm_or_redirect(
        update, context,
        f"✅ Cards in a sale now go up {interval()} seconds apart — 10 cards take "
        f"{_minutes(10)}. A sale that's going up right now slows down or speeds up too.")


# ---------- posting ----------

def launch(context, sale_id: int):
    """Posts in the background: a big sale takes a minute or more, and the check
    for other due sales mustn't wait for it."""
    if sale_id in _posting:
        return
    _posting.add(sale_id)
    context.application.create_task(post_sale(context, sale_id))


async def due_job(context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(timezone.utc)
    for sale in db.due_sales():
        due = datetime.strptime(sale["post_at"], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=timezone.utc)
        if now - due > LATE_LIMIT:
            # the bot was down at sale time; surprising everyone hours later
            # (maybe at 3am) is worse than asking
            if db.set_sale_status(sale["id"], "held", ("scheduled",)):
                await _tell(context, sale,
                            f"⏸ I was offline when sale #{sale['id']} was due "
                            f"({local_time_label(sale['post_at'])}), so I haven't posted it. "
                            f"/scheduled → Post now, or /reschedule {sale['id']} 8pm")
        elif db.set_sale_status(sale["id"], "posting", ("scheduled",)):
            launch(context, sale["id"])
    # a restart half way through: carry on with what hadn't gone out
    for sale in db.sales_with_status("posting"):
        if sale["id"] not in _posting:
            db.fail_unfinished_cards(sale["id"])
            launch(context, sale["id"])


async def post_sale(context, sale_id: int):
    _posting.add(sale_id)
    try:
        async with _post_lock:
            for card in db.sale_cards(sale_id, ("pending",)):
                await _wait_turn()
                if db.get_sale(sale_id)["status"] != "posting":
                    break  # cancelled half way
                if db.take_sale_card(card["id"]):
                    await _post_card(context, card)
                    _last_post[0] = time.monotonic()
        finished = db.set_sale_status(sale_id, "posted", ("posting",))
    finally:
        _posting.discard(sale_id)
    if finished:
        await _report(context, sale_id)


async def _patiently(send):
    """Runs a send, waiting out Telegram's 'slow down' replies."""
    for attempt in range(4):
        try:
            return await send()
        except RetryAfter as slow:
            if attempt == 3:
                raise
            wait = slow.retry_after
            wait = wait.total_seconds() if hasattr(wait, "total_seconds") else wait
            await asyncio.sleep(wait + 1)


async def _post_card(context, card):
    bot, group_id = context.bot, db.get_group_id()
    photos = [p for p in (card["photo"] or "").split(",") if p]
    album = len(photos) > 1
    listing_id = db.add_listing(
        # the shop's own stock, like a card an anonymous admin posts by hand.
        # Telegram can't put buttons on an album, so front + back goes up the way
        # a hand-posted one does: the photos, then a reply with the buttons
        group_id, "Admin Team", "sell", card["card"], card["details"], card["price"],
        photos[0] if photos else None, source="member" if album else "bot", shop=1,
    )
    db.set_sale_card(card["id"], "sending", listing_id)
    listing = db.get_listing(listing_id)
    where = {"read_timeout": 30, **topic_kwargs("claimsales")}
    shown = []
    try:
        if album:
            media = [InputMediaPhoto(p, caption=trading.listing_text(listing) if not i else None,
                                     parse_mode=ParseMode.HTML)
                     for i, p in enumerate(photos)]
            shown = await _patiently(lambda: bot.send_media_group(group_id, media, **where))
            # a "claim" reply to the back of the card counts as well
            db.note_album([m.message_id for m in shown], f"sale-card-{card['id']}")
            text, markup = trading.member_reply(context, listing)
            msg = await _patiently(lambda: bot.send_message(
                group_id, text, parse_mode=ParseMode.HTML, reply_markup=markup,
                # part of the same post: the photos have already notified everyone
                disable_notification=True,
                reply_parameters=ReplyParameters(shown[0].message_id,
                                                 allow_sending_without_reply=True), **where))
        else:
            text, markup = trading.shop_post(context, listing)
            style = {"parse_mode": ParseMode.HTML, "reply_markup": markup, **where}
            msg = await _patiently(
                (lambda: bot.send_photo(group_id, photos[0], caption=text, **style)) if photos
                else (lambda: bot.send_message(group_id, text, **style)))
    except Exception as exc:
        logging.warning("Scheduled card %s wasn't posted: %s", card["id"], exc)
        # off sale: if the post did get through on a timeout, its button is dead
        db.remove_listing(listing_id)
        db.set_sale_card(card["id"], "failed", listing_id)
        for photo in shown:  # photos nobody could buy from
            try:
                await bot.delete_message(group_id, photo.message_id)
            except Exception:
                pass
        return
    first = shown[0].message_id if shown else None
    db.set_listing_message(listing_id, msg.message_id, source_message_id=first)
    db.set_sale_card(card["id"], "posted", listing_id)
    listing = db.get_listing(listing_id)
    if listing["status"] == "claimed":  # tapped before the message id was saved
        await trading.edit_group_post_claimed(context, listing_id)
    try:
        await wants.notify_matches(context, [listing], first or msg.message_id)
    except Exception:
        pass


async def _report(context, sale_id: int):
    sale = db.get_sale(sale_id)
    posted, failed = db.sale_cards(sale_id, ("posted",)), db.sale_cards(sale_id, ("failed",))
    text = f"✅ <b>Sale #{sale_id} is up</b> — {len(posted)} card(s) in Claim Sales."
    if failed:
        text = (f"⚠️ <b>Sale #{sale_id}</b>: {len(posted)} card(s) posted, "
                f"{len(failed)} not:\n{card_lines(failed)}\n\nThose aren't on sale. If one "
                f"does appear in the topic, delete it — its button won't work. Check the "
                f"Claim Sales topic still exists, then post them again.")
    await _tell(context, sale, text)


async def _tell(context, sale, text: str):
    try:
        await context.bot.send_message(sale["created_by"], text, parse_mode=ParseMode.HTML)
    except Exception:
        pass


def register(application):
    # before the rule that ignores edits in DM (group -2)
    application.add_handler(MessageHandler(
        filters.UpdateType.EDITED_MESSAGE & filters.ChatType.PRIVATE, edited_card), group=-3)
    application.add_handler(ConversationHandler(
        entry_points=[CommandHandler(["schedulesale", "schedule"], start)],
        states={
            CARDS: [
                CommandHandler("done", done),
                CommandHandler("undo", undo),
                MessageHandler(~filters.COMMAND, got_card),
            ],
            WHEN: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_when)],
            CONFIRM: [
                CallbackQueryHandler(confirm, pattern=r"^sale:(go|time|drop)$"),
                # typing a different time instead of tapping works too
                MessageHandler(filters.TEXT & ~filters.COMMAND, got_when),
            ],
            ConversationHandler.TIMEOUT: [
                MessageHandler(filters.ALL, timed_out),
                CallbackQueryHandler(timed_out),
            ],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            MessageHandler(filters.COMMAND, other_command),
        ],
        conversation_timeout=60 * 60,
    ))
    application.add_handler(CommandHandler("scheduled", scheduled_cmd))
    application.add_handler(CommandHandler("reschedule", reschedule_cmd))
    application.add_handler(CommandHandler("saleinterval", interval_cmd))
    application.add_handler(CallbackQueryHandler(sale_button, pattern=r"^drop:\d+:(now|del)$"))
