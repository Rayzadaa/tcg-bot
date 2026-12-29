"""Trading: /sell and /trade guided flows (in DM), listings browse/search/close."""
import asyncio
import re

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    InputMediaPhoto,
    ReplyParameters,
    Update,
)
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
import pricelinks
import rep
import wants
from helpers import (
    AMOUNT,
    LISTINGS_CLOSED,
    OFFER_TEXT_RE,
    admin_only_notice,
    claim_release_hours,
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    member_listings_on,
    mention,
    posted_as_channel,
    read_amount,
    require_setup,
    schedule_delete,
    start_chat_markup,
    start_link,
    topic_kwargs,
)

CARD, DETAILS, PRICE_OR_WANT, PHOTO = range(4)
L_CHOOSE, L_VALUE = range(10, 12)  # member listing-edit conversation

KIND_INFO = {
    "sell": ("🃏 <b>FOR SALE</b>", "Price", "Seller"),
    "trade": ("🔄 <b>FOR TRADE</b>", "Looking for", "Trader"),
    "buy": ("🛒 <b>LOOKING TO BUY</b>", "Budget", "Buyer"),
}

KIND_TAGS = {"sell": "💰", "trade": "🔄", "buy": "🛒"}

KIND_LABELS = {"sell": "WTS", "trade": "trade", "buy": "WTB"}

MAX_CARDS_PER_POST = 10
POST_COOLDOWN_SECONDS = 24 * 3600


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


def bundle_text(listings) -> str:
    """One group post covering several cards from the same member."""
    header, label, who = KIND_INFO[listings[0]["kind"]]
    open_count = sum(1 for l in listings if l["status"] != "closed")
    lines = [
        f"{header} — {len(listings)} cards",
        f"<b>{who}:</b> {seller_html(listings[0])}",
    ]
    for l in listings:
        card = esc(l["card"])
        if l["status"] == "closed":
            lines.append(f"\n✅ <b>#{l['id']}</b> <s>{card}</s> — sold / closed")
        else:
            lines.append(f"\n<b>#{l['id']}</b> {card}")
            lines.append(f"{esc(l['details'])} — <b>{label}:</b> {esc(l['price_or_want'])}")
    if open_count == 0:
        lines.insert(0, "✅ <b>ALL SOLD / CLOSED</b>")
    return "\n".join(lines)


# ---------- structured claim-sales template ----------

CLAIM_TEMPLATE = "Card: \nPrice: S$\nGrade: \nDetails: "

# label -> which field it fills; first match wins, case-insensitive
_FIELD_LABELS = {
    "card": ("card", "name", "item", "product", "title"),
    "price": ("price", "asking", "cost", "value"),
    "grade": ("grade", "slab", "cert", "graded"),
    "details": ("details", "detail", "condition", "set", "notes", "note", "desc"),
}
_LABEL_LINE = re.compile(r"^[^\w]*([A-Za-z][A-Za-z ]*?)\s*[:\-]\s*(.*)$")


def resolve_reply_listing(reply_message_id: int, text: str = ""):
    """Which listing a reply refers to. Multi-card posts are ambiguous unless the
    reply names one (e.g. 'claim #12'), so return (None, siblings) to ask."""
    candidates = db.listings_by_message(reply_message_id)
    if not candidates:
        return None, None
    if len(candidates) == 1:
        return candidates[0], None
    m = re.search(r"#(\d+)", text or "")
    if m:
        wanted = int(m.group(1))
        for c in candidates:
            if c["id"] == wanted:
                return c, None
    return None, candidates


def bundle_choices(siblings) -> str:
    open_ones = [s for s in siblings if s["status"] == "open"]
    return "\n".join(
        f"• <b>#{s['id']}</b> {esc(s['card'])}"
        + (f" — {esc(s['price_or_want'])}" if s["price_or_want"] else "")
        for s in (open_ones or siblings)
    )


def looks_like_address(text: str) -> bool:
    """A post someone typed with their shipping details instead of DMing /address."""
    low = text.lower()
    if re.search(r"postal\s*(?:code)?\s*[:\-#]?\s*\d{4,}", low):
        return True  # a postal-code line is a strong signal
    hits = sum(lbl in low for lbl in ("address:", "unit no", "unit:", "postal", "contact:"))
    return hits >= 2


def parse_listing_fields(text: str):
    """Read a labelled template (Card:/Price:/Grade:/Details:).
    Returns (card, details, price_or_want) or None if it isn't templated."""
    fields = {}
    for raw in text.splitlines():
        m = _LABEL_LINE.match(raw.strip())
        if not m:
            continue
        label, value = m.group(1).strip().lower(), m.group(2).strip()
        for key, aliases in _FIELD_LABELS.items():
            if label in aliases and key not in fields:
                fields[key] = value
                break
    if not fields.get("card"):
        return None  # no recognisable card line -> fall back to plain parsing

    card = fields["card"][:80]
    price = fields.get("price", "").strip()
    if price and not re.search(r"[$]|sgd", price, re.I):
        # normalise a bare number to S$ so the cart/invoice can total it —
        # but only one that reads cleanly ("1 200" is left for the price check)
        num = re.search(AMOUNT, price, re.I)
        if num and read_amount(price, bare_ok=True) is not None:
            price = f"S${num.group(0)}"
    detail_bits = []
    if fields.get("grade"):
        detail_bits.append(f"Grade: {fields['grade']}")
    if fields.get("details"):
        detail_bits.append(fields["details"])
    details = " | ".join(detail_bits)[:200] or "see post"
    return card, details, price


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


def _cooldown_remaining(user_id: int, kind: str) -> str | None:
    """Time left (as 'Xh Ym') before the user may post this kind again, or None."""
    if db.get_setting("postlimit", "on") != "on":
        return None
    elapsed = db.seconds_since_last_post(user_id, kind)
    if elapsed is None or elapsed >= POST_COOLDOWN_SECONDS:
        return None
    left = int(POST_COOLDOWN_SECONDS - elapsed)
    return f"{left // 3600}h {left % 3600 // 60}m"


async def _group_command_cleanup(update: Update, context, kind: str):
    """A /sell-style command sent in the group: point to DM, then tidy both messages away."""
    user = update.effective_user
    await group_cleanup_note(
        update, context,
        f"👋 {mention(user.id, display_name(user))} — listings are created in DM to keep "
        f'this topic clean. Tap <a href="https://t.me/{context.bot.username}">'
        f"@{context.bot.username}</a>, press <b>Start</b>, then send /{kind} there.",
    )


