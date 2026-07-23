"""Wishlist alerts: /want saves a search term; when a matching card is listed
for sale or trade, the bot DMs the member with a link to the post."""
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

import db
from helpers import display_name, dm_or_redirect, esc, message_link

KIND_LABEL = {"sell": "for sale", "trade": "for trade"}


async def want_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    term = " ".join(context.args).strip() if context.args else ""
    if not (2 <= len(term) <= 60):
        await dm_or_redirect(
            update, context,
            "Usage: /want charizard ex\n"
            "I'll DM you whenever a matching card is listed for sale or trade.\n"
            "See your list with /wants (max 10).",
        )
        return
    user = update.effective_user
    want_id = db.add_want(user.id, display_name(user), term)
    if want_id is None:
        await dm_or_redirect(
            update, context,
            f'"{term}" is already on your wishlist, or you\'ve hit the limit of 10 '
            f"— manage it with /wants.",
        )
        return
    await dm_or_redirect(
        update, context,
        f'🔔 Added "{term}" to your wishlist — I\'ll DM you when someone lists a '
        f"match. Manage it with /wants.",
    )


async def wants_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    rows = db.user_wants(user.id)
    if not rows:
        await dm_or_redirect(
            update, context, "Your wishlist is empty. Add cards with /want <name>."
        )
        return
    if update.effective_chat.type != "private":
        await dm_or_redirect(
            update, context,
            "🔔 <b>Your wishlist</b>\n" +
            "\n".join(f"• {esc(r['term'])}" for r in rows) +
            "\n\nSend /wants here to remove entries.",
            parse_mode=ParseMode.HTML,
        )
        return
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton(f"❌ {r['term']}", callback_data=f"unwant:{r['id']}")]
         for r in rows]
    )
    await update.message.reply_text(
        "🔔 Your wishlist — tap an entry to remove it:", reply_markup=keyboard
    )


async def unwant_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    want_id = int(query.data.split(":")[1])
    if not db.remove_want(want_id, query.from_user.id):
        await query.answer("Already removed.")
        return
    await query.answer("Removed!")
    rows = db.user_wants(query.from_user.id)
    if not rows:
        await query.edit_message_text("Your wishlist is empty. Add cards with /want <name>.")
        return
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton(f"❌ {r['term']}", callback_data=f"unwant:{r['id']}")]
         for r in rows]
    )
    await query.edit_message_reply_markup(reply_markup=keyboard)


async def notify_matches(context, listings, group_message_id=None):
    """DM everyone whose wishlist matches a freshly posted sell/trade listing."""
    all_wants = db.all_wants()
    if not all_wants:
        return
    group_id = db.get_group_id()
    for listing in listings:
        if listing["kind"] not in KIND_LABEL:
            continue
        haystack = f"{listing['card']} {listing['details']}".lower()
        matched = {}  # user_id -> [terms]
        for w in all_wants:
            if w["user_id"] == listing["user_id"]:
                continue  # don't alert the seller about their own card
            if w["term"].lower() in haystack:
                matched.setdefault(w["user_id"], []).append(w["term"])
        if not matched:
            continue
        price = f" — {esc(listing['price_or_want'])}" if listing["price_or_want"] else ""
        link = message_link(group_id, group_message_id or listing["message_id"]) \
            if group_id else None
        link_html = f'\n<a href="{link}">Go to the post</a>' if link else ""
        for user_id, terms in matched.items():
            try:
                await context.bot.send_message(
                    user_id,
                    f"🔔 <b>Wishlist match:</b> {esc(', '.join(terms))}\n"
                    f"🃏 #{listing['id']} {esc(listing['card'])}{price} "
                    f"({KIND_LABEL[listing['kind']]} by {esc(listing['user_name'])})"
                    f"{link_html}",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                continue  # this member never started the bot


def register(application):
    application.add_handler(CommandHandler("want", want_cmd))
    application.add_handler(CommandHandler("wants", wants_cmd))
    application.add_handler(CallbackQueryHandler(unwant_callback, pattern=r"^unwant:\d+$"))
