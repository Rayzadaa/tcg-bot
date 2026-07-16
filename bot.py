"""TCG Group Bot — trading listings, events with RSVP, and group admin tools.

Run:  python bot.py
"""
import logging

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes

import admin
import config
import db
import events
import giveaway
import guides
import trading

logging.basicConfig(
    format="%(asctime)s %(name)s %(levelname)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)

HELP_TEXT = """🃏 <b>TCG Group Bot</b>

<b>Trading</b> (message me privately — one post per day, up to 10 cards per post)
/sell — post cards for sale
/trade — post cards for trade
/buy — post cards you're looking to buy
/mylistings — your open listings (close them here)
/listings — latest open listings
/search &lt;text&gt; — search listings
/paydetails — payment info for cards you've claimed

<b>Events</b>
/events — upcoming events
/newevent — create an event (admins)
/cancelevent &lt;id&gt; — cancel an event (admins)

<b>Giveaways</b>
/giveaway &lt;prize&gt; — start a giveaway (admins)
/draw &lt;id&gt; — pick a random winner (admins)

<b>Group</b>
/rules — show the group rules
/setrules, /setwelcome — customise texts (admins)
/verify on|off — new-member verification (admins)
/antilink on|off — auto-remove invite links (admins)
/autolist on|off — auto-save posts in marketplace topics as listings (admins)
/claimsonly on|off — claim sales topic: admins post, members only reply claim (admins)
/postlimit on|off — one WTS/WTB/trade post per member per day (admins)
/setpayment &lt;text&gt; — payment instructions sent to claimers (admins)
/reopen &lt;id&gt; — release a claim / reopen a listing (admins)
/setup — link the bot to this group (admins, run in group)
/settopic — send inside a topic to route posts there (admins)
/postguides — post &amp; pin a how-to guide in each assigned topic (admins)
"""


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(HELP_TEXT, parse_mode="HTML")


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
