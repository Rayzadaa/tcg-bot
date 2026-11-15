"""Real-dispatch test: the production handler stack, fed real Telegram updates.

selftest.py calls handlers directly, so it can't see what happens *between*
them: which handler group catches an update, what an ApplicationHandlerStop
blocks, how filters treat an edited message. This builds the actual
Application via bot.register_all, sends genuine update JSON through
process_update, and swaps only the network layer for a recorder.

Run with:  python dispatchtest.py      (exits non-zero on any failure)
"""
import asyncio
import json
import logging
import os
import tempfile
import time
import traceback

os.environ.setdefault("BOT_TOKEN", "123456:" + "A" * 35)
os.environ.setdefault("TIMEZONE", "Asia/Singapore")
os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(prefix="tcgbot-dispatch-"), "d.db")
logging.disable(logging.CRITICAL)

import config  # noqa: E402

config.init()
import db  # noqa: E402

db.init_db()

from telegram import Update  # noqa: E402
from telegram.ext import Application  # noqa: E402
from telegram.request import BaseRequest  # noqa: E402

import bot as botmod  # noqa: E402
import tgrules  # noqa: E402
import helpers  # noqa: E402

GROUP = -1001234567890
ADMIN_A, ADMIN_B, BOT_ID = 10, 11, 999
CLAIM_TOPIC, WTS_TOPIC, LOCKED_TOPIC = 42, 43, 77
CHANNEL_BOT = {"id": 136817688, "is_bot": True, "first_name": "Channel",
               "username": "Channel_Bot"}
USERS = {}

ADMIN_RIGHTS = {
    "status": "administrator", "can_be_edited": False, "is_anonymous": False,
    "can_manage_chat": True, "can_delete_messages": True,
    "can_manage_video_chats": True, "can_restrict_members": True,
    "can_promote_members": False, "can_change_info": True, "can_invite_users": True,
    "can_post_stories": True, "can_edit_stories": True, "can_delete_stories": True,
    "can_pin_messages": True,
}


def person(uid, name, username=None):
    USERS[uid] = {"id": uid, "is_bot": False, "first_name": name}
    if username:
        USERS[uid]["username"] = username
    return USERS[uid]


