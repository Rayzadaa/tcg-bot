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
import logging
import re
import time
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
    CONTEST_ENDED,
    admin_only_notice,
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    invite_contest_on,
    is_group_admin,
    local_time_label,
    mention,
    topic_kwargs,
)

MEDALS = ("🥇", "🥈", "🥉")

JOINED_STATUSES = ("member", "administrator", "creator", "restricted")
GONE_STATUSES = ("left", "kicked")

# personal links are named "inv<user_id>" when created, so ownership survives
# even if the link→owner table is lost (e.g. a database reset)
LINK_NAME_RE = re.compile(r"^inv(\d+)$")

LINK_ROTATE_COOLDOWN_SECONDS = 10 * 60  # between /mylink new rotations


def link_owner_id(invite_link) -> int | None:
    """Who a bot-created personal link belongs to: the stored mapping first,
    then the link's own name as a fallback."""
    if invite_link is None:
        return None
    owner = db.invite_link_owner(invite_link.invite_link)
    if owner is not None:
        return owner["user_id"]
    m = LINK_NAME_RE.match(invite_link.name or "")
    return int(m.group(1)) if m else None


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

    db.set_setting("last_chat_member_event", db.now_utc())
    logging.info(
        "chat_member: %s (%s) %s -> %s, link=%s",
        display_name(member), member.id, was, now,
        getattr(cmu.invite_link, "invite_link", None),
    )

    if was in GONE_STATUSES and now in JOINED_STATUSES:
        inviter = None
        if cmu.invite_link is not None:
            # personal links are created BY THE BOT, so Telegram reports the bot
            # as their creator — map the link back to the member who owns it
            owner_id = link_owner_id(cmu.invite_link)
            if owner_id is not None:
                stored = db.get_invite_link(owner_id)
                name = stored["user_name"] if stored else str(owner_id)
                inviter = types.SimpleNamespace(
                    id=owner_id, full_name=name, first_name=name, is_bot=False,
                )
            elif cmu.invite_link.creator and not cmu.invite_link.creator.is_bot:
                inviter = cmu.invite_link.creator   # a link a human made
        elif cmu.from_user is not None and cmu.from_user.id != member.id:
            inviter = cmu.from_user                 # added directly
        logging.info(
            "invite credit: %s -> inviter %s",
            member.id, getattr(inviter, "id", None),
        )
        # credits keep being recorded so a later season can pick them up, but
        # nobody is told about a contest that's been retired
        if _credit(member, inviter) and invite_contest_on():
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
    if not invite_contest_on():
        await dm_or_redirect(update, context, CONTEST_ENDED, parse_mode=ParseMode.HTML)
        return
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
    if wants_new and existing is not None:
        # rotating is legitimate, but each rotation creates a real invite link
        # on the group — don't let one member mint them in a loop
        age = db.seconds_since_link_created(user.id)
        if age is not None and age < LINK_ROTATE_COOLDOWN_SECONDS:
            wait = int((LINK_ROTATE_COOLDOWN_SECONDS - age) / 60) + 1
            await update.message.reply_text(
                f"⏳ You just refreshed your link. You can get a new one in about "
                f"{wait} minute(s) — here's your current one:\n\n{esc(existing['link'])}",
                parse_mode=ParseMode.HTML, disable_web_page_preview=True,
            )
            return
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
    if not invite_contest_on():
        await dm_or_redirect(update, context, CONTEST_ENDED, parse_mode=ParseMode.HTML)
        return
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
    if not invite_contest_on():
        await dm_or_redirect(update, context, CONTEST_ENDED, parse_mode=ParseMode.HTML)
        return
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
    if not invite_contest_on():
        await dm_or_redirect(update, context,
                             "The invite contest is retired — /invitecontest on to restart it.")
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
        await admin_only_notice(update, context, "Posting the leaderboard")
        return
    if not invite_contest_on():
        await dm_or_redirect(update, context,
                             "The invite contest is retired — /invitecontest on to restart it.")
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


async def creditinvite_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Reply to a member with /creditinvite [n] to credit invites the bot missed."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Crediting invites")
        return
    msg = update.effective_message
    reply = msg.reply_to_message
    if reply is None or reply.from_user is None or reply.from_user.is_bot:
        await msg.reply_text(
            "Reply to the inviter's message with /creditinvite [how many]\n"
            "Example: reply /creditinvite 2 to credit them with 2 invites."
        )
        return
    args = context.args or []
    count = int(args[0]) if args and args[0].isdigit() else 1
    count = max(1, min(count, 20))
    inviter = reply.from_user
    name = display_name(inviter)
    # synthetic negative ids keep the one-credit-per-person key intact while
    # marking these as manually granted rather than tracked joins
    added = 0
    for i in range(count):
        marker = -abs(int(time.time() * 1000) * 100 + i)
        if db.add_invite(marker, "manual credit", inviter.id, name):
            added += 1
    total = db.invite_count(inviter.id, season_start())
    logging.info("manual invite credit: +%d to %s (%s)", added, name, inviter.id)
    await msg.reply_text(
        f"✅ Credited {esc(name)} with {added} invite(s) — now on <b>{total}</b>.\n"
        f"Refresh the board with /postleaderboard.",
        parse_mode=ParseMode.HTML,
    )


