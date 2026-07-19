"""Events: /newevent flow (admins), RSVP buttons, reminders, /events list."""
from datetime import datetime, timedelta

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

import config
import db
from helpers import (
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    mention,
    require_setup,
    topic_kwargs,
)

TITLE, WHEN, LOCATION, DESCRIPTION = range(4)

RSVP_BUTTONS = [
    ("✅ Going", "going"),
    ("🤔 Maybe", "maybe"),
    ("❌ Can't", "no"),
]


DATE_FORMATS = (
    "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%d/%m/%y %H:%M", "%d/%m %H:%M",
    "%Y-%m-%d %I:%M%p", "%d/%m/%Y %I:%M%p", "%d/%m/%y %I:%M%p", "%d/%m %I:%M%p",
    "%d/%m %I%p",
)


def parse_when(text: str) -> datetime | None:
    t = " ".join(text.strip().lower().replace(".", ":").split())
    for fmt in DATE_FORMATS:
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        if dt.year == 1900:  # a year-less format: assume this year, or next if passed
            now = datetime.now(config.TZ)
            when = dt.replace(year=now.year, tzinfo=config.TZ)
            if when <= now:
                when = when.replace(year=now.year + 1)
            return when
        return dt.replace(tzinfo=config.TZ)
    return None


def event_dt(event) -> datetime:
    return datetime.strptime(event["event_time"], "%Y-%m-%d %H:%M").replace(tzinfo=config.TZ)


def rsvp_keyboard(event_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=f"rsvp:{event_id}:{code}")
          for label, code in RSVP_BUTTONS]]
    )


def event_text(event) -> str:
    when = event_dt(event).strftime("%a %d %b %Y, %I:%M %p")
    lines = [
        f"📅 <b>{esc(event['title'])}</b>  (event #{event['id']})",
        f"🕒 {when}",
        f"📍 {esc(event['location'])}",
    ]
    if event["description"]:
        lines.append(esc(event["description"]))

    rsvps = db.get_rsvps(event["id"])
    going = [r["user_name"] for r in rsvps if r["answer"] == "going"]
    maybe = [r["user_name"] for r in rsvps if r["answer"] == "maybe"]
    lines.append("")
    lines.append(f"✅ Going ({len(going)}): {esc(', '.join(going)) or '—'}")
    lines.append(f"🤔 Maybe ({len(maybe)}): {esc(', '.join(maybe)) or '—'}")
    return "\n".join(lines)


# ---------- create event conversation ----------

async def newevent(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_chat.type != "private":
        user = update.effective_user
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — let's build the event in DM: "
            f"tap @{context.bot.username} and send /newevent there.",
        )
        return ConversationHandler.END
    if await require_setup(update) is None:
        return ConversationHandler.END
    if not await is_group_admin(context, update.effective_user.id):
        await update.message.reply_text("Only group admins can create events.")
        return ConversationHandler.END
    context.user_data.clear()
    await update.message.reply_text(
        "What's the event called?\nExample: Friday Night Locals\n\n(/cancel to stop)"
    )
    return TITLE


async def got_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["title"] = update.message.text.strip()
    await update.message.reply_text(
        "When is it?\nExamples: 2026-07-24 19:30 · 24/7/2026 19:30 · 24/7 7:30pm"
    )
    return WHEN


