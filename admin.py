"""Group admin tools: /setup, welcome + verification for new members, rules, anti-link."""
from telegram import ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import db
from helpers import (
    admin_only_notice,
    display_name,
    dm_or_redirect,
    esc,
    is_group_admin,
    member_listings_on,
    mention,
    posted_as_channel,
    schedule_delete,
    topic_kwargs,
)

TOPIC_KEYS = {
    "claimsales": "admin-only claim sales — members reply 'claim' (your Claim Sales topic)",
    "sell": "member WTS /sell listings (a members' sales topic, if you have one)",
    "buy": "/buy looking-to-buy posts (e.g. your Buy topic)",
    "trade": "/trade listings (e.g. your Trades topic)",
    "welcome": "welcome messages & member verification (e.g. your Welcome topic)",
    "events": "events, RSVP posts & reminders (e.g. your Announcement topic)",
    "giveaway": "giveaways & winner announcements (e.g. your Giveaway topic)",
    "invites": "the invite contest & leaderboard (e.g. your Invite Leaderboard topic)",
    "digest": "the weekly Sunday digest post (defaults to General)",
}

DEFAULT_WELCOME = (
    "Welcome to the group, {name}! 🎉\n"
    "Send /rules to see the group rules, and message me privately — "
    "/help shows everything I can do."
)
DEFAULT_RULES = (
    "1. Be respectful.\n"
    "2. Card conditions must be stated honestly in listings.\n"
    "3. Deals are between buyer and seller — inspect before paying.\n"
    "4. No scalping or off-topic ads."
)


# ---------- setup ----------

async def setup_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat.type not in ("group", "supergroup"):
        await update.message.reply_text("Run /setup inside your TCG group.")
        return
    member = await chat.get_member(update.effective_user.id)
    if member.status not in ("administrator", "creator"):
        await update.message.reply_text("Only a group admin can run /setup.")
        return

    db.set_setting("group_chat_id", chat.id)
    # the owner is only a bootstrap fallback, so it's set once — re-running
    # /setup must not let a passing admin quietly claim it
    if not db.get_setting("owner_id"):
        db.set_setting("owner_id", update.effective_user.id)
    await update.message.reply_text(
        "✅ This group is now linked!\n\n"
        + ("Members can message me privately to use /sell and /trade.\n"
           if member_listings_on() else
           "Members can message me privately for claim-sales checkout.\n")
        + "Admins can use /newevent, /setrules, /setwelcome, /verify on, /antilink on.\n\n"
        "Tip: make me a group admin so I can pin events, verify new members, "
        "and remove spam."
    )


async def settopic_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Send `/settopic <key>` inside a topic to route that kind of post there."""
    group_id = db.get_group_id()
    chat = update.effective_chat

    usage = "\n".join(f"• /settopic {k} — {v}" for k, v in TOPIC_KEYS.items())

    if group_id is None or chat.id != group_id:
        await update.message.reply_text(
            f"Run /settopic inside your linked group, in the topic you're assigning:\n{usage}"
        )
        return
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Assigning topics")
        return

    if not context.args:
        lines = []
        for key in TOPIC_KEYS:
            val = db.get_setting(f"topic_{key}")
            lines.append(f"• {key}: {'✅ set' if val else '— General'}")
        await update.message.reply_text(
            "Current topic assignments:\n" + "\n".join(lines) + f"\n\nUsage:\n{usage}"
        )
        return

    key = context.args[0].lower()
    if key not in TOPIC_KEYS:
        await update.message.reply_text(f"Unknown type '{key}'. Options:\n{usage}")
        return

    if len(context.args) > 1 and context.args[1].lower() == "off":
        db.set_setting(f"topic_{key}", "")
        await update.message.reply_text(f"'{key}' posts will go to General now.")
        return

    thread_id = update.message.message_thread_id
    if thread_id is None:
        db.set_setting(f"topic_{key}", "")
        await update.message.reply_text(
            f"This is the General topic, so '{key}' posts will go to General.\n"
            f"To use a specific topic, send /settopic {key} inside that topic."
        )
    else:
        db.set_setting(f"topic_{key}", thread_id)
        await update.message.reply_text(
            f"✅ Done — {TOPIC_KEYS[key].split(' (')[0]} will be posted in this topic."
        )


async def setmarketplace_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Legacy: sets both sell and trade to the current topic."""
    await update.message.reply_text(
        "Tip: /setmarketplace is replaced by /settopic — e.g. send /settopic sell in "
        "your Claim Sales topic, /settopic trade in Trades, /settopic buy in Buy."
    )


