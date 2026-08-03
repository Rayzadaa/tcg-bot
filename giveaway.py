"""Giveaways: /giveaway <prize> posts a Join button, /draw <id> picks a random winner."""
import random

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

import db
from helpers import (
    admin_only_notice,
    display_name,
    esc,
    is_group_admin,
    mention,
    require_setup,
    topic_kwargs,
)


def giveaway_text(g, entries) -> str:
    text = (
        f"🎁 <b>GIVEAWAY</b>  #{g['id']}\n"
        f"<b>Prize:</b> {esc(g['prize'])}\n\n"
    )
    if g["status"] == "active":
        text += f"Tap the button to join — <b>{len(entries)}</b> joined so far!"
    else:
        text += f"🏆 <b>Winner:</b> {g['winner']}  ({len(entries)} joined)"
    return text


def join_keyboard(giveaway_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [[InlineKeyboardButton("🎉 Join giveaway", callback_data=f"gjoin:{giveaway_id}")]]
    )


async def giveaway_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    group_id = await require_setup(update)
    if group_id is None:
        return
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Starting giveaways")
        return
    prize = update.message.text.partition(" ")[2].strip()
    if not prize:
        await update.message.reply_text(
            "Usage: /giveaway <prize>\nExample: /giveaway Sealed Paldea Evolved booster pack"
        )
        return

    giveaway_id = db.add_giveaway(prize, update.effective_user.id)
    g = db.get_giveaway(giveaway_id)
    msg = await context.bot.send_message(
        group_id, giveaway_text(g, []), parse_mode=ParseMode.HTML,
        reply_markup=join_keyboard(giveaway_id), **topic_kwargs("giveaway"),
    )
    db.set_giveaway_message(giveaway_id, msg.message_id)
    if update.effective_chat.id != group_id:
        await update.message.reply_text(
            f"Giveaway #{giveaway_id} posted ✅ End it anytime with /draw {giveaway_id}"
        )


async def join_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    giveaway_id = int(query.data.split(":")[1])
    g = db.get_giveaway(giveaway_id)
    if g is None or g["status"] != "active":
        await query.answer("This giveaway has ended.")
        return

    added = db.add_giveaway_entry(
        giveaway_id, query.from_user.id, display_name(query.from_user)
    )
    if not added:
        await query.answer("You're already in! 🎉")
        return
    await query.answer("You're in — good luck! 🍀")

    entries = db.get_giveaway_entries(giveaway_id)
    try:
        await query.edit_message_text(
            giveaway_text(g, entries), parse_mode=ParseMode.HTML,
            reply_markup=join_keyboard(giveaway_id),
        )
    except Exception:
        pass


async def draw_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    group_id = await require_setup(update)
    if group_id is None:
        return
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Drawing giveaway winners")
        return

    active = db.active_giveaways()
    if context.args and context.args[0].isdigit():
        giveaway_id = int(context.args[0])
    elif len(active) == 1:
        giveaway_id = active[0]["id"]
    else:
        if not active:
            await update.message.reply_text("No active giveaways.")
        else:
            ids = ", ".join(f"#{g['id']} ({g['prize']})" for g in active)
            await update.message.reply_text(f"Which one? Usage: /draw <id>\nActive: {ids}")
        return

    g = db.get_giveaway(giveaway_id)
    if g is None or g["status"] != "active":
        await update.message.reply_text(f"No active giveaway #{giveaway_id}.")
        return
    entries = db.get_giveaway_entries(giveaway_id)
    if not entries:
        await update.message.reply_text(
            f"Nobody has joined giveaway #{giveaway_id} yet — nothing to draw."
        )
        return

    winner = random.choice(entries)
    winner_mention = mention(winner["user_id"], winner["user_name"])
    db.finish_giveaway(giveaway_id, winner_mention)

    g = db.get_giveaway(giveaway_id)
    if g["message_id"]:
        try:
            await context.bot.edit_message_text(
                giveaway_text(g, entries), chat_id=group_id, message_id=g["message_id"],
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass
    await context.bot.send_message(
        group_id,
        f"🎊 <b>Giveaway #{giveaway_id} result!</b>\n"
        f"Prize: {esc(g['prize'])}\n"
        f"🏆 Congratulations {winner_mention}! "
        f"({len(entries)} joined — thanks everyone!)",
        parse_mode=ParseMode.HTML, **topic_kwargs("giveaway"),
    )
    if update.effective_chat.id != group_id:
        await update.message.reply_text(f"Winner drawn and announced ✅")


def register(application):
    application.add_handler(CommandHandler("giveaway", giveaway_cmd))
    application.add_handler(CommandHandler("draw", draw_cmd))
    application.add_handler(CallbackQueryHandler(join_callback, pattern=r"^gjoin:\d+$"))