class Recorder(BaseRequest):
    """Stands in for Telegram: records every Bot API call, answers plausibly."""

    def __init__(self):
        self.calls, self.mid = [], 20000
        self.unreachable = set()  # members who never pressed Start on the bot

    async def initialize(self):
        pass

    async def shutdown(self):
        pass

    @property
    def read_timeout(self):
        return 5

    def _message(self, p, **extra):
        self.mid += 1
        chat_id = int(p.get("chat_id") or 0)
        m = {"message_id": self.mid, "date": int(time.time()),
             "chat": {"id": chat_id, "type": "supergroup" if chat_id < 0 else "private"},
             "from": {"id": BOT_ID, "is_bot": True, "first_name": "Ryujin"}}
        for key in ("text", "caption"):
            if key in p:
                m[key] = p[key]
        m.update(extra)
        return m

    async def do_request(self, url, method, request_data=None, read_timeout=None,
                         write_timeout=None, connect_timeout=None, pool_timeout=None):
        name = url.rsplit("/", 1)[-1]
        p = dict(request_data.parameters) if request_data else {}
        self.calls.append((name, p))
        if (name in ("sendMessage", "sendPhoto", "sendDocument")
                and int(p.get("chat_id") or 0) in self.unreachable):
            return 403, json.dumps({"ok": False, "error_code": 403, "description":
                                    "Forbidden: bot can't initiate conversation with a user"
                                    }).encode()
        text = p.get("text") if "text" in p else p.get("caption")
        if name == "answerCallbackQuery":
            broken = tgrules.check(name, alert=p.get("text"))
        else:
            broken = tgrules.check(name, text, p.get("parse_mode"),
                                   caption="caption" in p, markup=p.get("reply_markup"))
        if broken:  # refuse it, exactly as Telegram would — and it was never sent
            self.calls[-1] = (name + " (refused)", p)
            return 400, json.dumps({"ok": False, "error_code": 400,
                                    "description": f"Bad Request: {broken}"}).encode()
        if name == "getMe":
            r = {"id": BOT_ID, "is_bot": True, "first_name": "Ryujin",
                 "username": "RyujinBot", "can_join_groups": True,
                 "can_read_all_group_messages": True, "supports_inline_queries": False}
        elif name in ("sendMessage", "forwardMessage", "editMessageText",
                      "editMessageCaption"):
            r = self._message(p)
        elif name in ("sendPhoto", "sendDocument"):
            r = self._message(p, photo=[{"file_id": "x", "file_unique_id": "x",
                                         "width": 1, "height": 1}])
        elif name == "getChatAdministrators":
            r = [dict(ADMIN_RIGHTS, user=USERS[i]) for i in (ADMIN_A, ADMIN_B)]
        elif name == "getChatMember":
            uid = int(p["user_id"])
            r = (dict(ADMIN_RIGHTS, user={"id": uid, "is_bot": uid == BOT_ID,
                                          "first_name": "x"})
                 if uid in (BOT_ID, ADMIN_A, ADMIN_B)
                 else {"status": "member", "user": {"id": uid, "is_bot": False,
                                                    "first_name": "x"}})
        else:
            r = True
        return 200, json.dumps({"ok": True, "result": r}).encode()

    def to(self, chat_id):
        return [p.get("text") or p.get("caption") or "" for n, p in self.calls
                if n in ("sendMessage", "sendPhoto", "sendDocument")
                and int(p.get("chat_id") or 0) == chat_id]

    def deleted(self):
        return [int(p["message_id"]) for n, p in self.calls if n == "deleteMessage"]

    def sent(self, name="sendMessage"):
        return [p for n, p in self.calls if n == name]

    def answers(self):
        return [p.get("text") for n, p in self.calls if n == "answerCallbackQuery"]


NET = Recorder()
APP = None
ERRORS = []
RESULTS = []
_ids = {"update": 1000, "message": 100}


def check(name, ok, detail=""):
    RESULTS.append((name, bool(ok)))
    print(f"{'  PASS  ' if ok else '  FAIL  '}{name}" + (f"  — {detail}" if detail and not ok else ""))


def section(title):
    print(f"\n=== {title} ===")


def _next(kind):
    _ids[kind] += 1
    return _ids[kind]


def _entities(text, key):
    if text and text.startswith("/"):
        return {key: [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]}
    return {}


def group_post(sender, text=None, caption=None, photo=False, topic=None, reply_to=None,
               reply_from=None, edit_of=None, sender_chat=None, **extra):
    """A group message (or, with edit_of=<message id>, an edit of one)."""
    mid = edit_of or _next("message")
    chat = {"id": GROUP, "type": "supergroup", "title": "Ryujin TCG", "is_forum": True}
    m = {"message_id": mid, "date": int(time.time()), "chat": chat, "from": sender}
    if sender_chat:
        m["sender_chat"] = sender_chat
    if text is not None:
        m["text"] = text
        m.update(_entities(text, "entities"))
    if caption is not None:
        m["caption"] = caption
        m.update(_entities(caption, "caption_entities"))
    if photo:
        m["photo"] = [{"file_id": f"p{mid}", "file_unique_id": f"u{mid}",
                       "width": 9, "height": 9}]
    if topic:
        m["message_thread_id"], m["is_topic_message"] = topic, True
    if topic or reply_to:
        # a top-level topic post "replies" to the topic's root message
        m["reply_to_message"] = {
            "message_id": reply_to or topic, "date": int(time.time()), "chat": chat,
            "from": reply_from or {"id": BOT_ID, "is_bot": True, "first_name": "Ryujin"},
            **({"message_thread_id": topic} if topic else {})}
    if edit_of:
        m["edit_date"] = int(time.time()) + 5
    m.update(extra)
    return {"update_id": _next("update"),
            ("edited_message" if edit_of else "message"): m}, mid


