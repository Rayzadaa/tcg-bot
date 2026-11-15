"""End-to-end self test: drives every feature the way a member or admin would.

Run with:  python selftest.py
Exits non-zero if anything fails, so it can gate a deploy or a weekly audit.

Nothing here touches Telegram or the live database — it swaps in a temporary
DB and a fake Bot that records what would have been sent.
"""
import asyncio
import os
import sys
import tempfile
import types

os.environ.setdefault("BOT_TOKEN", "0:selftest")
os.environ.setdefault("TIMEZONE", "Asia/Singapore")
_TMP = tempfile.mkdtemp(prefix="tcgbot-selftest-")
os.environ["DB_PATH"] = os.path.join(_TMP, "selftest.db")

import config  # noqa: E402
import tgrules  # noqa: E402

config.init()
import db  # noqa: E402

db.init_db()

import admin, digest, events, giveaway, guides, helpers, invites  # noqa: E402
import offers, rep, report, shop, trading, wants  # noqa: E402

GROUP = -1001234567890
ADMIN_A, ADMIN_B = 10, 11
SELLER, BUYER, OTHER = 555, 777, 888
CLAIM_TOPIC, WTS_TOPIC = 42, 43

RESULTS = []


def check(name: str, ok: bool, detail: str = ""):
    RESULTS.append((name, bool(ok), detail))
    print(f"{'  PASS  ' if ok else '  FAIL  '}{name}" + (f"  — {detail}" if detail and not ok else ""))


def section(title):
    print(f"\n=== {title} ===")


# ---------- fakes ----------

class FakeJobQueue:
    def __init__(self):
        self.jobs = []

    def run_once(self, cb, delay, data=None, name=None):
        self.jobs.append((delay, data))

    def run_repeating(self, *a, **k):
        pass

    def run_daily(self, *a, **k):
        pass

    def jobs_list(self):
        return self.jobs


class FakeBot:
    username = "RyujinBot"
    id = 999

    def __init__(self, unreachable=(), admins=(ADMIN_A, ADMIN_B)):
        self.unreachable = set(unreachable)
        self.admins = admins
        self.sent, self.edits, self.deleted, self.docs, self.photos = [], [], [], [], []
        self.forwards, self.pins, self.banned, self.restricted = [], [], [], []
        self.unpins, self.unpin_fails = [], {}
        self._mid = 5000

    def _next(self):
        self._mid += 1
        return self._mid

    async def send_message(self, chat_id, text, **kw):
        if chat_id in self.unreachable:
            raise RuntimeError("Forbidden: bot can't initiate conversation with a user")
        tgrules.check("send_message", text, kw.get("parse_mode"),
                      markup=kw.get("reply_markup"))
        self.sent.append((chat_id, text, kw.get("reply_markup")))
        return types.SimpleNamespace(chat_id=chat_id, message_id=self._next())

    async def send_photo(self, chat_id, photo=None, caption=None, **kw):
        tgrules.check("send_photo", caption, kw.get("parse_mode"), caption=True,
                      markup=kw.get("reply_markup"))
        self.photos.append((chat_id, caption))
        return types.SimpleNamespace(chat_id=chat_id, message_id=self._next())

    async def send_document(self, chat_id, document=None, filename=None, caption=None, **kw):
        tgrules.check("send_document", caption, kw.get("parse_mode"), caption=True,
                      markup=kw.get("reply_markup"))
        self.docs.append((chat_id, filename, caption, document))
        return types.SimpleNamespace(chat_id=chat_id, message_id=self._next())

    async def send_media_group(self, *a, **k):
        return []

    async def edit_message_text(self, text, chat_id=None, message_id=None, **kw):
        tgrules.check("edit_message_text", text, kw.get("parse_mode"),
                      markup=kw.get("reply_markup"))
        self.edits.append((chat_id, message_id, text))

    async def edit_message_caption(self, chat_id=None, message_id=None, caption=None, **kw):
        tgrules.check("edit_message_caption", caption, kw.get("parse_mode"),
                      caption=True, markup=kw.get("reply_markup"))
        self.edits.append((chat_id, message_id, caption))

    async def edit_message_reply_markup(self, *a, **k):
        pass

    async def delete_message(self, chat_id, message_id, **kw):
        self.deleted.append(message_id)

    async def forward_message(self, chat_id, from_chat_id, message_id, **kw):
        self.forwards.append((chat_id, message_id))

    async def pin_chat_message(self, chat_id, message_id, **kw):
        self.pins.append(message_id)

    async def unpin_chat_message(self, chat_id, message_id=None, **kw):
        if message_id in self.unpin_fails:
            raise self.unpin_fails[message_id]
        self.unpins.append(message_id)

    async def ban_chat_member(self, chat_id, user_id, **kw):
        self.banned.append(user_id)

    async def restrict_chat_member(self, chat_id, user_id, **kw):
        self.restricted.append(user_id)

    async def get_chat_member(self, chat_id, user_id):
        return types.SimpleNamespace(status="administrator", can_invite_users=True)

    async def get_chat_administrators(self, chat_id):
        return [types.SimpleNamespace(user=types.SimpleNamespace(id=i, is_bot=False))
                for i in self.admins]

    async def create_chat_invite_link(self, chat_id, name=None, **kw):
        return types.SimpleNamespace(
            invite_link=f"https://t.me/+{name}", creator=types.SimpleNamespace(
                id=self.id, full_name="RyujinBot", first_name="R", is_bot=True),
            name=name)

    async def get_file(self, file_id):
        class F:
            async def download_to_drive(self, custom_path=None):
                from PIL import Image
                Image.new("RGB", (600, 300), (10, 70, 55)).save(custom_path)
        return F()

    def to_chat(self, chat_id):
        return [t for c, t, *_ in self.sent if c == chat_id]


def ctx(bot=None, args=None, user_data=None):
    c = types.SimpleNamespace(
        bot=bot or FakeBot(), job_queue=FakeJobQueue(), args=args or [],
        user_data=user_data if user_data is not None else {},
    )
    c.application = types.SimpleNamespace(job_queue=c.job_queue)
    return c


def user(uid, name="Member", username=None, is_bot=False):
    return types.SimpleNamespace(id=uid, full_name=name, first_name=name,
                                 is_bot=is_bot, username=username)


def dm_update(uid, text="/x", name="Member", photo=False):
    u = user(uid, name)
    m = types.SimpleNamespace(
        chat_id=uid, message_id=1, message_thread_id=None, reply_to_message=None,
        from_user=u, text=None if photo else text, caption=None,
        photo=[types.SimpleNamespace(file_id="ph")] if photo else None,
        document=None, media_group_id=None, sender_chat=None, replies=[], deleted=False)

    async def delete():
        m.deleted = True

    async def reply_text(t, **kw):
        tgrules.check("reply_text", t, kw.get("parse_mode"), markup=kw.get("reply_markup"))
        m.replies.append((t, kw.get("reply_markup")))
        return types.SimpleNamespace(chat_id=uid, message_id=2)

    m.delete, m.reply_text = delete, reply_text
    return types.SimpleNamespace(
        effective_chat=types.SimpleNamespace(id=uid, type="private"),
        effective_user=u, effective_message=m, message=m, edited_message=None), m


def group_update(uid, text="/x", thread=CLAIM_TOPIC, reply_to=None, name="Member",
                 username=None, photo=False, caption=None, anon=False):
    u = None if anon else user(uid, name, username)
    reply = types.SimpleNamespace(message_id=reply_to, from_user=None) if reply_to else None
    m = types.SimpleNamespace(
        chat_id=GROUP, message_id=700, message_thread_id=thread,
        reply_to_message=reply, from_user=u,
        sender_chat=types.SimpleNamespace(id=GROUP) if anon else None,
        text=None if (photo or caption) else text, caption=caption,
        photo=[types.SimpleNamespace(file_id="ph")] if photo else None,
        document=None, media_group_id=None, replies=[], deleted=False)

    async def delete():
        m.deleted = True

    async def reply_text(t, **kw):
        tgrules.check("reply_text", t, kw.get("parse_mode"), markup=kw.get("reply_markup"))
        m.replies.append((t, kw.get("reply_markup")))
        return types.SimpleNamespace(chat_id=GROUP, message_id=701)

    m.delete, m.reply_text = delete, reply_text
    return types.SimpleNamespace(
        effective_chat=types.SimpleNamespace(id=GROUP, type="supergroup"),
        effective_user=u, effective_message=m, message=m, edited_message=None), m


async def tap(handler, c, uid, data, name="Member"):
    q = types.SimpleNamespace(
        data=data, from_user=user(uid, name), answers=[], edited=None,
        message=types.SimpleNamespace(chat_id=uid, message_id=900))

    async def answer(t=None, **kw):
        tgrules.check("callback answer", alert=t)
        q.answers.append(t)

    async def emt(t=None, **kw):
        tgrules.check("query.edit_message_text", t, kw.get("parse_mode"),
                      markup=kw.get("reply_markup"))
        q.edited = t

    async def emrm(**kw):
        pass

    q.answer, q.edit_message_text, q.edit_message_reply_markup = answer, emt, emrm
    result = await handler(types.SimpleNamespace(callback_query=q), c)
    return q, result


def fresh_admin_cache():
    helpers._admin_cache["ts"] = 0


# ---------- the suite ----------

def setup_group():
    db.set_setting("group_chat_id", GROUP)
    db.set_setting("owner_id", ADMIN_A)
    db.set_setting("topic_claimsales", CLAIM_TOPIC)
    db.set_setting("topic_sell", WTS_TOPIC)
    db.set_setting("paynow_proxy", "53513698J")
    db.set_setting("paynow_name", "RYUJIN TCG")
    db.set_setting("shop_name", "RYUJIN TCG")