async def _start_listing(update: Update, context, kind: str) -> int:
    if not member_listings_on():
        await dm_or_redirect(update, context, LISTINGS_CLOSED, parse_mode=ParseMode.HTML)
        return ConversationHandler.END
    if update.effective_chat.type != "private":
        await _group_command_cleanup(update, context, kind)
        return ConversationHandler.END
    if await require_setup(update) is None:
        return ConversationHandler.END
    if not await is_group_admin(context, update.effective_user.id):
        wait = _cooldown_remaining(update.effective_user.id, kind)
        if wait:
            await update.message.reply_text(
                f"⏳ You've already made a {KIND_LABELS[kind]} post in the last 24 hours — "
                f"you can post again in {wait}.\n\n"
                f"Tip: one post can hold up to {MAX_CARDS_PER_POST} cards, so bundle "
                f"everything together. Send /mylistings to manage your current listings."
            )
            return ConversationHandler.END
    context.user_data.clear()
    context.user_data["kind"] = kind
    context.user_data["items"] = []
    verb = {"sell": "selling", "trade": "trading away", "buy": "looking to buy"}[kind]
    await update.message.reply_text(
        f"What card are you {verb}?\n"
        f"Example: Charizard ex 199/165\n\n"
        f"You can add up to {MAX_CARDS_PER_POST} cards — they all go out as one post.\n"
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
        return await _item_done(update, context, None)
    await update.message.reply_text("Send a photo of the card, or /skip to post without one.")
    return PHOTO


async def got_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    photo_file_id = update.message.photo[-1].file_id
    return await _item_done(update, context, photo_file_id)


async def skip_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _item_done(update, context, None)


async def _item_done(update: Update, context, photo_file_id) -> int:
    """One card is complete — loop back for the next one, or post at the cap."""
    items = context.user_data.setdefault("items", [])
    items.append({
        "card": context.user_data.pop("card")[:80],
        "details": context.user_data.pop("details")[:150],
        "price_or_want": context.user_data.pop("price_or_want")[:80],
        "photo": photo_file_id,
    })
    if len(items) >= MAX_CARDS_PER_POST:
        await update.message.reply_text(
            f"That's {MAX_CARDS_PER_POST} cards — the max for one post. Posting now!"
        )
        return await _post_listing(update, context)
    await update.message.reply_text(
        f"Card added ✅ ({len(items)} in this post so far)\n"
        f"Send the next card's name to add another, or /done to post everything."
    )
    return CARD


async def done_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not context.user_data.get("items"):
        await update.message.reply_text("Add at least one card first 🙂 What card is it?")
        return CARD
    return await _post_listing(update, context)


async def _post_listing(update: Update, context) -> int:
    group_id = db.get_group_id()
    user = update.effective_user
    kind = context.user_data["kind"]
    items = context.user_data["items"]

    listings = [
        db.get_listing(
            db.add_listing(
                user.id, display_name(user), kind,
                it["card"], it["details"], it["price_or_want"], it["photo"],
            )
        )
        for it in items
    ]

    thread_kwargs = topic_kwargs(kind)

    if len(listings) == 1:
        text = listing_text(listings[0])
        if items[0]["photo"]:
            msg = await context.bot.send_photo(
                group_id, items[0]["photo"], caption=text, parse_mode=ParseMode.HTML,
                **thread_kwargs,
            )
        else:
            msg = await context.bot.send_message(
                group_id, text, parse_mode=ParseMode.HTML, **thread_kwargs
            )
    else:
        msg = await context.bot.send_message(
            group_id, bundle_text(listings), parse_mode=ParseMode.HTML, **thread_kwargs
        )
        photo_ids = [it["photo"] for it in items if it["photo"]]
        try:
            if len(photo_ids) == 1:
                await context.bot.send_photo(
                    group_id, photo_ids[0], reply_to_message_id=msg.message_id,
                    **thread_kwargs,
                )
            elif photo_ids:  # media groups take 2-10 items
                await context.bot.send_media_group(
                    group_id, [InputMediaPhoto(p) for p in photo_ids],
                    reply_to_message_id=msg.message_id, **thread_kwargs,
                )
        except Exception:
            pass  # the text post is the listing of record; photos are best-effort

    for listing in listings:
        db.set_listing_message(listing["id"], msg.message_id, source_message_id=msg.message_id)

    ids = ", ".join(f"#{l['id']}" for l in listings)
    plural = "s" if len(listings) > 1 else ""
    await update.message.reply_text(
        f"Posted to the group ✅ ({len(listings)} card{plural}: {ids})\n"
        f"When something's done, send /mylistings here to mark it closed."
    )
    context.user_data.clear()
    try:
        await wants.notify_matches(context, listings, msg.message_id)
    except Exception:
        pass  # alerts are best-effort; the listing is already posted
    return ConversationHandler.END


async def cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END


async def conv_interrupted(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Another command arrived mid-flow: drop the draft so it can't eat messages."""
    context.user_data.clear()
    await update.message.reply_text(
        "That command cancelled your listing draft 🙂 Send it again now to run it, "
        "or /sell, /trade, /buy to start a new listing."
    )
    return ConversationHandler.END


async def conv_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    try:
        await update.effective_message.reply_text(
            "⌛ Your listing draft timed out — send /sell, /trade or /buy to start again."
        )
    except Exception:
        pass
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
    kind = _topic_kind(msg.message_thread_id)
    if kind is None:
        return
    if posted_as_channel(msg, group_id):
        # a channel identity has no member behind it: no claims-only, no daily
        # limit, no rep, nothing to ban — so it doesn't get to trade here
        try:
            await msg.delete()
        except Exception:
            pass
        if update.edited_message is None:
            warn = await context.bot.send_message(
                group_id,
                "📢 Posts made <b>as a channel</b> are removed here — please post as "
                "yourself so buyers know who they're dealing with.",
                parse_mode=ParseMode.HTML, message_thread_id=msg.message_thread_id,
            )
            schedule_delete(context, warn)
        return
    if msg.from_user is None or (msg.from_user.is_bot and not is_anon_admin):
        return

    text = (msg.text or msg.caption or "").strip()
    # top-level topic posts "reply" to the topic root; anything else is a real reply
    is_reply = bool(
        msg.reply_to_message and msg.reply_to_message.message_id != msg.message_thread_id
    )

    # Telegram re-sends a message every time it's edited
    edited = update.edited_message is not None

    # "claim" replies in the claim-sales topic (from real members, not anonymous admins)
    if kind == "claimsales" and is_reply and not is_anon_admin and text.lower().startswith("claim"):
        if not edited:  # the original reply already won or lost — an edit never re-claims
            await _handle_claim(context, msg)
        return

    user_is_admin = is_anon_admin or await is_group_admin(context, msg.from_user.id)
    if user_is_admin and msg.media_group_id:
        # front + back: a "claim" reply to either photo should find the card
        db.note_album([msg.message_id], msg.media_group_id)

    # claims-only mode: members may ONLY reply "claim" (or "offer <amount>",
    # which the offers handler picks up next) in the claim-sales topic
    if kind == "claimsales" and not user_is_admin and db.get_setting("claimsonly", "on") == "on":
        # only a real offer on a real listing is exempt, otherwise "Offer 5"
        # replies to anything would be a way around claims-only mode
        if (
            is_reply and OFFER_TEXT_RE.match(text)
            and db.listings_by_message(msg.reply_to_message.message_id)
        ):
            return  # handled by offers.text_offer_message (handler group 3)
        try:
            await msg.delete()
        except Exception:
            pass  # needs delete permission
        return

    if edited:
        if not is_reply:
            await _apply_post_edit(context, msg, text, kind, is_anon_admin)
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

    # privacy guard: never republish someone's shipping details as a public listing
    if text and looks_like_address(text):
        warn = await msg.reply_text(
            "🔒 That looks like personal shipping details, so I did <b>not</b> post it "
            "publicly. To save your address privately, DM me and send /address.",
            parse_mode=ParseMode.HTML,
        )
        try:
            await msg.delete()
        except Exception:
            pass  # needs delete permission
        schedule_delete(context, warn, delay=120)
        return

    if not user_is_admin and not member_listings_on():
        return  # claim sales only: a member's post never becomes a listing

    # claim-sales listings are stored as kind 'sell'; the topic decides the behavior
    listing_kind = "sell" if kind == "claimsales" else kind

    # one post per day per member (admins exempt) — direct topic posts count too
    if not user_is_admin:
        wait = _cooldown_remaining(msg.from_user.id, listing_kind)
        if wait:
            warn = await msg.reply_text(
                f"⏳ {mention(msg.from_user.id, display_name(msg.from_user))} — one "
                f"{KIND_LABELS[listing_kind]} post per day, please. You can post again "
                f"in {wait}.\nTip: put all your cards in a single post!",
                parse_mode=ParseMode.HTML,
            )
            try:
                await msg.delete()
            except Exception:
                pass  # needs delete permission
            schedule_delete(context, warn)
            return

    parsed = parse_listing_fields(text) if text else None

    # enforce the Card/Price template for claim-sales stock so nothing lists
    # without a price (that price feeds the buyer's cart & invoice)
    if kind == "claimsales" and db.get_setting("claimtemplate", "on") == "on":
        if parsed is None or read_amount(parsed[2], bare_ok=True) is None:
            if parsed and parsed[2]:
                # a price is there but can't be read for certain — refusing it
                # beats guessing what a buyer should be charged
                need = (f"a price I can read — I couldn't make sense of "
                        f"«{esc(parsed[2][:40])}». Write it like <b>S$110</b>, "
                        f"<b>S$1200</b> or <b>S$1,200</b>")
            elif parsed:
                need = "a <b>Price</b> line (e.g. Price: S$110)"
            else:
                need = "the Card / Price template"
            warn = await msg.reply_text(
                f"⚠️ Claim-sales posts need {need}, so I didn't list this one.\n"
                f"Fix it and re-post — here's the format (or send /claimtemplate):\n\n"
                f"<pre>{esc(CLAIM_TEMPLATE)}</pre>",
                parse_mode=ParseMode.HTML,
            )
            try:
                await msg.delete()  # keep the topic clean; admin re-posts corrected
            except Exception:
                pass  # needs delete permission
            schedule_delete(context, warn, delay=180)
            return

    if parsed:
        card, details, price_or_want = parsed
    else:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        card = (lines[0] if lines else "(photo listing)")[:80]
        details = " ".join(lines[1:])[:200] if len(lines) > 1 else "see post"
        price_or_want = ""

    if is_anon_admin:
        seller_id, seller_name = group_id, "Admin Team"
    else:
        seller_id, seller_name = msg.from_user.id, display_name(msg.from_user)
    listing_id = db.add_listing(
        seller_id, seller_name, listing_kind, card, details, price_or_want, photo,
        source="member", source_message_id=msg.message_id,
        # only an admin's post is shop stock — a member's card sold in this
        # topic must not be paid for through the shop's PayNow account
        shop=1 if (kind == "claimsales" and user_is_admin) else 0,
    )
    hint = 'Reply "claim" to buy!' if kind == "claimsales" else "Reply or PM to deal!"
    text, keyboard = member_reply(context, db.get_listing(listing_id), saved_hint=hint)
    reply = await msg.reply_text(text, parse_mode=ParseMode.HTML, reply_markup=keyboard)
    db.set_listing_message(listing_id, reply.message_id)
    try:
        await wants.notify_matches(context, [db.get_listing(listing_id)], msg.message_id)
    except Exception:
        pass


async def _apply_post_edit(context, msg, text, kind, is_anon_admin):
    """A topic post that's already a listing was edited: the listing follows it.
    An edit only ever updates what's there — it never creates a listing, counts
    toward the daily limit, or gets the post deleted (that's how fixing a typo
    used to cost members their post, and admins a duplicate card)."""
    rows = [r for r in db.listings_by_message(msg.message_id)
            if r["source_message_id"] == msg.message_id]
    if len(rows) != 1 or not text:
        return  # never captured (chatter, rejected, bundle) — nothing to follow
    listing = rows[0]
    if looks_like_address(text):
        return  # never copy shipping details into a public listing

    parsed = parse_listing_fields(text)
    if kind == "claimsales" and db.get_setting("claimtemplate", "on") == "on":
        if parsed is None or read_amount(parsed[2], bare_ok=True) is None:
            return  # e.g. caption swapped for "SOLD" — keep the card's price as it was
    if parsed:
        card, details, price = parsed
    else:
        lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
        card = lines[0][:80]
        details = " ".join(lines[1:])[:200] if len(lines) > 1 else "see post"
        price = listing["price_or_want"]
    if (card, details, price) == (listing["card"], listing["details"],
                                  listing["price_or_want"]):
        return

    editor = db.get_group_id() if is_anon_admin else msg.from_user.id
    if await _may_edit(context, listing, editor, as_team=is_anon_admin):
        return  # sold, paid for, or claimed by a member — the listing stays put
    db.update_listing_fields(listing["id"], card=card, details=details,
                             price_or_want=price)
    listing = db.get_listing(listing["id"])
    await refresh_group_post(context, listing)
    await after_shop_edit(context, listing, "price")


async def claimtemplate_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gives admins a copy-paste template for claim-sales posts."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "The claim-sales template")
        return
    await dm_or_redirect(
        update, context,
        "🃏 <b>Claim-sales post template</b>\n\n"
        "1️⃣ Take a clear photo of the card / slab.\n"
        "2️⃣ Paste this as the photo's <b>caption</b> and fill it in:\n\n"
        f"<pre>{esc(CLAIM_TEMPLATE)}</pre>\n"
        "3️⃣ Post it in the Claim Sales topic — I'll auto-capture it as a numbered "
        "listing.\n\n"
        "<b>Example</b>\n"
        "<pre>Card: Pikachu V #5 25th Anniv\n"
        "Price: S$110\n"
        "Grade: PSA 10\n"
        "Details: 25th Anniv Golden Box</pre>\n"
        "💡 Keep a <b>$ amount</b> on the Price line so buyers' carts total "
        "automatically. Members buy by replying <b>Claim</b> or <b>Offer 90</b>.",
        parse_mode=ParseMode.HTML,
    )


def claim_instructions(user_id: int) -> str:
    """Exactly what a buyer must do (and fill in) after securing a card."""
    lines = ["📋 <b>What happens next — all in this chat:</b>"]
    if db.get_address(user_id) is None:
        lines.append(
            "1️⃣ Send /address with your shipping details in this format:\n"
            "<pre>Name:\nAddress:\nUnit No.:\nPostal:\nContact:</pre>"
        )
    else:
        lines.append(
            "1️⃣ /address — check your saved shipping details are still correct"
        )
    lines.append("2️⃣ /invoice — choose delivery, get your invoice + PayNow QR")
    lines.append("3️⃣ Pay, then send your payment screenshot here for approval")
    hours = claim_release_hours()
    if hours:
        lines.append(f"\n⏰ <b>Pay within {hours} hours</b> — a claim with no payment "
                     f"screenshot by then goes back on sale.")
    lines.append("\n🛒 /cart shows everything you've claimed · /cancelpay to pay later")
    return "\n".join(lines)


async def _handle_claim(context: ContextTypes.DEFAULT_TYPE, msg):
    listing, siblings = resolve_reply_listing(
        msg.reply_to_message.message_id, msg.text or msg.caption or ""
    )
    if siblings:  # multi-card post — don't guess which card they meant
        await msg.reply_text(
            "🃏 That post has several cards — reply <b>claim #12</b> with the "
            "number of the one you want:\n" + bundle_choices(siblings),
            parse_mode=ParseMode.HTML,
        )
        return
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

    dm_ok = await _send_claim_dm(context, listing, user)
    await msg.reply_text(
        _claimed_note(context, user, dm_ok), parse_mode=ParseMode.HTML,
        reply_markup=start_chat_markup(context, "cart"),
    )
    await edit_group_post_claimed(context, listing["id"])


async def _send_claim_dm(context, listing, user) -> bool:
    """The buyer's 'you claimed it' DM. False if they never started the bot."""
    price = listing["price_or_want"] or "see the post"
    try:
        await context.bot.send_message(
            user.id,
            f"🎉 <b>You claimed listing #{listing['id']}!</b>\n"
            f"🃏 <b>{esc(listing['card'])}</b>\n"
            f"📝 {esc(listing['details'])}\n"
            f"💵 Price: {esc(price)}\n"
            f"👤 Seller: {seller_html(listing)}\n\n"
            + claim_instructions(user.id),
            parse_mode=ParseMode.HTML,
        )
        return True
    except Exception:
        return False


def _claimed_note(context, user, dm_ok: bool) -> str:
    """The public '✅ Claimed by …' confirmation under the card."""
    claimer = mention(user.id, display_name(user))
    username = f" | @{user.username}" if user.username else ""
    if dm_ok:
        note = "📩 Cart &amp; payment details sent to your DM!"
    else:
        note = (
            f"Follow these steps to generate your invoice:\n"
            f"🔹 PM @{context.bot.username}\n"
            f"🔹 Send '/start' to our bot\n"
            f"🔹 Then send /invoice to pay"
        )
    return f"✅ <b>Claimed</b> by {claimer}{esc(username)}\nQty: x1\n\n{note}"


async def add_claim_buttons_job(context: ContextTypes.DEFAULT_TYPE):
    """Once per change to the buttons: redraw the claim-sale cards already in the
    topic, so they get the new ones too (last: the 📈 price links)."""
    if db.get_setting("price_links_added"):
        return
    for listing in db.shop_listings(500):
        if listing["message_id"] and is_claim_sale(listing):
            await refresh_group_post(context, listing)
            await asyncio.sleep(3)  # well under Telegram's per-group edit limit
    db.set_setting("price_links_added", "1")


async def claim_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """🛒 Claim under a claim-sale card: the same first-claim-wins as replying
    "claim", for members who can't (or don't want to) type in the group."""
    query = update.callback_query
    user = query.from_user
    listing = db.get_listing(int(query.data.split(":")[1]))
    if listing is None or not is_claim_sale(listing):
        await query.answer("This card isn't available.", show_alert=True)
        return
    if user.id == listing["user_id"]:
        await query.answer("That's your own listing 😄", show_alert=True)
        return
    if listing["status"] != "open" or not db.claim_listing(
        listing["id"], user.id, display_name(user)
    ):
        listing = db.get_listing(listing["id"])
        if listing["status"] == "claimed" and listing["claimed_by"] == user.id:
            # a double tap — telling the winner they lost would cost the sale
            await query.answer(f"✅ #{listing['id']} is already yours! Check my DM, or "
                               f"send /cart for the next steps.", show_alert=True)
            return
        await query.answer(
            f"Sorry — #{listing['id']} was just claimed by someone else."
            if listing["status"] == "claimed" else f"Sorry — #{listing['id']} is sold.",
            show_alert=True,
        )
        # no redraw here: the winning tap already did it, and in a rush of
        # taps every loser redrawing the same post would hit Telegram's limits
        return

    listing = db.get_listing(listing["id"])
    dm_ok = await _send_claim_dm(context, listing, user)
    if dm_ok:
        await query.answer(f"🛒 You claimed #{listing['id']}! Check my DM for the next "
                           f"steps.", show_alert=True)
    else:
        # opens their chat with me; pressing Start shows their cart
        await query.answer(url=start_link(context, "cart"))

    group_id = db.get_group_id()
    anchor = listing["source_message_id"] or listing["message_id"]
    if group_id:
        try:
            await context.bot.send_message(
                group_id, _claimed_note(context, user, dm_ok),
                parse_mode=ParseMode.HTML,
                reply_markup=start_chat_markup(context, "cart"),
                reply_parameters=ReplyParameters(
                    message_id=anchor, allow_sending_without_reply=True
                ) if anchor else None,
                **topic_kwargs("claimsales"),
            )
        except Exception:
            pass  # the claim itself stands; the DM / cart has everything they need
    await edit_group_post_claimed(context, listing["id"])


async def paydetails_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = db.claimed_by_user(update.effective_user.id)
    if not rows:
        await dm_or_redirect(update, context, "You have no pending claims.")
        return
    payment = db.get_setting("payment", "Contact the seller directly for payment details.")
    lines = [
        f"🃏 <b>#{r['id']}</b> {esc(r['card'])} — {esc(r['price_or_want'] or 'see post')} "
        f"(seller: {seller_html(r)})"
        for r in rows
    ]
    await dm_or_redirect(
        update, context,
        "<b>Your pending claims</b>\n" + "\n".join(lines) +
        f"\n\n💳 <b>Payment:</b> {esc(payment)}\n"
        f"After paying, send proof to the seller.",
        parse_mode=ParseMode.HTML,
    )


# ---------- browse / search / close ----------

async def listings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = db.open_listings()
    if not rows:
        await dm_or_redirect(update, context, "No open listings right now.")
        return
    body = "\n".join(listing_line(r) for r in rows)
    await dm_or_redirect(
        update, context,
        f"📋 <b>Latest open listings</b>\n{body}", parse_mode=ParseMode.HTML
    )


async def search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    term = " ".join(context.args) if context.args else ""
    if not term:
        await dm_or_redirect(update, context, "Usage: /search charizard")
        return
    rows = db.search_listings(term)
    if not rows:
        await dm_or_redirect(update, context, f'No open listings matching "{term}".')
        return
    body = "\n".join(listing_line(r) for r in rows)
    await dm_or_redirect(
        update, context,
        f"🔎 <b>Results for {esc(term)}</b>\n{body}", parse_mode=ParseMode.HTML
    )


async def mylistings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    rows = db.user_open_listings(user.id)
    if not rows:
        await dm_or_redirect(update, context, "You have no open listings.")
        return
    in_group = update.effective_chat.type != "private"
    try:
        for r in rows:
            buttons = [InlineKeyboardButton("✅ Mark as sold / closed",
                                            callback_data=f"close:{r['id']}")]
            if r["status"] == "open":
                buttons.insert(0, InlineKeyboardButton(
                    "✏️ Edit", callback_data=f"ledit:{r['id']}"))
            keyboard = InlineKeyboardMarkup([buttons])
            # in DM this replies in place; from a group it goes to the user's DM
            await context.bot.send_message(
                user.id, listing_line(r), parse_mode=ParseMode.HTML, reply_markup=keyboard
            )
        note = f"📬 {mention(user.id, display_name(user))} — sent your listings to DM!"
    except Exception:  # bots can't DM users who never pressed Start
        if not in_group:
            raise
        note = (
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username}, "
            f"press <b>Start</b>, then send /mylistings there."
        )
    if in_group:
        await group_cleanup_note(update, context, note)


async def edit_group_post_claimed(context, listing_id: int):
    """Stamps a bot-posted single listing 🔒 CLAIMED so browsers stop offering."""
    listing = db.get_listing(listing_id)
    group_id = db.get_group_id()
    if listing is None or not group_id or not listing["message_id"]:
        return
    if listing["source"] == "member" and listing["status"] == "claimed":
        await refresh_group_post(context, listing)  # hides the Claim/Offer buttons
        return
    if listing["source"] != "bot" or listing["status"] != "claimed":
        return
    if len(db.listings_by_group_message(listing["message_id"])) > 1:
        return  # multi-card posts re-render on close instead
    text, markup = shop_post(context, listing) if is_claim_sale(listing) else (
        "🔒 <b>CLAIMED</b> — pending payment\n" + listing_text(listing), None)
    try:
        if listing["photo_file_id"]:
            await context.bot.edit_message_caption(
                chat_id=group_id, message_id=listing["message_id"],
                caption=text, parse_mode=ParseMode.HTML, reply_markup=markup,
            )
        else:
            await context.bot.edit_message_text(
                text, chat_id=group_id, message_id=listing["message_id"],
                parse_mode=ParseMode.HTML, reply_markup=markup,
            )
    except Exception:
        pass  # post may be too old to edit


def _closed_markup(listing):
    """'I bought this' rep button — only where a buyer is still unknown."""
    if is_anon_listing(listing) or listing["claimed_by"]:
        return None
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🤝 I bought this", callback_data=f"dealbuy:{listing['id']}")
    ]])


