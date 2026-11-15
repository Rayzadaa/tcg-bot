"""Events: /newevent flow (admins), RSVP buttons, reminders, /events list."""
import asyncio
import re
from datetime import datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import BadRequest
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
    admin_only_notice,
    display_name,
    dm_or_redirect,
    esc,
    group_cleanup_note,
    is_group_admin,
    mention,
    require_setup,
    topic_kwargs,
)

TITLE, WHEN, LOCATION, DESCRIPTION, EDIT_CHOOSE, EDIT_VALUE = range(6)

RSVP_BUTTONS = [
    ("✅ Going", "going"),
    ("🤔 Maybe", "maybe"),
    ("❌ Can't", "no"),
]


_DATE_PARTS = (
    "%Y-%m-%d", "%d/%m/%Y", "%d/%m/%y", "%d/%m",
    "%d %b %Y", "%d %B %Y", "%d %b", "%d %B", "%b %d", "%B %d",
)
TIME_ONLY_FORMATS = ("%H:%M", "%I:%M%p", "%I%p")
DATE_FORMATS = tuple(f"{d} {t}" for d in _DATE_PARTS for t in TIME_ONLY_FORMATS)

WEEKDAYS = {
    "mon": 0, "monday": 0, "tue": 1, "tues": 1, "tuesday": 1,
    "wed": 2, "wednesday": 2, "thu": 3, "thur": 3, "thurs": 3, "thursday": 3,
    "fri": 4, "friday": 4, "sat": 5, "saturday": 5, "sun": 6, "sunday": 6,
}


def _clean(text: str) -> str:
    return " ".join(text.strip().lower().replace(".", ":").replace(",", " ").split())


def _parse_time(text: str) -> datetime | None:
    for fmt in TIME_ONLY_FORMATS:
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def parse_when(text: str) -> datetime | None:
    t = _clean(text)
    now = datetime.now(config.TZ)

    # relative day words: today, tomorrow/tmr, weekday names, "next <weekday>"
    word, _, rest = t.partition(" ")
    force_next = False
    if word == "next" and rest:
        word, _, rest = rest.partition(" ")
        force_next = True
    day, is_weekday = None, False
    if word == "today":
        day = now
    elif word in ("tomorrow", "tmr", "tmrw"):
        day = now + timedelta(days=1)
    elif word in WEEKDAYS:
        ahead = (WEEKDAYS[word] - now.weekday()) % 7
        if force_next and ahead == 0:
            ahead = 7
        day, is_weekday = now + timedelta(days=ahead), True
    if day is not None:
        tm = _parse_time(rest) if rest else None
        if tm is None:
            return None
        when = day.replace(hour=tm.hour, minute=tm.minute, second=0, microsecond=0)
        if is_weekday and when <= now:  # "sat 2pm" said on a Saturday evening
            when += timedelta(days=7)
        return when

    for fmt in DATE_FORMATS:
        try:
            dt = datetime.strptime(t, fmt)
        except ValueError:
            continue
        if dt.year == 1900:  # a year-less format: assume this year, or next if passed
            when = dt.replace(year=now.year, tzinfo=config.TZ)
            if when <= now:
                when = when.replace(year=now.year + 1)
            return when
        return dt.replace(tzinfo=config.TZ)
    return None


def _parse_end(text: str, start: datetime) -> datetime | None:
    """The end of a range: a full date+time, a bare time, or a bare date."""
    end = parse_when(text)
    if end is not None:
        return end
    t = _parse_time(text)  # "10pm" — same day, or overnight into the next
    if t is not None:
        end = start.replace(hour=t.hour, minute=t.minute)
        return end + timedelta(days=1) if end <= start else end
    for fmt in _DATE_PARTS:  # "25/7" — ends next day at the same time
        try:
            d = datetime.strptime(text, fmt)
        except ValueError:
            continue
        year = start.year if d.year == 1900 else d.year
        end = start.replace(year=year, month=d.month, day=d.day)
        return end.replace(year=end.year + 1) if end <= start else end
    return None


def _parse_pair(start_s: str, end_s: str):
    if not start_s or not end_s:
        return None
    start = parse_when(start_s)
    if start is None:
        return None
    end = _parse_end(end_s, start)
    if end is None:
        return None
    return start, end


