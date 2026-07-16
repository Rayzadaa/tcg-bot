"""Trading: /sell and /trade guided flows (in DM), listings browse/search/close."""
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
from helpers import display_name, esc, is_group_admin, mention, require_setup, topic_kwargs

CARD, DETAILS, PRICE_OR_WANT, PHOTO = range(4)

KIND_INFO = {
    "sell": ("🃏 <b>FOR SALE</b>", "Price", "Seller"),
    "trade": ("🔄 <b>FOR TRADE</b>", "Looking for", "Trader"),
    "buy": ("🛒 <b>LOOKING TO BUY</b>", "Budget", "Buyer"),
}

KIND_TAGS = {"sell": "💰", "trade": "🔄", "buy": "🛒"}


def is_anon_listing(listing) -> bool:
    """Anonymous-admin listings are attributed to the group itself (negative id)."""
    return listing["user_id"] is not None and listing["user_id"] < 0


def seller_html(listing) -> str:
    if is_anon_listing(listing):
        return esc(listing["user_name"])  # no profile to link to
    return mention(listing["user_id"], listing["user_name"])


def listing_text(listing) -> str:
    header, label, who = KIND_INFO[listing["kind"]]
    return (
        f"{header}  #{listing['id']}\n"
        f"<b>Card:</b> {esc(listing['card'])}\n"
        f"<b>Details:</b> {esc(listing['details'])}\n"
        f"<b>{label}:</b> {esc(listing['price_or_want'])}\n"
        f"<b>{who}:</b> {seller_html(listing)}"
    )


def listing_line(listing) -> str:
    tag = KIND_TAGS[listing["kind"]]
    price = f" — {esc(listing['price_or_want'])}" if listing["price_or_want"] else ""
    return (
        f"{tag} <b>#{listing['id']}</b> {esc(listing['card'])}{price} "
        f"({esc(listing['user_name'])})"
    )


# ---------- create listing conversation (DM only) ----------