# ---------- new member welcome / verification ----------

async def _send_welcome_msg(context, group_id, text, keyboard=None):
    """Posts to the assigned Welcome topic (or General if none set)."""
    return await context.bot.send_message(
        group_id, text, parse_mode=ParseMode.HTML, reply_markup=keyboard,
        **topic_kwargs("welcome"),
    )


# both go out in one DM, which Telegram caps at 4096 characters
WELCOME_MAX, RULES_MAX = 800, 3000


def welcome_html(user) -> str:
    """The admin's welcome is plain text, like the rules: escaped, so a "<3" or
    "<b>" can't make Telegram reject the message and every new member miss it."""
    text = db.get_setting("welcome", DEFAULT_WELCOME)[:WELCOME_MAX]
    return esc(text).replace("{name}", mention(user.id, user.full_name))


async def _dm_welcome(context, user) -> bool:
    """DMs the welcome text + rules. False if the user never started the bot."""
    welcome = welcome_html(user)
    rules = db.get_setting("rules", DEFAULT_RULES)[:RULES_MAX]
    try:
        await context.bot.send_message(
            user.id,
            f"{welcome}\n\n"
            f"📜 <b>Group rules</b>\n{esc(rules)}\n\n"
            f"Send /help here anytime to see everything I can do for you.",
            parse_mode=ParseMode.HTML,
        )
        return True
    except Exception:
        return False


async def new_members(update: Update, context: ContextTypes.DEFAULT_TYPE):
    group_id = db.get_group_id()
    if group_id is None or update.effective_chat.id != group_id:
        return
    verify_on = db.get_setting("verify", "off") == "on"

    for user in update.message.new_chat_members:
        if user.is_bot:
            continue
        name = mention(user.id, user.full_name)

        if verify_on:
            restricted = True
            try:
                await context.bot.restrict_chat_member(
                    group_id, user.id,
                    permissions=ChatPermissions(can_send_messages=False),
                )
            except Exception:
                restricted = False  # bot isn't admin; fall back to plain welcome

            if restricted:
                keyboard = InlineKeyboardMarkup(
                    [[InlineKeyboardButton("✅ I'm human — let me in!",
                                           callback_data=f"verify:{user.id}")]]
                )
                await _send_welcome_msg(
                    context, group_id,
                    f"Welcome {name}! Tap the button below to unlock chatting. 🔓",
                    keyboard,
                )
                continue

        # welcome + rules go to DM to keep the group clean; if the member never
        # started the bot, leave a short self-deleting pointer in the group
        if await _dm_welcome(context, user):
            continue
        hint = await _send_welcome_msg(
            context, group_id,
            f"👋 Welcome {name}! I couldn't DM you the group guide &amp; rules — "
            f"tap @{context.bot.username}, press <b>Start</b>, then send /help there.",
        )
        schedule_delete(context, hint, delay=300)


async def verify_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    target_id = int(query.data.split(":")[1])
    if query.from_user.id != target_id:
        await query.answer("This button isn't for you 🙂", show_alert=True)
        return

    group_id = db.get_group_id()
    try:
        await context.bot.restrict_chat_member(
            group_id, target_id, permissions=ChatPermissions.all_permissions()
        )
    except Exception:
        pass
    await query.answer("Welcome in!")

    name = mention(query.from_user.id, query.from_user.full_name)
    if await _dm_welcome(context, query.from_user):
        # welcome + rules delivered by DM; shrink the group message and tidy it away
        await query.edit_message_text(
            f"✅ {name} verified — welcome! I've sent you the group guide by DM 📬",
            parse_mode=ParseMode.HTML,
        )
        schedule_delete(context, query.message, delay=300)
    else:
        await query.edit_message_text(
            welcome_html(query.from_user) +
            f"\n\n💡 Tap @{context.bot.username}, press <b>Start</b>, then send /help "
            f"to get the rules &amp; guide by DM.",
            parse_mode=ParseMode.HTML,
        )