async def _edit_group_post_done(context, listing, expired: bool = False):
    """Re-renders the group post after a listing closes (or expires)."""
    group_id = db.get_group_id()
    if not (group_id and listing["message_id"]):
        return
    tag = "⌛ <b>EXPIRED</b>" if expired else "✅ <b>CLOSED</b>"
    markup = None if expired else _closed_markup(listing)
    siblings = db.listings_by_group_message(listing["message_id"])
    try:
        if listing["source"] == "member":
            # our reply under the member's own post
            done = "⌛ <b>EXPIRED</b>" if expired else "✅ <b>SOLD / CLOSED</b>"
            await context.bot.edit_message_text(
                f"{done} — listing #{listing['id']} ({esc(listing['card'])})",
                chat_id=group_id, message_id=listing["message_id"],
                parse_mode=ParseMode.HTML, reply_markup=markup,
            )
        elif len(siblings) > 1:
            # multi-card post: re-render with this card struck through
            await context.bot.edit_message_text(
                bundle_text(siblings), chat_id=group_id,
                message_id=listing["message_id"], parse_mode=ParseMode.HTML,
            )
        elif listing["photo_file_id"]:
            await context.bot.edit_message_caption(
                chat_id=group_id, message_id=listing["message_id"],
                caption=f"{tag}\n" + listing_text(listing),
                parse_mode=ParseMode.HTML, reply_markup=markup,
            )
        else:
            await context.bot.edit_message_text(
                f"{tag}\n" + listing_text(listing),
                chat_id=group_id, message_id=listing["message_id"],
                parse_mode=ParseMode.HTML, reply_markup=markup,
            )
    except Exception:
        pass  # group post may be too old to edit; the DB is still correct


