"""Invite contest: tracks who brought each new member and ranks the top inviters.

Credit is given when someone is added directly to the group, or when they join
through an invite link the bot can see (it must be a group admin for that).
Each person can only ever be credited once, and if they leave the group the
credit stops counting — so add-and-remove farming doesn't work.

Members ask the bot for a personal invite link with /mylink; because the bot
creates those links, Telegram reports the bot as their creator, so each link is
mapped back to its owner in the invite_links table.

Members: /mylink (personal link) · /invites (score & rank) · /leaderboard
Admins:  /invitewinner [n] (announce the top n in the group as prize winners)
         /resetinvites (start a fresh contest season)
"""
import types

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import (
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db
from helpers import (
    admin_only_notice,
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    mention,
    topic_kwargs,
)

MEDALS = ("🥇", "🥈", "🥉")

JOINED_STATUSES = ("member", "administrator", "creator", "restricted")
GONE_STATUSES = ("left", "kicked")


def season_start():
    return db.get_setting("invite_season_start")


def _credit(invitee, inviter) -> bool:
    if inviter is None or invitee is None:
        return False
    if invitee.is_bot or inviter.is_bot or inviter.id == invitee.id:
        return False
    return db.add_invite(
        invitee.id, display_name(invitee), inviter.id, display_name(inviter)
    )


async def track_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Someone was added to the group by tapping 'Add members'."""
    group_id = db.get_group_id()
    if group_id is None or update.effective_chat.id != group_id:
        return
    adder = update.effective_message.from_user
    for member in update.effective_message.new_chat_members:
        # joining via a public link shows the member as their own 'adder'
        if adder is None or adder.id == member.id:
            continue
        _credit(member, adder)


async def track_chat_member(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Join/leave events — catches invite-link joins and departures."""
    cmu = update.chat_member
    group_id = db.get_group_id()
    if cmu is None or group_id is None or cmu.chat.id != group_id:
        return
    was = cmu.old_chat_member.status
    now = cmu.new_chat_member.status
    member = cmu.new_chat_member.user

    if was in GONE_STATUSES and now in JOINED_STATUSES:
        inviter = None
        if cmu.invite_link is not None:
            # personal links are created BY THE BOT, so Telegram reports the bot
            # as their creator — map the link back to the member who owns it
            owner = db.invite_link_owner(cmu.invite_link.invite_link)
            if owner is not None:
                inviter = types.SimpleNamespace(
                    id=owner["user_id"], full_name=owner["user_name"],
                    first_name=owner["user_name"], is_bot=False,
                )
            else:
                inviter = cmu.invite_link.creator   # a link a human made
        elif cmu.from_user is not None and cmu.from_user.id != member.id:
            inviter = cmu.from_user                 # added directly
        if _credit(member, inviter):
            try:
                await context.bot.send_message(
                    inviter.id,
                    f"🎉 {esc(display_name(member))} joined through your invite — "
                    f"that's <b>{db.invite_count(inviter.id, season_start())}</b> "
                    f"so far! See /leaderboard.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass  # inviter never started the bot
    elif was in JOINED_STATUSES and now in GONE_STATUSES:
        db.set_invite_status(member.id, "left")


# ---------- personal invite links ----------

async def mylink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Gives the member their own invite link; joins through it score for them."""
    user = update.effective_user
    if update.effective_chat.type != "private":
        # a personal link must never be posted publicly — anyone could reuse it
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username} "
            f"and send /mylink there to get your personal invite link.",
        )
        return
    group_id = db.get_group_id()
    if group_id is None:
        await update.message.reply_text("The bot isn't linked to a group yet.")
        return

    wants_new = bool(context.args) and context.args[0].lower() in ("new", "reset")
    existing = db.get_invite_link(user.id)
    if existing is not None and not wants_new:
        link = existing["link"]
    else:
        try:
            created = await context.bot.create_chat_invite_link(
                group_id, name=f"inv{user.id}"[:32], creates_join_request=False,
            )
        except Exception:
            await update.message.reply_text(
                "⚠️ I couldn't create your link — an admin needs to give me the "
                "<b>Invite users via link</b> permission in the group. Please let "
                "them know and try again after that.",
                parse_mode=ParseMode.HTML,
            )
            return
        link = created.invite_link
        db.save_invite_link(user.id, display_name(user), link)

    count = db.invite_count(user.id, season_start())
    await update.message.reply_text(
        f"🔗 <b>Your personal invite link</b>\n\n{esc(link)}\n\n"
        f"Share it with friends — everyone who joins through it counts as "
        f"<b>your</b> invite.\n"
        f"👥 Score so far: <b>{count}</b> · see /invites and /leaderboard.\n\n"
        f"<i>Keep it to yourself — send /mylink new if you ever want a fresh one.</i>",
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


# ---------- member commands ----------

async def invites_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    start = season_start()
    count = db.invite_count(user.id, start)
    rank = db.invite_rank(user.id, start)
    if not count:
        await dm_or_redirect(
            update, context,
            "🤝 You haven't invited anyone yet.\n"
            "Invite friends to the group — the top inviters win prizes! "
            "Check /leaderboard.",
        )
        return
    place = f"#{rank}" if rank else "—"
    await dm_or_redirect(
        update, context,
        f"🤝 <b>Your invites</b>\n"
        f"👥 Members you brought: <b>{count}</b>\n"
        f"🏆 Leaderboard position: <b>{place}</b>\n\n"
        f"Only members who stay in the group count. See /leaderboard.",
        parse_mode=ParseMode.HTML,
    )


async def leaderboard_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = db.invite_leaderboard(10, season_start())
    if not rows:
        await dm_or_redirect(
            update, context,
            "🏆 No invites recorded yet — be the first to bring a friend in!",
        )
        return
    lines = []
    for i, r in enumerate(rows):
        badge = MEDALS[i] if i < len(MEDALS) else f"{i + 1}."
        lines.append(f"{badge} {esc(r['inviter_name'])} — <b>{r['n']}</b>")
    await dm_or_redirect(
        update, context,
        "🏆 <b>Top inviters</b>\n" + "\n".join(lines) +
        "\n\nSend /invites to see your own score.",
        parse_mode=ParseMode.HTML,
    )


# ---------- admin commands ----------

async def invitewinner_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Announces the current top inviter(s) in the group as prize winners."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Announcing contest winners")
        return
    group_id = db.get_group_id()
    if group_id is None:
        await update.effective_message.reply_text("The bot isn't linked to a group yet.")
        return
    args = context.args or []
    top_n = int(args[0]) if args and args[0].isdigit() else 1
    prize = " ".join(args[1:]) if args and args[0].isdigit() else " ".join(args)

    rows = db.invite_leaderboard(max(1, min(top_n, 10)), season_start())
    if not rows:
        await update.effective_message.reply_text("No invites recorded yet.")
        return
    lines = [
        f"{MEDALS[i] if i < len(MEDALS) else f'{i + 1}.'} "
        f"{mention(r['inviter_id'], r['inviter_name'])} — <b>{r['n']}</b> invites"
        for i, r in enumerate(rows)
    ]
    text = "🎉 <b>INVITE CONTEST RESULTS</b>\n\n" + "\n".join(lines)
    if prize:
        text += f"\n\n🎁 Prize: {esc(prize)}"
    text += "\n\nCongratulations — an admin will be in touch! 🙌"
    await context.bot.send_message(
        group_id, text, parse_mode=ParseMode.HTML, **topic_kwargs("invites")
    )
    await update.effective_message.reply_text("Winners announced in the group ✅")


def leaderboard_post_text() -> str:
    rows = db.invite_leaderboard(10, season_start())
    if not rows:
        body = "No invites yet — be the first! DM me /mylink to get your link."
    else:
        body = "\n".join(
            f"{MEDALS[i] if i < len(MEDALS) else f'{i + 1}.'} "
            f"{esc(r['inviter_name'])} — <b>{r['n']}</b>"
            for i, r in enumerate(rows)
        )
    return (
        "🏆 <b>INVITE LEADERBOARD</b>\n\n" + body +
        "\n\n🔗 DM me <b>/mylink</b> for your personal invite link.\n"
        "📊 /invites shows your own score.\n"
        "<i>Updated whenever an admin refreshes it.</i>"
    )


async def postleaderboard_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Posts the leaderboard in the invites topic, then edits it in place."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Resetting the invite season")
        return
    group_id = db.get_group_id()
    if group_id is None:
        await update.effective_message.reply_text("The bot isn't linked to a group yet.")
        return
    text = leaderboard_post_text()
    existing = db.get_setting("leaderboard_msg")
    if existing:
        try:
            await context.bot.edit_message_text(
                text, chat_id=group_id, message_id=int(existing),
                parse_mode=ParseMode.HTML,
            )
            await update.effective_message.reply_text(
                "🏆 Leaderboard refreshed in place ✅"
            )
            return
        except Exception as exc:
            if "not modified" in str(exc).lower():
                await update.effective_message.reply_text("🏆 Leaderboard already current ✅")
                return
            # deleted or too old — post a fresh one below

    msg = await context.bot.send_message(
        group_id, text, parse_mode=ParseMode.HTML, **topic_kwargs("invites")
    )
    db.set_setting("leaderboard_msg", msg.message_id)
    try:
        await context.bot.pin_chat_message(group_id, msg.message_id, disable_notification=True)
    except Exception:
        pass  # pinning needs admin rights
    await update.effective_message.reply_text(
        "🏆 Leaderboard posted & pinned ✅ Run /postleaderboard again anytime to "
        "refresh it — it edits the same message instead of posting a new one."
    )


async def resetinvites_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Starts a new contest season; past invites stay in the database."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Posting the leaderboard")
        return
    arg = (context.args[0].lower() if context.args else "")
    if arg == "confirm":
        db.set_setting("invite_season_start", db.now_utc())
        await update.effective_message.reply_text(
            "🔄 New invite season started — the leaderboard is back to zero. "
            "(Past invites are kept, just not counted.)"
        )
        return
    start = season_start()
    await update.effective_message.reply_text(
        f"Current season started: {start or 'the beginning'}\n"
        f"Send /resetinvites confirm to start a new season and clear the leaderboard."
    )


def register(application):
    application.add_handler(CommandHandler(["mylink", "invitelink"], mylink_cmd))
    application.add_handler(CommandHandler("invites", invites_cmd))
    application.add_handler(CommandHandler(["leaderboard", "topinviters"], leaderboard_cmd))
    application.add_handler(CommandHandler("invitewinner", invitewinner_cmd))
    application.add_handler(CommandHandler("postleaderboard", postleaderboard_cmd))
    application.add_handler(CommandHandler("resetinvites", resetinvites_cmd))
    application.add_handler(
        ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER)
    )
    # group=5 so this runs alongside admin.py's welcome handler, not instead of it
    application.add_handler(
        MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, track_new_members),
        group=5,
    )
