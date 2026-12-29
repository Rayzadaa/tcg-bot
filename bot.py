"""TCG Group Bot — trading listings, events with RSVP, and group admin tools.

Run:  python bot.py
"""
import logging
import os
import platform
import socket
import time

import telegram
from telegram import Update
from telegram.constants import ParseMode
from telegram.error import BadRequest, Conflict, Forbidden, NetworkError, RetryAfter, TimedOut
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from datetime import time as dtime

import admin
import buyers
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
import schedule
import shop
import trading
import wants
from helpers import (
    claim_release_hours,
    dm_or_redirect,
    esc,
    invite_contest_on,
    is_group_admin,
    member_listings_on,
)

logging.basicConfig(
    format="%(asctime)s %(name)s %(levelname)s: %(message)s", level=logging.INFO
)
logging.getLogger("httpx").setLevel(logging.WARNING)

# Lines tagged [L] show only while member listings are on, [l] only once
# they're retired (claim sales only), [I] only while the invite contest runs,
# [C] only while unpaid claims auto-release (/claimhours).
HELP_TEXT = """🃏 <b>TCG Group Bot — what you can do</b>

[L]<b>Trading</b> (right here in DM — one post per day, up to 10 cards per post)
[L]/sell — post cards for sale
[L]/trade — post cards for trade
[L]/buy — post cards you're looking to buy
[L]/mylistings — your listings: ✏️ edit the price/details or mark them sold
[L]/listings — latest open listings
[L]/search &lt;text&gt; — search listings
[L]/paydetails — payment info for cards you've claimed
[L]Listings auto-close after 14 days — I'll DM you a renew button first.
[l]<b>Browsing</b>
[l]/listings — cards on sale right now
[l]/search &lt;text&gt; — search them

<b>Offers</b>
Tap <b>💰 Make an offer</b> on a claim-sale card, or reply <b>Offer 60</b>
(or /offer 60) to any listing to negotiate.
[L]The seller can accept, decline or counter; you'll get the response here.
[L]/offers — offers waiting on you (sellers &amp; admins)
[l]The admins can accept, decline or counter; you'll get the response here.

<b>Reputation &amp; wishlist</b>
/rep — your deal reputation (reply to someone to see theirs)
/want &lt;card&gt; — get a DM when a matching card is listed
/wants — manage your wishlist
[L]After a sale closes, the buyer taps «🤝 I bought this» and the seller
[L]confirms — both earn rep.

<b>Buying in the Claim Sales topic</b>
Tap <b>🛒 Claim</b> under a card (or reply <b>claim</b>) — first claim wins!
Then in this chat:
/cart — your claimed items &amp; total
/invoice — choose delivery, get a PDF invoice + PayNow QR
/address — save your shipping details (/deleteaddress removes them)
/history — past paid invoices &amp; tracking numbers
/topbuyers — who buys the most, and your rank
[C]Pay within {claimhours} hours of claiming — unpaid claims go back on sale.

<b>Events &amp; giveaways</b>
/events — upcoming events (tap RSVP on the group post)
Giveaways: tap «🎉 Join» on the giveaway post.

[I]<b>Invite contest</b>
[I]/mylink — your personal invite link (joins through it score for you)
[I]/invites — how many members you've brought in &amp; your rank
[I]/leaderboard — top inviters (highest win prizes!)
[I]
<b>Group</b>
/rules — the group rules
[L]/guide — how-to guides for WTS, WTB, trades &amp; claim sales
[l]/guide — how-to guides for claim sales, events &amp; giveaways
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
[L]/autolist on|off — auto-save posts in marketplace topics as listings
/claimsonly on|off — claim sales topic: admins post, members only reply claim
/adminonly — send inside a topic to lock it to admins (members' posts removed)
[L]/postlimit on|off — one WTS/WTB/trade post per member per day
[L]/expiry &lt;days&gt;|off — auto-close stale member listings (default 14 days; claim-sales stock never expires)
/memberlistings on|off — member WTS/WTB/trades (off = claim sales only)
/ban — reply to a member: ban them and remove all their posts
/unban &lt;id&gt; · /banned — reverse a ban / list bans
/id — reply to a message: get the sender's ID by DM
/strike — reply to a member: issue a strike (2 = mute, 3 = ban)
/unstrike — reply to a member: remove their latest strike
/digest on|off|now — weekly Sunday summary post
/invitecontest on|off — run or retire the invite contest
[I]/invitewinner [n] [prize] — announce the top n inviters in the group
[I]/postleaderboard — post/refresh the pinned leaderboard in the invites topic
[I]/resetinvites — start a new invite-contest season
/schedulesale — prepare claim-sale cards now, I post them at the time you pick
/scheduled · /reschedule &lt;id&gt; fri 8pm — see, post early, cancel or move them
/saleinterval 20 — seconds between the cards of a sale (default 10)
/stock — claim-sales stock: ✏️ edit any card's name, price or details
/offers — offers waiting on the admin team, with Accept / Counter / Decline
/topbuyers — who buys the most, with spend (add month or last)
/posttopbuyers — share it in Claim Sales, without amounts
/orders — recent invoices &amp; payment status
/invoicepdf &lt;id&gt; — a paid order's invoice + shipping address (sent to your DM)
/ship &lt;invoice&gt; &lt;tracking&gt; [carrier] — mark shipped, buyer gets a DM
/setpaynow &lt;UEN|mobile&gt; &lt;name&gt; — PayNow QR on invoices
/setdelivery Meetup:0 | Mail:2 — delivery options &amp; fees
/setshop &lt;name&gt; — shop name printed on invoices
/setlogo — send your logo image captioned /setlogo (off to remove)
/setpayment &lt;text&gt; — fallback payment instructions
/reopen &lt;id&gt; — release a claim / reopen a listing
/claimhours 24|off — pay-within deadline; unpaid claims go back on sale
/addresskeep 12|off — delete saved addresses after N months without an order
/claimtemplate — copy-paste template for posting a claim sale
/requiretemplate on|off — enforce the claim-sales template (default on)
/setup — link the bot to this group (run in group)
/settopic — send inside a topic to route posts there
/postguides — post &amp; pin a how-to guide in each assigned topic
"""


