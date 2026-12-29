"""Per-topic how-to guides. /postguides posts + pins them in topics; /guide DMs them."""
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CommandHandler, ContextTypes

import db
from helpers import (
    LISTINGS_CLOSED,
    admin_only_notice,
    dm_or_redirect,
    invite_contest_on,
    is_group_admin,
    member_listings_on,
    require_setup,
    topic_kwargs,
)

GUIDES = {
    "claimsales": (
        "🃏 <b>CLAIM SALES — HOW IT WORKS</b>\n\n"
        "⚠️ <b>Admin-only sales topic.</b> Only admins post cards &amp; slabs here.\n"
        "Members can't chat in this topic — the only reply allowed is <b>claim</b>.\n\n"
        "<b>Admins:</b> posts must use the template (photo + Card / Price / "
        "Grade / Details) — send /claimtemplate for it. Posts without a price "
        "aren't listed. /schedulesale posts a batch at a set time.\n\n"
        "<b>How to buy</b>\n"
        "1️⃣ See a card you want? Tap <b>🛒 Claim</b> under it (or reply <b>claim</b>).\n"
        "💰 Or negotiate: tap <b>💰 Make an offer</b> (or reply <b>Offer 60</b>) — it "
        "goes privately to the admins.\n"
        "📈 Checking the price? <b>eBay last sold</b> and <b>SNKRDUNK</b> under each "
        "card search recent sales.\n"
        "2️⃣ First claim wins! I'll DM you the card details and what to do next.\n"
        "3️⃣ In our chat: /address (your shipping details) → /invoice "
        "(delivery + PayNow QR) → send your payment screenshot.\n"
        "4️⃣ An admin approves it and ships — you get the tracking number.\n\n"
        "<b>Important</b>\n"
        "• Start a chat with me first ({bot} → press <b>Start</b>) or I can't DM you.\n"
        "• Lost the payment info? DM me /paydetails.\n"
        "• A claim is a commitment to buy — no claim-and-ghost 🙅\n"
        "• <b>Pay within 24 hours</b> — a claim with no payment screenshot by "
        "then goes back on sale (you get a reminder 4 hours before).\n"
        "• Any other message here gets removed automatically.\n\n"
        "📜 Group /rules apply. Happy claiming!"
    ),
    "sell": (
        "💰 <b>MEMBER SALES (WTS) — HOW IT WORKS</b>\n\n"
        "<b>Posting a sale</b>\n"
        "• Message me privately ({bot} → press <b>Start</b>) and send /sell.\n"
        "• I'll guide you card by card — bundle up to 10 cards in one post!\n"
        "• <b>One WTS post per member per day</b>, so include everything at once.\n"
        "• Typing /sell here in the group gets tidied away automatically —\n"
        "  listings are created in DM to keep this topic clean.\n\n"
        "<b>Buying</b>\n"
        "• Reply to the post or PM the seller to deal.\n"
        "• Or reply <b>Offer 60</b> to negotiate — the seller responds privately.\n"
        "• Deals are between buyer and seller — check condition before paying 🙂\n\n"
        "<b>Price change or typo?</b>\n"
        "• DM me /mylistings and tap «✏️ Edit» — the group post updates itself.\n\n"
        "<b>When it's sold</b>\n"
        "• Seller DMs me /mylistings and taps «✅ Mark as sold» per card.\n\n"
        "📜 Group /rules apply. Happy selling!"
    ),
    "trade": (
        "🔄 <b>TRADES — HOW IT WORKS</b>\n\n"
        "<b>Posting a trade</b>\n"
        "• Message me privately ({bot} → press <b>Start</b>) and send /trade.\n"
        "• I'll guide you card by card — bundle up to 10 cards in one post!\n"
        "• <b>One trade post per member per day</b>, so include everything at once.\n"
        "• Typing /trade here in the group gets tidied away automatically.\n\n"
        "<b>Making a deal</b>\n"
        "• Reply to the post or PM the trader to negotiate.\n"
        "• State card conditions honestly — check /rules.\n\n"
        "<b>When it's traded</b>\n"
        "• DM me /mylistings and tap «✅ Mark as sold / closed» per card.\n\n"
        "Happy trading! 🤝"
    ),
    "buy": (
        "🛒 <b>BUY — LOOKING FOR A CARD?</b>\n\n"
        "<b>Posting a want</b>\n"
        "• Message me privately ({bot} → press <b>Start</b>) and send /buy.\n"
        "• I'll guide you card by card — bundle up to 10 wants in one post!\n"
        "• <b>One WTB post per member per day</b>, so include everything at once.\n"
        "• Typing /buy here in the group gets tidied away automatically.\n\n"
        "<b>Selling to a buyer</b>\n"
        "• Have the card? Reply to their post or PM them directly.\n\n"
        "<b>Found it?</b>\n"
        "• DM me /mylistings and tap «✅ Mark as sold / closed» so people stop offering.\n\n"
        "💡 Tip: /search shows if someone is already selling what you want!"
    ),
    "welcome": (
        "👋 <b>WELCOME TO THE GROUP!</b>\n\n"
        "We're a Pokémon TCG community — trades, sales, meetups and giveaways.\n\n"
        "<b>Getting started</b>\n"
        "• Read the group /rules first.\n"
        "• New members may need to tap the «✅ I'm human» button to unlock chat.\n\n"
        "<b>Where things happen</b>\n"
        "• 🃏 <b>Claim Sales</b> — admin sales; tap <b>🛒 Claim</b> on a card to buy\n"
        "• 🔄 <b>Trades</b> — swap cards\n"
        "• 🛒 <b>Buy</b> — post cards you're hunting for\n"
        "• 📅 <b>Announcement</b> — events &amp; meetups (tap RSVP!)\n"
        "• 🎁 <b>Giveaway</b> — free stuff, tap Join\n\n"
        "<b>Handy bot commands</b>\n"
        "• /listings — latest open listings\n"
        "• /search charizard — find a card\n"
        "• /events — upcoming meetups\n"
        "• /guide — how each topic works\n"
        "• Message me privately for /sell, /trade, /buy guided posts\n\n"
        "Say hi and show us your collection! 🎉"
    ),
    "events": (
        "📅 <b>ANNOUNCEMENTS &amp; EVENTS</b>\n\n"
        "• Meetups, locals and tournaments are posted here.\n"
        "• Tap <b>✅ Going</b> / <b>🤔 Maybe</b> / <b>❌ Can't</b> on an event post — "
        "you can change your answer anytime.\n"
        "• I'll remind everyone 24 hours and 2 hours before each event.\n"
        "• Send /events anytime to see what's coming up.\n\n"
        "See you at the next one! 🔥"
    ),
    "invites": (
        "🤝 <b>INVITE CONTEST — HOW IT WORKS</b>\n\n"
        "Bring friends into the group and climb the leaderboard — the top "
        "inviters win prizes! 🏆\n\n"
        "<b>Getting your link</b>\n"
        "1️⃣ Message me privately ({bot} → press <b>Start</b>).\n"
        "2️⃣ Send <b>/mylink</b> — I'll give you your own invite link.\n"
        "3️⃣ Share it with friends. Everyone who joins with it counts as "
        "<b>your</b> invite, automatically.\n\n"
        "<b>Checking your score</b>\n"
        "• /invites — how many you've brought in &amp; your position\n"
        "• /leaderboard — the current top 10\n\n"
        "<b>The rules</b>\n"
        "• Each person counts once — re-joining doesn't add points.\n"
        "• If someone you invited leaves, that point is removed.\n"
        "• No fake or throwaway accounts — cheaters are disqualified.\n"
        "• Adding yourself or bots doesn't count 🙂\n\n"
        "Good luck — invite your trainer friends! 🎉"
    ),
    "giveaway": (
        "🎁 <b>GIVEAWAYS — HOW IT WORKS</b>\n\n"
        "• Admins post giveaways here with a «🎉 Join giveaway» button.\n"
        "• Tap it to enter — one entry per person, no strings attached.\n"
        "• The winner is picked at random by the bot and announced right here "
        "with a tag, so keep notifications on!\n\n"
        "Good luck, trainers! 🍀"
    ),
}