# ---------- member listing edits ----------

L_FIELDS = {
    "card": ("card", "Send the new card name:"),
    "details": ("details", "Send the new details (set / condition / language):"),
    "price": ("price_or_want", None),  # prompt depends on the listing kind
}


def listing_edit_keyboard(listing_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🃏 Card", callback_data=f"lfld:{listing_id}:card"),
         InlineKeyboardButton("📝 Details", callback_data=f"lfld:{listing_id}:details")],
        [InlineKeyboardButton("💵 Price", callback_data=f"lfld:{listing_id}:price"),
         InlineKeyboardButton("✅ Done", callback_data=f"lfld:{listing_id}:done")],
    ])


def listing_edit_summary(listing) -> str:
    _, label, _ = KIND_INFO[listing["kind"]]
    return (
        f"✏️ <b>Editing listing #{listing['id']}</b>\n"
        f"🃏 {esc(listing['card'])}\n"
        f"📝 {esc(listing['details'])}\n"
        f"💵 {label}: {esc(listing['price_or_want']) or '—'}\n\n"
        f"What do you want to change?"
    )


def is_claim_sale(listing) -> bool:
    """Shop stock in the claim-sales topic — the cards that get Claim/Offer buttons."""
    return is_shop_listing(listing) and listing["kind"] == "sell"