def parse_when_range(text: str):
    """'24/7 7pm to 25/7 9pm' → (start, end); no end part → (start, None);
    unreadable → None. The caller checks that end is after start."""
    t = _clean(text)
    for sep in (" to ", " until ", " till "):
        if sep in t:
            pair = _parse_pair(*(p.strip() for p in t.split(sep, 1)))
            if pair:
                return pair
    # dashes also appear inside ISO dates, so try each dash as the split point
    for m in re.finditer(r"\s*[-–—]\s*", t):
        pair = _parse_pair(t[:m.start()].strip(), t[m.end():].strip())
        if pair:
            return pair
    start = parse_when(t)
    return (start, None) if start is not None else None


def event_dt(event) -> datetime:
    return datetime.strptime(event["event_time"], "%Y-%m-%d %H:%M").replace(tzinfo=config.TZ)


def event_end_dt(event) -> datetime | None:
    if not event["end_time"]:
        return None
    return datetime.strptime(event["end_time"], "%Y-%m-%d %H:%M").replace(tzinfo=config.TZ)


def when_html(event) -> str:
    """'Sat 25 Jul, 07:30 PM', plus the end for multi-day / timed events."""
    start = event_dt(event)
    end = event_end_dt(event)
    text = start.strftime("%a %d %b, %I:%M %p")
    if end is None:
        return text
    if end.date() == start.date():
        return f"{text} – {end.strftime('%I:%M %p')}"
    return f"{text} → {end.strftime('%a %d %b, %I:%M %p')}"


def rsvp_keyboard(event_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=f"rsvp:{event_id}:{code}")
          for label, code in RSVP_BUTTONS]]
    )


def event_text(event) -> str:
    lines = [
        f"📅 <b>{esc(event['title'])}</b>  (event #{event['id']})",
        f"🕒 {when_html(event)}",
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
    # check rights first, so a member is told why rather than sent to DM
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Creating events")
        return ConversationHandler.END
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
    context.user_data.clear()
    await update.message.reply_text(
        "What's the event called?\nExample: Friday Night Locals\n\n(/cancel to stop)"
    )
    return TITLE


async def got_title(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data["title"] = update.message.text.strip()
    await update.message.reply_text(
        "When is it?\n"
        "Examples: 24/7 7:30pm · 26 July 7pm · tomorrow 7pm · sat 2pm\n"
        "Runs longer? Add the end: 24/7 7pm-10pm · 24/7 7pm to 25/7 9pm"
    )
    return WHEN


async def got_when(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    parsed = parse_when_range(update.message.text)
    if parsed is None:
        await update.message.reply_text(
            "I couldn't read that date 😅 Try one of these:\n"
            "24/7 7:30pm · 26 July 7pm · tomorrow 7pm · sat 2pm\n"
            "With an end: 24/7 7pm-10pm · 24/7 7pm to 25/7 9pm"
        )
        return WHEN
    when, end = parsed
    if when <= datetime.now(config.TZ):
        await update.message.reply_text("That time is in the past — try again.")
        return WHEN
    if end is not None and end <= when:
        await update.message.reply_text(
            "The end is before the start 😅 Try again, e.g. 24/7 7pm to 25/7 9pm"
        )
        return WHEN
    context.user_data["when"] = when.strftime("%Y-%m-%d %H:%M")
    context.user_data["end"] = end.strftime("%Y-%m-%d %H:%M") if end else None
    got = when.strftime("%a %d %b %Y, %I:%M %p")
    if end:
        got += " → " + end.strftime("%a %d %b %Y, %I:%M %p")
    await update.message.reply_text(
        f"🕒 {got}\nWhere is it?\nExample: GameHub Cafe, SS15 Subang"
    )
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
        end_time=context.user_data.get("end"),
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
        "or /newevent / /editevent to restart."
    )
    return ConversationHandler.END


async def conv_timeout(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    context.user_data.clear()
    try:
        await update.effective_message.reply_text(
            "⌛ That timed out — send /newevent or /editevent to start again."
        )
    except Exception:
        pass
    return ConversationHandler.END


# ---------- edit an existing event ----------

EDIT_PROMPTS = {
    "title": "Send the new title:",
    "when": "Send the new date & time:\n"
            "Examples: 24/7 7:30pm · sat 2pm-6pm · 24/7 7pm to 25/7 9pm",
    "location": "Send the new location:",
    "description": "Send the new details (or /clear to remove them):",
}


def edit_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📅 Title", callback_data="editf:title"),
         InlineKeyboardButton("🕒 Date & time", callback_data="editf:when")],
        [InlineKeyboardButton("📍 Location", callback_data="editf:location"),
         InlineKeyboardButton("📝 Details", callback_data="editf:description")],
        [InlineKeyboardButton("✅ Done", callback_data="editf:done")],
    ])


