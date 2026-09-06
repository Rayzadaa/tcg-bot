"""TCG Group Bot — trading listings, events with RSVP, and group admin tools.

Run:  python bot.py
"""
import logging
import os
import time

import telegram
from telegram import Update
from telegram.constants import ParseMode
from telegram.error import Conflict
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from datetime import time as dtime

import admin
import config
import db
import digest
import events
import giveaway
import guides
import invites
import offers
import rep
import report
import shop
import trading
import wants
from helpers import dm_or_redirect, is_group_admin

logging.basicConfig(
    format="%(asctime)s %(name)s %(levelname)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)

HELP_TEXT = """🃏 <b>TCG Group Bot — what you can do</b>

<b>Trading</b> (right here in DM — one post per day, up to 10 cards per post)
/sell — post cards for sale
/trade — post cards for trade
/buy — post cards you're looking to buy
/mylistings — your listings: ✏️ edit the price/details or mark them sold
/listings — latest open listings
/search &lt;text&gt; — search listings
/paydetails — payment info for cards you've claimed
Listings auto-close after 14 days — I'll DM you a renew button first.

<b>Offers</b>
Reply <b>Offer 60</b> (or /offer 60) to any listing to negotiate.
The seller can accept, decline or counter; you'll get the response here.
/offers — offers waiting on you (sellers &amp; admins)

<b>Reputation &amp; wishlist</b>
/rep — your deal reputation (reply to someone to see theirs)
/want &lt;card&gt; — get a DM when a matching card is listed
/wants — manage your wishlist
After a sale closes, the buyer taps «🤝 I bought this» and the seller
confirms — both earn rep.

<b>Buying in the Claim Sales topic</b>
Reply <b>claim</b> to an admin's post — first claim wins! Then in this chat:
/cart — your claimed items &amp; total
/invoice — choose delivery, get a PDF invoice + PayNow QR
/address — save your shipping details
/history — past paid invoices &amp; tracking numbers

<b>Events &amp; giveaways</b>
/events — upcoming events (tap RSVP on the group post)
Giveaways: tap «🎉 Join» on the giveaway post.

<b>Invite contest</b>
/mylink — your personal invite link (joins through it score for you)
/invites — how many members you've brought in &amp; your rank
/leaderboard — top inviters (highest win prizes!)

<b>Group</b>
/rules — the group rules
/guide — how-to guides for WTS, WTB, trades &amp; claim sales
/report — reply to a scam or bait post to alert the admins privately
/help — see this guide again
"""

ADMIN_HELP = """
<b>Admin commands</b>
/newevent — create an event
/editevent &lt;id&gt; — edit an event (updates the group post)
/cancelevent &lt;id&gt; — cancel an event
/giveaway &lt;prize&gt; — start a giveaway
/draw &lt;id&gt; — pick a random winner
/setrules, /setwelcome — customise texts
/verify on|off — new-member verification
/antilink on|off — auto-remove invite links
/autolist on|off — auto-save posts in marketplace topics as listings
/claimsonly on|off — claim sales topic: admins post, members only reply claim
/adminonly — send inside a topic to lock it to admins (members' posts removed)
/postlimit on|off — one WTS/WTB/trade post per member per day
/expiry &lt;days&gt;|off — auto-close stale listings (default 14 days)
/strike — reply to a member: issue a strike (2 = mute, 3 = ban)
/unstrike — reply to a member: remove their latest strike
/digest on|off|now — weekly Sunday summary post
/invitewinner [n] [prize] — announce the top n inviters in the group
/postleaderboard — post/refresh the pinned leaderboard in the invites topic
/resetinvites — start a new invite-contest season
/orders — recent invoices &amp; payment status
/invoicepdf &lt;id&gt; — a paid order's invoice + shipping address (sent to your DM)
/ship &lt;invoice&gt; &lt;tracking&gt; [carrier] — mark shipped, buyer gets a DM
/setpaynow &lt;UEN|mobile&gt; &lt;name&gt; — PayNow QR on invoices
/setdelivery Meetup:0 | Mail:2 — delivery options &amp; fees
/setshop &lt;name&gt; — shop name printed on invoices
/setlogo — send your logo image captioned /setlogo (off to remove)
/setpayment &lt;text&gt; — fallback payment instructions
/reopen &lt;id&gt; — release a claim / reopen a listing
/claimtemplate — copy-paste template for posting a claim sale
/requiretemplate on|off — enforce the claim-sales template (default on)
/setup — link the bot to this group (run in group)
/settopic — send inside a topic to route posts there
/postguides — post &amp; pin a how-to guide in each assigned topic
"""


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = HELP_TEXT
    if await is_group_admin(context, update.effective_user.id):
        text += ADMIN_HELP
    await dm_or_redirect(update, context, text, parse_mode=ParseMode.HTML)


# which build is actually running — key for debugging "it's not working"
STARTED = time.time()
BUILD = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "unknown")[:10]