def price_link_rows(listing) -> list:
    """📈 what the card last sold for elsewhere — nothing if its name has no words."""
    ebay, snkr = pricelinks.ebay_sold_url(listing), pricelinks.snkrdunk_url(listing)
    if not (ebay and snkr):
        return []
    return [[InlineKeyboardButton("📈 eBay last sold", url=ebay),
             InlineKeyboardButton("📈 SNKRDUNK", url=snkr)]]


def shop_post(context, listing):
    """Text + buttons for a claim-sale card the bot posted itself (a scheduled
    sale), for its current state. The buttons sit on the card's own post."""
    text = listing_text(listing)
    if listing["status"] == "open":
        text += "\n\nTap <b>🛒 Claim</b> or reply <b>claim</b> — first claim wins!"
    elif listing["status"] == "claimed":
        who = esc((listing["claimed_by_name"] or "a member")[:64])
        text = f"🔒 <b>CLAIMED</b> by {who} — pending payment\n" + text
    return text, member_reply(context, listing)[1]


def member_reply(context, listing, saved_hint=None):
    """Text + buttons for the bot's reply under a topic post, for its current
    state. Claim-sale cards carry 🛒 Claim / 💰 Offer while open, so members
    can buy with a tap even when they can't type in the group."""
    lid = listing["id"]
    sold_button = [InlineKeyboardButton("✅ Mark as sold / closed",
                                        callback_data=f"close:{lid}")]
    if is_claim_sale(listing):
        price = esc(listing["price_or_want"]) or "price on the post"
        if listing["status"] == "open":
            text = (f"🃏 <b>#{lid} {esc(listing['card'])}</b> — {price}\n"
                    f"Tap <b>🛒 Claim</b> or reply <b>claim</b> — first claim wins!")
            rows = [[InlineKeyboardButton("🛒 Claim", callback_data=f"buy:{lid}"),
                     InlineKeyboardButton("💰 Make an offer",
                                          url=start_link(context, f"offer_{lid}"))],
                    *price_link_rows(listing), sold_button]
            return text, InlineKeyboardMarkup(rows)
        if listing["status"] == "claimed":
            who = esc(listing["claimed_by_name"] or "a member")
            return (f"🔒 <b>#{lid} {esc(listing['card'])}</b> — claimed by {who}, "
                    f"pending payment",
                    InlineKeyboardMarkup([*price_link_rows(listing), sold_button]))
        return (f"✅ <b>SOLD / CLOSED</b> — listing #{lid} ({esc(listing['card'])})",
                None)
    if saved_hint:
        return (f"📌 Saved as listing #{lid} — findable via /search and /listings. "
                f"{saved_hint}", InlineKeyboardMarkup([sold_button]))
    _, label, _ = KIND_INFO[listing["kind"]]
    price = f" — {label}: {esc(listing['price_or_want'])}" if listing["price_or_want"] else ""
    return (f"📌 Listing #{lid} (edited): <b>{esc(listing['card'])}</b>{price}\n"
            f"{esc(listing['details'])}", InlineKeyboardMarkup([sold_button]))


