"""Reputation & strikes.

Deals: closing a claimed listing records a confirmed deal automatically. For
other closed listings the group post gains an "🤝 I bought this" button — the
buyer taps it, the seller confirms by DM, and both sides earn reputation.
/rep shows a member's confirmed deals, open listings and strikes.

Strikes: admins reply /strike <reason> to a member's message. 2 strikes mute
for a week, 3 ban — announced publicly so the record is visible.
"""
from datetime import datetime, timedelta

from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

import config
import db
from helpers import (
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    mention,
)

MUTE_AT, BAN_AT = 2, 3
MUTE_DAYS = 7


# ---------- /rep ----------

async def rep_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    target_id, target_name = update.effective_user.id, display_name(update.effective_user)
    reply = msg.reply_to_message
    if reply is not None and reply.from_user is not None:
        if reply.from_user.is_bot:
            # bot-posted listings belong to the member who created them
            listing = db.find_listing_by_message(reply.message_id)
            if listing is not None and listing["user_id"] and listing["user_id"] > 0:
                target_id, target_name = listing["user_id"], listing["user_name"]
        else:
            target_id, target_name = reply.from_user.id, display_name(reply.from_user)

    deals = db.confirmed_deals_count(target_id)
    open_listings = len(db.user_open_listings(target_id))
    strikes = db.strikes_count(target_id)
    badge = "🌟 " if deals >= 10 else ""
    await dm_or_redirect(
        update, context,
        f"🤝 <b>Reputation — {badge}{esc(target_name)}</b>\n"
        f"✅ Confirmed deals: {deals}\n"
        f"🃏 Open / claimed listings: {open_listings}\n"
        f"⚠️ Strikes: {strikes}/{BAN_AT}",
        parse_mode=ParseMode.HTML,
    )


# ---------- deal confirmation ----------

async def buyer_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """A member tapped '🤝 I bought this' under a closed listing."""
    query = update.callback_query
    listing_id = int(query.data.split(":")[1])
    listing = db.get_listing(listing_id)
    if listing is None:
        await query.answer("Listing not found.", show_alert=True)
        return
    buyer = query.from_user
    if buyer.id == listing["user_id"]:
        await query.answer("That's your own listing 😄", show_alert=True)
        return
    for deal in db.deals_for_listing(listing_id):
        if deal["status"] == "confirmed":
            await query.answer("This deal is already recorded.")
            return
        if deal["buyer_id"] == buyer.id:
            await query.answer("Waiting for the seller to confirm — hang tight!")
            return

    deal_id = db.add_deal(
        listing_id, listing["user_id"], listing["user_name"],
        buyer.id, display_name(buyer),
    )
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Yes, they bought it", callback_data=f"dealok:{deal_id}:yes"),
        InlineKeyboardButton("❌ No", callback_data=f"dealok:{deal_id}:no"),
    ]])
    try:
        await context.bot.send_message(
            listing["user_id"],
            f"🤝 {mention(buyer.id, display_name(buyer))} says they bought your "
            f"listing #{listing_id} ({esc(listing['card'])}). Confirm the deal?\n"
            f"Confirmed deals build both of your reputations (/rep).",
            parse_mode=ParseMode.HTML, reply_markup=keyboard,
        )
    except Exception:  # seller never started the bot
        db.set_deal_status(deal_id, "rejected")
        await query.answer(
            "I couldn't reach the seller by DM — ask them to press Start on me, "
            "then tap this again.", show_alert=True,
        )
        return
    await query.answer("Asked the seller to confirm — thanks!")