async def invitecheck_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Diagnoses why invites might not be tracking."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "The invite diagnostics")
        return
    group_id = db.get_group_id()
    lines = ["🔧 <b>Invite tracking check</b>"]
    if group_id is None:
        await update.effective_message.reply_text(
            "The bot isn't linked to a group yet — run /setup in the group."
        )
        return

    # 1. is the bot an admin? Telegram only sends join events to admin bots
    try:
        me = await context.bot.get_chat_member(group_id, context.bot.id)
        is_admin = me.status == "administrator"
        can_invite = bool(getattr(me, "can_invite_users", False))
        lines.append(
            f"{'✅' if is_admin else '❌'} Bot is a group admin: {me.status}"
            + ("" if is_admin else "\n   → join events are ONLY sent to admin bots")
        )
        lines.append(
            f"{'✅' if can_invite else '❌'} Can invite via link: {can_invite}"
            + ("" if can_invite else "\n   → needed for /mylink")
        )
    except Exception as exc:
        lines.append(f"⚠️ Couldn't read my permissions: {esc(str(exc)[:80])}")

    # 2. have any join/leave events arrived since this build started?
    last = db.get_setting("last_chat_member_event")
    started = db.get_setting("bot_started_at")
    if last:
        lines.append(f"✅ Join/leave events seen: last at {local_time_label(last)}")
    elif started:
        lines.append(
            f"⏳ Join/leave events seen: none since the bot restarted "
            f"({local_time_label(started)})\n"
            f"   → this is normal if nobody has joined since then. Ask a friend "
            f"who is NOT in the group to join with your /mylink to test."
        )
    else:
        lines.append(
            "❌ Join/leave events seen: NEVER\n"
            "   → the bot must be a group admin to receive them"
        )

    # 3. links and credits
    with db.get_conn() as conn:
        links = conn.execute("SELECT COUNT(*) AS n FROM invite_links").fetchone()["n"]
        total = conn.execute("SELECT COUNT(*) AS n FROM invites").fetchone()["n"]
        joined = conn.execute(
            "SELECT COUNT(*) AS n FROM invites WHERE status = 'joined'"
        ).fetchone()["n"]
    lines.append(f"🔗 Personal links issued: {links}")
    lines.append(f"👥 Invites recorded: {total} ({joined} still counting)")
    start = season_start()
    if start:
        lines.append(f"📅 Season started: {local_time_label(start)} "
                     f"(earlier invites don't count)")
    lines.append(
        "\n<i>Note: someone already in the group can't be credited — a link only "
        "scores when a NEW member joins with it.</i>"
    )
    await update.effective_message.reply_text("\n".join(lines), parse_mode=ParseMode.HTML)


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
        f"Current season started: {local_time_label(start) if start else 'the beginning'}\n"
        f"Send /resetinvites confirm to start a new season and clear the leaderboard."
    )


async def invitecontest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/invitecontest off — retire the invite contest and its leaderboard topic."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Turning the invite contest on or off")
        return
    arg = context.args[0].lower() if context.args else ""
    if arg == "off":
        db.set_setting("invitecontest", "off")
        for key in ("topic_invites", "leaderboard_msg", "guide_msg_invites"):
            db.set_setting(key, "")  # that topic is being deleted
        text = (
            "🏁 <b>Invite contest retired.</b>\n\n"
            "• /mylink, /invites and /leaderboard now tell members the contest has ended.\n"
            "• Leaderboard and winner posts are off, and the leaderboard topic "
            "assignment is cleared, so you can delete that topic.\n"
            "• Joins through personal links are still recorded quietly.\n\n"
            "Restart anytime: /invitecontest on (and /resetinvites for a fresh season)."
        )
    elif arg == "on":
        db.set_setting("invitecontest", "on")
        text = ("✅ The invite contest is back on. Leaderboard posts go to the Giveaway "
                "topic unless you /settopic invites somewhere else.")
    else:
        state = "on" if invite_contest_on() else "retired"
        text = f"The invite contest is {state}. Usage: /invitecontest on|off"
    await dm_or_redirect(update, context, text, parse_mode=ParseMode.HTML)


def register(application):
    application.add_handler(CommandHandler("invitecontest", invitecontest_cmd))
    application.add_handler(CommandHandler(["mylink", "invitelink"], mylink_cmd))
    application.add_handler(CommandHandler("invites", invites_cmd))
    application.add_handler(CommandHandler(["leaderboard", "topinviters"], leaderboard_cmd))
    application.add_handler(CommandHandler("invitewinner", invitewinner_cmd))
    application.add_handler(CommandHandler("postleaderboard", postleaderboard_cmd))
    application.add_handler(CommandHandler("invitecheck", invitecheck_cmd))
    application.add_handler(CommandHandler("creditinvite", creditinvite_cmd))
    application.add_handler(CommandHandler("resetinvites", resetinvites_cmd))
    application.add_handler(
        ChatMemberHandler(track_chat_member, ChatMemberHandler.CHAT_MEMBER)
    )
    # group=5 so this runs alongside admin.py's welcome handler, not instead of it
    application.add_handler(
        MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, track_new_members),
        group=5,
    )