async def refresh_group_post(context, listing):
    """Re-renders whatever the bot posted for this listing after an edit."""
    group_id = db.get_group_id()
    if not (group_id and listing["message_id"]):
        return
    if listing["status"] == "claimed" and listing["source"] == "bot":
        # keep the 🔒 CLAIMED stamp rather than reverting it to an open listing
        await edit_group_post_claimed(context, listing["id"])
        return
    siblings = db.listings_by_group_message(listing["message_id"])
    try:
        if listing["source"] == "member":
            # the member's own post can't be edited by a bot; update our reply
            text, markup = member_reply(context, listing)
            await context.bot.edit_message_text(
                text, chat_id=group_id, message_id=listing["message_id"],
                parse_mode=ParseMode.HTML, reply_markup=markup,
            )
        elif len(siblings) > 1:
            await context.bot.edit_message_text(
                bundle_text(siblings), chat_id=group_id,
                message_id=listing["message_id"], parse_mode=ParseMode.HTML,
            )
        else:
            text, markup = (shop_post(context, listing) if is_claim_sale(listing)
                            else (listing_text(listing), None))
            if listing["photo_file_id"]:
                await context.bot.edit_message_caption(
                    chat_id=group_id, message_id=listing["message_id"],
                    caption=text, parse_mode=ParseMode.HTML, reply_markup=markup,
                )
            else:
                await context.bot.edit_message_text(
                    text, chat_id=group_id, message_id=listing["message_id"],
                    parse_mode=ParseMode.HTML, reply_markup=markup,
                )
    except Exception:
        pass  # post may be too old to edit; the DB is still correct


def is_shop_listing(listing) -> bool:
    """Claim-sales stock: the admin team's, not one member's."""
    return bool(listing["shop"]) or is_anon_listing(listing)


async def _may_edit(context, listing, user_id, as_team=False) -> str | None:
    """None if the user may edit, else the reason they can't. as_team: the
    edit comes from an anonymous admin, i.e. the admin team itself."""
    if listing is None:
        return "Listing not found."
    is_owner = listing["user_id"] == user_id
    # claim-sales stock belongs to the whole admin team, however it was posted
    is_shop_admin = is_shop_listing(listing) and (
        as_team or await is_group_admin(context, user_id)
    )
    if not is_owner and not is_shop_admin:
        return "That's not your listing."
    if listing["status"] in ("closed", "removed"):
        return f"Listing #{listing['id']} is already closed."
    if listing["status"] == "claimed":
        if not is_shop_admin:
            return (
                f"Listing #{listing['id']} is claimed and awaiting payment — editing "
                f"it now would change what the buyer owes. Ask an admin to /reopen "
                f"it first."
            )
        # admins may still fix shop stock after a claim, but not after it's paid
        if db.invoices_with_listing(listing["id"], ("paid",)):
            return (
                f"Listing #{listing['id']} has already been paid for. Editing it now "
                f"would change a settled order — sort it out with the buyer instead."
            )
    return None


async def after_shop_edit(context, listing, field: str):
    """A claimed shop item changed: keep the buyer and their invoice honest."""
    if listing["status"] != "claimed" or not is_shop_listing(listing):
        return
    buyer = listing["claimed_by"]
    if not buyer:
        return
    open_invoices = db.invoices_with_listing(listing["id"])
    for inv in open_invoices:
        db.set_invoice_status(inv["id"], "cancelled")
    price = listing["price_or_want"] or "see the post"
    note = (
        f"✏️ <b>An admin updated the card you claimed</b>\n"
        f"🃏 #{listing['id']} {esc(listing['card'])}\n"
        f"📝 {esc(listing['details'])}\n"
        f"💵 {esc(price)}\n"
    )
    if open_invoices:
        note += (
            f"\nYour previous invoice was cancelled because the details changed — "
            f"send /invoice again for an updated one."
        )
    else:
        note += "\nIt's still in your /cart — send /invoice when you're ready."
    try:
        await context.bot.send_message(buyer, note, parse_mode=ParseMode.HTML)
    except Exception:
        pass  # buyer never started the bot; the cart still reflects the change
    return len(open_invoices)