def private(sender, text, edit_of=None):
    mid = edit_of or _next("message")
    m = {"message_id": mid, "date": int(time.time()), "from": sender, "text": text,
         "chat": {"id": sender["id"], "type": "private", "first_name": sender["first_name"]},
         **_entities(text, "entities")}
    if edit_of:
        m["edit_date"] = int(time.time()) + 5
    return {"update_id": _next("update"),
            ("edited_message" if edit_of else "message"): m}, mid


def button(sender, data, in_group_message=None):
    """A button tap — in the sender's DM, or on a group message by its id."""
    chat = ({"id": GROUP, "type": "supergroup", "title": "Ryujin TCG", "is_forum": True}
            if in_group_message else {"id": sender["id"], "type": "private"})
    return {"update_id": _next("update"), "callback_query": {
        "id": str(_next("update")), "from": sender, "chat_instance": "c", "data": data,
        "message": {"message_id": in_group_message or _next("message"),
                    "date": int(time.time()), "chat": chat,
                    "from": {"id": BOT_ID, "is_bot": True, "first_name": "Ryujin"},
                    "text": "x"}}}


async def send(update_json):
    helpers._admin_cache["ts"] = 0
    NET.calls.clear()
    await APP.process_update(Update.de_json(update_json, APP.bot))


async def boot():
    global APP
    APP = (Application.builder().token(os.environ["BOT_TOKEN"])
           .request(NET).get_updates_request(Recorder()).build())
    botmod.register_all(APP)

    async def on_error(update, context):
        ERRORS.append("".join(traceback.format_exception(context.error)))
    APP.add_error_handler(on_error)
    await APP.initialize()
    person(ADMIN_A, "RyanAdmin")
    person(ADMIN_B, "AdminB")
    for key, val in (("group_chat_id", GROUP), ("owner_id", ADMIN_A),
                     ("topic_claimsales", CLAIM_TOPIC), ("topic_sell", WTS_TOPIC),
                     ("adminonly_topics", LOCKED_TOPIC), ("antilink", "on"),
                     ("paynow_proxy", "53513698J")):
        db.set_setting(key, val)


# ---------- scenarios ----------

async def test_edits():
    section("Edited messages")
    max_ = person(555, "Max")
    fer = person(777, "Fernando")
    bob = person(888, "Bob")
    admin = USERS[ADMIN_A]

    upd, post = group_post(max_, text="WTS Charizard ex 199/165 NM, S$80 ono", topic=WTS_TOPIC)
    await send(upd)
    await send(group_post(max_, text="WTS Charizard ex 199/165 NM, S$75 ono",
                          topic=WTS_TOPIC, edit_of=post)[0])
    mine = db.user_listings_all(555)
    check("fixing a typo in a WTS post keeps the post", post not in NET.deleted())
    check("...and doesn't create a second listing", len(mine) == 1)
    check("...and the listing follows the edit", mine and "S$75" in mine[0]["card"])

    upd, card = group_post(admin, caption="Card: Pikachu V\nPrice: S$110\nGrade: PSA 10",
                           photo=True, topic=CLAIM_TOPIC)
    await send(upd)
    await send(group_post(admin, caption="Card: Pikachu V\nPrice: S$95\nGrade: PSA 10",
                          photo=True, topic=CLAIM_TOPIC, edit_of=card)[0])
    stock = [r for r in db.shop_listings() if r["source_message_id"] == card]
    check("editing a claim-sale caption doesn't duplicate the card", len(stock) == 1)
    check("...and the new price is what buyers pay",
          stock and stock[0]["price_or_want"] == "S$95")

    await send(group_post(admin, caption="SOLD OUT", photo=True, topic=CLAIM_TOPIC,
                          edit_of=card)[0])
    check("a caption edited to 'SOLD' doesn't delete the post or lose the price",
          card not in NET.deleted()
          and db.get_listing(stock[0]["id"])["price_or_want"] == "S$95")

    # a claimed card's price changes -> the buyer hears about it
    await send(group_post(fer, text="claim", topic=CLAIM_TOPIC, reply_to=card,
                          reply_from=admin)[0])
    await send(group_post(admin, caption="Card: Pikachu V\nPrice: S$90\nGrade: PSA 10",
                          photo=True, topic=CLAIM_TOPIC, edit_of=card)[0])
    check("repricing a claimed card by editing its caption tells the buyer",
          any("updated the card you claimed" in t for t in NET.to(777)))

    upd, chat = group_post(bob, text="anyone selling 151 boxes?")
    await send(upd)
    await send(group_post(bob, text="join t.me/+AbCdEf", edit_of=chat)[0])
    check("an invite link edited in later is still removed", chat in NET.deleted())

    upd, cmd = private(max_, "/version")
    await send(upd)
    await send(private(max_, "/version ", edit_of=cmd)[0])
    check("an edited command doesn't run again", not NET.to(555))

    db.set_setting("postlimit", "off")
    await send(private(bob, "/sell")[0])
    upd, answer = private(bob, "Charizrd ex")
    await send(upd)
    await send(private(bob, "Charizard ex", edit_of=answer)[0])
    check("an edit mid-/sell is ignored rather than crashing the flow", not ERRORS)
    await send(private(bob, "/cancel")[0])


