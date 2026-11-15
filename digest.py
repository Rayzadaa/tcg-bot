"""Weekly digest: every Sunday 10:00 the bot posts a summary of the week's
listings, upcoming events and active giveaways. /digest on|off|now (admins)."""
from datetime import datetime

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CommandHandler, ContextTypes

import config
import db
import events
from helpers import admin_only_notice, esc, is_group_admin, topic_kwargs
from trading import listing_line


async def post_digest(context) -> bool:
    group_id = db.get_group_id()
    if not group_id:
        return False
    new = db.listings_since(7)
    newest_open = [l for l in new if l["status"] == "open"][:5]
    now = datetime.now(config.TZ)
    upcoming = [e for e in db.active_events() if events.event_dt(e) >= now]
    giveaways = db.active_giveaways()

    lines = ["📣 <b>Weekly digest</b>"]
    lines.append(f"\n🆕 <b>{len(new)}</b> new listings this week"
                 + (" — latest still open:" if newest_open else ""))
    lines.extend(listing_line(l) for l in newest_open)
    if upcoming:
        lines.append("\n📅 <b>Upcoming events</b> — RSVP on the pinned posts!")
        lines.extend(
            f"#{e['id']} {esc(e['title'])} — {events.when_html(e)}" for e in upcoming[:5]
        )
    if giveaways:
        lines.append("\n🎁 <b>Active giveaways:</b> "
                     + ", ".join(esc(g["prize"]) for g in giveaways))
    lines.append("\n💡 DM me: /search &lt;card&gt; to browse · /want &lt;card&gt; for alerts")
    await context.bot.send_message(
        group_id, "\n".join(lines), parse_mode=ParseMode.HTML, **topic_kwargs("digest")
    )
    return True


async def digest_job(context: ContextTypes.DEFAULT_TYPE):
    """Runs daily at 10:00; only posts on Sundays (avoids PTB weekday-numbering traps)."""
    if db.get_setting("digest", "on") != "on":
        return
    if datetime.now(config.TZ).weekday() != 6:  # Python: Monday=0 … Sunday=6
        return
    await post_digest(context)


async def digest_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "The weekly digest")
        return
    arg = context.args[0].lower() if context.args else ""
    if arg == "now":
        if await post_digest(context):
            await update.effective_message.reply_text("Digest posted ✅")
        else:
            await update.effective_message.reply_text("The bot isn't linked to a group yet.")
        return
    if arg in ("on", "off"):
        db.set_setting("digest", arg)
        await update.effective_message.reply_text(f"Weekly digest turned {arg} ✅")
        return
    current = db.get_setting("digest", "on")
    await update.effective_message.reply_text(
        f"Weekly digest is {current} (posts Sundays 10:00).\n"
        f"Usage: /digest on|off|now"
    )


def register(application):
    application.add_handler(CommandHandler("digest", digest_cmd))
