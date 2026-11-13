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
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config
import db
from helpers import (
    admin_only_notice,
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    local_time_label,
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
    # the same conditions the button is drawn under (trading._closed_markup) —
    # button data can be sent without the button, so they're checked again here
    if (listing["status"] != "closed" or listing["claimed_by"]
            or not listing["user_id"] or listing["user_id"] < 0):
        await query.answer("There's no finished sale to confirm here.", show_alert=True)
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
        await admin_only_notice(update, context, "Issuing strikes")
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


# ---------- bans ----------

async def _delete_listing_posts(context, listing) -> int:
    """Removes the group messages for one listing: the bot's post and, for a
    member's direct topic post, their original too."""
    group_id = db.get_group_id()
    if not group_id:
        return 0
    gone = 0
    for message_id in {listing["message_id"], listing["source_message_id"]}:
        if not message_id:
            continue
        try:
            await context.bot.delete_message(group_id, message_id)
            gone += 1
        except Exception:
            pass  # too old to delete, already gone, or no delete rights
    return gone


async def ban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Bans a member and takes every post of theirs down."""
    msg = update.effective_message
    admin = update.effective_user
    if not await is_group_admin(context, admin.id):
        await admin_only_notice(update, context, "Banning members")
        return

    target_id, target_name = await _resolve_target(msg)
    args = context.args or []
    if target_id is None and args and args[0].lstrip("-").isdigit():
        target_id = int(args[0])
        target_name = str(target_id)
        args = args[1:]
    if target_id is None:
        await dm_or_redirect(
            update, context,
            "To ban someone, <b>reply to their message</b> with /ban &lt;reason&gt; — "
            "or use /ban &lt;user id&gt; &lt;reason&gt; (reply /id to any of their "
            "messages to get it).\n\n"
            "It removes every listing of theirs, cancels their unpaid invoices and "
            "deletes their messages from the group.",
            parse_mode=ParseMode.HTML,
        )
        return
    if target_id <= 0 or target_id == context.bot.id:
        # a channel/group id (negative) or me — neither is a member to ban
        await dm_or_redirect(
            update, context,
            f"<code>{target_id}</code> isn't a member id. Reply to the person's "
            f"message with /ban &lt;reason&gt; instead.",
            parse_mode=ParseMode.HTML,
        )
        return
    if await is_group_admin(context, target_id):
        await dm_or_redirect(update, context, "You can't ban an admin 🙂")
        return
    reason = " ".join(args).strip()

    # 1. take their listings out of the group, then out of search
    listings = db.user_listings_all(target_id)
    deleted_posts = 0
    for listing in listings:
        deleted_posts += await _delete_listing_posts(context, listing)
    held = [r["id"] for r in db.claimed_by_user(target_id)]
    counts = db.purge_member_data(target_id)
    import trading  # local import: trading imports rep
    for listing_id in held:  # released claims get their Claim/Offer buttons back
        released = db.get_listing(listing_id)
        if released is not None and released["status"] == "open":
            await trading.refresh_group_post(context, released)

    # 2. remove them from the group, revoking their own messages with them
    group_id = db.get_group_id()
    banned_ok = False
    if group_id:
        try:
            await context.bot.ban_chat_member(
                group_id, target_id, revoke_messages=True
            )
            banned_ok = True
        except Exception:
            pass  # bot lacks ban rights, or they already left
    db.add_ban(target_id, target_name, reason, admin.id, display_name(admin),
               removed=counts["listings"])

    summary = (
        f"🚫 <b>Banned</b> {esc(target_name)}"
        + (f" — {esc(reason)}" if reason else "")
        + f"\n\n🗑 {counts['listings']} listing(s) removed"
        f" · {deleted_posts} group post(s) deleted\n"
        f"🧾 {counts['invoices']} unpaid invoice(s) cancelled\n"
        f"💰 {counts['offers']} pending offer(s) withdrawn\n"
        f"🔁 {counts['claims']} claim(s) released back on sale\n"
        f"🤝 {counts['invites']} invite credit(s) voided"
    )
    if counts["address"]:
        summary += "\n🏠 Their saved shipping address was deleted"
    elif counts["address_kept"]:
        summary += ("\n🏠 Their shipping address is kept for now — a paid order "
                    "still has to be posted")
    if counts["paid_kept"]:
        summary += (
            f"\n\n💵 {counts['paid_kept']} card(s) they had already <b>paid</b> for "
            f"are still held for them — decide whether to post or refund "
            f"(/orders), then /reopen if you want them back on sale."
        )
    if not banned_ok:
        summary += ("\n\n⚠️ I couldn't remove them from the group — give me the "
                    "<b>Ban users</b> permission, then re-run this.")
    summary += "\n\nThey can no longer use me. Undo with /unban " + str(target_id)
    await dm_or_redirect(update, context, summary, parse_mode=ParseMode.HTML)

    if group_id and banned_ok:
        try:
            await context.bot.send_message(
                group_id,
                f"🚫 <b>{esc(target_name)} has been banned</b>"
                + (f" — {esc(reason)}" if reason else "")
                + "\nTheir listings have been removed.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass


async def unban_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Unbanning members")
        return
    args = context.args or []
    target_id, _ = await _resolve_target(update.effective_message)
    if target_id is None and args and args[0].lstrip("-").isdigit():
        target_id = int(args[0])
    if target_id is None:
        await dm_or_redirect(update, context, "Usage: /unban <user id> (see /banned)")
        return
    if not db.remove_ban(target_id):
        await dm_or_redirect(update, context, f"{target_id} isn't banned.")
        return
    group_id = db.get_group_id()
    if group_id:
        try:
            await context.bot.unban_chat_member(group_id, target_id, only_if_banned=True)
        except Exception:
            pass
    await dm_or_redirect(
        update, context,
        f"✅ Unbanned {target_id} — they can rejoin and use me again.\n"
        f"<i>Their removed listings stay removed; they can post fresh ones.</i>",
        parse_mode=ParseMode.HTML,
    )


async def banned_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "The ban list")
        return
    rows = db.banned_list()
    if not rows:
        await dm_or_redirect(update, context, "🚫 Nobody is banned.")
        return
    lines = [
        f"• <code>{r['user_id']}</code> {esc(r['user_name'])}"
        + (f" — {esc(r['reason'])}" if r["reason"] else "")
        + f"  <i>({local_time_label(r['created_at'])})</i>"
        for r in rows
    ]
    await dm_or_redirect(
        update, context,
        f"🚫 <b>Banned members ({len(rows)})</b>\n" + "\n".join(lines) +
        "\n\nUndo with /unban &lt;user id&gt;.",
        parse_mode=ParseMode.HTML,
    )


def _id_card(uid, name, username=None) -> str:
    lines = [f"👤 <b>{esc(name)}</b>" + (f" (@{esc(username)})" if username else ""),
             f"🆔 <code>{uid}</code>"]
    if db.is_banned(uid):
        lines.append("🚫 Already banned — /unban " + str(uid) + " to reverse")
    else:
        strikes = db.strikes_count(uid)
        if strikes:
            lines.append(f"⚠️ {strikes}/{BAN_AT} strike(s)")
        lines.append(f"\nTo ban: <code>/ban {uid} reason</code>")
    return "\n".join(lines)


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins: reply to any message to get its sender's Telegram ID, by DM only."""
    msg = update.effective_message
    user = update.effective_user
    if not await is_group_admin(context, user.id):
        await admin_only_notice(update, context, "Looking up member IDs")
        return

    reply = msg.reply_to_message
    if reply is None or reply.message_id == msg.message_thread_id:
        await dm_or_redirect(
            update, context,
            "<b>Reply to someone's message</b> with /id and I'll DM you their ID — "
            "it works even if they've since left the group.\n\n"
            f"Your own ID: <code>{user.id}</code>",
            parse_mode=ParseMode.HTML,
        )
        return

    cards = []
    if reply.sender_chat is not None:
        # anonymous admin or a channel — there is no personal account behind it
        cards.append(f"📢 That was posted as <b>{esc(reply.sender_chat.title or 'a channel')}</b> "
                     f"(<code>{reply.sender_chat.id}</code>), not by a member account, "
                     f"so there's no one to ban.")
    else:
        target_id, target_name = await _resolve_target(msg)
        if target_id is None:
            cards.append("🤖 That's one of my own posts with no member behind it.")
        else:
            username = None
            if reply.from_user is not None and reply.from_user.id == target_id:
                username = reply.from_user.username
            cards.append(_id_card(target_id, target_name, username))

    # a forward's original author, when their privacy settings allow it
    origin = getattr(reply, "forward_origin", None)
    original = getattr(origin, "sender_user", None) if origin is not None else None
    if original is not None and not original.is_bot:
        cards.append("↪️ <b>Originally sent by</b>\n"
                     + _id_card(original.id, display_name(original), original.username))
    elif origin is not None and getattr(origin, "sender_user_name", None):
        cards.append(f"↪️ Forwarded from {esc(origin.sender_user_name)} — they hide "
                     f"their account on forwards, so Telegram doesn't share their ID.")

    await dm_or_redirect(update, context, "\n\n".join(cards), parse_mode=ParseMode.HTML)


async def block_banned(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Registered first: a banned member gets no further handling anywhere."""
    user = update.effective_user
    if user is not None and db.is_banned(user.id):
        raise ApplicationHandlerStop


async def block_banned_taps(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Buttons need blocking too — old posts stay tappable in their client, so
    without this a banned member could still join giveaways, RSVP or farm rep."""
    user = update.effective_user
    if user is not None and db.is_banned(user.id):
        try:
            await update.callback_query.answer(
                "You can no longer use this bot.", show_alert=True
            )
        except Exception:
            pass
        raise ApplicationHandlerStop


def register(application):
    # group=-1: runs before everything, so a banned member is simply ignored
    application.add_handler(
        MessageHandler(filters.ALL, block_banned), group=-1
    )
    application.add_handler(CallbackQueryHandler(block_banned_taps), group=-1)
    application.add_handler(CommandHandler("ban", ban_cmd))
    application.add_handler(CommandHandler("unban", unban_cmd))
    application.add_handler(CommandHandler("banned", banned_cmd))
    application.add_handler(CommandHandler("id", id_cmd))
    application.add_handler(CommandHandler("rep", rep_cmd))
    application.add_handler(CommandHandler("strike", strike_cmd))
    application.add_handler(CommandHandler("unstrike", unstrike_cmd))
    application.add_handler(CallbackQueryHandler(buyer_callback, pattern=r"^dealbuy:\d+$"))
    application.add_handler(
        CallbackQueryHandler(seller_confirm_callback, pattern=r"^dealok:\d+:(yes|no)$")
    )