async def stock_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins: browse claim-sales stock and edit any of it."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "The claim-sales stock list")
        return
    rows = db.shop_listings()
    if not rows:
        await dm_or_redirect(
            update, context,
            "📦 No claim-sales stock is live right now. Post a card in the Claim "
            "Sales topic — /claimtemplate has the format.",
        )
        return
    if update.effective_chat.type != "private":
        user = update.effective_user
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — sent your stock list "
            f"({len(rows)} cards) to your DM.",
        )
    header = (
        f"📦 <b>Claim-sales stock</b> — {len(rows)} live\n"
        f"Tap ✏️ to fix a card name, price or details. The group post updates itself."
    )
    try:
        await context.bot.send_message(
            update.effective_user.id, header, parse_mode=ParseMode.HTML
        )
        for r in rows:
            price = esc(r["price_or_want"]) or "—"
            state = "🔒 claimed" if r["status"] == "claimed" else "🟢 open"
            await context.bot.send_message(
                update.effective_user.id,
                f"<b>#{r['id']}</b> {esc(r['card'])}\n"
                f"📝 {esc(r['details'])}\n💵 {price} · {state}",
                parse_mode=ParseMode.HTML,
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("✏️ Edit", callback_data=f"ledit:{r['id']}"),
                    InlineKeyboardButton("✅ Mark as sold",
                                         callback_data=f"close:{r['id']}"),
                ]]),
            )
    except Exception:
        await dm_or_redirect(
            update, context,
            f"⚠️ I couldn't DM you — tap @{context.bot.username} and press "
            f"<b>Start</b>, then try again.",
            parse_mode=ParseMode.HTML,
        )


async def editlisting_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_chat.type != "private":
        user = update.effective_user
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username} "
            f"and send /mylistings there to edit your listings.",
        )
        return ConversationHandler.END
    args = context.args or []
    if not args or not args[0].lstrip("#").isdigit():
        await update.message.reply_text(
            "Usage: /editlisting 12\nOr send /mylistings and tap ✏️ Edit."
        )
        return ConversationHandler.END
    listing = db.get_listing(int(args[0].lstrip("#")))
    reason = await _may_edit(context, listing, update.effective_user.id)
    if reason:
        await update.message.reply_text(reason)
        return ConversationHandler.END
    context.user_data.clear()
    context.user_data["ledit_id"] = listing["id"]
    await update.message.reply_text(
        listing_edit_summary(listing), parse_mode=ParseMode.HTML,
        reply_markup=listing_edit_keyboard(listing["id"]),
    )
    return L_CHOOSE


async def listing_edit_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """✏️ Edit tapped under /mylistings."""
    query = update.callback_query
    listing = db.get_listing(int(query.data.split(":")[1]))
    reason = await _may_edit(context, listing, query.from_user.id)
    if reason:
        await query.answer(reason, show_alert=True)
        return ConversationHandler.END
    await query.answer()
    context.user_data.clear()
    context.user_data["ledit_id"] = listing["id"]
    try:
        await query.edit_message_text(
            listing_edit_summary(listing), parse_mode=ParseMode.HTML,
            reply_markup=listing_edit_keyboard(listing["id"]),
        )
    except Exception:
        pass
    return L_CHOOSE


async def listing_field_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    _, listing_id, field = query.data.split(":")
    listing = db.get_listing(int(listing_id))
    reason = await _may_edit(context, listing, query.from_user.id)
    if reason:
        await query.answer(reason, show_alert=True)
        return ConversationHandler.END
    await query.answer()
    if field == "done":
        context.user_data.clear()
        try:
            await query.edit_message_text(
                f"Done ✅ Listing #{listing['id']} is up to date in the group."
            )
        except Exception:
            pass
        return ConversationHandler.END
    context.user_data["ledit_id"] = listing["id"]
    context.user_data["ledit_field"] = field
    prompt = L_FIELDS[field][1]
    if prompt is None:  # price prompt depends on sell / trade / buy
        _, label, _ = KIND_INFO[listing["kind"]]
        prompt = f"Send the new {label.lower()}:"
    try:
        await query.edit_message_text(prompt)
    except Exception:
        pass
    return L_VALUE


async def listing_edit_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    listing = db.get_listing(context.user_data.get("ledit_id", 0))
    field = context.user_data.get("ledit_field")
    reason = await _may_edit(context, listing, update.effective_user.id)
    if reason or field not in L_FIELDS:
        await update.message.reply_text(reason or "Send /mylistings to start again.")
        context.user_data.clear()
        return ConversationHandler.END

    column = L_FIELDS[field][0]
    limit = 80 if column != "details" else 150
    value = update.message.text.strip()[:limit]
    if column == "price_or_want" and is_claim_sale(listing):
        # this price is what the buyer's invoice charges, so it must be readable
        charged = read_amount(value, bare_ok=True)
        if charged is None:
            await update.message.reply_text(
                f"⚠️ I couldn't read «{value[:40]}» as a price, so nothing was "
                f"changed. Send it like S$110, S$1200 or S$1,200."
            )
            return L_VALUE
        if not re.search(r"[$]|sgd", value, re.I):
            value = f"S${value}"
    db.update_listing_fields(listing["id"], **{column: value})
    listing = db.get_listing(listing["id"])
    await refresh_group_post(context, listing)
    cancelled = await after_shop_edit(context, listing, field)
    note = "Updated ✅ — the group post now shows the new details."
    if listing["status"] == "claimed":
        note += "\n📩 The buyer has been told what changed."
        if cancelled:
            note += " Their unpaid invoice was cancelled so they re-run /invoice."
    await update.message.reply_text(
        note + "\n\n" + listing_edit_summary(listing),
        parse_mode=ParseMode.HTML, reply_markup=listing_edit_keyboard(listing["id"]),
    )
    return L_CHOOSE


async def listing_edit_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text("Done — send /mylistings anytime.")
    return ConversationHandler.END


async def close_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    listing_id = int(query.data.split(":")[1])
    listing = db.get_listing(listing_id)

    if listing is None:
        await query.answer("Listing not found.", show_alert=True)
        return
    is_owner = listing["user_id"] == query.from_user.id
    # claim-sales stock belongs to the whole admin team, however it was posted
    # (the same rule as editing it — /stock offers both buttons to every admin)
    if not is_owner and not (
        is_shop_listing(listing) and await is_group_admin(context, query.from_user.id)
    ):
        await query.answer("That's not your listing.", show_alert=True)
        return
    if listing["status"] == "closed":
        await query.answer("Already closed.")
        return

    db.close_listing(listing_id)
    await query.answer("Closed!")

    # reputation: a claimed listing closed by its seller = a confirmed deal
    rep.record_claimed_deal(listing)

    await _edit_group_post_done(context, listing)

    # If the button was clicked somewhere else (e.g. /mylistings in DM), update that too.
    group_id = db.get_group_id()
    if query.message and (
        query.message.chat_id != group_id or query.message.message_id != listing["message_id"]
    ):
        try:
            await query.edit_message_text(f"Listing #{listing_id} closed ✅")
        except Exception:
            pass