def edit_summary(event) -> str:
    lines = [
        f"✏️ <b>Editing event #{event['id']}</b>",
        f"📅 {esc(event['title'])}",
        f"🕒 {when_html(event)}",
        f"📍 {esc(event['location'])}",
    ]
    if event["description"]:
        lines.append(f"📝 {esc(event['description'])}")
    lines.append("\nWhat do you want to change?")
    return "\n".join(lines)


async def _refresh_event_post(context, event):
    """Re-renders the pinned group post so it matches the edited event."""
    group_id = db.get_group_id()
    if not group_id or not event["message_id"]:
        return
    try:
        await context.bot.edit_message_text(
            event_text(event), chat_id=group_id, message_id=event["message_id"],
            parse_mode=ParseMode.HTML, reply_markup=rsvp_keyboard(event["id"]),
        )
    except Exception:
        pass  # nothing changed, or the post is too old to edit


def _reschedule(application, event):
    for job in application.job_queue.jobs():
        if job.name and job.name.startswith(f"event_{event['id']}_"):
            job.schedule_removal()
    schedule_reminders(application, event)


async def editevent_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Editing events")
        return ConversationHandler.END
    if update.effective_chat.type != "private":
        user = update.effective_user
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username} "
            f"and send /editevent there.",
        )
        return ConversationHandler.END
    if not context.args or not context.args[0].isdigit():
        now = datetime.now(config.TZ)
        upcoming = [e for e in db.active_events() if event_dt(e) >= now]
        lines = [f"#{e['id']} {esc(e['title'])} — {when_html(e)}" for e in upcoming]
        await update.message.reply_text(
            "Usage: /editevent &lt;id&gt;\n\n" +
            ("<b>Active events</b>\n" + "\n".join(lines) if lines else "No upcoming events."),
            parse_mode=ParseMode.HTML,
        )
        return ConversationHandler.END
    event = db.get_event(int(context.args[0]))
    if event is None or event["status"] != "active":
        await update.message.reply_text(f"No active event #{context.args[0]}.")
        return ConversationHandler.END
    context.user_data.clear()
    context.user_data["edit_id"] = event["id"]
    await update.message.reply_text(
        edit_summary(event), parse_mode=ParseMode.HTML, reply_markup=edit_keyboard()
    )
    return EDIT_CHOOSE


async def edit_field_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    query = update.callback_query
    await query.answer()
    field = query.data.split(":")[1]
    if field == "done":
        await query.edit_message_text("Done ✅ The group post is up to date.")
        context.user_data.clear()
        return ConversationHandler.END
    context.user_data["edit_field"] = field
    await query.edit_message_text(EDIT_PROMPTS[field])
    return EDIT_VALUE


async def _apply_edit(update, context, **fields) -> int:
    event_id = context.user_data["edit_id"]
    db.update_event_fields(event_id, **fields)
    event = db.get_event(event_id)
    await _refresh_event_post(context, event)
    if "event_time" in fields:
        _reschedule(context.application, event)
        group_id = db.get_group_id()
        if group_id and event["unpinned"] and event["message_id"]:
            # it had ended and been unpinned; with a new date it's live again
            try:
                await context.bot.pin_chat_message(
                    group_id, event["message_id"], disable_notification=True
                )
                db.mark_event_unpinned(event_id, False)
            except Exception:
                pass  # pinning needs admin rights; fine without
        if group_id:  # attendees won't notice a silent edit of the pinned post
            await context.bot.send_message(
                group_id,
                f"✏️ <b>Updated:</b> {esc(event['title'])} is now {when_html(event)} "
                f"— check the pinned post!",
                parse_mode=ParseMode.HTML, **topic_kwargs("events"),
            )
    await update.effective_message.reply_text(
        "Updated ✅\n\n" + edit_summary(event),
        parse_mode=ParseMode.HTML, reply_markup=edit_keyboard(),
    )
    return EDIT_CHOOSE