# ---------- rules / welcome text ----------

async def rules_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rules = db.get_setting("rules", DEFAULT_RULES)
    await dm_or_redirect(
        update, context, f"📜 <b>Group rules</b>\n{esc(rules)}",
        parse_mode=ParseMode.HTML,
    )


async def setrules_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Changing the rules")
        return
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        await update.message.reply_text("Usage: /setrules <the rules text>")
        return
    if len(text) > RULES_MAX:
        await update.message.reply_text(
            f"That's {len(text)} characters — please keep the rules under {RULES_MAX} "
            f"so they fit in one message with the welcome."
        )
        return
    db.set_setting("rules", text)
    await update.message.reply_text("Rules updated ✅")


async def setwelcome_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Changing the welcome message")
        return
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setwelcome <text>  — use {name} where the member's name should go."
        )
        return
    if len(text) > WELCOME_MAX:
        await update.message.reply_text(
            f"That's {len(text)} characters — please keep the welcome under "
            f"{WELCOME_MAX}; the rules are sent along with it."
        )
        return
    db.set_setting("welcome", text)
    await update.message.reply_text("Welcome message updated ✅")


# ---------- toggles ----------

async def _toggle(update, context, key: str, label: str, default: str = "off"):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, f"/{key}")
        return
    arg = (context.args[0].lower() if context.args else "")
    if arg not in ("on", "off"):
        current = db.get_setting(key, default)
        await update.message.reply_text(f"{label} is currently {current}. Usage: /{key} on|off")
        return
    db.set_setting(key, arg)
    await update.message.reply_text(f"{label} turned {arg} ✅")


async def verify_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _toggle(update, context, "verify", "New-member verification")


async def antilink_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _toggle(update, context, "antilink", "Invite-link filter")


async def autolist_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _toggle(update, context, "autolist",
                  "Auto-capture of posts in marketplace topics", default="on")


async def claimsonly_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _toggle(update, context, "claimsonly",
                  "Claims-only mode in the sell topic (admins post, members reply claim)",
                  default="on")


async def postlimit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _toggle(update, context, "postlimit",
                  "Daily post limit (one WTS/WTB/trade post per member per day)",
                  default="on")


async def requiretemplate_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _toggle(update, context, "claimtemplate",
                  "Require the Card/Price template for claim-sales posts",
                  default="on")


async def expiry_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Changing listing expiry")
        return
    arg = context.args[0].lower() if context.args else ""
    if arg == "off":
        db.set_setting("expiry_days", "off")
        await update.message.reply_text("Listing auto-expiry turned off ✅")
    elif arg.isdigit() and int(arg) >= 2:
        db.set_setting("expiry_days", arg)
        await update.message.reply_text(
            f"Listings now auto-close after {arg} days (sellers get a renewal "
            f"reminder a day before). Claim-sales stock never expires ✅"
        )
    else:
        current = db.get_setting("expiry_days", "14")
        await update.message.reply_text(
            f"Listing auto-expiry: {current}"
            + ("" if current == "off" else " days")
            + "\nUsage: /expiry 14 or /expiry off (minimum 2 days)"
        )


async def setpayment_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Setting payment instructions")
        return
    text = update.message.text.partition(" ")[2].strip()
    if not text:
        current = db.get_setting("payment", "(not set)")
        await update.message.reply_text(
            f"Current payment instructions:\n{current}\n\n"
            f"Usage: /setpayment PayNow 91234567 (John) — include reference & listing #"
        )
        return
    db.set_setting("payment", text)
    await update.message.reply_text("Payment instructions updated ✅")