async def got_when(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    when = parse_when(update.message.text)
    if when is None:
        await update.message.reply_text(
            "I couldn't read that date 😅 Try one of these:\n"
            "2026-07-24 19:30 · 24/7/2026 19:30 · 24/7 7:30pm"
        )
        return WHEN
    if when <= datetime.now(config.TZ):
        await update.message.reply_text("That time is in the past — try again.")
        return WHEN
    context.user_data["when"] = when.strftime("%Y-%m-%d %H:%M")
    await update.message.reply_text("Where is it?\nExample: GameHub Cafe, SS15 Subang")
    return LOCATION


async def got_location(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["location"] = update.message.text.strip()
    await update.message.reply_text(
        "Any extra details? (entry fee, format, prizes...)\nOr /skip."
    )
    return DESCRIPTION


async def got_description(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _post_event(update, context, update.message.text.strip())


async def skip_description(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    return await _post_event(update, context, None)


async def _post_event(update: Update, context, description) -> int:
    group_id = db.get_group_id()
    event_id = db.add_event(
        context.user_data["title"],
        context.user_data["when"],
        context.user_data["location"],
        description,
        update.effective_user.id,
    )
    event = db.get_event(event_id)
    msg = await context.bot.send_message(
        group_id, event_text(event), parse_mode=ParseMode.HTML,
        reply_markup=rsvp_keyboard(event_id), **topic_kwargs("events"),
    )
    db.set_event_message(event_id, msg.message_id)
    try:
        await context.bot.pin_chat_message(group_id, msg.message_id, disable_notification=True)
    except Exception:
        pass  # pinning needs admin rights; fine without

    schedule_reminders(context.application, event)
    await update.message.reply_text(f"Event #{event_id} posted to the group ✅")
    context.user_data.clear()
    return ConversationHandler.END


async def cancel_conv(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END


async def conv_interrupted(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    """Another command arrived mid-flow: drop the draft so it can't eat messages."""
    context.user_data.clear()
    await update.message.reply_text(
        "That command cancelled the event draft 🙂 Send it again now to run it, "
        "or /newevent to restart."
    )
    return ConversationHandler.END


async def conv_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    try:
        await update.effective_message.reply_text(
            "⌛ Event creation timed out — send /newevent to start again."
        )
    except Exception:
        pass
    return ConversationHandler.END


# ---------- RSVP ----------

async def rsvp_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, event_id, answer = query.data.split(":")
    event_id = int(event_id)
    event = db.get_event(event_id)
    if event is None or event["status"] != "active":
        await query.answer("This event is no longer active.")
        return

    db.set_rsvp(event_id, query.from_user.id, display_name(query.from_user), answer)
    label = {"going": "You're going! ✅", "maybe": "Marked as maybe 🤔", "no": "Noted ❌"}[answer]
    await query.answer(label)

    event = db.get_event(event_id)
    try:
        await query.edit_message_text(
            event_text(event), parse_mode=ParseMode.HTML,
            reply_markup=rsvp_keyboard(event_id),
        )
    except Exception:
        pass  # text unchanged (same button pressed twice)


# ---------- list / cancel ----------

async def events_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    now = datetime.now(config.TZ)
    upcoming = [e for e in db.active_events() if event_dt(e) >= now]
    if not upcoming:
        await dm_or_redirect(update, context, "No upcoming events.")
        return
    lines = []
    for e in upcoming:
        going = sum(1 for r in db.get_rsvps(e["id"]) if r["answer"] == "going")
        when = event_dt(e).strftime("%a %d %b, %I:%M %p")
        lines.append(f"📅 <b>#{e['id']} {esc(e['title'])}</b> — {when} @ {esc(e['location'])} "
                     f"({going} going)")
    await dm_or_redirect(
        update, context,
        "<b>Upcoming events</b>\n" + "\n".join(lines), parse_mode=ParseMode.HTML
    )


async def cancelevent_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await update.message.reply_text("Only group admins can cancel events.")
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /cancelevent 3  (see /events for numbers)")
        return
    event_id = int(context.args[0])
    event = db.get_event(event_id)
    if event is None or event["status"] != "active":
        await update.message.reply_text(f"No active event #{event_id}.")
        return

    db.cancel_event(event_id)
    for job in context.application.job_queue.jobs():
        if job.name and job.name.startswith(f"event_{event_id}_"):
            job.schedule_removal()

    group_id = db.get_group_id()
    if group_id:
        await context.bot.send_message(
            group_id,
            f"❌ <b>Event cancelled:</b> {esc(event['title'])} "
            f"({event_dt(event).strftime('%a %d %b, %I:%M %p')})",
            parse_mode=ParseMode.HTML, **topic_kwargs("events"),
        )
    await update.message.reply_text(f"Event #{event_id} cancelled.")


# ---------- reminders ----------

async def _reminder_job(context: ContextTypes.DEFAULT_TYPE):
    event_id, label = context.job.data
    event = db.get_event(event_id)
    group_id = db.get_group_id()
    if event is None or event["status"] != "active" or group_id is None:
        return
    going = sum(1 for r in db.get_rsvps(event_id) if r["answer"] == "going")
    await context.bot.send_message(
        group_id,
        f"⏰ <b>Reminder:</b> {esc(event['title'])} is {label}!\n"
        f"🕒 {event_dt(event).strftime('%a %d %b, %I:%M %p')}\n"
        f"📍 {esc(event['location'])}\n"
        f"✅ {going} going so far — see the pinned post to RSVP.",
        parse_mode=ParseMode.HTML, **topic_kwargs("events"),
    )


def schedule_reminders(application, event):
    when = event_dt(event)
    now = datetime.now(config.TZ)
    for delta, label in ((timedelta(hours=24), "tomorrow"), (timedelta(hours=2), "in 2 hours")):
        fire_at = when - delta
        if fire_at > now:
            application.job_queue.run_once(
                _reminder_job, when=fire_at,
                data=(event["id"], label),
                name=f"event_{event['id']}_{int(delta.total_seconds())}",
            )


def reschedule_all(application):
    """Called on startup so reminders survive bot restarts."""
    for event in db.active_events():
        schedule_reminders(application, event)


def register(application):
    conv = ConversationHandler(
        entry_points=[CommandHandler("newevent", newevent)],
        states={
            TITLE: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_title)],
            WHEN: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_when)],
            LOCATION: [MessageHandler(filters.TEXT & ~filters.COMMAND, got_location)],
            DESCRIPTION: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, got_description),
                CommandHandler("skip", skip_description),
            ],
            ConversationHandler.TIMEOUT: [MessageHandler(filters.ALL, conv_timeout)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_conv),
            # any other command ends the draft instead of silently eating messages
            MessageHandler(filters.COMMAND, conv_interrupted),
        ],
        conversation_timeout=15 * 60,
    )
    application.add_handler(conv)
    application.add_handler(CommandHandler("events", events_cmd))
    application.add_handler(CommandHandler("cancelevent", cancelevent_cmd))
    application.add_handler(CallbackQueryHandler(rsvp_callback, pattern=r"^rsvp:\d+:(going|maybe|no)$"))