# ---------- listing auto-expiry ----------

def _expiry_days() -> int | None:
    val = db.get_setting("expiry_days", "14")
    if val == "off":
        return None
    try:
        return max(2, int(val))
    except ValueError:
        return 14


async def expiry_job(context: ContextTypes.DEFAULT_TYPE):
    """Runs every few hours: warn sellers a day ahead, then close stale listings."""
    days = _expiry_days()
    if days is None:
        return
    for listing in db.listings_needing_expiry_warning(days):
        db.mark_expire_warned(listing["id"])
        keyboard = InlineKeyboardMarkup([[
            InlineKeyboardButton("🔄 Keep it open", callback_data=f"renew:{listing['id']}"),
            InlineKeyboardButton("✅ Mark sold", callback_data=f"close:{listing['id']}"),
        ]])
        try:
            await context.bot.send_message(
                listing["user_id"],
                f"⌛ Your listing #{listing['id']} ({esc(listing['card'])}) has been "
                f"open {days - 1} days and auto-closes in about a day.\n"
                f"Still available?",
                parse_mode=ParseMode.HTML, reply_markup=keyboard,
            )
        except Exception:
            pass  # seller unreachable; the listing will simply expire
    for listing in db.listings_to_expire(days):
        db.close_listing(listing["id"])
        await _edit_group_post_done(context, listing, expired=True)
        try:
            await context.bot.send_message(
                listing["user_id"],
                f"⌛ Listing #{listing['id']} ({esc(listing['card'])}) expired after "
                f"{days} days and was closed. Still selling? Just post it again "
                f"with /sell.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


async def renew_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    listing_id = int(query.data.split(":")[1])
    listing = db.get_listing(listing_id)
    if listing is None or listing["user_id"] != query.from_user.id:
        await query.answer("That's not your listing.", show_alert=True)
        return
    if listing["status"] != "open":
        await query.answer("This listing is already closed.")
        return
    db.renew_listing(listing_id)
    days = _expiry_days() or 14
    await query.answer("Renewed!")
    try:
        await query.edit_message_text(
            f"🔄 Listing #{listing_id} ({esc(listing['card'])}) renewed for another "
            f"{days} days ✅",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


RETIRED_TOPIC_SETTINGS = ("topic_sell", "topic_buy", "topic_trade", "marketplace_topic",
                          "guide_msg_sell", "guide_msg_buy", "guide_msg_trade")


async def memberlistings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/memberlistings off — retire member WTS/WTB/trades: claim sales only."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Turning member listings on or off")
        return
    arg = context.args[0].lower() if context.args else ""
    if arg == "off":
        db.set_setting("memberlistings", "off")
        archived = db.archive_member_listings()
        for key in RETIRED_TOPIC_SETTINGS:  # those topics are being deleted
            db.set_setting(key, "")
        text = (
            "🃏 <b>Member listings retired</b> — claim sales only.\n\n"
            f"• {archived} open member listing(s) archived: out of /search, "
            f"/listings and the digest, pending offers on them withdrawn. "
            f"Nobody was messaged.\n"
            "• /sell, /buy and /trade now reply that member listings are closed.\n"
            "• The WTS / WTB / Trade topic assignments are cleared, so you can "
            "delete those topics.\n\n"
            "Undo anytime: /memberlistings on, then /settopic in new topics."
        )
    elif arg == "on":
        db.set_setting("memberlistings", "on")
        text = ("✅ Member listings are back on. Assign their topics with /settopic "
                "sell, /settopic buy and /settopic trade.")
    else:
        state = "on" if member_listings_on() else "off (claim sales only)"
        text = f"Member listings are {state}. Usage: /memberlistings on|off"
    await dm_or_redirect(update, context, text, parse_mode=ParseMode.HTML)


def register(application):
    application.add_handler(CommandHandler("memberlistings", memberlistings_cmd))
    conv = ConversationHandler(
        entry_points=[
            CommandHandler("sell", start_sell),
            CommandHandler("trade", start_trade),
            CommandHandler("buy", start_buy),
        ],
        states={
            CARD: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, got_card),
                CommandHandler("done", done_cmd),
            ],
            DETAILS: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_details)],
            PRICE_OR_WANT: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_price)],
            PHOTO: [
                MessageHandler(filters.PHOTO, got_photo),
                CommandHandler("skip", skip_photo),
            ],
            ConversationHandler.TIMEOUT: [MessageHandler(filters.ALL, conv_timeout)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel),
            # any other command ends the draft instead of silently eating messages
            MessageHandler(filters.COMMAND, conv_interrupted),
        ],
        conversation_timeout=15 * 60,
    )
    edit_conv = ConversationHandler(
        entry_points=[
            CallbackQueryHandler(listing_edit_start, pattern=r"^ledit:\d+$"),
            CommandHandler("editlisting", editlisting_cmd),
        ],
        states={
            L_CHOOSE: [CallbackQueryHandler(listing_field_callback, pattern=r"^lfld:\d+:")],
            L_VALUE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, listing_edit_value),
                CallbackQueryHandler(listing_field_callback, pattern=r"^lfld:\d+:"),
            ],
            ConversationHandler.TIMEOUT: [MessageHandler(filters.ALL, conv_timeout)],
        },
        fallbacks=[
            CommandHandler("cancel", listing_edit_cancel),
            MessageHandler(filters.COMMAND, listing_edit_cancel),
        ],
        conversation_timeout=15 * 60,
        # tapping ✏️ Edit on another card (e.g. down the /stock list) switches
        # to that card instead of doing nothing
        allow_reentry=True,
    )
    application.add_handler(conv)
    application.add_handler(edit_conv)
    application.add_handler(CommandHandler(["stock", "shoplistings"], stock_cmd))
    application.add_handler(CommandHandler("listings", listings_cmd))
    application.add_handler(CommandHandler(["claimtemplate", "template"], claimtemplate_cmd))
    application.add_handler(CommandHandler("search", search_cmd))
    application.add_handler(CommandHandler("mylistings", mylistings_cmd))
    application.add_handler(CommandHandler("paydetails", paydetails_cmd))
    application.add_handler(CallbackQueryHandler(close_callback, pattern=r"^close:\d+$"))
    application.add_handler(CallbackQueryHandler(claim_button, pattern=r"^buy:\d+$"))
    application.add_handler(CallbackQueryHandler(renew_callback, pattern=r"^renew:\d+$"))
    # group=2: runs alongside command handlers and the anti-link filter (group=1)
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & (filters.TEXT | filters.PHOTO) & ~filters.COMMAND,
            marketplace_message,
        ),
        group=2,
    )
