"""TCG Group Bot — trading listings, events with RSVP, and group admin tools.

Run:  python bot.py
"""
import logging

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import Application, CommandHandler, ContextTypes

import admin
import config
import db
import events
import giveaway
import guides
import trading
from helpers import display_name, is_group_admin, mention, schedule_delete

logging.basicConfig(
    format="%(asctime)s %(name)s %(levelname)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)

HELP_TEXT = """🃏 <b>TCG Group Bot — what you can do</b>

<b>Trading</b> (right here in DM — one post per day, up to 10 cards per post)
/sell — post cards for sale
/trade — post cards for trade
/buy — post cards you're looking to buy
/mylistings — your open listings (close them here)
/listings — latest open listings
/search &lt;text&gt; — search listings
/paydetails — payment info for cards you've claimed

<b>Buying in the Claim Sales topic</b>
Reply <b>claim</b> to an admin's post — first claim wins, I'll DM you payment info.

<b>Events &amp; giveaways</b>
/events — upcoming events (tap RSVP on the group post)
Giveaways: tap «🎉 Join» on the giveaway post.

<b>Group</b>
/rules — show the group rules
/help — see this guide again
"""

ADMIN_HELP = """
<b>Admin commands</b>
/newevent — create an event
/cancelevent &lt;id&gt; — cancel an event
/giveaway &lt;prize&gt; — start a giveaway
/draw &lt;id&gt; — pick a random winner
/setrules, /setwelcome — customise texts
/verify on|off — new-member verification
/antilink on|off — auto-remove invite links
/autolist on|off — auto-save posts in marketplace topics as listings
/claimsonly on|off — claim sales topic: admins post, members only reply claim
/postlimit on|off — one WTS/WTB/trade post per member per day
/setpayment &lt;text&gt; — payment instructions sent to claimers
/reopen &lt;id&gt; — release a claim / reopen a listing
/setup — link the bot to this group (run in group)
/settopic — send inside a topic to route posts there
/postguides — post &amp; pin a how-to guide in each assigned topic
"""


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    text = HELP_TEXT
    if await is_group_admin(context, user.id):
        text += ADMIN_HELP

    if update.effective_chat.type == "private":
        await update.message.reply_text(text, parse_mode=ParseMode.HTML)
        return

    # /help or /start in the group: deliver the guide by DM and tidy the topic
    msg = update.effective_message
    thread = {"message_thread_id": msg.message_thread_id} if msg.message_thread_id else {}
    try:
        await context.bot.send_message(user.id, text, parse_mode=ParseMode.HTML)
        note_text = (
            f"📬 {mention(user.id, display_name(user))} — I've sent you the guide in DM!"
        )
    except Exception:  # the member never started the bot, so it can't DM them
        note_text = (
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username}, "
            f"press <b>Start</b>, then send /help there to get the guide by DM."
        )
    note = await context.bot.send_message(
        msg.chat_id, note_text, parse_mode=ParseMode.HTML, **thread
    )
    schedule_delete(context, note)
    try:
        await msg.delete()
    except Exception:
        pass  # needs delete permission


async def post_init(application: Application):
    events.reschedule_all(application)
    logging.info("Reminders rescheduled for active events.")


def main():
    config.init()
    db.init_db()

    # one-time migration: 'sell' used to mean the admin Claim Sales topic;
    # it now means member WTS, and claim sales moved to its own 'claimsales' key
    if not db.get_setting("topic_claimsales") and db.get_setting("topic_sell"):
        db.set_setting("topic_claimsales", db.get_setting("topic_sell"))
        db.set_setting("topic_sell", "")
        logging.info("Migrated topic assignment: sell -> claimsales")

    application = (
        Application.builder()
        .token(config.CONFIG["bot_token"])
        .post_init(post_init)
        .build()
    )

    application.add_handler(CommandHandler(["start", "help"], start_cmd))
    trading.register(application)
    events.register(application)
    giveaway.register(application)
    guides.register(application)
    admin.register(application)

    print("Bot is running. Press Ctrl+C to stop.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