# what members may type after /guide → which guide they get
GUIDE_ALIASES = {
    "wts": "sell", "sell": "sell", "sale": "sell", "sales": "sell",
    "wtb": "buy", "buy": "buy",
    "trade": "trade", "trades": "trade",
    "claimsales": "claimsales", "claimsale": "claimsales",
    "claim": "claimsales", "claims": "claimsales",
    "welcome": "welcome",
    "events": "events", "event": "events",
    "giveaway": "giveaway", "giveaways": "giveaway",
}

MEMBER_LISTING_GUIDES = ("sell", "buy", "trade")

# the welcome guide once member listings are retired: claim sales only
WELCOME_CLAIMS_ONLY = (
    "👋 <b>WELCOME TO THE GROUP!</b>\n\n"
    "We're a Pokémon TCG community — claim sales, meetups and giveaways.\n\n"
    "<b>Getting started</b>\n"
    "• Read the group /rules first.\n"
    "• Message me privately ({bot} → press <b>Start</b>) so I can DM you.\n\n"
    "<b>Where things happen</b>\n"
    "• 🃏 <b>Claim Sales</b> — tap <b>🛒 Claim</b> on a card to buy, or "
    "<b>💰 Make an offer</b> to negotiate\n"
    "• 📅 <b>Announcement</b> — events &amp; meetups (tap RSVP!)\n"
    "• 🎁 <b>Giveaway</b> — free stuff, tap Join\n\n"
    "<b>Handy bot commands</b>\n"
    "• /want charizard — DM alert when a matching card goes up\n"
    "• /listings — cards on sale right now\n"
    "• /events — upcoming meetups\n"
    "• /guide — how each topic works\n\n"
    "Happy collecting! 🎉"
)