def render_help(text: str) -> str:
    """Drops the lines of features this group has switched off (see tags above)."""
    hours = claim_release_hours()
    shown = {"[L]": member_listings_on(), "[l]": not member_listings_on(),
             "[I]": invite_contest_on(), "[C]": hours is not None}
    out = []
    for line in text.split("\n"):
        tag = line[:3]
        if tag in shown:
            if not shown[tag]:
                continue
            line = line[3:]
        out.append(line)
    return "\n".join(out).replace("{claimhours}", str(hours))


async def start_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # "/start cart" — from the 🛒 Claim button when I couldn't DM them yet
    if context.args and context.args[0] == "cart" and update.effective_chat.type == "private":
        await shop.cart_cmd(update, context)
        return
    delivered = await dm_or_redirect(
        update, context, render_help(HELP_TEXT), parse_mode=ParseMode.HTML
    )
    if delivered and await is_group_admin(context, update.effective_user.id):
        # a message of its own: together the two passed Telegram's 4096-character
        # limit, and the whole /help was refused for admins
        await context.bot.send_message(
            update.effective_user.id, render_help(ADMIN_HELP).strip(),
            parse_mode=ParseMode.HTML,
        )


# which build is actually running — key for debugging "it's not working"
STARTED = time.time()
BUILD = (os.environ.get("RAILWAY_GIT_COMMIT_SHA") or "unknown")[:10]

# Telegram never says who the other poller is, so each copy names itself —
# that's how you tell which machine answered a /version.
HOST = socket.gethostname()
INSTANCE = os.environ.get("BOT_INSTANCE") or f"{HOST}/{os.getpid()}"
ON_RAILWAY = any(k.startswith("RAILWAY_") for k in os.environ)
WHERE = "Railway" if ON_RAILWAY else f"{platform.system()} ({HOST})"

# Exactly one copy may poll a token. The deployed copy is the one that should
# survive a clash; anything else yields. Override with BOT_PRIMARY=1/0.
IS_PRIMARY = os.environ.get("BOT_PRIMARY", "1" if ON_RAILWAY else "0") == "1"


async def version_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    up = int(time.time() - STARTED)
    await update.effective_message.reply_text(
        f"🤖 build: {BUILD}\n"
        f"up for: {up // 3600}h {up % 3600 // 60}m\n"
        f"running on: {WHERE}\n"
        f"instance: {INSTANCE}{'' if IS_PRIMARY else '  ⚠️ not the primary copy'}\n"
        f"python-telegram-bot {telegram.__version__}"
    )