async def version_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    up = int(time.time() - STARTED)
    await update.effective_message.reply_text(
        f"🤖 build: {BUILD}\n"
        f"up for: {up // 3600}h {up % 3600 // 60}m\n"
        f"python-telegram-bot {telegram.__version__}"
    )


async def unknown_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """DM-only, registered last: fires when no other handler knew the command."""
    await update.message.reply_text(
        "🤔 I don't recognise that command — maybe this build doesn't have it yet.\n"
        "Send /help for what I can do, or /version to see which build is running."
    )


_conflict_note = {"ts": 0.0}


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logging.error("Error while handling an update", exc_info=context.error)
    # Conflict = another process is polling with this same bot token
    if isinstance(context.error, Conflict) and time.time() - _conflict_note["ts"] > 3600:
        _conflict_note["ts"] = time.time()
        owner = db.get_setting("owner_id")
        if owner:
            try:
                await context.bot.send_message(
                    int(owner),
                    "⚠️ Another copy of me is running with this same bot token "
                    "(for example Railway AND start_bot.bat on a PC at the same "
                    "time). Telegram then splits messages randomly between the "
                    "two copies, so commands lag and conversations break.\n\n"
                    "Stop one of the copies — only one bot may run per token. "
                    "Send /version to see which build answers.",
                )
            except Exception:
                pass


async def post_init(application: Application):
    db.set_setting("bot_started_at", db.now_utc())
    logging.info("Subscribed update types: %s", [str(t) for t in Update.ALL_TYPES])
    events.reschedule_all(application)
    application.job_queue.run_repeating(trading.expiry_job, interval=6 * 3600, first=300)
    application.job_queue.run_repeating(shop.reminder_job, interval=12 * 3600, first=900)
    application.job_queue.run_daily(digest.digest_job, time=dtime(hour=10, tzinfo=config.TZ))
    logging.info("Reminders, listing expiry, payment reminders and digest scheduled.")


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
        # handle updates in parallel — otherwise one slow API call (a DM, a
        # delete, a pin) blocks every other message and the bot feels laggy
        .concurrent_updates(True)
        .build()
    )

    application.add_handler(CommandHandler(["start", "help"], start_cmd))
    application.add_handler(CommandHandler("version", version_cmd))
    application.add_error_handler(on_error)
    logging.info("RyujinBot starting, build %s", BUILD)
    trading.register(application)
    events.register(application)
    giveaway.register(application)
    guides.register(application)
    report.register(application)
    rep.register(application)
    wants.register(application)
    digest.register(application)
    invites.register(application)
    offers.register(application)
    shop.register(application)  # after trading so /sell photo steps keep priority
    admin.register(application)
    # keep this last in group 0: it only fires when nothing above matched
    application.add_handler(
        MessageHandler(filters.COMMAND & filters.ChatType.PRIVATE, unknown_cmd)
    )

    print("Bot is running. Press Ctrl+C to stop.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