async def test_forged_buttons():
    section("Forged button taps (data sent without the button)")
    bob = USERS[888]
    max_card = db.add_listing(555, "Max", "sell", "Gengar VMAX", "PSA 9", "S$400", None)
    anon_card = db.add_listing(GROUP, "Admin Team", "sell", "Mew ex", "PSA 10", "S$150",
                               None, shop=1)
    team_card = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Lugia V", "PSA 10",
                               "S$900", None, shop=1)
    offer = db.add_offer(max_card, 777, "Fernando", 350.0)

    for data, label, held in (
        (f"ofr:{offer}:acc", "accept an offer on someone else's card",
         lambda: db.get_offer(offer)["status"] == "pending"),
        (f"close:{max_card}", "close someone else's listing",
         lambda: db.get_listing(max_card)["status"] == "open"),
        (f"dealbuy:{max_card}", "'I bought this' on a listing still for sale",
         lambda: not NET.to(555)),
        (f"dealbuy:{anon_card}", "'I bought this' on an anonymous-admin card",
         lambda: not NET.to(GROUP)),
        ("payok:1:yes", "approve a payment", lambda: "Admins only." in NET.answers()),
    ):
        await send(button(bob, data))
        check(f"a member can't {label}", held(), str(NET.answers()))

    # ✏️ Edit on one card, then on another: the second tap must switch cards
    card_a = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Card A", "PSA 9", "S$10",
                            None, shop=1)
    card_b = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Card B", "PSA 9", "S$20",
                            None, shop=1)
    await send(button(USERS[ADMIN_B], f"ledit:{card_a}"))
    await send(button(USERS[ADMIN_B], f"ledit:{card_b}"))
    switched = any(n == "editMessageText" and "Card B" in (p.get("text") or "")
                   for n, p in NET.calls)
    await send(button(USERS[ADMIN_B], f"lfld:{card_b}:price"))
    await send(private(USERS[ADMIN_B], "S$25")[0])
    check("tapping ✏️ Edit on a second card switches to it",
          switched and db.get_listing(card_b)["price_or_want"] == "S$25"
          and db.get_listing(card_a)["price_or_want"] == "S$10")

    # a button from a menu that no longer exists gets an answer, not a spinner
    await send(button(bob, "editf:title"))
    check("an expired button says so instead of spinning",
          any("expired" in (a or "") for a in NET.answers()))

    await send(button(USERS[ADMIN_B], f"close:{team_card}"))
    check("any admin can mark another admin's shop card sold (/stock)",
          db.get_listing(team_card)["status"] == "closed")
    check("...and Mark as sold finishes without crashing", not ERRORS,
          ERRORS[-1].splitlines()[-1] if ERRORS else "")