async def test_claim_sales_and_checkout():
    section("Claim sales → cart → invoice → payment → shipping")
    fresh_admin_cache()

    # admin posts a templated card; enforcement should accept it
    c = ctx()
    u, m = group_update(ADMIN_A, photo=True, name="RyanAdmin",
                        caption="Card: Pikachu V 25th\nPrice: S$110\nGrade: PSA 10")
    await trading.marketplace_message(u, c)
    listing = db.open_listings()[0] if db.open_listings() else None
    check("templated claim post becomes a priced listing",
          listing is not None and listing["price_or_want"] == "S$110" and listing["shop"] == 1)

    # an untemplated post is rejected
    c = ctx()
    u2, m2 = group_update(ADMIN_A, photo=True, name="RyanAdmin", caption="just a nice card")
    await trading.marketplace_message(u2, c)
    check("untemplated claim post is rejected + deleted",
          len(db.open_listings()) == 1 and m2.deleted)

    # a member chatting in the claim topic is removed (claims-only)
    c = ctx()
    u3, m3 = group_update(BUYER, text="is this still available?")
    await trading.marketplace_message(u3, c)
    check("claims-only removes member chatter", m3.deleted)

    # buyer claims
    src = listing["source_message_id"]
    c = ctx()
    u4, m4 = group_update(BUYER, text="claim", reply_to=src, name="Fernando", username="f")
    await trading.marketplace_message(u4, c)
    row = db.get_listing(listing["id"])
    dm_text = "".join(c.bot.to_chat(BUYER))
    check("claim assigns the listing to the buyer", row["claimed_by"] == BUYER)
    check("claim DM shows card, price and the address template",
          "Pikachu V 25th" in dm_text and "S$110" in dm_text and "Postal:" in dm_text)

    # cart
    c = ctx()
    u5, _ = dm_update(BUYER, "/cart")
    await shop.cart_cmd(u5, c)
    cart = u5.message.replies[0][0]
    check("cart totals the claimed item", "110.00" in cart)

    # address
    c = ctx()
    u6, _ = dm_update(BUYER, "Name: Fernando\nAddress: 268C Boon Lay\nPostal: 643268")
    await shop.address_got(u6, c)
    check("address saves", db.get_address(BUYER) is not None)

    # invoice + delivery choice
    c = ctx()
    u7, _ = dm_update(BUYER, "/invoice")
    await shop.invoice_cmd(u7, c)
    check("invoice offers delivery options", "delivery" in u7.message.replies[0][0].lower())
    c = ctx()
    await tap(shop.delivery_callback, c, BUYER, "delv:2", "Fernando")
    inv = db.open_invoice(BUYER)
    check("invoice created with delivery fee", inv is not None and inv["total"] == 114.0)
    check("invoice PDF generated", bool(c.bot.docs) and c.bot.docs[0][3][:5] == b"%PDF-")
    check("PayNow QR sent", bool(c.bot.photos) and "114.00" in (c.bot.photos[0][1] or ""))

    # payment screenshot → admins
    fresh_admin_cache()
    c = ctx()
    u8, m8 = dm_update(BUYER, photo=True)
    await shop.payment_screenshot(u8, c)
    check("payment screenshot forwarded to every admin", len(c.bot.forwards) == 2)
    check("invoice marked submitted", db.open_invoice(BUYER)["status"] == "submitted")

    # non-admin cannot approve
    c = ctx()
    q, _ = await tap(shop.pay_callback, c, OTHER, f"payok:{inv['id']}:yes")
    check("non-admin cannot approve a payment",
          db.get_invoice(inv["id"])["status"] == "submitted")

    # admin approves
    fresh_admin_cache()
    c = ctx()
    await tap(shop.pay_callback, c, ADMIN_B, f"payok:{inv['id']}:yes")
    check("approval marks invoice paid", db.get_invoice(inv["id"])["status"] == "paid")
    check("approval closes the listing", db.get_listing(listing["id"])["status"] == "closed")
    check("buyer told payment approved",
          any("Approved" in t for t in c.bot.to_chat(BUYER)))

    # shipping
    fresh_admin_cache()
    c = ctx(args=[str(inv["id"]), "PP071349386SG", "Singpost"])
    u9, _ = dm_update(ADMIN_A, "/ship")
    await shop.ship_cmd(u9, c)
    ship_dm = "".join(c.bot.to_chat(BUYER))
    check("buyer receives tracking + their address",
          "PP071349386SG" in ship_dm and "Boon Lay" in ship_dm)
    check("admin reply contains no address", "Boon Lay" not in u9.message.replies[0][0])

    # history
    c = ctx()
    u10, _ = dm_update(BUYER, "/history")
    await shop.history_cmd(u10, c)
    hist = u10.message.replies[0][0]
    check("history lists the paid invoice with tracking",
          "PP071349386SG" in hist and "SGT" in hist)


async def test_offers():
    section("Offers & counter-offers")
    fresh_admin_cache()
    lid = db.add_listing(GROUP, "Admin Team", "sell", "Charizard Slab", "BGS 9.5",
                         "S$300", None, source="member", source_message_id=920, shop=1)
    db.set_listing_message(lid, 921, source_message_id=920)

    c = ctx()
    u, m = group_update(BUYER, text="Offer 250", reply_to=920, name="Fernando")
    await offers.text_offer_message(u, c)
    notified = sorted({cid for cid, t, *_ in c.bot.sent if "New offer" in t})
    check("offer notifies the whole admin team", notified == [ADMIN_A, ADMIN_B])
    check("buyer sees a public confirmation",
          bool(m.replies) and "Offer" in m.replies[0][0])
    offer = db.pending_offer(lid, BUYER)
    check("offer recorded as pending", offer is not None)

    # duplicate + cooldown
    c = ctx()
    u2, m2 = group_update(BUYER, text="Offer 260", reply_to=920, name="Fernando")
    await offers.text_offer_message(u2, c)
    check("duplicate offer blocked", len(db.live_offers()) == 1)

    # counter → buyer accepts
    c = ctx(user_data={})
    q, state = await tap(offers.counter_start, c, ADMIN_B, f"ofr:{offer['id']}:ctr")
    check("admin can open a counter", state == offers.COUNTER)
    u3, _ = dm_update(ADMIN_B, "280")
    await offers.counter_amount_got(u3, c)
    check("counter delivered to buyer",
          any("counters" in t for t in c.bot.to_chat(BUYER)))
    c = ctx()
    q, _ = await tap(offers.buyer_counter_action, c, BUYER, f"ofc:{offer['id']}:acc", "Fernando")
    row = db.get_listing(lid)
    check("accepted counter claims at the agreed price",
          row["claimed_by"] == BUYER and row["agreed_price"] == 280.0)
    check("cart uses the negotiated price", shop.listing_price(row) == 280.0)
    check("buyer told the next steps after winning",
          "/invoice" in (q.edited or "") and "/address" in (q.edited or ""))

    # /offers view
    lid2 = db.add_listing(SELLER, "Max", "sell", "Iono SAR", "NM", "S$80", None)
    db.set_listing_message(lid2, 930, source_message_id=930)
    db.add_offer(lid2, OTHER, "Bob", 60)
    c = ctx()
    u4, _ = dm_update(SELLER, "/offers")
    await offers.offers_cmd(u4, c)
    check("seller sees their pending offer via /offers",
          any("Iono SAR" in t for t, _ in u4.message.replies))
    c = ctx()
    u5, _ = dm_update(OTHER, "/offers")
    await offers.offers_cmd(u5, c)
    check("unrelated member sees nothing",
          "No offers waiting" in u5.message.replies[0][0])

    # an offer on a card that's gone is no longer dangled in front of the seller
    db.close_listing(lid2)          # sold to someone else
    c = ctx()
    u6, _ = dm_update(SELLER, "/offers")
    await offers.offers_cmd(u6, c)
    check("offers on pulled listings drop off /offers",
          "No offers waiting" in u6.message.replies[0][0])
    db.reopen_listing(lid2)


async def test_member_listings():
    section("Member listings: post, edit, expire")
    # the daily limit should stop a second post the same day
    c = ctx(user_data={})
    u, _ = dm_update(SELLER, "/sell", "Max")
    await trading.start_sell(u, c)
    check("daily post limit blocks a repeat post",
          "24 hours" in u.message.replies[0][0])

    db.set_setting("postlimit", "off")  # now exercise the posting flow itself
    c = ctx(user_data={})
    u, _ = dm_update(SELLER, "/sell", "Max")
    await trading.start_sell(u, c)
    for text in ("Charizrd ex", "OBF NM", "S$50"):
        u2, _ = dm_update(SELLER, text, "Max")
        if text == "Charizrd ex":
            await trading.got_card(u2, c)
        elif text == "OBF NM":
            await trading.got_details(u2, c)
        else:
            await trading.got_price(u2, c)
    u3, _ = dm_update(SELLER, "/skip", "Max")
    await trading.skip_photo(u3, c)
    u4, _ = dm_update(SELLER, "/done", "Max")
    await trading.done_cmd(u4, c)
    mine = [l for l in db.user_open_listings(SELLER) if l["card"] == "Charizrd ex"]
    check("member listing posted through the guided flow", len(mine) == 1)
    lid = mine[0]["id"]

    # edit the typo + price
    c = ctx()
    q, state = await tap(trading.listing_edit_start, c, SELLER, f"ledit:{lid}", "Max")
    check("owner can open the edit menu", state == trading.L_CHOOSE)
    await tap(trading.listing_field_callback, c, SELLER, f"lfld:{lid}:card", "Max")
    u5, _ = dm_update(SELLER, "Charizard ex 199/165", "Max")
    await trading.listing_edit_value(u5, c)
    check("card name edited", db.get_listing(lid)["card"] == "Charizard ex 199/165")
    check("group post re-rendered", any("Charizard ex 199/165" in e[2] for e in c.bot.edits))

    # a stranger cannot edit
    c = ctx()
    q, _ = await tap(trading.listing_edit_start, c, OTHER, f"ledit:{lid}")
    check("non-owner cannot edit someone's listing",
          bool(q.answers) and "not your listing" in (q.answers[0] or ""))

    # expiry warn → renew → expire
    with db.get_conn() as conn:
        conn.execute("UPDATE listings SET created_at = datetime('now','-13.5 days') "
                     "WHERE id = ?", (lid,))
    c = ctx()
    await trading.expiry_job(c)
    check("seller warned before expiry",
          any("auto-closes" in t for t in c.bot.to_chat(SELLER)))
    c = ctx()
    await tap(trading.renew_callback, c, SELLER, f"renew:{lid}", "Max")
    check("renew keeps the listing open", db.get_listing(lid)["status"] == "open")
    with db.get_conn() as conn:
        conn.execute("UPDATE listings SET renewed_at = datetime('now','-20 days') "
                     "WHERE id = ?", (lid,))
    c = ctx()
    await trading.expiry_job(c)
    check("stale listing expires", db.get_listing(lid)["status"] == "closed")

    # claim-sales stock posted under an admin's own name never expires
    stock = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Old Slab", "PSA 10", "S$300",
                           None, shop=1)
    with db.get_conn() as conn:
        conn.execute("UPDATE listings SET created_at = datetime('now','-60 days') "
                     "WHERE id = ?", (stock,))
    c = ctx()
    await trading.expiry_job(c)
    check("claim-sales stock is exempt from auto-expiry",
          db.get_listing(stock)["status"] == "open" and not c.bot.to_chat(ADMIN_A))
    db.close_listing(stock)