async def _tell_released_buyer(context, listing):
    """/reopen took a card back from whoever had claimed it: their unpaid
    invoice still asks for its price, so cancel that and let them know."""
    if listing["status"] != "claimed" or not listing["claimed_by"]:
        return
    cancelled = False
    for inv in db.invoices_with_listing(listing["id"], ("unpaid",)):
        if inv["user_id"] == listing["claimed_by"]:
            cancelled |= db.set_invoice_status(inv["id"], "cancelled", only_from=("unpaid",))
    note = (f"🔓 An admin released your claim on <b>#{listing['id']} "
            f"{esc(listing['card'])}</b>, so it's no longer in your cart.")
    if cancelled:
        note += ("\n⚠️ <b>Please don't pay your last invoice</b> — it included this card "
                 "and has been cancelled. Send /invoice for a new one if you have other "
                 "cards. Already paid? Send the screenshot here and an admin will sort it out.")
    try:
        await context.bot.send_message(listing["claimed_by"], note, parse_mode=ParseMode.HTML)
    except Exception:
        pass  # never started the bot


async def reopen_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Reopening listings")
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /reopen 12  (makes a claimed/closed listing open again)")
        return
    listing_id = int(context.args[0])
    before = db.get_listing(listing_id)
    confirmed = len(context.args) > 1 and context.args[1].lower() == "confirm"
    if db.invoices_with_listing(listing_id, ("submitted",)):
        await update.message.reply_text(
            f"⚠️ The buyer of #{listing_id} has sent payment proof that's still waiting "
            f"for you. Approve or reject that first — if you reject it, /reopen works."
        )
        return
    if db.invoices_with_listing(listing_id, ("paid",)) and not confirmed:
        await update.message.reply_text(
            f"⚠️ #{listing_id} has been paid for. Reopening it would let someone else "
            f"buy it too.\n\nIf you've refunded the buyer: /reopen {listing_id} confirm"
        )
        return
    if db.reopen_listing(listing_id):
        await _tell_released_buyer(context, before)
        import trading  # local import: trading imports helpers, not admin
        # redraw the post: drop the 🔒 CLAIMED stamp, bring the Claim/Offer buttons back
        await trading.refresh_group_post(context, db.get_listing(listing_id))
        await update.message.reply_text(
            f"Listing #{listing_id} is open again ✅ (claim released)"
        )
    else:
        await update.message.reply_text(f"No claimed or closed listing #{listing_id} found.")


# ---------- admin-only topics (read-only for members) ----------

def _adminonly_topics() -> set[int]:
    raw = db.get_setting("adminonly_topics", "")
    return {int(x) for x in raw.split(",") if x.strip().lstrip("-").isdigit()}


def _save_adminonly_topics(topics: set[int]):
    db.set_setting("adminonly_topics", ",".join(str(t) for t in sorted(topics)))