async def test_channel_identities():
    section("Posting 'as a channel'")
    admin = USERS[ADMIN_A]
    their_channel = {"id": -1009998887776, "type": "channel", "title": "Bob's Cards"}
    upd, card = group_post(admin, caption="Card: Charizard\nPrice: S$500", photo=True,
                           topic=CLAIM_TOPIC)
    await send(upd)

    upd, ad = group_post(CHANNEL_BOT, text="DM me, cheaper!", topic=CLAIM_TOPIC,
                         reply_to=card, reply_from=admin, sender_chat=their_channel)
    await send(upd)
    check("a channel identity can't get around claims-only", ad in NET.deleted())

    upd, ad2 = group_post(CHANNEL_BOT, text="buy my stuff", topic=LOCKED_TOPIC,
                          sender_chat=their_channel)
    await send(upd)
    check("a channel identity can't post in a locked topic", ad2 in NET.deleted())

    upd, news = group_post(CHANNEL_BOT, text="📣 Drop this Saturday!",
                           sender_chat={"id": -1001112223334, "type": "channel",
                                        "title": "Ryujin TCG"},
                           is_automatic_forward=True)
    await send(upd)
    check("the group's own linked-channel posts are left alone", news not in NET.deleted())

    upd, anon = group_post({"id": 1087968824, "is_bot": True, "first_name": "Group",
                            "username": "GroupAnonymousBot"}, text="Restock 8pm",
                           topic=LOCKED_TOPIC,
                           sender_chat={"id": GROUP, "type": "supergroup", "title": "R"})
    await send(upd)
    check("anonymous admins can still post in a locked topic", anon not in NET.deleted())


def _buttons(params):
    """Every button on a recorded send/edit, as (text, callback_data or url)."""
    markup = params.get("reply_markup") or {}
    if isinstance(markup, str):
        markup = json.loads(markup)
    return [(b["text"], b.get("callback_data") or b.get("url"))
            for row in markup.get("inline_keyboard", []) for b in row]


async def post_card(caption):
    """An admin posts a templated claim-sale card; returns (listing, bot reply id)."""
    upd, mid = group_post(USERS[ADMIN_A], caption=caption, photo=True, topic=CLAIM_TOPIC)
    await send(upd)
    listing = db.listings_by_message(mid)[0]
    reply = next(p for p in NET.sent() if "#%d" % listing["id"] in (p.get("text") or ""))
    return listing, reply