def retired(key: str) -> bool:
    return ((key in MEMBER_LISTING_GUIDES and not member_listings_on())
            or (key == "invites" and not invite_contest_on()))


def guide_text(key: str, bot_username: str) -> str:
    text = GUIDES[key]
    if key == "welcome" and not member_listings_on():
        text = WELCOME_CLAIMS_ONLY
    return text.replace("{bot}", f"@{bot_username}")


def guide_menu() -> str:
    lines = ["📚 <b>Topic guides</b> — send one of these to read it:"]
    if member_listings_on():
        lines += ["/guide wts — selling cards (WTS)",
                  "/guide wtb — looking to buy (WTB)",
                  "/guide trade — trading cards"]
    lines += ["/guide claimsales — buying from admin claim sales",
              "/guide events — events &amp; RSVPs",
              "/guide giveaway — giveaways"]
    return "\n".join(lines)


async def guide_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/guide [wts|wtb|trade|claimsales|events|giveaway] — the how-to guide, by DM."""
    key = GUIDE_ALIASES.get(context.args[0].lower()) if context.args else None
    if key is None:
        text = guide_menu()
    elif retired(key):
        text = LISTINGS_CLOSED
    else:
        text = guide_text(key, context.bot.username)
    await dm_or_redirect(update, context, text, parse_mode=ParseMode.HTML)


async def postguides_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/postguides — post + pin every guide. /postguides sell — just one."""
    group_id = await require_setup(update)
    if group_id is None:
        return
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Posting the guides")
        return

    args = [a.lower() for a in (context.args or [])]
    fresh = "new" in args
    args = [a for a in args if a != "new"]

    keys = [k for k in GUIDES if not retired(k)]
    if args:
        key = args[0]
        if key not in GUIDES or retired(key):
            await update.message.reply_text(
                "Unknown or retired guide. Options: "
                + ", ".join(k for k in GUIDES if not retired(k))
            )
            return
        keys = [key]

    posted, updated, skipped = [], [], []
    for key in keys:
        kwargs = topic_kwargs(key)
        if not kwargs:
            skipped.append(key)
            continue
        text = guide_text(key, context.bot.username)

        # edit the guide already pinned in that topic instead of posting again
        existing = db.get_setting(f"guide_msg_{key}")
        if existing and not fresh:
            try:
                await context.bot.edit_message_text(
                    text, chat_id=group_id, message_id=int(existing),
                    parse_mode=ParseMode.HTML,
                )
                updated.append(key)
                continue
            except Exception as exc:
                if "not modified" in str(exc).lower():
                    updated.append(key)  # already current, nothing to do
                    continue
                # deleted or too old to edit — fall through and post a new one

        msg = await context.bot.send_message(
            group_id, text, parse_mode=ParseMode.HTML, **kwargs
        )
        db.set_setting(f"guide_msg_{key}", msg.message_id)
        try:
            await context.bot.pin_chat_message(
                group_id, msg.message_id, disable_notification=True
            )
        except Exception:
            pass  # pinning needs admin rights
        posted.append(key)

    lines = []
    if updated:
        lines.append("♻️ Guide updated in place (no new post): " + ", ".join(updated))
    if posted:
        lines.append("✅ Guide posted & pinned in: " + ", ".join(posted))
    if skipped:
        lines.append(
            "⏭️ Skipped (no topic assigned yet — use /settopic first): "
            + ", ".join(skipped)
        )
    lines.append("\nTip: /postguides sell new forces a brand-new post.")
    await update.message.reply_text("\n".join(lines))


def register(application):
    application.add_handler(CommandHandler("postguides", postguides_cmd))
    application.add_handler(CommandHandler(["guide", "guides"], guide_cmd))