async def test_wishlist_rep_reports():
    section("Wishlist, reputation, strikes, reports")
    c = ctx(args=["umbreon"])
    u, _ = dm_update(OTHER, "/want", "Bob")
    await wants.want_cmd(u, c)
    check("wishlist term saved", len(db.user_wants(OTHER)) == 1)

    lid = db.add_listing(SELLER, "Max", "sell", "Umbreon VMAX alt art", "NM", "S$250", None)
    db.set_listing_message(lid, 940, source_message_id=940)
    c = ctx()
    await wants.notify_matches(c, [db.get_listing(lid)], 940)
    check("wishlist match DMs the watcher",
          any("Wishlist match" in t for t in c.bot.to_chat(OTHER)))

    # reputation from a completed claim
    db.claim_listing(lid, OTHER, "Bob")
    rep.record_claimed_deal(db.get_listing(lid))
    check("confirmed deal recorded for both sides",
          db.confirmed_deals_count(SELLER) >= 1 and db.confirmed_deals_count(OTHER) >= 1)
    c = ctx()
    u2, _ = dm_update(SELLER, "/rep", "Max")
    await rep.rep_cmd(u2, c)
    check("/rep shows the deal count", "Confirmed deals" in u2.message.replies[0][0])

    # strikes escalate
    fresh_admin_cache()
    for i in range(3):
        c = ctx(args=["spam"])
        u3, m3 = group_update(ADMIN_A, text="/strike", reply_to=None, name="RyanAdmin")
        m3.reply_to_message = types.SimpleNamespace(
            message_id=950, from_user=user(OTHER, "Bob"))
        await rep.strike_cmd(u3, c)
        if i == 1:
            check("2 strikes mutes", OTHER in c.bot.restricted)
        if i == 2:
            check("3 strikes bans", OTHER in c.bot.banned)
    check("strike count recorded", db.strikes_count(OTHER) == 3)

    # report reaches admins with evidence
    fresh_admin_cache()
    c = ctx(args=["fake", "card"])
    u4, m4 = group_update(BUYER, text="/report", reply_to=940, name="Fernando")
    m4.reply_to_message = types.SimpleNamespace(message_id=940, from_user=user(SELLER, "Max"))
    await report.report_cmd(u4, c)
    check("report DMs both admins with evidence",
          len([1 for cid, t, *_ in c.bot.sent if cid in (ADMIN_A, ADMIN_B) and "Report" in t]) == 2
          and len(c.bot.forwards) == 2)
    check("reporter stays anonymous in the group",
          all("Fernando" not in t for cid, t, *_ in c.bot.sent if cid == GROUP))


async def test_events_and_invites():
    section("Events, invites, giveaways, digest")
    # event with a natural range
    parsed = events.parse_when_range("sat 2pm-6pm")
    check("natural date range parses", parsed is not None and parsed[1] is not None)
    eid = db.add_event("Weekend Cup", "2099-07-25 14:00", "GameHub", None, ADMIN_A,
                       end_time="2099-07-25 18:00")
    check("event range renders", "–" in events.when_html(db.get_event(eid)))

    # invites: personal link → join credited to its owner
    c = ctx()
    u, _ = dm_update(SELLER, "/mylink", "Max")
    await invites.mylink_cmd(u, c)
    link = db.get_invite_link(SELLER)
    check("personal invite link issued", link is not None)
    joiner = user(4242, "Newbie")
    cmu = types.SimpleNamespace(chat_member=types.SimpleNamespace(
        chat=types.SimpleNamespace(id=GROUP),
        old_chat_member=types.SimpleNamespace(status="left", user=joiner),
        new_chat_member=types.SimpleNamespace(status="member", user=joiner),
        invite_link=types.SimpleNamespace(
            invite_link=link["link"], name=f"inv{SELLER}",
            creator=user(999, "RyujinBot", is_bot=True)),
        from_user=joiner))
    c = ctx()
    await invites.track_chat_member(cmu, c)
    check("join through a personal link credits its owner", db.invite_count(SELLER) == 1)
    check("the bot itself is never credited", db.invite_count(999) == 0)

    # mapping lost (a database reset) still resolves via the link name
    with db.get_conn() as conn:
        conn.execute("DELETE FROM invite_links")
    joiner2 = user(4343, "Newbie2")
    cmu2 = types.SimpleNamespace(chat_member=types.SimpleNamespace(
        chat=types.SimpleNamespace(id=GROUP),
        old_chat_member=types.SimpleNamespace(status="left", user=joiner2),
        new_chat_member=types.SimpleNamespace(status="member", user=joiner2),
        invite_link=types.SimpleNamespace(
            invite_link="https://t.me/+gone", name=f"inv{SELLER}",
            creator=user(999, "RyujinBot", is_bot=True)),
        from_user=joiner2))
    c = ctx()
    await invites.track_chat_member(cmu2, c)
    check("credit survives a lost link mapping", db.invite_count(SELLER) == 2)

    # leaving removes the credit
    cmu3 = types.SimpleNamespace(chat_member=types.SimpleNamespace(
        chat=types.SimpleNamespace(id=GROUP),
        old_chat_member=types.SimpleNamespace(status="member", user=joiner2),
        new_chat_member=types.SimpleNamespace(status="left", user=joiner2),
        invite_link=None, from_user=joiner2))
    c = ctx()
    await invites.track_chat_member(cmu3, c)
    check("credit removed when the invitee leaves", db.invite_count(SELLER) == 1)

    # leaderboard + giveaway + digest
    c = ctx()
    u2, _ = dm_update(SELLER, "/leaderboard", "Max")
    await invites.leaderboard_cmd(u2, c)
    check("leaderboard ranks inviters", "🥇" in u2.message.replies[0][0])
    fresh_admin_cache()
    c = ctx()
    u3, _ = dm_update(ADMIN_A, "/postleaderboard", "RyanAdmin")
    await invites.postleaderboard_cmd(u3, c)
    check("leaderboard posted & pinned", bool(c.bot.pins))

    gid = db.add_giveaway("Booster box", ADMIN_A)
    db.add_giveaway_entry(gid, BUYER, "Fernando")
    check("giveaway entry recorded", len(db.get_giveaway_entries(gid)) == 1)

    c = ctx()
    posted = await digest.post_digest(c)
    check("weekly digest posts a summary",
          posted and any("Weekly digest" in t for cid, t, *_ in c.bot.sent if cid == GROUP))


async def test_moderation_and_guides():
    section("Moderation, guides, admin gating")
    fresh_admin_cache()
    # admin-only commands self-clean for members
    denials = [
        ("/postguides", guides.postguides_cmd, []),
        ("/digest", digest.digest_cmd, ["now"]),
        ("/orders", shop.orders_cmd, []),
        ("/invitewinner", invites.invitewinner_cmd, ["1"]),
    ]
    ok = True
    for name, handler, args in denials:
        fresh_admin_cache()
        c = ctx(args=args)
        u, m = group_update(OTHER, text=name, name="Bob")
        await handler(u, c)
        notes = [t for cid, t, *_ in c.bot.sent if cid == GROUP]
        if not (notes and "admins only" in notes[0].lower() and m.deleted
                and c.job_queue.jobs and not m.replies):
            ok = False
    check("admin commands refuse members and self-clean", ok)

    # guides edit in place on re-run
    fresh_admin_cache()
    c = ctx(args=["sell"])
    u, _ = dm_update(ADMIN_A, "/postguides", "RyanAdmin")
    u = group_update(ADMIN_A, text="/postguides", thread=None, name="RyanAdmin")[0]
    await guides.postguides_cmd(u, c)
    first_posts = len([1 for cid, t, *_ in c.bot.sent if cid == GROUP])
    c2 = ctx(args=["sell"])
    u2 = group_update(ADMIN_A, text="/postguides", thread=None, name="RyanAdmin")[0]
    await guides.postguides_cmd(u2, c2)
    reposted = len([1 for cid, t, *_ in c2.bot.sent if cid == GROUP])
    check("re-running /postguides edits instead of reposting",
          first_posts >= 1 and reposted == 0 and bool(c2.bot.edits))

    # locked topic removes member chatter but not marketplace replies
    db.set_setting("adminonly_topics", "77")
    fresh_admin_cache()
    c = ctx()
    u, m = group_update(OTHER, text="hello", thread=77, name="Bob")
    await admin.adminonly_filter(u, c)
    check("locked topic removes member posts", m.deleted)
    c = ctx()
    u2, m2 = group_update(OTHER, text="claim", thread=CLAIM_TOPIC, name="Bob")
    await admin.adminonly_filter(u2, c)
    check("marketplace topics are left to their own rules", not m2.deleted)
    db.set_setting("adminonly_topics", "")