async def test_claim_and_offer_buttons():
    section("🛒 Claim and 💰 Offer buttons")
    import trading
    fer, bob = USERS[777], USERS[888]
    ann = person(999001, "Ann")

    card, reply = await post_card("Card: Umbreon VMAX Alt\nPrice: S$300\nGrade: PSA 10")
    lid, post = card["id"], db.get_listing(card["id"])["message_id"]
    kinds = dict(_buttons(reply))
    check("a new claim-sale card gets 🛒 Claim and 💰 Make an offer buttons",
          kinds.get("🛒 Claim") == f"buy:{lid}"
          and (kinds.get("💰 Make an offer") or "").endswith(f"?start=offer_{lid}"))

    await send(button(fer, f"buy:{lid}", in_group_message=post))
    listing = db.get_listing(lid)
    check("tapping 🛒 Claim claims the card", listing["claimed_by"] == 777)
    check("...the buyer gets the claim DM and a confirmation pop-up",
          any("You claimed listing" in t for t in NET.to(777))
          and any("You claimed" in (a or "") for a in NET.answers()))
    check("...the group sees '✅ Claimed by' under the card",
          any("Claimed</b> by" in t for t in NET.to(GROUP)))
    redraw = [p for p in NET.sent("editMessageText") if int(p["message_id"]) == post]
    check("...and the card's buttons switch to 'claimed'",
          redraw and "claimed by Fernando" in redraw[-1]["text"]
          and not any(d == f"buy:{lid}" for _, d in _buttons(redraw[-1])))

    await send(button(bob, f"buy:{lid}", in_group_message=post))
    check("a second tap loses: first claim wins",
          db.get_listing(lid)["claimed_by"] == 777
          and any("just claimed by someone else" in (a or "") for a in NET.answers()))

    # reply-claims still work alongside the button, and hide the buttons too
    card2, _ = await post_card("Card: Espeon VMAX\nPrice: S$120")
    post2 = db.get_listing(card2["id"])["message_id"]
    await send(group_post(bob, text="claim", topic=CLAIM_TOPIC,
                          reply_to=card2["source_message_id"],
                          reply_from=USERS[ADMIN_A])[0])
    redraw2 = [p for p in NET.sent("editMessageText") if int(p["message_id"]) == post2]
    check("replying 'claim' still works, and hides the buttons",
          db.get_listing(card2["id"])["claimed_by"] == 888
          and redraw2 and not _buttons(redraw2[-1])[0][1].startswith("buy:"))

    await send(private(USERS[ADMIN_A], f"/reopen {lid}")[0])
    redraw = [p for p in NET.sent("editMessageText") if int(p["message_id"]) == post]
    check("/reopen brings the buttons back",
          db.get_listing(lid)["status"] == "open"
          and redraw and (f"buy:{lid}") in dict(_buttons(redraw[-1])).values())

    # a buyer who never started the bot is sent to it, and lands on their cart
    NET.unreachable.add(999001)
    await send(button(ann, f"buy:{lid}", in_group_message=post))
    opened = [p.get("url") for n, p in NET.calls if n == "answerCallbackQuery"]
    check("a buyer I can't DM yet is opened straight into my chat",
          db.get_listing(lid)["claimed_by"] == 999001
          and any((u or "").endswith("?start=cart") for u in opened))
    NET.unreachable.discard(999001)
    await send(private(ann, "/start cart")[0])
    check("...and pressing Start shows their cart",
          any("Cart" in t and "Umbreon" in t for t in NET.to(999001)))

    # 💰 Make an offer: deep link -> amount -> the usual admin review
    card3, _ = await post_card("Card: Sylveon VMAX\nPrice: S$200")
    await send(private(bob, f"/start offer_{card3['id']}")[0])
    check("💰 Make an offer asks for an amount in DM",
          any("Make an offer" in t and "S$200" in t for t in NET.to(888)))
    await send(private(bob, "about ninety")[0])
    check("...a non-number is asked again", any("just the amount" in t for t in NET.to(888)))
    await send(private(bob, "180")[0])
    offer = db.pending_offer(card3["id"], 888)
    check("...the amount becomes an offer for the admins to review",
          offer is not None and offer["amount"] == 180.0
          and any("New offer" in t for t in NET.to(ADMIN_A) + NET.to(ADMIN_B)))
    await send(private(fer, f"/start offer_{lid}")[0])
    check("an offer on a card that's already claimed is refused",
          any("isn't available" in t for t in NET.to(777))
          and db.pending_offer(lid, 777) is None)
    await send(private(fer, "/start")[0])
    check("a plain /start still shows the help",
          any("what you can do" in t for t in NET.to(777)))

    # the winner double-tapping must not be told they lost
    card4, _ = await post_card("Card: Glaceon VMAX\nPrice: S$90")
    post4 = db.get_listing(card4["id"])["message_id"]
    await send(button(fer, f"buy:{card4['id']}", in_group_message=post4))
    await send(button(fer, f"buy:{card4['id']}", in_group_message=post4))
    check("the winner's double tap says the card is theirs, not taken",
          any("already yours" in (a or "") for a in NET.answers())
          and not any("someone else" in (a or "") for a in NET.answers()))

    # tapping 💰 Offer on a second card switches to that card
    card5, _ = await post_card("Card: Leafeon VMAX\nPrice: S$80")
    card6, _ = await post_card("Card: Flareon VMAX\nPrice: S$70")
    await send(private(ann, f"/start offer_{card5['id']}")[0])
    await send(private(ann, f"/start offer_{card6['id']}")[0])
    switched = any("Flareon" in t for t in NET.to(999001))
    await send(private(ann, "65")[0])
    check("a second 💰 Offer tap opens that card instead of cancelling",
          switched and db.pending_offer(card6["id"], 999001) is not None
          and db.pending_offer(card5["id"], 999001) is None)

    # money sent after the 24-hour release is never silently dropped
    card7, _ = await post_card("Card: Jolteon VMAX\nPrice: S$75")
    await send(button(bob, f"buy:{card7['id']}",
                      in_group_message=db.get_listing(card7["id"])["message_id"]))
    late_inv = db.add_invoice(888, "Bob", str(card7["id"]), 75.0, "Meetup", 0.0, 75.0)
    with db.get_conn() as conn:
        conn.execute("UPDATE listings SET claimed_at = datetime('now', '-25 hours') "
                     "WHERE id = ?", (card7["id"],))
    db.release_unpaid_claim(card7["id"], 888, 24)
    screenshot, _ = private(bob, "x")
    shot = screenshot["message"]
    del shot["text"]
    shot.pop("entities", None)
    shot["photo"] = [{"file_id": "pay", "file_unique_id": "pay", "width": 9, "height": 9}]
    await send(screenshot)
    flagged = [t for t in NET.to(ADMIN_A) if "CANCELLED invoice" in t]
    check("a late payment screenshot reaches the admins, flagged",
          db.get_invoice(late_inv)["status"] == "cancelled" and flagged
          and any(n == "forwardMessage" and int(p["chat_id"]) == ADMIN_A
                  for n, p in NET.calls))
    check("...and the buyer is told it's with the admins, not ignored",
          any("sent your screenshot to the admins" in t for t in NET.to(888)))

    # cards posted before the buttons existed get them once, after deploy
    old_card = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Old Stock", "PSA 9",
                              "S$90", None, source="member", source_message_id=8999,
                              shop=1)
    db.set_listing_message(old_card, 9000, source_message_id=8999)
    real_sleep, trading.asyncio = trading.asyncio, type(
        "A", (), {"sleep": staticmethod(lambda s: asyncio.sleep(0))})
    try:
        NET.calls.clear()
        job = type("Ctx", (), {"bot": APP.bot})()
        await trading.add_claim_buttons_job(job)
        await trading.add_claim_buttons_job(job)  # second run is a no-op
    finally:
        trading.asyncio = real_sleep
    backfilled = [p for p in NET.sent("editMessageText") if int(p["message_id"]) == 9000]
    check("existing cards get their buttons once after the update",
          len(backfilled) == 1
          and f"buy:{old_card}" in dict(_buttons(backfilled[0])).values())