async def start_sell(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _start_listing(update, context, "sell")


async def start_trade(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _start_listing(update, context, "trade")


async def start_buy(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _start_listing(update, context, "buy")


async def _start_listing(update: Update, context, kind: str) -> int:
    if update.effective_chat.type != "private":
        await update.message.reply_text(
            f"Message me privately to create a listing 🙂 Tap my name and send /{kind} there."
        )
        return ConversationHandler.END
    if await require_setup(update) is None:
        return ConversationHandler.END
    context.user_data["kind"] = kind
    verb = {"sell": "selling", "trade": "trading away", "buy": "looking to buy"}[kind]
    await update.message.reply_text(
        f"What card are you {verb}?\n"
        f"Example: Charizard ex 199/165\n\n"
        f"(Send /cancel anytime to stop.)"
    )
    return CARD


async def got_card(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["card"] = update.message.text.strip()
    await update.message.reply_text(
        "Set / condition / language?\nExample: Obsidian Flames, NM, English"
    )
    return DETAILS


async def got_details(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["details"] = update.message.text.strip()
    kind = context.user_data["kind"]
    if kind == "sell":
        await update.message.reply_text("Asking price?\nExample: S$50 or best offer")
    elif kind == "trade":
        await update.message.reply_text(
            "What are you looking for in return?\nExample: Iono SAR or Pikachu ex"
        )
    else:
        await update.message.reply_text("What's your budget?\nExample: S$40, or negotiable")
    return PRICE_OR_WANT


async def got_price(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["price_or_want"] = update.message.text.strip()
    if context.user_data["kind"] == "buy":
        # no photo needed when you don't have the card yet
        return await _post_listing(update, context, None)
    await update.message.reply_text("Send a photo of the card, or /skip to post without one.")
    return PHOTO


async def got_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photo_file_id = update.message.photo[-1].file_id
    return await _post_listing(update, context, photo_file_id)


async def skip_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _post_listing(update, context, None)


async def _post_listing(update: Update, context, photo_file_id) -> int:
    group_id = db.get_group_id()
    user = update.effective_user
    listing_id = db.add_listing(
        user.id,
        display_name(user),
        context.user_data["kind"],
        context.user_data["card"],
        context.user_data["details"],
        context.user_data["price_or_want"],
        photo_file_id,
    )
    listing = db.get_listing(listing_id)
    text = listing_text(listing)

    thread_kwargs = topic_kwargs(context.user_data["kind"])

    if photo_file_id:
        msg = await context.bot.send_photo(
            group_id, photo_file_id, caption=text, parse_mode=ParseMode.HTML,
            **thread_kwargs,
        )
    else:
        msg = await context.bot.send_message(
            group_id, text, parse_mode=ParseMode.HTML, **thread_kwargs
        )
    db.set_listing_message(listing_id, msg.message_id, source_message_id=msg.message_id)

    await update.message.reply_text(
        f"Posted to the group as listing #{listing_id} ✅\n"
        f"When it's done, send /mylistings here to mark it closed."
    )
    context.user_data.clear()
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END


# ---------- auto-capture direct posts in marketplace topics ----------

def _topic_kind(thread_id: int) -> str | None:
    """Which marketplace role (if any) the given forum topic is assigned to."""
    for kind in ("claimsales", "sell", "trade", "buy"):
        val = db.get_setting(f"topic_{kind}")
        if not val and kind in ("sell", "trade"):
            val = db.get_setting("marketplace_topic")
        if val and int(val) == thread_id:
            return kind
    return None


async def marketplace_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handles every message in a sell/trade/buy topic: claims, enforcement, auto-capture."""
    msg = update.effective_message
    group_id = db.get_group_id()
    if (
        group_id is None
        or update.effective_chat.id != group_id
        or msg is None
        or msg.message_thread_id is None
    ):
        return
    # admins posting with "Remain anonymous" show up as the group itself
    is_anon_admin = msg.sender_chat is not None and msg.sender_chat.id == group_id
    if msg.from_user is None or (msg.from_user.is_bot and not is_anon_admin):
        return
    kind = _topic_kind(msg.message_thread_id)
    if kind is None:
        return

    text = (msg.text or msg.caption or "").strip()
    # top-level topic posts "reply" to the topic root; anything else is a real reply
    is_reply = bool(
        msg.reply_to_message and msg.reply_to_message.message_id != msg.message_thread_id
    )

    # "claim" replies in the claim-sales topic (from real members, not anonymous admins)
    if kind == "claimsales" and is_reply and not is_anon_admin and text.lower().startswith("claim"):
        await _handle_claim(context, msg)
        return

    user_is_admin = is_anon_admin or await is_group_admin(context, msg.from_user.id)

    # claims-only mode: members may ONLY reply "claim" in the claim-sales topic
    if kind == "claimsales" and not user_is_admin and db.get_setting("claimsonly", "on") == "on":
        try:
            await msg.delete()
        except Exception:
            pass  # needs delete permission
        return

    # auto-capture top-level posts as listings
    if is_reply or db.get_setting("autolist", "on") != "on":
        return
    # for photo albums, only the message carrying the caption becomes the listing
    if msg.media_group_id and not msg.caption:
        return
    photo = msg.photo[-1].file_id if msg.photo else None
    if not photo and len(text) < 15:
        return  # short chatter like "up" or "still available?"

    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    card = (lines[0] if lines else "(photo listing)")[:80]
    details = " ".join(lines[1:])[:200] if len(lines) > 1 else "see post"

    if is_anon_admin:
        seller_id, seller_name = group_id, "Admin Team"
    else:
        seller_id, seller_name = msg.from_user.id, display_name(msg.from_user)
    # claim-sales listings are stored as kind 'sell'; the topic decides the behavior
    listing_kind = "sell" if kind == "claimsales" else kind
    listing_id = db.add_listing(
        seller_id, seller_name, listing_kind, card, details, "", photo,
        source="member", source_message_id=msg.message_id,
    )
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton("✅ Mark as sold / closed", callback_data=f"close:{listing_id}")]]
    )
    hint = 'Reply "claim" to buy!' if kind == "claimsales" else "Reply or PM to deal!"
    reply = await msg.reply_text(
        f"📌 Saved as listing #{listing_id} — findable via /search and /listings. {hint}",
        reply_markup=keyboard,
    )
    db.set_listing_message(listing_id, reply.message_id)


async def _handle_claim(context: ContextTypes.DEFAULT_TYPE, msg):
    listing = db.find_listing_by_message(msg.reply_to_message.message_id)
    if listing is None or listing["kind"] != "sell":
        return  # not replying to a tracked listing

    user = msg.from_user
    if user.id == listing["user_id"]:
        await msg.reply_text("That's your own listing 😄")
        return
    if listing["status"] != "open" or not db.claim_listing(
        listing["id"], user.id, display_name(user)
    ):
        listing = db.get_listing(listing["id"])
        taken_by = listing["claimed_by_name"] or "someone"
        note = (
            f"claimed by {esc(taken_by)}" if listing["status"] == "claimed" else "closed"
        )
        await msg.reply_text(
            f"Sorry — listing #{listing['id']} is already {note}.", parse_mode=ParseMode.HTML
        )
        return

    payment = db.get_setting("payment", "Contact the seller directly for payment details.")
    price = listing["price_or_want"] or "see the post"
    proof_to = "any group admin" if is_anon_listing(listing) else "the seller"
    dm_ok = True
    try:
        await context.bot.send_message(
            user.id,
            f"🎉 <b>You claimed listing #{listing['id']}!</b>\n"
            f"🃏 {esc(listing['card'])}\n"
            f"💵 Price: {esc(price)}\n"
            f"👤 Seller: {seller_html(listing)}\n\n"
            f"💳 <b>Payment:</b> {esc(payment)}\n\n"
            f"After paying, send your payment proof to {proof_to} — they'll mark the "
            f"listing as sold. Send /paydetails anytime to see this again.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        dm_ok = False

    claimer = mention(user.id, display_name(user))
    if dm_ok:
        note = "📩 Payment details sent to your DM!"
    else:
        note = (
            f"⚠️ I couldn't DM you — tap @{context.bot.username}, press <b>Start</b>, "
            f"then send /paydetails to get the payment info."
        )
    await msg.reply_text(
        f"✅ <b>Claimed by {claimer}!</b> {note}", parse_mode=ParseMode.HTML
    )


async def paydetails_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.message.reply_text("Message me privately and send /paydetails there 🙂")
        return
    rows = db.claimed_by_user(update.effective_user.id)
    if not rows:
        await update.message.reply_text("You have no pending claims.")
        return
    payment = db.get_setting("payment", "Contact the seller directly for payment details.")
    lines = [
        f"🃏 <b>#{r['id']}</b> {esc(r['card'])} — {esc(r['price_or_want'] or 'see post')} "
        f"(seller: {seller_html(r)})"
        for r in rows
    ]
    await update.message.reply_text(
        "<b>Your pending claims</b>\n" + "\n".join(lines) +
        f"\n\n💳 <b>Payment:</b> {esc(payment)}\n"
        f"After paying, send proof to the seller.",
        parse_mode=ParseMode.HTML,
    )


# ---------- browse / search / close ----------

async def listings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = db.open_listings()
    if not rows:
        await update.message.reply_text("No open listings right now.")
        return
    body = "\n".join(listing_line(r) for r in rows)
    await update.message.reply_text(
        f"📋 <b>Latest open listings</b>\n{body}", parse_mode=ParseMode.HTML
    )


async def search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    term = " ".join(context.args) if context.args else ""
    if not term:
        await update.message.reply_text("Usage: /search charizard")
        return
    rows = db.search_listings(term)
    if not rows:
        await update.message.reply_text(f'No open listings matching "{term}".')
        return
    body = "\n".join(listing_line(r) for r in rows)
    await update.message.reply_text(
        f"🔎 <b>Results for {esc(term)}</b>\n{body}", parse_mode=ParseMode.HTML
    )


async def mylistings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        await update.message.reply_text("Message me privately and send /mylistings there 🙂")
        return
    rows = db.user_open_listings(update.effective_user.id)
    if not rows:
        await update.message.reply_text("You have no open listings.")
        return
    for r in rows:
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton("✅ Mark as sold / closed", callback_data=f"close:{r['id']}")]]
        )
        await update.message.reply_text(
            listing_line(r), parse_mode=ParseMode.HTML, reply_markup=keyboard
        )


async def close_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    listing_id = int(query.data.split(":")[1])
    listing = db.get_listing(listing_id)

    if listing is None:
        await query.answer("Listing not found.", show_alert=True)
        return
    is_owner = listing["user_id"] == query.from_user.id
    # anonymous admin listings belong to the whole admin team
    if not is_owner and not (
        is_anon_listing(listing) and await is_group_admin(context, query.from_user.id)
    ):
        await query.answer("That's not your listing.", show_alert=True)
        return
    if listing["status"] == "closed":
        await query.answer("Already closed.")
        return

    db.close_listing(listing_id)
    await query.answer("Closed!")

    # Update the group post so buyers know it's gone.
    group_id = db.get_group_id()
    if group_id and listing["message_id"]:
        try:
            if listing["source"] == "member":
                # our reply under the member's own post
                await context.bot.edit_message_text(
                    f"✅ <b>SOLD / CLOSED</b> — listing #{listing_id} ({esc(listing['card'])})",
                    chat_id=group_id,
                    message_id=listing["message_id"],
                    parse_mode=ParseMode.HTML,
                )
            elif listing["photo_file_id"]:
                await context.bot.edit_message_caption(
                    chat_id=group_id,
                    message_id=listing["message_id"],
                    caption="✅ <b>CLOSED</b>\n" + listing_text(listing),
                    parse_mode=ParseMode.HTML,
                )
            else:
                await context.bot.edit_message_text(
                    "✅ <b>CLOSED</b>\n" + listing_text(listing),
                    chat_id=group_id,
                    message_id=listing["message_id"],
                    parse_mode=ParseMode.HTML,
                )
        except Exception:
            pass  # group post may be too old to edit; the DB is still correct

    # If the button was clicked somewhere else (e.g. /mylistings in DM), update that too.
    if query.message and (
        query.message.chat_id != group_id or query.message.message_id != listing["message_id"]
    ):
        try:
            await query.edit_message_text(f"Listing #{listing_id} closed ✅")
        except Exception:
            pass


def register(application):
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("sell", start_sell),
            CommandHandler("trade", start_trade),
            CommandHandler("buy", start_buy),
        ],
        states={
            CARD: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_card)],
            DETAILS: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_details)],
            PRICE_OR_WANT: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_price)],
            PHOTO: [
                MessageHandler(filters.PHOTO, got_photo),
                CommandHandler("skip", skip_photo),
            ],
        },
        fallbacks=[CommandHandler("cancel", cancel)],
    )
    application.add_handler(conv)
    application.add_handler(CommandHandler("listings", listings_cmd))
    application.add_handler(CommandHandler("search", search_cmd))
    application.add_handler(CommandHandler("mylistings", mylistings_cmd))
    application.add_handler(CommandHandler("paydetails", paydetails_cmd))
    application.add_handler(CallbackQueryHandler(close_callback, pattern=r"^close:\d+$"))
    # group=2: runs alongside command handlers and the anti-link filter (group=1)
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & (filters.TEXT | filters.PHOTO) & ~filters.COMMAND,
            marketplace_message,
        ),
        group=2,
    )