async def adminonly_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Sent inside a topic, locks/unlocks it so only admins may post there."""
    group_id = db.get_group_id()
    chat = update.effective_chat
    if group_id is None or chat.id != group_id:
        await update.message.reply_text(
            "Run /adminonly inside the group, in the topic you want to make admin-only."
        )
        return
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Locking topics")
        return
    thread_id = update.message.message_thread_id
    if thread_id is None:
        await update.message.reply_text(
            "Send /adminonly inside the specific topic you want to lock (not General)."
        )
        return
    topics = _adminonly_topics()
    if thread_id in topics:
        topics.discard(thread_id)
        _save_adminonly_topics(topics)
        await update.message.reply_text("🔓 This topic is open to everyone again.")
    else:
        topics.add(thread_id)
        _save_adminonly_topics(topics)
        await update.message.reply_text(
            "🔒 This topic is now <b>admin-only</b>. Members' messages here will be "
            "removed with a friendly note pointing them to General.",
            parse_mode=ParseMode.HTML,
        )


async def adminonly_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Removes non-admin posts in locked topics and tells them where to chat."""
    group_id = db.get_group_id()
    msg = update.effective_message
    if (
        group_id is None
        or update.effective_chat.id != group_id
        or msg is None
        or msg.message_thread_id is None
        or msg.message_thread_id not in _adminonly_topics()
    ):
        return
    # anonymous admins post as the group itself — always allowed
    if msg.sender_chat is not None and msg.sender_chat.id == group_id:
        return
    if posted_as_channel(msg, group_id):
        try:
            await msg.delete()  # a channel identity is never an admin
        except Exception:
            pass
        return
    if msg.from_user is None or msg.from_user.is_bot:
        return
    if await is_group_admin(context, msg.from_user.id):
        return
    # marketplace topics police themselves (claims-only / auto-listing); locking
    # one must not scold buyers for a legitimate "claim" or "Offer 60" reply
    import trading  # local import: trading imports helpers, not admin
    if trading._topic_kind(msg.message_thread_id) is not None:
        return
    try:
        await msg.delete()
    except Exception:
        pass  # needs delete permission
    warn = await context.bot.send_message(
        group_id,
        f"🔒 {mention(msg.from_user.id, display_name(msg.from_user))} — this topic is "
        f"admin-only (announcements &amp; commands). Please chat in the General topic "
        f"instead 🙂",
        parse_mode=ParseMode.HTML,
        message_thread_id=msg.message_thread_id,
    )
    schedule_delete(context, warn)


# ---------- anti invite-link spam ----------

async def link_filter(update: Update, context: ContextTypes.DEFAULT_TYPE):
    group_id = db.get_group_id()
    msg = update.effective_message
    if (
        group_id is None
        or update.effective_chat.id != group_id
        or db.get_setting("antilink", "off") != "on"
        or msg is None
    ):
        return
    text = (msg.text or msg.caption or "").lower()
    if "t.me/joinchat" not in text and "t.me/+" not in text:
        return
    if await is_group_admin(context, update.effective_user.id):
        return
    try:
        await msg.delete()
        await context.bot.send_message(
            group_id,
            f"🧹 Removed an invite link from {mention(update.effective_user.id, update.effective_user.full_name)}.",
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass  # needs delete permission; ignore if not admin


def register(application):
    application.add_handler(CommandHandler("setup", setup_cmd))
    application.add_handler(CommandHandler("settopic", settopic_cmd))
    application.add_handler(CommandHandler("setmarketplace", setmarketplace_cmd))
    application.add_handler(CommandHandler("rules", rules_cmd))
    application.add_handler(CommandHandler("setrules", setrules_cmd))
    application.add_handler(CommandHandler("setwelcome", setwelcome_cmd))
    application.add_handler(CommandHandler("verify", verify_cmd))
    application.add_handler(CommandHandler("antilink", antilink_cmd))
    application.add_handler(CommandHandler("autolist", autolist_cmd))
    application.add_handler(CommandHandler("claimsonly", claimsonly_cmd))
    application.add_handler(CommandHandler("adminonly", adminonly_cmd))
    application.add_handler(CommandHandler("postlimit", postlimit_cmd))
    application.add_handler(CommandHandler("requiretemplate", requiretemplate_cmd))
    application.add_handler(CommandHandler("expiry", expiry_cmd))
    application.add_handler(CommandHandler("setpayment", setpayment_cmd))
    application.add_handler(CommandHandler("reopen", reopen_cmd))
    application.add_handler(
        MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, new_members)
    )
    application.add_handler(CallbackQueryHandler(verify_callback, pattern=r"^verify:\d+$"))
    # group=1 so it runs alongside (not instead of) command handlers
    application.add_handler(
        MessageHandler(filters.ChatType.GROUPS & (filters.TEXT | filters.CAPTION), link_filter),
        group=1,
    )
    # group=4: locked-topic guard, its own group so the other filters don't shadow it
    application.add_handler(
        MessageHandler(
            filters.ChatType.GROUPS & ~filters.COMMAND & ~filters.StatusUpdate.ALL,
            adminonly_filter,
        ),
        group=4,
    )