async def test_ban_through_dispatch():
    section("Bans, end to end")
    troll = person(4242, "Troll")
    db.add_ban(4242, "Troll", "spam", ADMIN_A, "RyanAdmin")
    await send(private(troll, "/sell")[0])
    check("a banned member's commands reach nothing", not NET.to(4242))
    await send(button(troll, "gjoin:1"))
    check("a banned member's button taps are refused",
          any("no longer use" in (a or "") for a in NET.answers()))


async def test_every_command():
    """Sends every command the bot registers, with nothing after it, as an
    admin and as a member, in DM and in the group. Whatever it answers must be
    something Telegram accepts, and nothing may crash. This is what catches a
    usage text or summary with a stray "<" that no other test happens to reach."""
    section("Every command, as admin and member, in DM and group")
    from telegram.ext import CommandHandler, ConversationHandler

    names = set()

    def collect(handler):
        if isinstance(handler, CommandHandler):
            names.update(handler.commands)
        elif isinstance(handler, ConversationHandler):
            for inner in (list(handler.entry_points) + list(handler.fallbacks)
                          + [h for state in handler.states.values() for h in state]):
                collect(inner)

    for group in APP.handlers.values():
        for handler in group:
            collect(handler)

    admin, member = USERS[ADMIN_A], person(31337, "Probe <b>&</b> Member")
    errors_before, problems_before = len(ERRORS), len(tgrules.PROBLEMS)
    answered = 0
    for name in sorted(names):
        for sender in (admin, member):
            await send(private(sender, f"/{name}")[0])
            answered += bool(NET.calls)
            await send(private(sender, "/cancel")[0])   # leave any conversation
            await send(group_post(sender, text=f"/{name}")[0])
    check(f"all {len(names)} commands answer without crashing",
          len(ERRORS) == errors_before and len(names) > 60,
          ERRORS[-1].strip().splitlines()[-1] if len(ERRORS) > errors_before else "")
    check("...and every reply is valid for Telegram",
          len(tgrules.PROBLEMS) == problems_before,
          "; ".join(f"{p[1]} «{p[2][:40]}»" for p in tgrules.PROBLEMS[problems_before:][:3]))

    # the commands whose real output needs an argument
    db.add_listing(555, "Max", "sell", "Digest <Card> & Co", "NM", "S$5", None)
    await send(private(admin, "/digest now")[0])
    check("the weekly digest posts (it was refused every Sunday for months)",
          any("Weekly digest" in t for t in NET.to(GROUP)))
    for extra in ("/guide wts", "/guide claimsales", "/guide events", "/guide giveaway",
                  "/postguides", "/search <card> & <3", "/want <script>", "/wants", "/orders",
                  "/stock", "/banned", "/rep", "/events", "/listings", "/history"):
        await send(private(admin, extra)[0])
        await send(private(member, extra)[0])
    check("guides, lists and searches with hostile text are valid too",
          len(ERRORS) == errors_before and len(tgrules.PROBLEMS) == problems_before,
          (ERRORS[-1].strip().splitlines()[-1] if len(ERRORS) > errors_before else "")
          + "; ".join(f"{p[1]} «{p[2][:40]}»" for p in tgrules.PROBLEMS[problems_before:][:3]))


