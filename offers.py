"""Offers & counter-offers on listings.

Buyer: reply /offer 60 to a listing post in the group (the command is tidied
away and the amount stays private), or /offer <listing #> <amount> in DM.
The seller — or every admin, for shop/anonymous listings — gets the offer by
DM with Accept / Counter / Decline buttons. A counter goes back to the buyer
with its own Accept / Decline buttons.

Accepting claims the listing for the buyer at the agreed price: shop items
land in the buyer's /cart for the invoice + PayNow flow; member-to-member
deals are settled directly and closed via /mylistings (which records rep).
"""
import re

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import db
from helpers import (
    OFFER_TEXT_RE,
    display_name,
    esc,
    get_admin_ids,
    group_cleanup_note,
    is_group_admin,
    mention,
    schedule_delete,
    start_chat_markup,
)
from trading import (
    bundle_choices,
    edit_group_post_claimed,
    is_anon_listing,
    resolve_reply_listing,
)

COUNTER = 0  # conversation state for entering a counter amount

OFFER_COOLDOWN_SECONDS = 120


def _amount(text: str) -> float | None:
    m = re.fullmatch(r"(?:s?\$|sgd\s*)?(\d+(?:\.\d{1,2})?)", (text or "").strip(), re.I)
    if not m:
        return None
    val = float(m.group(1))
    return val if 0 < val <= 100000 else None


def _is_shop(listing) -> bool:
    return bool(listing["shop"]) or is_anon_listing(listing)


def _next_steps(listing) -> str:
    if _is_shop(listing):
        return "🛒 It's in your cart — /cart to view, /invoice to pay."
    return ("💬 Deal directly with the seller for payment & handoff. Once done, "
            "the seller marks it sold via /mylistings — that builds rep for both of you.")


async def _seller_ids(context, listing) -> set[int]:
    """Who may act on an offer: the seller, or every admin for shop stock."""
    if is_anon_listing(listing):
        ids = set(await get_admin_ids(context))
        owner = db.get_setting("owner_id")
        if owner:
            ids.add(int(owner))
        return ids
    return {listing["user_id"]}


async def _may_act(context, listing, user_id: int) -> bool:
    if user_id == listing["user_id"]:
        return True
    return is_anon_listing(listing) and await is_group_admin(context, user_id)


# ---------- making an offer (shared core) ----------

async def _place_offer(context, listing, user, amount) -> tuple[bool, str, bool]:
    """Runs all guards, records the offer and notifies the seller side.
    Returns (ok, buyer-facing HTML text, show a Start-Chat button)."""
    if listing["status"] != "open":
        return False, f"Listing #{listing['id']} is no longer open.", False
    if listing["user_id"] == user.id:
        return False, "That's your own listing 😄", False
    if db.pending_offer(listing["id"], user.id):
        return False, (
            f"You already have an offer pending on listing #{listing['id']} — "
            f"wait for the seller to respond."
        ), False
    elapsed = db.seconds_since_last_offer(user.id)
    if elapsed is not None and elapsed < OFFER_COOLDOWN_SECONDS:
        return False, "⏳ Easy there — wait a couple of minutes between offers.", False

    offer_id = db.add_offer(listing["id"], user.id, display_name(user), amount)
    # responses arrive by DM, so the buyer must be reachable before we proceed
    try:
        await context.bot.send_message(
            user.id,
            f"💰 Offer sent: <b>${amount:.2f}</b> for listing #{listing['id']} "
            f"({esc(listing['card'])}).\nI'll DM you as soon as the seller responds.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        db.set_offer_status(offer_id, "withdrawn")
        return False, (
            f"👋 {mention(user.id, display_name(user))} — tap <b>Start Chat with Bot</b> "
            f"below and press <b>Start</b> so the response can reach you, then send "
            f"your offer again."
        ), True

    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Accept", callback_data=f"ofr:{offer_id}:acc"),
        InlineKeyboardButton("↩️ Counter", callback_data=f"ofr:{offer_id}:ctr"),
        InlineKeyboardButton("❌ Decline", callback_data=f"ofr:{offer_id}:dec"),
    ]])
    asking = listing["price_or_want"] or "see the post"
    text = (
        f"💰 <b>New offer</b> on listing #{listing['id']}\n"
        f"🃏 {esc(listing['card'])}\n"
        f"🏷 Asking: {esc(asking)}\n"
        f"🙋 {mention(user.id, display_name(user))} offers: <b>${amount:.2f}</b>"
    )
    delivered = 0
    for seller_id in await _seller_ids(context, listing):
        try:
            await context.bot.send_message(
                seller_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard
            )
            delivered += 1
        except Exception:
            continue
    if not delivered:
        db.set_offer_status(offer_id, "withdrawn")
        try:
            await context.bot.send_message(
                user.id,
                "⚠️ I couldn't reach the seller by DM — try again later or PM them directly.",
            )
        except Exception:
            pass
        return False, "⚠️ The seller can't be reached right now — try again later.", False
    if _is_shop(listing):
        return True, "✅ <b>Offer</b> sent for admin review!", True
    return True, "✅ <b>Offer</b> sent — the seller will respond privately!", True