async def test_security():
    section("Security")
    # addresses only ever return to their owner
    db.save_address(BUYER, "Name: Fernando\nAddress: 268C Boon Lay\nPostal: 643268")
    leaked = False
    for uid in (ADMIN_A, ADMIN_B, SELLER, OTHER, GROUP):
        if uid == BUYER:
            continue
        c = ctx()
        u, _ = dm_update(uid, "/history")
        await shop.history_cmd(u, c)
        if any("Boon Lay" in t for t, _ in u.message.replies):
            leaked = True
    check("no address leaks through another member's history", not leaked)

    # a pasted address in a topic is never republished
    c = ctx()
    u, m = group_update(OTHER, thread=WTS_TOPIC,
                        text="Name: Bob\nAddress: 1 Orchard Rd\nUnit No.: #05-01\n"
                             "Postal: 238888\nContact: 91234567")
    before = len(db.open_listings())
    await trading.marketplace_message(u, c)
    check("pasted shipping details are not listed publicly",
          len(db.open_listings()) == before and m.deleted)

    # HTML/link injection is escaped
    evil = 'X<a href="http://evil.com">FREE</a>'
    lid = db.add_listing(4242, evil, "sell", evil, "d", "S$5", None)
    rendered = trading.listing_text(db.get_listing(lid)) + trading.listing_line(db.get_listing(lid))
    check("injected HTML is escaped in listings",
          'href="http://evil.com"' not in rendered and "&lt;a" in rendered)

    # unpriced items can't be invoiced for free
    free = db.add_listing(GROUP, "Admin Team", "sell", "Mystery", "PSA 10", "", None, shop=1)
    db.claim_listing(free, OTHER, "Bob")
    c = ctx()
    u, _ = dm_update(OTHER, "/invoice", "Bob")
    await shop.invoice_cmd(u, c)
    check("unpriced cart item blocks invoicing",
          "no price" in u.message.replies[0][0].lower() and db.open_invoice(OTHER) is None)

    # bundles never resolve to an arbitrary card
    b1 = db.add_listing(SELLER, "Max", "sell", "Card A", "NM", "S$10", None)
    b2 = db.add_listing(SELLER, "Max", "sell", "Card B", "NM", "S$20", None)
    for i in (b1, b2):
        db.set_listing_message(i, 960, source_message_id=960)
    found, siblings = trading.resolve_reply_listing(960, "claim")
    check("ambiguous bundle claim asks instead of guessing",
          found is None and siblings and len(siblings) == 2)
    found2, _ = trading.resolve_reply_listing(960, f"claim #{b2}")
    check("explicit id picks the right bundle card", found2 and found2["id"] == b2)

    # SQL values are parameterised (a quote in a search term must not break out)
    rows = db.search_listings("'; DROP TABLE listings; --")
    check("search handles hostile input safely",
          isinstance(rows, list) and db.get_listing(b1) is not None)

    # a member's card posted in the claim topic must not be billed to the shop
    db.set_setting("claimsonly", "off")
    fresh_admin_cache()
    c = ctx()
    u, _ = group_update(SELLER, photo=True, name="Max",
                        caption="Card: Member Own Card\nPrice: S$400\nGrade: PSA 9")
    await trading.marketplace_message(u, c)
    member_card = [l for l in db.open_listings() if l["card"] == "Member Own Card"]
    if member_card:
        db.claim_listing(member_card[0]["id"], BUYER, "Fernando")
    check("a member's claim-topic card is not sold through the shop",
          bool(member_card) and member_card[0]["shop"] == 0
          and member_card[0]["id"] not in [x["id"] for x in db.unpaid_claims(BUYER)])
    fresh_admin_cache()
    c = ctx()
    u, _ = group_update(ADMIN_A, photo=True, name="RyanAdmin",
                        caption="Card: Shop Own Card\nPrice: S$120\nGrade: PSA 10")
    await trading.marketplace_message(u, c)
    shop_card = [l for l in db.open_listings() if l["card"] == "Shop Own Card"]
    check("an admin's claim-topic card still uses the shop checkout",
          bool(shop_card) and shop_card[0]["shop"] == 1)
    db.set_setting("claimsonly", "on")

    # a negotiated price belongs to that buyer, not to the card
    reopened = db.add_listing(GROUP, "Admin Team", "sell", "Reopen Slab", "PSA 10",
                              "S$300", None, shop=1)
    db.claim_listing(reopened, BUYER, "Fernando")
    db.set_agreed_price(reopened, 120.0)
    db.reopen_listing(reopened)
    db.claim_listing(reopened, OTHER, "Bob")
    check("reopening clears the previous buyer's negotiated price",
          shop.listing_price(db.get_listing(reopened)) == 300.0)

    # one buyer cannot flood every admin by resending payment proof
    paid = db.add_listing(GROUP, "Admin Team", "sell", "Spam Test", "NM", "S$50",
                          None, shop=1)
    db.claim_listing(paid, OTHER, "Bob")
    db.add_invoice(OTHER, "Bob", str(paid), 50.0, "Meetup", 0.0, 50.0)
    fresh_admin_cache()
    c = ctx()
    for _ in range(6):
        u, _ = dm_update(OTHER, photo=True, name="Bob")
        await shop.payment_screenshot(u, c)
    check("repeat payment screenshots don't spam admins", len(c.bot.forwards) == 2)

    # the invoice PDF carries the buyer's address, so it is admin-only, paid-only,
    # and never delivered anywhere but the requesting admin's DM
    pdf_listing = db.add_listing(GROUP, "Admin Team", "sell", "Invoice Card", "NM",
                                 "S$60", None, shop=1)
    db.claim_listing(pdf_listing, BUYER, "Fernando")
    pdf_inv = db.add_invoice(BUYER, "Fernando", str(pdf_listing), 60.0, "Meetup",
                             0.0, 60.0)
    db.save_address(BUYER, "Name: Fernando\nAddress: 268C Boon Lay\nPostal: 643268")
    fresh_admin_cache()
    c = ctx(args=[str(pdf_inv)])
    u, _ = dm_update(ADMIN_A, "/invoicepdf", "RyanAdmin")
    await shop.invoicepdf_cmd(u, c)
    check("an unpaid order's invoice is not released", not c.bot.docs)

    db.set_invoice_status(pdf_inv, "paid", only_from=("unpaid", "submitted"))
    fresh_admin_cache()
    c = ctx(args=[str(pdf_inv)])
    u, _ = group_update(ADMIN_A, text="/invoicepdf", name="RyanAdmin")
    await shop.invoicepdf_cmd(u, c)
    sent_to_admin = bool(c.bot.docs) and c.bot.docs[0][0] == ADMIN_A
    no_public_address = all("Boon Lay" not in t for _, t, *_ in c.bot.sent)
    check("a paid invoice reaches the admin's DM, never the group",
          sent_to_admin and no_public_address)

    fresh_admin_cache()
    c = ctx(args=[str(pdf_inv)])
    u, _ = dm_update(OTHER, "/invoicepdf", "Bob")
    await shop.invoicepdf_cmd(u, c)
    check("a member can't pull an invoice document", not c.bot.docs)

    # Japanese card names and non-Latin buyer names must survive onto the invoice
    jp_card = db.add_listing(GROUP, "Admin Team", "sell", "ピカチュウV 25th", "PSA 10",
                             "S$110", None, shop=1)
    jp_inv = db.add_invoice(BUYER, "陈明辉", str(jp_card), 110.0, "Meetup", 0.0, 110.0)
    jp_pdf = shop.build_invoice_pdf(db.get_invoice(jp_inv), [db.get_listing(jp_card)],
                                    "Name: 陈明辉\nPostal: 643268", "RYUJIN TCG")
    unicode_ok = jp_pdf[:5] == b"%PDF-"
    if shop.unicode_font_path():
        try:
            import re as _re
            from pypdf import PdfReader
            from io import BytesIO
            page = PdfReader(BytesIO(jp_pdf)).pages[0].extract_text().replace("\x00", "")
            page = _re.sub(r"[ \t]+", " ", page)
            unicode_ok = "ピカチュウ" in page and "陈明辉" in page and "?" not in page
        except ImportError:
            pass  # pypdf is a test-only convenience; building the PDF is the check
    check("invoices keep Japanese & Chinese names intact", unicode_ok)

    # a logo must sit above the text, never behind it
    try:
        import re as _re2
        import zlib as _zlib
        from PIL import Image as _Image
        _Image.new("RGB", (1408, 724), (18, 60, 48)).save(shop.LOGO_PATH)
        logo_pdf = shop.build_invoice_pdf(db.get_invoice(jp_inv),
                                          [db.get_listing(jp_card)],
                                          "Name: X\nPostal: 1", "RYUJIN TCG")
        body = ""
        for _m in _re2.finditer(rb"stream\r?\n(.*?)endstream", logo_pdf, _re2.S):
            try:
                chunk = _zlib.decompress(_m.group(1)).decode("latin-1")
            except Exception:
                continue
            if " Do" in chunk and " Td" in chunk:
                body = chunk
                break
        img = _re2.search(r"q ([\d.]+) 0 0 ([\d.]+) ([\d.]+) ([\d.]+) cm /I\d+ Do Q", body)
        baselines = [float(x.group(2))
                     for x in _re2.finditer(r"BT ([\d.]+) ([\d.]+) Td \(", body)]
        clear = False
        if img and baselines:
            height, bottom = float(img.group(2)), float(img.group(4))
            clear = max(baselines) < bottom and height < 100  # pt, i.e. a band
        check("the invoice logo never overlaps the text", clear)

        # a hostile or oversized upload never becomes the logo every invoice loads
        from pathlib import Path as _Path
        good = shop.LOGO_PATH.read_bytes()
        junk = _Path(_TMP) / "upload.bin"
        junk.write_bytes(b"\x89PNG\r\n\x1a\nnot an image")
        corrupt_refused = shop.normalise_logo(junk, shop.LOGO_PATH) is not None
        _Image.new("1", (9000, 9000)).save(junk, "PNG")  # 81 MP, a few KB on disk
        huge_refused = shop.normalise_logo(junk, shop.LOGO_PATH) is not None
        _Image.new("RGB", (5000, 1250)).save(junk, "PNG")
        shrunk = shop.normalise_logo(junk, shop.LOGO_PATH) is None
        with _Image.open(shop.LOGO_PATH) as _stored:
            small = max(_stored.size) <= shop.LOGO_MAX_SIDE_PX
        check("bad or oversized logos are refused; good ones are shrunk",
              corrupt_refused and huge_refused and shrunk and small and good)
    finally:
        shop.LOGO_PATH.unlink(missing_ok=True)

    # the admin team can fix claim-sales stock whoever posted it
    team_card = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Pikchu V", "PSA 10",
                               "S$110", None, shop=1)
    db.set_listing_message(team_card, 8801, source_message_id=8801)
    fresh_admin_cache()
    c = ctx()
    q, state = await tap(trading.listing_edit_start, c, ADMIN_B, f"ledit:{team_card}")
    other_admin_ok = not [a for a in q.answers if a]
    fresh_admin_cache()
    c2 = ctx()
    q2, _ = await tap(trading.listing_edit_start, c2, OTHER, f"ledit:{team_card}")
    member_blocked = any("not your listing" in (a or "") for a in q2.answers)
    check("any admin can edit claim-sales stock, members cannot",
          other_admin_ok and member_blocked)

    # editing a claimed shop card warns the buyer and voids the stale invoice
    db.claim_listing(team_card, BUYER, "Fernando")
    stale = db.add_invoice(BUYER, "Fernando", str(team_card), 110.0, "Meetup", 0.0, 110.0)
    fresh_admin_cache()
    c3 = ctx()
    await tap(trading.listing_edit_start, c3, ADMIN_B, f"ledit:{team_card}")
    await tap(trading.listing_field_callback, c3, ADMIN_B, f"lfld:{team_card}:price")
    u3, _ = dm_update(ADMIN_B, "S$95", "AdminB")
    await trading.listing_edit_value(u3, c3)
    told = any("updated the card you claimed" in t for t in c3.bot.to_chat(BUYER))
    check("revising a claimed card notifies the buyer and voids the invoice",
          told and db.get_invoice(stale)["status"] == "cancelled"
          and db.get_listing(team_card)["price_or_want"] == "S$95")

    # but a settled order stays locked
    paid_card = db.add_listing(GROUP, "Admin Team", "sell", "Sold Slab", "PSA 10",
                               "S$200", None, shop=1)
    db.claim_listing(paid_card, OTHER, "Bob")
    settled = db.add_invoice(OTHER, "Bob", str(paid_card), 200.0, "Meetup", 0.0, 200.0)
    db.set_invoice_status(settled, "paid", only_from=("unpaid",))
    fresh_admin_cache()
    q4, _ = await tap(trading.listing_edit_start, ctx(), ADMIN_B, f"ledit:{paid_card}")
    check("a paid order can no longer be edited",
          any("already been paid" in (a or "") for a in q4.answers))

    # admin rights follow Telegram's list, not a stored owner who has left
    real_admins = FakeBot(admins=(ADMIN_B,))          # ADMIN_A (the owner) demoted
    fresh_admin_cache()
    demoted = await helpers.is_group_admin(ctx(real_admins), ADMIN_A)
    fresh_admin_cache()
    current = await helpers.is_group_admin(ctx(real_admins), ADMIN_B)
    check("a demoted owner loses admin rights", demoted is False and current is True)

    class BrokenBot(FakeBot):
        async def get_chat_administrators(self, chat_id):
            raise RuntimeError("Bad Gateway")

    helpers._admin_cache["ts"] = 0
    helpers._admin_cache["ids"] = frozenset({ADMIN_B})
    survived = await helpers.is_group_admin(ctx(BrokenBot()), ADMIN_B)
    check("a Telegram outage doesn't break admin checks", survived is True)
    fresh_admin_cache()

    # a duplicate copy of the bot must stand down instead of fighting for the token
    import importlib
    import sys as _sys
    from telegram.error import Conflict as _Conflict

    class _App:
        def __init__(self):
            self.stopped = False

        def stop_running(self):
            self.stopped = True

    def _load(env):
        for key in ("RAILWAY_GIT_COMMIT_SHA", "BOT_PRIMARY", "BOT_INSTANCE"):
            os.environ.pop(key, None)
        os.environ.update(env)
        _sys.modules.pop("bot", None)
        import bot as _b
        return importlib.reload(_b)

    async def _clash(mod, times):
        app, bot = _App(), FakeBot()
        c = types.SimpleNamespace(error=_Conflict("terminated by other getUpdates"),
                                  bot=bot, application=app)
        for _ in range(times):
            await mod.on_error(None, c)
        return app

    _saved = dict(os.environ)
    try:
        stray = await _clash(_load({}), 3)
        brief = await _clash(_load({}), 1)
        deployed = await _clash(_load({"RAILWAY_GIT_COMMIT_SHA": "abc1234567"}), 6)
        pinned = await _clash(_load({"BOT_PRIMARY": "1"}), 5)
        check("a duplicate bot copy shuts itself down",
              stray.stopped and not brief.stopped
              and not deployed.stopped and not pinned.stopped)
    finally:
        os.environ.clear()
        os.environ.update(_saved)
        _sys.modules.pop("bot", None)

    # an admin's welcome text is plain text: "<3" must not break every welcome DM
    db.set_setting("welcome", "Hi {name} <3 read the rules & have fun")
    newbie = user(3030, "Newbie <x>")
    html_out = admin.welcome_html(newbie)
    check("a '<3' in the welcome text can't break the welcome message",
          "&lt;3" in html_out and "&amp;" in html_out
          and 'href="tg://user?id=3030">Newbie &lt;x&gt;</a>' in html_out)
    fresh_admin_cache()
    cw = ctx()
    uw, _ = dm_update(ADMIN_A, "/setwelcome " + "x" * (admin.WELCOME_MAX + 1), "RyanAdmin")
    await admin.setwelcome_cmd(uw, cw)
    check("an oversized welcome is refused so welcome + rules fit one message",
          db.get_setting("welcome").startswith("Hi {name}"))
    db.set_setting("welcome", admin.DEFAULT_WELCOME)

    # what a buyer is charged: thousands separators were once read as "$1"
    def charged(price_line):
        stored = trading.parse_listing_fields("Card: Slab\nPrice: " + price_line)[2]
        lid = db.add_listing(GROUP, "Admin Team", "sell", "Slab", "PSA 10", stored,
                             None, shop=1)
        amount = shop.listing_price(db.get_listing(lid))
        db.close_listing(lid)
        return amount

    check("a S$1,200 slab is charged $1,200, not $1",
          charged("S$1,200") == 1200.0 and charged("SGD 2,500") == 2500.0
          and charged("$12,000.50") == 12000.5 and charged("1,200") == 1200.0
          and charged("S$1.2k") == 1200.0)
    check("everyday prices still read the same",
          charged("S$110") == 110.0 and charged("110") == 110.0
          and charged("$110 firm") == 110.0 and charged("PSA 10 $95") == 95.0
          and charged("S$110.5") == 110.5)
    check("a price that can't be read for certain is never guessed low",
          charged("1 200") is None and charged("S$1,2000") is None
          and charged("S$1.234") is None and charged("$0") is None)

    # ...and such a post is refused up front, with the reason
    fresh_admin_cache()
    c = ctx()
    u, m = group_update(ADMIN_A, caption="Card: Big Slab\nPrice: 1 200", photo=True,
                        name="RyanAdmin")
    m.message_id = 9301
    before = len(db.shop_listings(500))
    await trading.marketplace_message(u, c)
    check("a claim post with an unreadable price is refused with the reason",
          m.deleted and len(db.shop_listings(500)) == before
          and any("couldn't make sense of" in t for t, _ in m.replies))

    # an admin setting a bare number through /stock gets a priced card
    edit_card = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Edit Me", "PSA 9", "S$50",
                               None, shop=1)
    fresh_admin_cache()
    ce = ctx()
    await tap(trading.listing_edit_start, ce, ADMIN_B, f"ledit:{edit_card}")
    await tap(trading.listing_field_callback, ce, ADMIN_B, f"lfld:{edit_card}:price")
    ue, _ = dm_update(ADMIN_B, "1,250", "AdminB")
    await trading.listing_edit_value(ue, ce)
    bare_ok = shop.listing_price(db.get_listing(edit_card)) == 1250.0
    ue2, _ = dm_update(ADMIN_B, "ask me", "AdminB")
    state = await trading.listing_edit_value(ue2, ce)
    check("/stock price edits must be readable, and bare numbers work",
          bare_ok and state == trading.L_VALUE
          and shop.listing_price(db.get_listing(edit_card)) == 1250.0)
    db.close_listing(edit_card)

    # offers understand the same formats
    check("'Offer 1,200' and 'Offer 1.2k' are offers of $1,200",
          offers._amount(helpers.OFFER_TEXT_RE.match("Offer 1,200").group(1)) == 1200.0
          and offers._amount(helpers.OFFER_TEXT_RE.match("offer 1.2k").group(1)) == 1200.0
          and helpers.OFFER_TEXT_RE.match("offer 1 200") is None)

    # claims are atomic — only one buyer can win the same card
    hot = db.add_listing(GROUP, "Admin Team", "sell", "Hot Slab", "PSA 10", "S$500",
                         None, shop=1)
    winners = [uid for uid in (2001, 2002, 2003)
               if db.claim_listing(hot, uid, f"U{uid}")]
    check("only one buyer can claim the same card", len(winners) == 1)

    # rotating a personal invite link is rate limited
    c = ctx()
    u, _ = dm_update(ADMIN_B, "/mylink", "AdminB")
    await invites.mylink_cmd(u, c)
    before = db.get_invite_link(ADMIN_B)["link"]
    for _ in range(8):
        c2 = ctx(args=["new"])
        u2, _ = dm_update(ADMIN_B, "/mylink new", "AdminB")
        await invites.mylink_cmd(u2, c2)
    check("personal invite links can't be minted in a loop",
          db.get_invite_link(ADMIN_B)["link"] == before)