async def test_error_alert():
    """A handler that crashes in production: the owner hears about it."""
    section("Error alerts, end to end")
    from telegram.ext import CommandHandler

    async def explode(update, context):
        raise ValueError("deliberate test failure")

    APP.add_handler(CommandHandler("explode", explode), group=-3)
    APP.add_error_handler(botmod.on_error)
    botmod._alerts["last"].clear()
    botmod._alerts["recent"].clear()
    secret = "/explode Blk 123 Bedok North Ave 4"
    await send(private(USERS[888], secret)[0])
    alert = " ".join(NET.to(ADMIN_A))
    check("a crashing handler DMs the owner the error, place and command",
          "ValueError: deliberate test failure" in alert
          and "dispatchtest.py:" in alert and "the command /explode" in alert)
    check("...but not what the member typed after the command", "Bedok" not in alert)
    await send(private(USERS[888], "/explode")[0])
    check("...and only once for the same error", not NET.to(ADMIN_A))


async def main():
    await boot()
    await test_edits()
    await test_forged_buttons()
    await test_channel_identities()
    await test_claim_and_offer_buttons()
    await test_ban_through_dispatch()
    await test_every_command()

    for what, problem, start in tgrules.PROBLEMS[:15]:
        print(f"    {what}: {problem}  «{start}»")
    check("everything the bot sent is something Telegram accepts",
          not tgrules.PROBLEMS, f"{len(tgrules.PROBLEMS)} problem(s), listed above")
    check("no handler raised an error anywhere", not ERRORS,
          ERRORS[0].strip().splitlines()[-1] if ERRORS else "")
    await test_error_alert()
    passed = sum(ok for _, ok in RESULTS)
    print("\n" + "=" * 60)
    print(f"DISPATCH TEST: {passed}/{len(RESULTS)} checks passed")
    for name, ok in RESULTS:
        if not ok:
            print(f"  ✗ {name}")
    print("=" * 60)
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