async def ignore_edits(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Telegram re-sends a message every time it's edited, and by default every
    handler treats that as a brand-new message. An edited command ran twice, and
    an edited answer mid-/sell was taken as the answer to the NEXT question.
    Group posts still get through: the link filter must see edited-in links, and
    a listing follows its post's edits (trading.marketplace_message)."""
    raise ApplicationHandlerStop


EDITS_TO_IGNORE = filters.UpdateType.EDITED_MESSAGE & (
    filters.ChatType.PRIVATE | filters.COMMAND
)


async def stale_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Registered last: a tap nothing else handled. Usually a menu from a
    conversation that timed out or was cut off by a restart (every deploy is
    one) — without an answer the button just spins on the member's phone."""
    await update.callback_query.answer(
        "This button has expired — send the command again to get a fresh one.",
        show_alert=True,
    )


async def unknown_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """DM-only, registered last: fires when no other handler knew the command."""
    await update.message.reply_text(
        "🤔 I don't recognise that command — maybe this build doesn't have it yet.\n"
        "Send /help for what I can do, or /version to see which build is running."
    )


_conflict = {"last": 0.0, "count": 0, "told_owner": 0.0}

CONFLICTS_BEFORE_YIELDING = 3


# ---------- error alerts to the owner ----------

ALERT_REPEAT_SECONDS = 3600   # the same error is reported once an hour
ALERT_MAX_PER_HOUR = 5        # and never more than this many alerts an hour
_alerts = {"last": {}, "recent": []}
_HERE = os.path.dirname(os.path.abspath(__file__))


def _is_noise(error) -> bool:
    """Things that go wrong on their own and fix themselves: a slow network,
    Telegram asking us to slow down, a member who blocked the bot."""
    if isinstance(error, (TimedOut, RetryAfter, Forbidden)):
        return True
    if isinstance(error, BadRequest):
        text = str(error).lower()
        return "not modified" in text or "query is too old" in text
    return isinstance(error, NetworkError)


def _where(error) -> str:
    """file:line in the bot's own code where the error surfaced."""
    spot = None
    tb = error.__traceback__
    while tb is not None:
        filename = tb.tb_frame.f_code.co_filename
        if os.path.dirname(os.path.abspath(filename)) == _HERE:
            spot = f"{os.path.basename(filename)}:{tb.tb_lineno} in {tb.tb_frame.f_code.co_name}"
        tb = tb.tb_next
    return spot or "outside the bot's own code"


def _doing(update, context) -> str:
    """What was being handled — the kind of action only, never what the member
    typed (a message can be someone's home address)."""
    job = getattr(context, "job", None)
    if job is not None:
        return f"scheduled job {getattr(job, 'name', None) or 'unnamed'}"
    if update is None or not hasattr(update, "effective_message"):
        return "background work"
    who = update.effective_user
    by = f" from {esc(who.full_name)} (<code>{who.id}</code>)" if who else ""
    if update.callback_query is not None:
        kind = (update.callback_query.data or "").split(":")[0][:20]
        return f"a button tap ({esc(kind)}){by}"
    msg = update.effective_message
    if msg is not None and msg.text and msg.text.startswith("/"):
        return f"the command {esc(msg.text.split()[0].split('@')[0][:30])}{by}"
    if msg is not None and (msg.photo or msg.document):
        return f"a photo or file{by}"
    return f"a message{by}"


async def alert_owner(update, context) -> bool:
    """DMs the owner a short note about an unexpected error. Rate limited, so a
    bug that fires on every message can't flood them. True if one was sent."""
    error = context.error
    if error is None or _is_noise(error):
        return False
    owner = db.get_setting("owner_id")
    if not owner:
        return False
    where = _where(error)
    signature = f"{type(error).__name__}@{where}"
    now = time.time()
    _alerts["recent"] = [t for t in _alerts["recent"] if now - t < 3600]
    if (now - _alerts["last"].get(signature, 0) < ALERT_REPEAT_SECONDS
            or len(_alerts["recent"]) >= ALERT_MAX_PER_HOUR):
        return False
    _alerts["last"][signature] = now
    _alerts["recent"].append(now)
    try:
        await context.bot.send_message(
            int(owner),
            f"🚨 <b>Something went wrong in the bot</b>\n\n"
            f"<code>{esc(type(error).__name__)}: {esc(str(error)[:200])}</code>\n"
            f"📍 {esc(where)}\n"
            f"▶️ while handling {_doing(update, context)}\n"
            f"🤖 build <code>{esc(BUILD)}</code>\n\n"
            f"The bot is still running; that one action didn't finish. The full "
            f"details are in Railway's logs. I won't repeat this same error for "
            f"an hour.",
            parse_mode=ParseMode.HTML,
        )
        return True
    except Exception:
        return False  # the owner hasn't started the bot, or Telegram is down


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE):
    logging.error("Error while handling an update", exc_info=context.error)
    if not isinstance(context.error, Conflict):
        await alert_owner(update, context)
        return

    # Conflict = a second process is polling this same token. Telegram tells us
    # nothing about the other one, so we can only report who WE are and, if we
    # aren't the copy that should be running, get out of the way.
    now = time.time()
    if now - _conflict["last"] > 120:
        _conflict["count"] = 0          # an old, unrelated clash
    _conflict["last"] = now
    _conflict["count"] += 1
    logging.error(
        "TOKEN CONFLICT #%d — another process is polling this bot token. "
        "This copy: instance=%s host=%s where=%s build=%s primary=%s",
        _conflict["count"], INSTANCE, HOST, WHERE, BUILD, IS_PRIMARY,
    )
    db.set_setting("last_conflict_at", db.now_utc())
    db.set_setting("last_conflict_seen_by", f"{INSTANCE} on {WHERE}")

    if _conflict["count"] >= CONFLICTS_BEFORE_YIELDING and not IS_PRIMARY:
        logging.error(
            "Shutting this copy down: it is not the primary instance, and the "
            "deployed copy owns this token. Set BOT_PRIMARY=1 here if this "
            "machine is meant to be the one that runs."
        )
        owner = db.get_setting("owner_id")
        if owner:
            try:
                await context.bot.send_message(
                    int(owner),
                    f"🛑 A duplicate copy of me was running on <b>{esc(WHERE)}</b> "
                    f"(instance <code>{esc(INSTANCE)}</code>) and has shut itself "
                    f"down. The deployed copy keeps running — nothing else to do.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass
        context.application.stop_running()
        return

    if now - _conflict["told_owner"] > 3600:
        _conflict["told_owner"] = now
        owner = db.get_setting("owner_id")
        if owner:
            try:
                await context.bot.send_message(
                    int(owner),
                    f"⚠️ <b>Another copy of me is running with this same bot "
                    f"token.</b>\n\n"
                    f"This message comes from the copy on <b>{esc(WHERE)}</b> "
                    f"(instance <code>{esc(INSTANCE)}</code>, build "
                    f"<code>{esc(BUILD)}</code>) — that one is fine and staying up.\n\n"
                    f"The other copy is somewhere I can't see: Telegram never says "
                    f"who it is. It's almost always <b>start_bot.bat</b> or "
                    f"<b>python bot.py</b> left running on a PC. Close that window "
                    f"and it stops.\n\n"
                    f"Any copy started without <code>BOT_PRIMARY=1</code> now shuts "
                    f"itself down automatically, so this should clear on its own "
                    f"within a minute.\n\n"
                    f"Send /version to see which copy answers.",
                    parse_mode=ParseMode.HTML,
                )
            except Exception:
                pass


async def post_init(application: Application):
    db.set_setting("bot_started_at", db.now_utc())
    logging.info("Subscribed update types: %s", [str(t) for t in Update.ALL_TYPES])
    logging.info("This copy: instance=%s where=%s build=%s primary=%s",
                 INSTANCE, WHERE, BUILD, IS_PRIMARY)
    events.reschedule_all(application)
    application.job_queue.run_repeating(trading.expiry_job, interval=6 * 3600, first=300)
    application.job_queue.run_repeating(shop.reminder_job, interval=12 * 3600, first=900)
    application.job_queue.run_repeating(shop.claim_release_job, interval=15 * 60, first=120)
    application.job_queue.run_repeating(events.unpin_finished_job, interval=15 * 60, first=90)
    application.job_queue.run_repeating(shop.address_cleanup_job, interval=24 * 3600, first=600)
    application.job_queue.run_daily(digest.digest_job, time=dtime(hour=10, tzinfo=config.TZ))
    application.job_queue.run_once(trading.add_claim_buttons_job, 60)
    application.job_queue.run_repeating(
        schedule.due_job, interval=schedule.CHECK_EVERY_SECONDS, first=5)
    logging.info("Reminders, listing expiry, payment reminders and digest scheduled.")


def register_all(application):
    """Every handler, in production order — the dispatch tests build from this too."""
    # group=-2: before everything, the ban check included
    application.add_handler(MessageHandler(EDITS_TO_IGNORE, ignore_edits), group=-2)
    offers.register_offer_link(application)  # "/start offer_12" before plain /start
    application.add_handler(CommandHandler(["start", "help"], start_cmd))
    application.add_handler(CommandHandler("version", version_cmd))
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
    buyers.register(application)
    schedule.register(application)  # before shop: its photos aren't payment proof
    shop.register(application)  # after trading so /sell photo steps keep priority
    admin.register(application)
    # keep this last in group 0: it only fires when nothing above matched
    application.add_handler(
        MessageHandler(filters.COMMAND & filters.ChatType.PRIVATE, unknown_cmd)
    )
    application.add_handler(CallbackQueryHandler(stale_button))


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

    register_all(application)
    application.add_error_handler(on_error)
    logging.info("RyujinBot starting, build %s", BUILD)

    print("Bot is running. Press Ctrl+C to stop.")
    application.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