async def edit_value(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    field = context.user_data.get("edit_field")
    text = update.message.text.strip()
    if field == "when":
        parsed = parse_when_range(text)
        if parsed is None:
            await update.message.reply_text(
                "I couldn't read that date 😅 Try: 24/7 7:30pm · sat 2pm-6pm"
            )
            return EDIT_VALUE
        when, end = parsed
        if when <= datetime.now(config.TZ):
            await update.message.reply_text("That time is in the past — try again.")
            return EDIT_VALUE
        if end is not None and end <= when:
            await update.message.reply_text("The end is before the start 😅 Try again.")
            return EDIT_VALUE
        return await _apply_edit(
            update, context,
            event_time=when.strftime("%Y-%m-%d %H:%M"),
            end_time=end.strftime("%Y-%m-%d %H:%M") if end else None,
        )
    if field == "title":
        return await _apply_edit(update, context, title=text[:100])
    if field == "location":
        return await _apply_edit(update, context, location=text[:150])
    return await _apply_edit(update, context, description=text[:500])


async def edit_clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if context.user_data.get("edit_field") != "description":
        await update.message.reply_text("Send the new text (or /cancel to stop).")
        return EDIT_VALUE
    return await _apply_edit(update, context, description=None)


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
        lines.append(f"📅 <b>#{e['id']} {esc(e['title'])}</b> — {when_html(e)} @ "
                     f"{esc(e['location'])} ({going} going)")
    await dm_or_redirect(
        update, context,
        "<b>Upcoming events</b>\n" + "\n".join(lines), parse_mode=ParseMode.HTML
    )


async def cancelevent_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Cancelling events")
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
    await unpin_event(context, db.get_event(event_id))

    group_id = db.get_group_id()
    if group_id:
        await context.bot.send_message(
            group_id,
            f"❌ <b>Event cancelled:</b> {esc(event['title'])} ({when_html(event)})",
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
        f"🕒 {when_html(event)}\n"
        f"📍 {esc(event['location'])}\n"
        f"✅ {going} going so far — see the pinned post to RSVP.",
        parse_mode=ParseMode.HTML, **topic_kwargs("events"),
    )


# ---------- unpinning finished events ----------

# an event with no end time counts as over this long after it starts
UNPIN_AFTER_START = timedelta(hours=6)


def event_is_over(event, now=None) -> bool:
    if event["status"] != "active":
        return True  # cancelled
    now = now or datetime.now(config.TZ)
    return now >= (event_end_dt(event) or event_dt(event) + UNPIN_AFTER_START)


async def unpin_event(context, event) -> bool:
    """Takes one event's post off the pinned bar. True once it's dealt with."""
    group_id = db.get_group_id()
    if event is None or not event["message_id"] or event["unpinned"] or not group_id:
        return False
    try:
        await context.bot.unpin_chat_message(group_id, message_id=event["message_id"])
    except BadRequest:
        pass  # already unpinned by hand, or the post was deleted — nothing left to do
    except Exception:
        return False  # network hiccup or missing rights: the next run tries again
    db.mark_event_unpinned(event["id"])
    return True


async def unpin_finished_job(context: ContextTypes.DEFAULT_TYPE):
    """Every 15 minutes: unpin events that have ended or been cancelled, so
    old events don't sit at the top of the group."""
    for event in db.events_still_pinned():
        if event_is_over(event) and await unpin_event(context, event):
            await asyncio.sleep(1)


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
    edit_conv = ConversationHandler(
        entry_points=[CommandHandler("editevent", editevent_cmd)],
        states={
            EDIT_CHOOSE: [CallbackQueryHandler(edit_field_callback, pattern=r"^editf:")],
            EDIT_VALUE: [
                MessageHandler(filters.TEXT & ~filters.COMMAND, edit_value),
                CommandHandler("clear", edit_clear),
            ],
            ConversationHandler.TIMEOUT: [MessageHandler(filters.ALL, conv_timeout)],
        },
        fallbacks=[
            CommandHandler("cancel", cancel_conv),
            MessageHandler(filters.COMMAND, conv_interrupted),
        ],
        conversation_timeout=15 * 60,
    )
    application.add_handler(conv)
    application.add_handler(edit_conv)
    application.add_handler(CommandHandler("events", events_cmd))
    application.add_handler(CommandHandler("cancelevent", cancelevent_cmd))
    application.add_handler(CallbackQueryHandler(rsvp_callback, pattern=r"^rsvp:\d+:(going|maybe|no)$"))