async def test_bans():
    section("Bans")
    SPAMMER = 4242
    fresh_admin_cache()

    # a spammer with a bot-posted card, a direct topic post, a claim, an unpaid
    # invoice, a live offer, a wishlist term and an invite credit
    posted = db.add_listing(SPAMMER, "Spammer", "sell", "Fake Charizard", "PSA 10",
                            "S$50", None)
    db.set_listing_message(posted, 7101)
    direct = db.add_listing(SPAMMER, "Spammer", "buy", "Cheap slabs", "", "any", None,
                            source="topic", source_message_id=7102)
    db.set_listing_message(direct, 7103, source_message_id=7102)

    unpaid_card = db.add_listing(GROUP, "Admin Team", "sell", "Umbreon VMAX", "PSA 9",
                                 "S$300", None, shop=1)
    settled_card = db.add_listing(GROUP, "Admin Team", "sell", "Lugia V", "PSA 10",
                                  "S$900", None, shop=1)
    db.claim_listing(unpaid_card, SPAMMER, "Spammer")
    db.claim_listing(settled_card, SPAMMER, "Spammer")
    open_inv = db.add_invoice(SPAMMER, "Spammer", str(unpaid_card), 300.0, "Mail", 2.0, 302.0)
    paid_inv = db.add_invoice(SPAMMER, "Spammer", str(settled_card), 900.0, "Mail", 2.0, 902.0)
    db.set_invoice_status(paid_inv, "paid", only_from=("unpaid",))

    seller_card = db.add_listing(SELLER, "Max", "sell", "Gengar VMAX", "PSA 9",
                                 "S$400", None)
    db.add_offer(seller_card, SPAMMER, "Spammer", 350.0)
    db.add_want(SPAMMER, "Spammer", "charizard")
    db.add_invite(3131, "Newbie", SPAMMER, "Spammer")

    c = ctx(args=["scam", "reports"])
    u, m = group_update(ADMIN_A, text="/ban scam reports", reply_to=7101, name="RyanAdmin")
    m.reply_to_message = types.SimpleNamespace(message_id=7101, from_user=user(SPAMMER, "Spammer"))
    await rep.ban_cmd(u, c)

    check("ban deletes the member's group posts",
          {7101, 7102, 7103} <= set(c.bot.deleted))
    check("ban takes their listings out of search",
          db.get_listing(posted)["status"] == "removed"
          and db.get_listing(direct)["status"] == "removed"
          and all(r["id"] not in (posted, direct) for r in db.open_listings(50)))
    check("ban releases an unpaid claim back on sale",
          db.get_listing(unpaid_card)["status"] == "open"
          and db.get_listing(unpaid_card)["claimed_by"] is None
          and db.get_invoice(open_inv)["status"] == "cancelled")
    check("a card they already paid for is NOT resold",
          db.get_listing(settled_card)["status"] == "claimed"
          and db.get_listing(settled_card)["claimed_by"] == SPAMMER
          and db.get_invoice(paid_inv)["status"] == "paid")
    check("the admin is told about the paid card still owed",
          any("already <b>paid</b> for" in t for t in c.bot.to_chat(ADMIN_A)))
    check("ban withdraws their offers, wishlist and invite credits",
          not [o for o in db.live_offers() if o["buyer_id"] == SPAMMER]
          and not db.user_wants(SPAMMER) and db.invite_count(SPAMMER) == 0)
    check("ban removes them from the group and revokes their messages",
          SPAMMER in c.bot.banned)
    check("the group is told who was banned",
          any("has been banned" in t for t in c.bot.to_chat(GROUP)))

    # they are locked out of the bot everywhere
    stopped = False
    try:
        await rep.block_banned(*[dm_update(SPAMMER, "/sell", "Spammer")[0], ctx()])
    except Exception as exc:
        stopped = type(exc).__name__ == "ApplicationHandlerStop"
    ok_member = True
    try:
        await rep.block_banned(dm_update(BUYER, "/sell", "Fernando")[0], ctx())
    except Exception:
        ok_member = False
    check("a banned member gets no further handling; others are unaffected",
          stopped and ok_member)

    # old posts stay tappable in their client — buttons must be blocked too,
    # or a banned member could still join giveaways, RSVP or farm reputation
    def button_update(uid, name):
        q = types.SimpleNamespace(data="gjoin:1", from_user=user(uid, name), answers=[])

        async def answer(t=None, **kw):
            q.answers.append(t)

        q.answer = answer
        return types.SimpleNamespace(callback_query=q, effective_user=user(uid, name)), q

    tap_stopped = False
    bu, bq = button_update(SPAMMER, "Spammer")
    try:
        await rep.block_banned_taps(bu, ctx())
    except Exception as exc:
        tap_stopped = type(exc).__name__ == "ApplicationHandlerStop"
    tap_stopped = tap_stopped and any("no longer use" in (a or "") for a in bq.answers)
    tap_ok = True
    try:
        await rep.block_banned_taps(button_update(BUYER, "Fernando")[0], ctx())
    except Exception:
        tap_ok = False
    check("a banned member's button taps are blocked, everyone else's aren't",
          tap_stopped and tap_ok)

    # admins are out of reach
    fresh_admin_cache()
    c2 = ctx()
    u2, m2 = group_update(ADMIN_B, text="/ban", reply_to=7200, name="AdminB")
    m2.reply_to_message = types.SimpleNamespace(message_id=7200, from_user=user(ADMIN_A, "RyanAdmin"))
    await rep.ban_cmd(u2, c2)
    check("admins cannot be banned",
          not db.is_banned(ADMIN_A) and ADMIN_A not in c2.bot.banned)

    # the group itself and the bot are not members
    fresh_admin_cache()
    cg = ctx(args=[str(GROUP), "oops"])
    ug, _ = group_update(ADMIN_A, text=f"/ban {GROUP} oops", name="RyanAdmin")
    await rep.ban_cmd(ug, cg)
    cb = ctx(args=[str(FakeBot.id), "oops"])
    ub, _ = group_update(ADMIN_A, text=f"/ban {FakeBot.id}", name="RyanAdmin")
    await rep.ban_cmd(ub, cb)
    check("the group id and the bot itself can't be banned",
          not db.is_banned(GROUP) and not db.is_banned(FakeBot.id))

    # members cannot ban
    fresh_admin_cache()
    c3 = ctx()
    u3, m3 = group_update(OTHER, text="/ban", reply_to=7300, name="Bob")
    m3.reply_to_message = types.SimpleNamespace(message_id=7300, from_user=user(SELLER, "Max"))
    await rep.ban_cmd(u3, c3)
    check("members cannot ban anyone",
          not db.is_banned(SELLER) and m3.deleted)

    # the list, then the undo
    fresh_admin_cache()
    c4 = ctx()
    u4, _ = dm_update(ADMIN_A, "/banned", "RyanAdmin")
    await rep.banned_cmd(u4, c4)
    check("/banned lists the ban with its reason",
          any("scam reports" in t for t in c4.bot.to_chat(ADMIN_A))
          or any("scam reports" in t for t, _ in u4.message.replies))

    fresh_admin_cache()
    c5 = ctx(args=[str(SPAMMER)])
    u5, _ = dm_update(ADMIN_A, f"/unban {SPAMMER}", "RyanAdmin")
    await rep.unban_cmd(u5, c5)
    # /id — reply to a message, the sender's ID arrives by DM only
    def reply_msg(from_user=None, sender_chat=None, origin=None, mid=7400):
        return types.SimpleNamespace(message_id=mid, from_user=from_user,
                                     sender_chat=sender_chat, forward_origin=origin)

    fresh_admin_cache()
    ci = ctx()
    ui, mi = group_update(ADMIN_A, text="/id", reply_to=7400, name="RyanAdmin")
    mi.reply_to_message = reply_msg(user(5151, "Scammer", username="scam_sg"))
    await rep.id_cmd(ui, ci)
    dm = " ".join(ci.bot.to_chat(ADMIN_A))
    check("/id DMs the admin the sender's ID and a ready /ban line",
          "<code>5151</code>" in dm and "/ban 5151" in dm and "@scam_sg" in dm)
    check("/id never shows the ID in the group",
          all("5151" not in t for t in ci.bot.to_chat(GROUP)) and mi.deleted)

    fresh_admin_cache()
    cm = ctx()
    um, mm = group_update(OTHER, text="/id", reply_to=7400, name="Bob")
    mm.reply_to_message = reply_msg(user(5151, "Scammer"))
    await rep.id_cmd(um, cm)
    check("members can't look up IDs",
          mm.deleted and not any("5151" in t for _, t, *_ in cm.bot.sent))

    fresh_admin_cache()
    cf = ctx()
    uf, mf = group_update(ADMIN_A, text="/id", reply_to=7401, name="RyanAdmin")
    mf.reply_to_message = reply_msg(
        user(OTHER, "Bob"), mid=7401,
        origin=types.SimpleNamespace(sender_user=user(6262, "Original Scammer")))
    await rep.id_cmd(uf, cf)
    fwd = " ".join(cf.bot.to_chat(ADMIN_A))
    check("/id on a forward also shows the original author",
          "<code>6262</code>" in fwd and f"<code>{OTHER}</code>" in fwd)

    fresh_admin_cache()
    ca = ctx()
    ua, ma = group_update(ADMIN_A, text="/id", reply_to=7402, name="RyanAdmin")
    ma.reply_to_message = reply_msg(
        sender_chat=types.SimpleNamespace(id=GROUP, title="Ryujin TCG"), mid=7402)
    await rep.id_cmd(ua, ca)
    check("/id on an anonymous post says there's no member to ban",
          any("no one to ban" in t for t in ca.bot.to_chat(ADMIN_A)))

    check("/unban lets them back in",
          not db.is_banned(SPAMMER)
          and db.get_listing(posted)["status"] == "removed")


