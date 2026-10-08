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


def button(sender, data):
    return {"update_id": _next("update"), "callback_query": {
        "id": str(_next("update")), "from": sender, "chat_instance": "c", "data": data,
        "message": {"message_id": _next("message"), "date": int(time.time()),
                    "chat": {"id": sender["id"], "type": "private"},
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


async def test_ban_through_dispatch():
    section("Bans, end to end")
    troll = person(4242, "Troll")
    db.add_ban(4242, "Troll", "spam", ADMIN_A, "RyanAdmin")
    await send(private(troll, "/sell")[0])
    check("a banned member's commands reach nothing", not NET.to(4242))
    await send(button(troll, "gjoin:1"))
    check("a banned member's button taps are refused",
          any("no longer use" in (a or "") for a in NET.answers()))


async def main():
    await boot()
    await test_edits()
    await test_forged_buttons()
    await test_channel_identities()
    await test_ban_through_dispatch()

    check("no handler raised an error anywhere", not ERRORS,
          ERRORS[0].strip().splitlines()[-1] if ERRORS else "")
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