async def offer_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    in_group = update.effective_chat.type != "private"
    args = context.args or []

    async def respond(text, markup=None):
        if in_group:
            await group_cleanup_note(update, context, text, reply_markup=markup)
        else:
            await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=markup)

    if in_group:
        reply = msg.reply_to_message
        listing, siblings = None, None
        if reply is not None and reply.message_id != msg.message_thread_id:
            listing, siblings = resolve_reply_listing(reply.message_id, msg.text or "")
        amount = _amount(args[0]) if args else None
        if siblings and amount is not None:
            await respond(
                "🃏 That post has several cards — say which one, e.g. "
                f"<b>Offer {args[0]} #12</b>:\n" + bundle_choices(siblings)
            )
            return
        if listing is None or amount is None:
            await respond(
                "💰 To make an offer, <b>reply to the listing</b> with "
                "Offer &lt;amount&gt; — e.g. Offer 60."
            )
            return
    else:
        if len(args) < 2 or not args[0].lstrip("#").isdigit():
            await respond(
                "Usage: /offer &lt;listing #&gt; &lt;amount&gt;\nExample: /offer 12 60\n"
                "Or reply 'Offer 60' to a listing in the group."
            )
            return
        listing = db.get_listing(int(args[0].lstrip("#")))
        amount = _amount(args[1])
        if listing is None:
            await respond("No such listing.")
            return
        if amount is None:
            await respond("I couldn't read that amount — try /offer 12 60")
            return

    ok, text, show_button = await _place_offer(context, listing, user, amount)
    markup = start_chat_markup(context) if show_button else None
    if in_group:
        await respond(
            "📨 Offer sent privately — the seller will respond by DM!" if ok else text,
            markup=None if ok else markup,
        )
    elif not ok:
        await respond(text, markup=markup)


async def text_offer_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Plain 'Offer 90' replies on listing posts — the comment-to-buy flow."""
    msg = update.effective_message
    group_id = db.get_group_id()
    if (
        msg is None or group_id is None or update.effective_chat.id != group_id
        or msg.from_user is None or msg.from_user.is_bot
        or msg.reply_to_message is None
        or msg.reply_to_message.message_id == msg.message_thread_id
    ):
        return
    text = (msg.text or "").strip()
    m = OFFER_TEXT_RE.match(text)
    if not m:
        return
    listing, siblings = resolve_reply_listing(msg.reply_to_message.message_id, text)
    if siblings:  # multi-card post — ask which card instead of guessing
        hint = await msg.reply_text(
            "🃏 That post has several cards — say which one, e.g. "
            f"<b>Offer {m.group(1)} #12</b>:\n" + bundle_choices(siblings),
            parse_mode=ParseMode.HTML,
        )
        schedule_delete(context, hint, delay=120)
        return
    if listing is None:
        return
    amount = _amount(m.group(1))
    if amount is None:
        return
    ok, text, show_button = await _place_offer(context, listing, msg.from_user, amount)
    try:
        reply = await msg.reply_text(
            text, parse_mode=ParseMode.HTML,
            reply_markup=start_chat_markup(context) if show_button else None,
        )
    except Exception:
        return
    if not ok:
        # failed attempts tidy themselves away; successful ones stay visible
        schedule_delete(context, reply, delay=120)
        try:
            await msg.delete()
        except Exception:
            pass


# ---------- seller: accept / decline ----------

def _accept_core(offer, listing, price: float) -> bool:
    """Atomically claims the listing at the agreed price. False if it's gone."""
    if not db.claim_listing(listing["id"], offer["buyer_id"], offer["buyer_name"]):
        db.set_offer_status(offer["id"], "expired")
        return False
    db.set_agreed_price(listing["id"], price)
    db.set_offer_status(offer["id"], "accepted")
    return True