async def test_retired_features():
    """Claim sales only: member listings and the invite contest switched off."""
    section("Retiring member listings & the invite contest")
    import bot as botmod
    import guides
    fresh_admin_cache()

    # members can't flip the switches
    cm = ctx(args=["off"])
    um, mm = group_update(OTHER, text="/memberlistings off", name="Bob")
    await trading.memberlistings_cmd(um, cm)
    check("members can't retire member listings",
          helpers.member_listings_on() and mm.deleted)

    db.set_setting("topic_buy", 44)
    open_card = db.add_listing(SELLER, "Max", "sell", "Retire Me", "NM", "S$20", None)
    claimed_card = db.add_listing(SELLER, "Max", "sell", "Mid Deal", "NM", "S$30", None)
    db.claim_listing(claimed_card, BUYER, "Fernando")
    shop_card = db.add_listing(ADMIN_A, "RyanAdmin", "sell", "Shop Slab", "PSA 10",
                               "S$200", None, shop=1)
    stale_offer = db.add_offer(open_card, BUYER, "Fernando", 15.0)

    fresh_admin_cache()
    c = ctx(args=["off"])
    u, _ = dm_update(ADMIN_A, "/memberlistings off", "RyanAdmin")
    await trading.memberlistings_cmd(u, c)
    check("open member listings are archived out of search",
          db.get_listing(open_card)["status"] == "removed"
          and all(r["id"] != open_card for r in db.open_listings(50)))
    check("deals in progress and shop stock are left alone",
          db.get_listing(claimed_card)["status"] == "claimed"
          and db.get_listing(shop_card)["status"] == "open")
    check("offers on archived listings are withdrawn",
          db.get_offer(stale_offer)["status"] == "withdrawn")
    check("the WTS/WTB/Trade topic assignments are cleared",
          not db.get_setting("topic_sell") and not db.get_setting("topic_buy"))
    check("sellers are not messaged when their listings are archived",
          not c.bot.to_chat(SELLER))

    c2 = ctx()
    u2, _ = dm_update(OTHER, "/sell", "Bob")
    state = await trading.start_sell(u2, c2)
    check("/sell tells members listings are closed",
          state == trading.ConversationHandler.END
          and "Member listings are closed" in u2.message.replies[0][0])

    fresh_admin_cache()
    c3 = ctx(args=["off"])
    u3, _ = dm_update(ADMIN_A, "/invitecontest off", "RyanAdmin")
    await invites.invitecontest_cmd(u3, c3)
    c4 = ctx()
    u4, _ = dm_update(OTHER, "/mylink", "Bob")
    await invites.mylink_cmd(u4, c4)
    check("/mylink says the invite contest has ended",
          "contest has ended" in u4.message.replies[0][0]
          and db.get_invite_link(OTHER) is None)
    fresh_admin_cache()
    c5 = ctx()
    u5, _ = dm_update(ADMIN_A, "/postleaderboard", "RyanAdmin")
    await invites.postleaderboard_cmd(u5, c5)
    check("no leaderboard is posted once the contest is retired",
          not c5.bot.sent and not c5.bot.pins)

    # joins are still recorded, just without the "joined through your invite" DM
    before = db.invite_count(SELLER)
    late = user(5353, "LateJoiner")
    db.save_invite_link(SELLER, "Max", "https://t.me/+quietlink")
    link = db.get_invite_link(SELLER)
    cmu = types.SimpleNamespace(chat_member=types.SimpleNamespace(
        chat=types.SimpleNamespace(id=GROUP),
        old_chat_member=types.SimpleNamespace(status="left", user=late),
        new_chat_member=types.SimpleNamespace(status="member", user=late),
        invite_link=types.SimpleNamespace(invite_link=link["link"], name=f"inv{SELLER}",
                                          creator=user(999, "RyujinBot", is_bot=True)),
        from_user=late))
    c6 = ctx()
    await invites.track_chat_member(cmu, c6)
    check("joins are still recorded quietly",
          db.invite_count(SELLER) == before + 1 and not c6.bot.to_chat(SELLER))

    # /help, /guide and /postguides no longer point anyone at retired features
    fresh_admin_cache()
    c7 = ctx()
    u7, _ = dm_update(ADMIN_A, "/help", "RyanAdmin")
    await botmod.start_cmd(u7, c7)
    # the admin list arrives as a second message (together they'd pass 4096 chars)
    help_text = u7.message.replies[0][0] + "\n" + "\n".join(c7.bot.to_chat(ADMIN_A))
    check("/help drops /sell, the contest and member-listing admin tools",
          "/sell" not in help_text and "/mylink" not in help_text
          and "/postlimit" not in help_text and "/postleaderboard" not in help_text
          and "/listings — cards on sale right now" in help_text
          and "/memberlistings" in help_text and "[L]" not in help_text)
    c8 = ctx(args=["wts"])
    u8, _ = dm_update(OTHER, "/guide wts", "Bob")
    await guides.guide_cmd(u8, c8)
    c9 = ctx()
    u9, _ = dm_update(OTHER, "/guide", "Bob")
    await guides.guide_cmd(u9, c9)
    check("/guide no longer offers the WTS/WTB/Trade guides",
          "Member listings are closed" in u8.message.replies[0][0]
          and "/guide wts" not in u9.message.replies[0][0]
          and "Trades" not in guides.guide_text("welcome", "RyujinBot"))
    db.set_setting("topic_giveaway", 46)
    fresh_admin_cache()
    c10 = ctx()
    u10, _ = group_update(ADMIN_A, text="/postguides", name="RyanAdmin")
    await guides.postguides_cmd(u10, c10)
    check("/postguides doesn't drop the contest guide into the Giveaway topic",
          all("INVITE CONTEST" not in t for _, t, *_ in c10.bot.sent))

    # and both come straight back
    fresh_admin_cache()
    await trading.memberlistings_cmd(dm_update(ADMIN_A, "/memberlistings on")[0],
                                     ctx(args=["on"]))
    await invites.invitecontest_cmd(dm_update(ADMIN_A, "/invitecontest on")[0],
                                    ctx(args=["on"]))
    u11, _ = dm_update(OTHER, "/sell", "Bob")
    db.set_setting("postlimit", "off")
    state = await trading.start_sell(u11, ctx())
    # with everything switched on the help is at its longest: both parts must fit
    fresh_admin_cache()
    ch = ctx()
    uh, _ = dm_update(ADMIN_A, "/help", "RyanAdmin")
    await botmod.start_cmd(uh, ch)
    parts = [uh.message.replies[0][0]] + ch.bot.to_chat(ADMIN_A)
    check("an admin's /help fits Telegram's message limit, in two parts",
          len(parts) == 2 and "Admin commands" in parts[1] and "/sell" in parts[0]
          and all(tgrules.visible_length(p, True) <= tgrules.MAX_TEXT for p in parts))
    check("switching them back on restores /sell and the contest",
          state == trading.CARD and helpers.invite_contest_on())
    db.set_setting("postlimit", "on")


