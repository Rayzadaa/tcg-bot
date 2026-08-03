"""Invite contest: tracks who brought each new member and ranks the top inviters.

Credit is given when someone is added directly to the group, or when they join
through an invite link the bot can see (it must be a group admin for that).
Each person can only ever be credited once, and if they leave the group the
credit stops counting — so add-and-remove farming doesn't work.

Members: /invites (your score & rank) · /leaderboard (top 10)
Admins:  /invitewinner [n] (announce the top n in the group as prize winners)
         /resetinvites (start a fresh contest season)
"""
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
from helpers import display_name, dm_or_redirect, esc, is_group_admin, mention, topic_kwargs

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
        if cmu.invite_link is not None:          # joined through someone's link
            inviter = cmu.invite_link.creator
        elif cmu.from_user is not None and cmu.from_user.id != member.id:
            inviter = cmu.from_user              # added directly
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
        await update.effective_message.reply_text("Admins only.")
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
        group_id, text, parse_mode=ParseMode.HTML, **topic_kwargs("giveaway")
    )
    await update.effective_message.reply_text("Winners announced in the group ✅")


async def resetinvites_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Starts a new contest season; past invites stay in the database."""
    if not await is_group_admin(context, update.effective_user.id):
        await update.effective_message.reply_text("Admins only.")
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
    application.add_handler(CommandHandler("invites", invites_cmd))
    application.add_handler(CommandHandler(["leaderboard", "topinviters"], leaderboard_cmd))
    application.add_handler(CommandHandler("invitewinner", invitewinner_cmd))
    application.add_handler(CommandHandler("resetinvites", resetinvites_cmd))
    application.add_handler(
        ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER)
    )
    # group=5 so this runs alongside admin.py's welcome handler, not instead of it
    application.add_handler(
        MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, track_new_members),
        group=5,
    )