async def seller_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, offer_id, action = query.data.split(":")
    offer = db.get_offer(int(offer_id))
    if offer is None:
        await query.answer("Offer not found.", show_alert=True)
        return
    listing = db.get_listing(offer["listing_id"])
    if listing is None or not await _may_act(context, listing, query.from_user.id):
        await query.answer("This offer isn't yours to answer 🙂", show_alert=True)
        return
    if offer["status"] not in ("pending", "countered"):
        await query.answer("Already handled.")
        return

    if action == "dec":
        db.set_offer_status(offer["id"], "declined")
        await query.answer("Declined.")
        try:
            await query.edit_message_text(
                f"❌ Declined {esc(offer['buyer_name'])}'s ${offer['amount']:.2f} "
                f"offer on #{listing['id']} ({esc(listing['card'])}).",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        try:
            await context.bot.send_message(
                offer["buyer_id"],
                f"📨 <b>Offer Declined</b>\n\n"
                f"Product: {esc(listing['card'])} (#{listing['id']})\n"
                f"Offer: ${offer['amount']:.2f}\n\n"
                f"Feel free to make another offer!",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        return

    # accept at the offered amount
    if not _accept_core(offer, listing, offer["amount"]):
        await query.answer("Too late — this listing was just claimed or closed.",
                           show_alert=True)
        try:
            await query.edit_message_text(
                f"⚠️ #{listing['id']} ({esc(listing['card'])}) is no longer open — "
                f"the offer lapsed.", parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        return
    await query.answer("Accepted!")
    await edit_group_post_claimed(context, listing["id"])
    try:
        await query.edit_message_text(
            f"✅ Accepted <b>${offer['amount']:.2f}</b> from "
            f"{esc(offer['buyer_name'])} for #{listing['id']} "
            f"({esc(listing['card'])}) — it's claimed for them.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    try:
        await context.bot.send_message(
            offer["buyer_id"],
            f"🤝 <b>Offer Accepted</b>\n\n"
            f"Product: {esc(listing['card'])} (#{listing['id']})\n"
            f"Price: <b>${offer['amount']:.2f}</b>\n\n"
            f"{_next_steps(listing)}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


# ---------- seller: counter (tiny conversation) ----------

async def counter_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    offer = db.get_offer(int(query.data.split(":")[1]))
    if offer is None:
        await query.answer("Offer not found.", show_alert=True)
        return ConversationHandler.END
    listing = db.get_listing(offer["listing_id"])
    if listing is None or not await _may_act(context, listing, query.from_user.id):
        await query.answer("This offer isn't yours to answer 🙂", show_alert=True)
        return ConversationHandler.END
    if offer["status"] != "pending":
        await query.answer("Already handled.")
        return ConversationHandler.END
    await query.answer()
    context.user_data["counter_offer_id"] = offer["id"]
    try:
        await query.edit_message_text(
            f"↩️ Countering {esc(offer['buyer_name'])}'s <b>${offer['amount']:.2f}</b> "
            f"on #{listing['id']} ({esc(listing['card'])}).\n\n"
            f"Send your counter amount (e.g. 95), or /cancel.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    return COUNTER


async def counter_amount_got(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    amount = _amount(update.message.text)
    if amount is None:
        await update.message.reply_text("Just the number please, e.g. 95 — or /cancel.")
        return COUNTER
    offer = db.get_offer(context.user_data.get("counter_offer_id", 0))
    context.user_data.pop("counter_offer_id", None)
    if offer is None or not db.set_offer_counter(offer["id"], amount):
        await update.message.reply_text("That offer was already handled.")
        return ConversationHandler.END
    listing = db.get_listing(offer["listing_id"])
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Accept", callback_data=f"ofc:{offer['id']}:acc"),
        InlineKeyboardButton("❌ Decline", callback_data=f"ofc:{offer['id']}:dec"),
    ]])
    try:
        await context.bot.send_message(
            offer["buyer_id"],
            f"↩️ <b>Counter offer</b>\n\n"
            f"Product: {esc(listing['card'])} (#{listing['id']})\n"
            f"Your offer: ${offer['amount']:.2f}\n"
            f"Seller counters: <b>${amount:.2f}</b>",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
    except Exception:
        db.set_offer_status(offer["id"], "expired")
        await update.message.reply_text("⚠️ I couldn't reach the buyer — offer dropped.")
        return ConversationHandler.END
    await update.message.reply_text(f"↩️ Counter of ${amount:.2f} sent ✅")
    return ConversationHandler.END


async def counter_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.pop("counter_offer_id", None)
    await update.message.reply_text("Cancelled — the offer is still pending.")
    return ConversationHandler.END


# ---------- buyer: respond to a counter ----------

async def buyer_counter_action(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, offer_id, action = query.data.split(":")
    offer = db.get_offer(int(offer_id))
    if offer is None or query.from_user.id != offer["buyer_id"]:
        await query.answer("This isn't yours to answer 🙂", show_alert=True)
        return
    if offer["status"] != "countered":
        await query.answer("Already handled.")
        return
    listing = db.get_listing(offer["listing_id"])
    price = offer["counter_amount"]

    if action == "dec":
        db.set_offer_status(offer["id"], "declined")
        await query.answer("Declined.")
        try:
            await query.edit_message_text(
                f"❌ You declined the counter of ${price:.2f} for "
                f"{esc(listing['card'])}. You can /offer again anytime.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        for seller_id in await _seller_ids(context, listing):
            try:
                await context.bot.send_message(
                    seller_id,
                    f"📨 {esc(offer['buyer_name'])} declined your ${price:.2f} counter "
                    f"on #{listing['id']} ({esc(listing['card'])}).",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                continue
        return

    if not _accept_core(offer, listing, price):
        await query.answer("Too late — this listing was just claimed or closed.",
                           show_alert=True)
        return
    await query.answer("Accepted!")
    await edit_group_post_claimed(context, listing["id"])
    try:
        await query.edit_message_text(
            f"✅ You accepted the counter offer of <b>${price:.2f}</b>!\n\n"
            f"Product: {esc(listing['card'])} (#{listing['id']})\n\n"
            f"{_next_steps(listing)}",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass
    for seller_id in await _seller_ids(context, listing):
        try:
            await context.bot.send_message(
                seller_id,
                f"🤝 {esc(offer['buyer_name'])} accepted your ${price:.2f} counter on "
                f"#{listing['id']} ({esc(listing['card'])}) — it's claimed for them.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            continue


def register(application):
    counter_conv = ConversationHandler(
        entry_points=[CallbackQueryHandler(counter_start, pattern=r"^ofr:\d+:ctr$")],
        states={
            COUNTER: [MessageHandler(filters.TEXT & ~filters.COMMAND, counter_amount_got)],
        },
        fallbacks=[
            CommandHandler("cancel", counter_cancel),
            MessageHandler(filters.COMMAND, counter_cancel),
        ],
        conversation_timeout=15 * 60,
    )
    application.add_handler(counter_conv)
    application.add_handler(CommandHandler("offer", offer_cmd))
    application.add_handler(CallbackQueryHandler(seller_action, pattern=r"^ofr:\d+:(acc|dec)$"))
    application.add_handler(
        CallbackQueryHandler(buyer_counter_action, pattern=r"^ofc:\d+:(acc|dec)$")
    )
    # group=3: runs after the marketplace handler (group 2), which leaves
    # "Offer 90" replies in place for this to pick up
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND & filters.REPLY,
            text_offer_message,
        ),
        group=3,
    )