async def seller_confirm_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, deal_id, answer = query.data.split(":")
    deal = db.get_deal(int(deal_id))
    if deal is None or query.from_user.id != deal["seller_id"]:
        await query.answer("This isn't yours to confirm 🙂", show_alert=True)
        return
    if not db.set_deal_status(deal["id"], "confirmed" if answer == "yes" else "rejected"):
        await query.answer("Already handled.")
        return
    if answer == "yes":
        await query.answer("Deal recorded 🤝")
        try:
            await query.edit_message_text(
                f"🤝 Deal recorded with {esc(deal['buyer_name'])} — "
                f"listing #{deal['listing_id']}. Rep +1 for both!",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
        try:
            await context.bot.send_message(
                deal["buyer_id"],
                f"🎉 {esc(deal['seller_name'])} confirmed your deal on listing "
                f"#{deal['listing_id']} — rep +1! Check yours with /rep.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    else:
        await query.answer("Okay, not recorded.")
        try:
            await query.edit_message_text("Okay — the deal was not recorded.")
        except Exception:
            pass


def record_claimed_deal(listing):
    """A claimed listing was closed by its seller: both sides acted, auto-confirm."""
    if listing["claimed_by"] and listing["user_id"] and listing["user_id"] > 0:
        db.add_deal(
            listing["id"], listing["user_id"], listing["user_name"],
            listing["claimed_by"], listing["claimed_by_name"] or "buyer",
            status="confirmed",
        )


# ---------- strikes ----------

async def _resolve_target(msg):
    """The struck member: the author of the replied-to message (or its listing's seller)."""
    reply = msg.reply_to_message
    if reply is None or reply.message_id == msg.message_thread_id or reply.from_user is None:
        return None, None
    target = reply.from_user
    if target.is_bot:
        listing = db.find_listing_by_message(reply.message_id)
        if listing is not None and listing["user_id"] and listing["user_id"] > 0:
            return listing["user_id"], listing["user_name"]
        return None, None
    return target.id, display_name(target)


async def strike_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    admin = update.effective_user
    if not await is_group_admin(context, admin.id):
        if update.effective_chat.type == "private":
            await msg.reply_text("Only group admins can issue strikes.")
        else:
            await group_cleanup_note(update, context, "Only group admins can issue strikes.")
        return
    if update.effective_chat.type == "private":
        await msg.reply_text(
            "Use /strike in the group, as a reply to the member's message:\n"
            "/strike <reason>"
        )
        return
    target_id, target_name = await _resolve_target(msg)
    if target_id is None:
        await group_cleanup_note(
            update, context,
            "To issue a strike, <b>reply to the member's message</b> with /strike &lt;reason&gt;.",
        )
        return
    if await is_group_admin(context, target_id):
        await group_cleanup_note(update, context, "You can't strike an admin 🙂")
        return

    reason = " ".join(context.args) if context.args else ""
    count = db.add_strike(target_id, target_name, reason, admin.id, display_name(admin))

    group_id = update.effective_chat.id
    consequence = ""
    if count >= BAN_AT:
        try:
            await context.bot.ban_chat_member(group_id, target_id)
            consequence = "🚫 Banned from the group."
        except Exception:
            consequence = "🚫 3 strikes — an admin should remove them (I lack ban rights)."
    elif count == MUTE_AT:
        try:
            await context.bot.restrict_chat_member(
                group_id, target_id,
                permissions=ChatPermissions(can_send_messages=False),
                until_date=datetime.now(config.TZ) + timedelta(days=MUTE_DAYS),
            )
            consequence = f"🔇 Muted for {MUTE_DAYS} days."
        except Exception:
            consequence = "🔇 2 strikes — mute failed (I lack restrict rights)."

    text = (f"⚠️ {mention(target_id, target_name)} received a strike "
            f"({min(count, BAN_AT)}/{BAN_AT})")
    if reason:
        text += f": {esc(reason)}"
    if consequence:
        text += f"\n{consequence}"
    # deliberately NOT self-deleting: the strike announcement is the public record
    thread = {"message_thread_id": msg.message_thread_id} if msg.message_thread_id else {}
    await context.bot.send_message(group_id, text, parse_mode=ParseMode.HTML, **thread)
    try:
        await msg.delete()
    except Exception:
        pass


async def unstrike_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if not await is_group_admin(context, update.effective_user.id):
        return
    if update.effective_chat.type == "private":
        await msg.reply_text("Use /unstrike in the group, as a reply to the member's message.")
        return
    target_id, target_name = await _resolve_target(msg)
    if target_id is None:
        await group_cleanup_note(
            update, context, "Reply to the member's message with /unstrike."
        )
        return
    count = db.remove_last_strike(target_id)
    if count is None:
        await group_cleanup_note(update, context, f"{esc(target_name)} has no strikes.")
        return
    if count < MUTE_AT:
        try:  # lift an active mute when they drop below the threshold
            await context.bot.restrict_chat_member(
                update.effective_chat.id, target_id,
                permissions=ChatPermissions.all_permissions(),
            )
        except Exception:
            pass
    await group_cleanup_note(
        update, context,
        f"✅ Strike removed — {mention(target_id, target_name)} is now at "
        f"{count}/{BAN_AT}.",
    )


def register(application):
    application.add_handler(CommandHandler("rep", rep_cmd))
    application.add_handler(CommandHandler("strike", strike_cmd))
    application.add_handler(CommandHandler("unstrike", unstrike_cmd))
    application.add_handler(CallbackQueryHandler(buyer_callback, pattern=r"^dealbuy:\d+$"))
    application.add_handler(
        CallbackQueryHandler(seller_confirm_callback, pattern=r"^dealok:\d+:(yes|no)$")
    )