async def test_claim_release():
    section("Pay within 24 hours, or the card goes back on sale")
    import bot as botmod

    async def no_wait(_):
        return None

    real_asyncio, shop.asyncio = shop.asyncio, types.SimpleNamespace(sleep=no_wait)

    def age(listing_id, hours):
        with db.get_conn() as conn:
            conn.execute("UPDATE listings SET claimed_at = datetime('now', ?) WHERE id = ?",
                         (f"-{hours} hours", listing_id))

    def shop_card(name, mid):
        lid = db.add_listing(GROUP, "Admin Team", "sell", name, "PSA 10", "S$150", None,
                             source="member", source_message_id=mid, shop=1)
        db.set_listing_message(lid, mid + 1, source_message_id=mid)
        return lid

    try:
        fresh_admin_cache()
        late = shop_card("Late Payer Slab", 9100)
        db.claim_listing(late, OTHER, "Bob")
        check("a claim records when it was made", db.get_listing(late)["claimed_at"])
        stale_inv = db.add_invoice(OTHER, "Bob", str(late), 150.0, "Meetup", 0.0, 150.0)
        proof = shop_card("Paid Slab", 9110)
        db.claim_listing(proof, BUYER, "Fernando")
        proof_inv = db.add_invoice(BUYER, "Fernando", str(proof), 150.0, "Meetup", 0.0, 150.0)
        db.set_invoice_status(proof_inv, "submitted")
        member_deal = db.add_listing(SELLER, "Max", "sell", "Member Card", "NM", "S$40", None)
        db.claim_listing(member_deal, OTHER, "Bob")
        fresh = shop_card("Fresh Claim", 9120)
        db.claim_listing(fresh, OTHER, "Bob")
        for lid in (proof, member_deal):
            age(lid, 30)

        age(late, 21)
        c = ctx()
        await shop.claim_release_job(c)
        check("the buyer is reminded 4 hours before the deadline",
              any("hours left to pay" in t and f"#{late}" in t for t in c.bot.to_chat(OTHER))
              and db.get_listing(late)["status"] == "claimed")
        c = ctx()
        await shop.claim_release_job(c)
        check("...only once", not any("hours left" in t for t in c.bot.to_chat(OTHER)))

        age(late, 25)
        fresh_admin_cache()
        c = ctx()
        await shop.claim_release_job(c)
        row = db.get_listing(late)
        check("an unpaid claim goes back on sale after 24 hours",
              row["status"] == "open" and row["claimed_by"] is None)
        check("...its unpaid invoice is cancelled and the buyer is told",
              db.get_invoice(stale_inv)["status"] == "cancelled"
              and any("was released" in t for t in c.bot.to_chat(OTHER)))
        check("...the card's 🛒 Claim button comes back",
              any(mid == 9101 and "Tap <b>🛒 Claim</b>" in (t or "")
                  for _, mid, t in c.bot.edits))
        check("...the topic gets one 'back on sale' post, admins a summary",
              sum("Back on sale" in t for t in c.bot.to_chat(GROUP)) == 1
              and any("Released unpaid claims" in t and "Bob" in t
                      for t in c.bot.to_chat(ADMIN_A)))
        check("a claim with payment proof sent is never released",
              db.get_listing(proof)["status"] == "claimed")
        check("member-to-member deals are never auto-released",
              db.get_listing(member_deal)["status"] == "claimed")
        check("a fresh claim is left alone", db.get_listing(fresh)["status"] == "claimed")

        # payment proof arriving at the very last moment wins the race
        racer = shop_card("Last Second", 9130)
        db.claim_listing(racer, OTHER, "Bob")
        age(racer, 25)
        picked = [r["id"] for r in db.stale_unpaid_claims(24)]
        racer_inv = db.add_invoice(OTHER, "Bob", str(racer), 150.0, "Meetup", 0.0, 150.0)
        db.set_invoice_status(racer_inv, "submitted")
        check("payment proof sent at the last second still wins",
              racer in picked and db.release_unpaid_claim(racer, OTHER, 24) is None
              and db.get_listing(racer)["status"] == "claimed")

        # a rejected screenshot gives the buyer a fresh window, not an instant release
        fresh_admin_cache()
        await tap(shop.pay_callback, ctx(), ADMIN_A, f"payok:{proof_inv}:no", "RyanAdmin")
        c = ctx()
        await shop.claim_release_job(c)
        check("a rejected screenshot restarts the buyer's 24 hours",
              db.get_invoice(proof_inv)["status"] == "unpaid"
              and db.get_listing(proof)["status"] == "claimed")

        check("the claim DM states the deadline",
              "Pay within 24 hours" in trading.claim_instructions(OTHER))
        u, _ = dm_update(OTHER, "/help", "Bob")
        await botmod.start_cmd(u, ctx())
        on_help = u.message.replies[0][0]
        db.set_setting("claim_release_hours", "off")
        age(fresh, 30)
        await shop.claim_release_job(ctx())
        u2, _ = dm_update(OTHER, "/help", "Bob")
        await botmod.start_cmd(u2, ctx())
        check("/claimhours off stops releases (and /help says so)",
              db.get_listing(fresh)["status"] == "claimed"
              and "Pay within 24 hours" in on_help
              and "Pay within" not in u2.message.replies[0][0])
        fresh_admin_cache()
        cm = ctx(args=["off"])
        um, mm = group_update(OTHER, text="/claimhours off", name="Bob")
        db.set_setting("claim_release_hours", "24")
        await shop.claimhours_cmd(um, cm)
        check("members can't change the deadline",
              mm.deleted and db.get_setting("claim_release_hours") == "24")
    finally:
        shop.asyncio = real_asyncio
        db.set_setting("claim_release_hours", "24")


