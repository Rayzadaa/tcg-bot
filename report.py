"""Member reports: /report sends scam / bait-listing reports to the admins by DM.

In the group, members reply to the offending post with /report <reason> — the
command is deleted right away so the reporter isn't exposed, and every admin
gets a DM with the details plus a forwarded copy of the reported message.
In DM, /report <details> works for anything that can't be replied to.
"""
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CommandHandler, ContextTypes

import db
from helpers import (
    display_name,
    esc,
    get_admin_ids,
    group_cleanup_note,
    mention,
)

REPORT_COOLDOWN_SECONDS = 10 * 60  # one report per member per 10 minutes


def _message_link(group_id: int, message_id: int) -> str | None:
    """Deep link to a supergroup message (t.me/c/<internal id>/<message id>)."""
    gid = str(group_id)
    if not gid.startswith("-100"):
        return None
    return f"https://t.me/c/{gid[4:]}/{message_id}"


async def _notify_admins(context, group_id, text, evidence_id) -> int:
    """DMs the report to every human admin. Returns how many were reached."""
    admin_ids = set(await get_admin_ids(context))
    owner = db.get_setting("owner_id")
    if owner:
        admin_ids.add(int(owner))
    delivered = 0
    for admin_id in admin_ids:
        try:
            await context.bot.send_message(admin_id, text, parse_mode=ParseMode.HTML)
            delivered += 1
        except Exception:
            continue  # this admin never started the bot
        if evidence_id and group_id:
            try:
                await context.bot.forward_message(admin_id, group_id, evidence_id)
            except Exception:
                pass  # reported message may already be deleted
    return delivered


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    user = update.effective_user
    group_id = db.get_group_id()
    in_group = update.effective_chat.type != "private"
    reason = " ".join(context.args) if context.args else ""

    # throttle to stop report spam
    elapsed = db.seconds_since_last_report(user.id)
    if elapsed is not None and elapsed < REPORT_COOLDOWN_SECONDS:
        wait = int((REPORT_COOLDOWN_SECONDS - elapsed) // 60) + 1
        text = f"⏳ You reported something recently — please wait ~{wait} min before reporting again."
        if in_group:
            await group_cleanup_note(update, context, text)
        else:
            await msg.reply_text(text)
        return

    target_id = target_name = None
    evidence_id = None

    if in_group:
        reply = msg.reply_to_message
        # top-level topic posts "reply" to the topic root; that's not a real reply
        if reply is None or reply.message_id == msg.message_thread_id:
            await group_cleanup_note(
                update, context,
                "🚨 To report a post, <b>reply to it</b> with /report &lt;reason&gt;. "
                "Reports go privately to the admins.",
            )
            return
        evidence_id = reply.message_id
        target = reply.from_user
        if target is not None:
            target_id, target_name = target.id, display_name(target)
            if target.is_bot:
                # bot-posted listings belong to the member who created them
                listing = db.find_listing_by_message(reply.message_id)
                if listing is not None and listing["user_id"] and listing["user_id"] > 0:
                    target_id, target_name = listing["user_id"], listing["user_name"]
    elif not reason:
        await msg.reply_text(
            "To report a scam or bait listing:\n"
            "• In the group, reply to the offending post with /report <reason> "
            "(your report goes privately to the admins), or\n"
            "• Describe it here: /report <who + what happened>"
        )
        return

    report_id = db.add_report(
        user.id, display_name(user), target_id, target_name, reason, evidence_id
    )

    if target_id:
        reported = mention(target_id, target_name)
    elif target_name:
        reported = esc(target_name)
    else:
        reported = "(described in reason)"
    lines = [
        f"🚨 <b>Report #{report_id}</b>",
        f"👤 <b>Reported:</b> {reported}",
        f"🧾 <b>Reason:</b> {esc(reason) if reason else '—'}",
        f"🙋 <b>Reporter:</b> {mention(user.id, display_name(user))}",
    ]
    if evidence_id and group_id:
        link = _message_link(group_id, evidence_id)
        if link:
            lines.append(f'🔗 <a href="{link}">Go to the reported post</a>')
    delivered = await _notify_admins(context, group_id, "\n".join(lines), evidence_id)

    if in_group:
        # keep the reporter anonymous in the group; confirm privately when possible
        try:
            await context.bot.send_message(
                user.id,
                f"✅ Report #{report_id} sent to {delivered} admin(s). "
                f"Thanks for keeping the group safe!",
            )
        except Exception:
            pass
        await group_cleanup_note(
            update, context, "🚨 Report received — the admins have been notified."
        )
    elif delivered:
        await msg.reply_text(
            f"✅ Report #{report_id} sent to {delivered} admin(s). "
            f"Thanks for keeping the group safe!"
        )
    else:
        await msg.reply_text(
            "⚠️ I couldn't reach any admin by DM right now, but your report "
            f"#{report_id} is logged — please also contact an admin directly."
        )


def register(application):
    application.add_handler(CommandHandler("report", report_cmd))