async def test_housekeeping():
    """Error alerts, deleting addresses, unpinning finished events."""
    import bot as botmod
    from datetime import datetime, timedelta
    from telegram.error import BadRequest, TimedOut

    section("Error alerts to the owner")

    def boom(kind):
        try:
            raise kind("name 'group_id' is not defined")
        except Exception as exc:  # carries a traceback into this folder's code
            return exc

    def error_ctx(error, bot=None, job=None):
        return types.SimpleNamespace(error=error, bot=bot or FakeBot(), job=job)

    botmod._alerts["last"].clear()
    botmod._alerts["recent"].clear()
    secret = "Blk 123 Bedok North Ave 4 #05-678"
    upd, _ = dm_update(OTHER, secret, "Bob")
    upd.callback_query = None
    c = error_ctx(boom(NameError))
    await botmod.on_error(upd, c)
    alert = " ".join(c.bot.to_chat(ADMIN_A))
    check("an unexpected error DMs the owner what broke and where",
          "NameError" in alert and "selftest.py:" in alert and "a message" in alert)
    check("...without the member's message in it", secret not in alert and "Bedok" not in alert)

    c2 = error_ctx(boom(NameError))
    await botmod.on_error(upd, c2)
    check("the same error isn't reported again within the hour", not c2.bot.sent)

    c3 = error_ctx(boom(TimedOut))
    await botmod.on_error(upd, c3)
    c4 = error_ctx(BadRequest("Message is not modified"))
    await botmod.on_error(upd, c4)
    check("network hiccups and harmless Telegram replies don't raise alerts",
          not c3.bot.sent and not c4.bot.sent)

    c5 = error_ctx(boom(KeyError), job=types.SimpleNamespace(name="claim_release_job"))
    await botmod.on_error(None, c5)
    check("a failing scheduled job is reported by name",
          any("scheduled job claim_release_job" in t for t in c5.bot.to_chat(ADMIN_A)))

    flood = FakeBot()
    for kind in (ValueError, TypeError, IndexError, ZeroDivisionError, AttributeError,
                 RuntimeError, LookupError):
        await botmod.on_error(upd, error_ctx(boom(kind), bot=flood))
    check("a burst of different errors is capped at 5 alerts an hour",
          len(flood.sent) == botmod.ALERT_MAX_PER_HOUR - 2)  # 2 already sent above
    botmod._alerts["last"].clear()
    botmod._alerts["recent"].clear()

    section("Deleting saved addresses")
    MEMBER, DORMANT, ACTIVE, BUSY = 6101, 6102, 6103, 6104

    def backdate(user_id, months):
        with db.get_conn() as conn:
            conn.execute("UPDATE addresses SET updated_at = datetime('now', ?) "
                         "WHERE user_id = ?", (f"-{int(months * 31)} days", user_id))

    db.save_address(MEMBER, "Name: A\nPostal: 1")
    u, _ = dm_update(MEMBER, "/deleteaddress", "Ann")
    await shop.deleteaddress_cmd(u, ctx())
    check("/deleteaddress removes the member's saved address",
          db.get_address(MEMBER) is None and "deleted" in u.message.replies[0][0])
    u, _ = dm_update(MEMBER, "/deleteaddress", "Ann")
    await shop.deleteaddress_cmd(u, ctx())
    check("...and says so when there's nothing saved",
          "don't have an address" in u.message.replies[0][0])

    db.save_address(BUSY, "Name: B\nPostal: 2")
    order = db.add_invoice(BUSY, "Ben", "1", 10.0, "Mail", 2.0, 12.0)
    u, _ = dm_update(BUSY, "/deleteaddress", "Ben")
    await shop.deleteaddress_cmd(u, ctx())
    warned = db.get_address(BUSY) is not None and "order in progress" in u.message.replies[0][0]
    u, _ = dm_update(BUSY, "/deleteaddress confirm", "Ben")
    await shop.deleteaddress_cmd(u, ctx(args=["confirm"]))
    check("an order in progress asks for confirmation first, then deletes",
          warned and db.get_address(BUSY) is None)

    db.save_address(DORMANT, "Name: D\nPostal: 3")
    db.save_address(ACTIVE, "Name: E\nPostal: 4")
    db.save_address(BUSY, "Name: B\nPostal: 2")       # still has the open order
    for uid in (DORMANT, ACTIVE, BUSY):
        backdate(uid, 13)
    recent = db.add_invoice(ACTIVE, "Eve", "1", 10.0, "Meetup", 0.0, 10.0)
    db.set_invoice_status(recent, "paid", only_from=("unpaid",))
    await shop.address_cleanup_job(ctx())
    check("an address unused for 12 months is deleted automatically",
          db.get_address(DORMANT) is None)
    check("...but not a recent buyer's, or one with an order in progress",
          db.get_address(ACTIVE) is not None and db.get_address(BUSY) is not None)

    db.save_address(DORMANT, "Name: D\nPostal: 3")
    backdate(DORMANT, 13)
    db.set_setting("address_keep_months", "off")
    await shop.address_cleanup_job(ctx())
    kept_when_off = db.get_address(DORMANT) is not None
    fresh_admin_cache()
    um, mm = group_update(OTHER, text="/addresskeep 1", name="Bob")
    await shop.addresskeep_cmd(um, ctx(args=["1"]))
    check("/addresskeep off keeps them; members can't change it",
          kept_when_off and mm.deleted and db.get_setting("address_keep_months") == "off")
    db.set_setting("address_keep_months", "12")
    db.set_invoice_status(order, "cancelled")

    # a ban removes the address — unless a paid order still has to be posted
    GONE, OWED = 6201, 6202
    db.save_address(GONE, "Name: G\nPostal: 5")
    db.save_address(OWED, "Name: O\nPostal: 6")
    owed_inv = db.add_invoice(OWED, "Olly", "1", 50.0, "Mail", 2.0, 52.0)
    db.set_invoice_status(owed_inv, "paid", only_from=("unpaid",))
    gone, owed = db.purge_member_data(GONE), db.purge_member_data(OWED)
    check("a ban deletes the address, unless a paid order still needs posting",
          db.get_address(GONE) is None and gone["address"] == 1
          and db.get_address(OWED) is not None and owed["address_kept"])

    section("Unpinning finished events")
    now = datetime.now(config.TZ)

    def event(title, start, end=None, mid=None):
        fmt = "%Y-%m-%d %H:%M"
        eid = db.add_event(title, start.strftime(fmt), "Expo", "", ADMIN_A,
                           end_time=end.strftime(fmt) if end else None)
        db.set_event_message(eid, mid)
        return eid

    for old in db.events_still_pinned():  # events left by earlier sections
        db.mark_event_unpinned(old["id"])
    ended = event("Ended", now - timedelta(days=2), now - timedelta(days=1), 8801)
    running = event("Running", now - timedelta(hours=1), now + timedelta(hours=3), 8802)
    upcoming = event("Upcoming", now + timedelta(days=3), None, 8803)
    no_end_old = event("No end, long ago", now - timedelta(hours=7), None, 8804)
    no_end_new = event("No end, just started", now - timedelta(hours=1), None, 8805)
    removed_by_hand = event("Unpinned by an admin", now - timedelta(days=3), None, 8806)

    real_asyncio, events.asyncio = events.asyncio, types.SimpleNamespace(
        sleep=lambda s: asyncio.sleep(0))
    try:
        c = ctx()
        c.bot.unpin_fails[8806] = BadRequest("Message to unpin not found")
        await events.unpin_finished_job(c)
        check("events that have ended are unpinned",
              set(c.bot.unpins) == {8801, 8804})
        check("running and upcoming events stay pinned",
              8802 not in c.bot.unpins and 8803 not in c.bot.unpins
              and 8805 not in c.bot.unpins)
        c2 = ctx()
        await events.unpin_finished_job(c2)
        check("each event is unpinned only once (even one already unpinned by hand)",
              not c2.bot.unpins and db.get_event(removed_by_hand)["unpinned"] == 1)

        fresh_admin_cache()
        quiet_jobs = types.SimpleNamespace(jobs=lambda: [], run_once=lambda *a, **k: None)
        c3 = ctx(args=[str(upcoming)])
        c3.application = types.SimpleNamespace(job_queue=quiet_jobs)
        u3, _ = dm_update(ADMIN_A, f"/cancelevent {upcoming}", "RyanAdmin")
        await events.cancelevent_cmd(u3, c3)
        check("cancelling an event unpins it straight away", 8803 in c3.bot.unpins)

        # an ended event given a new date goes back on the pinned bar
        c4 = ctx(user_data={"edit_id": ended})
        c4.application = types.SimpleNamespace(job_queue=quiet_jobs)
        u4, _ = dm_update(ADMIN_A, "x", "RyanAdmin")
        await events._apply_edit(
            u4, c4, event_time=(now + timedelta(days=5)).strftime("%Y-%m-%d %H:%M"),
            end_time=None)
        check("an ended event moved to a new date is pinned again",
              8801 in c4.bot.pins and db.get_event(ended)["unpinned"] == 0)
    finally:
        events.asyncio = real_asyncio
    for eid in (ended, running, no_end_new):
        db.cancel_event(eid)
        db.mark_event_unpinned(eid)


async def main():
    setup_group()
    await test_claim_sales_and_checkout()
    await test_offers()
    await test_member_listings()
    await test_wishlist_rep_reports()
    await test_events_and_invites()
    await test_moderation_and_guides()
    await test_bans()
    await test_security()
    await test_retired_features()
    await test_claim_release()
    await test_housekeeping()

    section("Telegram's own rules")
    for what, problem, start in tgrules.PROBLEMS[:15]:
        print(f"    {what}: {problem}  «{start}»")
    check("everything the bot sent is something Telegram accepts",
          not tgrules.PROBLEMS, f"{len(tgrules.PROBLEMS)} problem(s), listed above")

    passed = sum(1 for _, ok, _ in RESULTS if ok)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print("\n" + "=" * 60)
    print(f"SELF TEST: {passed}/{len(RESULTS)} checks passed")
    if failed:
        print("FAILED:")
        for name in failed:
            print(f"  ✗ {name}")
    print("=" * 60)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
