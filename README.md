# TCG Group Bot

Telegram bot for running a Pokémon TCG community group: card sale/trade listings,
events with RSVP + reminders, and group admin tools.

## One-time setup

1. **Create the bot on Telegram**
   - Message [@BotFather](https://t.me/BotFather)
   - Send `/newbot`, pick a name (e.g. *My TCG Group Bot*) and a username (must end in `bot`)
   - Copy the **token** it gives you
   - Also send `/setprivacy` to BotFather, pick your bot, choose **Disable**
     (needed so the welcome/anti-spam features can see group activity)

2. **Install & configure** (in this folder)
   ```
   python -m venv venv
   venv\Scripts\pip install -r requirements.txt
   python bot.py        (first run creates config.json, then exits)
   ```
   Open `config.json` and paste your token into `bot_token`.
   Set `timezone` if you're not in Singapore (default `Asia/Singapore`).

3. **Run it**
   - Double-click `start_bot.bat` (or run `python bot.py` inside the venv)

4. **Link your group**
   - Add the bot to your TCG group
   - Promote it to **admin** (lets it pin events, verify members, delete spam)
   - Send `/setup` in the group (you must be a group admin)

## Claim sales only (retiring features)

Two switches turn the group into a claim-sales shop without deleting anything:

- **`/memberlistings off`** — retires member WTS/WTB/trades. Open member listings
  are archived silently (out of `/search`, `/listings` and the digest; pending
  offers on them withdrawn); deals already claimed are left to finish. `/sell`,
  `/buy` and `/trade` reply that member listings are closed, the WTS/WTB/Trade topic
  assignments are cleared so those topics can be deleted, and `/help`, `/guide`
  and the welcome guide stop mentioning them.
- **`/invitecontest off`** — retires the invite contest. `/mylink`, `/invites` and
  `/leaderboard` say the contest has ended, leaderboard/winner posts stop, and the
  leaderboard topic assignment is cleared. Joins through existing personal links
  are still recorded quietly, so a future season can pick them up.

Both come back with `on` (`/memberlistings on` then `/settopic` the new topics;
`/invitecontest on` then `/resetinvites` for a fresh season).

## Commands

| Command | Who | Where | What |
|---|---|---|---|
| `/help`, `/start` | anyone | anywhere | the guide, by DM; in the group the command is auto-deleted (admins see extra commands) |
| `/sell`, `/trade`, `/buy` | anyone | DM the bot | guided flow, up to 10 cards in one post; in the group the command is auto-deleted with a DM hint. Off with `/memberlistings off` |
| `/mylistings`, `/editlisting <id>` | anyone | anywhere | your listings by DM: ✏️ edit card/details/price (group post re-renders) or mark sold; claimed items must be reopened first |
| `/listings`, `/search <text>` | anyone | anywhere | browse open listings (answered by DM from the group) |
| `/guide [wts\|wtb\|trade\|claimsales\|events\|giveaway]` | anyone | anywhere | topic how-to guides, by DM |
| `/report [reason]` | anyone | reply to a post, or DM | scam/bait report DM'd to all admins with forwarded evidence; command is deleted so the reporter stays anonymous |
| `/deleteaddress` | anyone | DM | removes your saved shipping address; with an order in progress it asks for `/deleteaddress confirm` first |
| `/addresskeep <months>\|off` | admins | anywhere | a saved address is deleted automatically after this many months without an order (default 12); never while an order is in progress |
| `/cart`, `/invoice`, `/address`, `/history`, `/cancelpay` | anyone | DM | claim-sales checkout: cart with totals, delivery choice, PDF invoice + PayNow QR, payment-screenshot approval, past invoices |
| `/stock` | admins | anywhere (answered in DM) | every live claim-sales card with ✏️ Edit / Mark-as-sold buttons; any admin may edit any shop card, including claimed ones (the buyer is notified and an unpaid invoice is cancelled) |
| `/orders`, `/ship <id> <tracking> [carrier]` | admins | anywhere | invoice overview; mark shipped (buyer gets a tracking DM) |
| `/invoicepdf <id>` | admins | anywhere (answered in DM) | rebuilds a **paid** order's invoice PDF including the buyer's shipping address, so you can post the parcel |
| `/setpaynow`, `/setdelivery`, `/setshop` | admins | anywhere | PayNow QR target (UEN/mobile), delivery options & fees, invoice shop name |
| `/setlogo` | admins | DM (photo captioned `/setlogo`) | logo banner on invoices, stored next to the database; `/setlogo off` removes it |
| `/offer <amount>` | anyone | reply to a listing (or `/offer <id> <amount>` in DM, or the 💰 Make an offer button on claim-sale cards) | private offer to the seller (all admins for shop stock) with Accept/Counter/Decline buttons; accepted offers claim the item at the agreed price |
| `/offers` | sellers & admins | DM | every offer still waiting on you, with the same buttons |
| `/rep` | anyone | anywhere | reputation card (confirmed deals, listings, strikes); reply to a member to see theirs |
| `/want <card>`, `/wants` | anyone | anywhere | wishlist: DM alert when a matching card is listed (max 10 terms) |
| `/strike`, `/unstrike` | admins | reply in group | strike a member — 2 strikes = 7-day mute, 3 = ban, announced publicly |
| `/ban [reason]`, `/unban <id>`, `/banned` | admins | reply in group, or `/ban <id>` | ban a member: deletes their listings' group posts, removes the listings from search, cancels unpaid invoices, withdraws offers, releases their unpaid claims, voids invite credits, and revokes their messages. A card they already **paid** for stays held for them, so nothing is sold twice — the admin is told to post it or refund. Afterwards neither their messages nor their button taps reach the bot |
| `/id` | admins | reply to any message | DMs you the sender's Telegram ID (plus strikes/ban status and a ready-to-copy `/ban <id>`); works after they've left the group, and on forwards shows the original author when their privacy allows. Nothing is shown in the group |
| `/expiry <days>\|off` | admins | anywhere | member listings auto-close after N days (default 14) with a renew reminder DM; claim-sales stock never expires |
| `/digest on\|off\|now` | admins | anywhere | weekly Sunday 10:00 digest of listings, events & giveaways |
| `/mylink [new]` | anyone | DM | personal invite link (bot needs "Invite users via link"); joins through it are credited to that member |
| `/invites`, `/leaderboard` | anyone | anywhere | invite contest: your score & rank, top 10 inviters (by DM). Off with `/invitecontest off` |
| `/invitewinner [n] [prize]`, `/resetinvites` | admins | anywhere | announce the top inviters in the invites topic; start a new contest season |
| `/postleaderboard` | admins | anywhere | post & pin the leaderboard in the invites topic; re-running edits it in place |
| `/events` | anyone | anywhere | upcoming events with RSVP counts (answered by DM from the group) |
| `/newevent` | admins | DM | create event → posted + pinned with RSVP buttons |
| `/editevent <id>` | admins | DM | edit title/time/location/details; group post updates, time changes are announced |
| `/cancelevent <id>` | admins | anywhere | cancel an event |
| `/rules` | anyone | anywhere | show rules (answered by DM from the group) |
| `/setrules <text>`, `/setwelcome <text>` | admins | anywhere | customise texts as plain text (`{name}` = new member); welcome up to 800 characters, rules up to 3000 so both fit in one DM |
| `/verify on\|off` | admins | anywhere | new members must tap a button before chatting |
| — new-member welcome | — | — | welcome text + rules are DM'd to joiners; if they never started the bot, a short self-deleting pointer is posted in the group instead |
| `/antilink on\|off` | admins | anywhere | auto-delete Telegram invite links from non-admins |
| `/paydetails` | anyone | anywhere | payment info for cards you've claimed, by DM |
| `/setpayment <text>` | admins | anywhere | payment instructions DM'd to claimers |
| `/claimsonly on\|off` | admins | anywhere | sell topic: admins post, members only reply "claim" (default on) |
| `/adminonly` | admins | inside a topic | lock/unlock that topic so only admins can post; members' messages are removed with a note pointing them to General |
| `/postlimit on\|off` | admins | anywhere | one WTS/WTB/trade post per member per day, admins exempt (default on) |
| `/topbuyers [month\|last]` | anyone | anywhere (answered in DM) | top 10 by claim-sale cards bought: all time, this month or last month, with your own rank. Admins also see what each buyer spent. Counts cards sold (payment approved, or a claimed card marked sold); refunds via `/reopen`, admins and banned members don't count |
| `/posttopbuyers [month\|last]` | admins | anywhere | posts that board in the Claim Sales topic, tagging the buyers, without amounts |
| `/schedulesale` | admins | DM | prepare claim-sale cards now and have the bot post them at a set time (see below) |
| `/scheduled`, `/reschedule <id> <time>` | admins | anywhere (answered in DM) | queued sales with ▶️ Post now / ❌ Cancel; move one, or revive a cancelled one |
| `/reopen <id>` | admins | anywhere | release a claim / reopen a listing. Cancels the buyer's unpaid invoice and tells them; refused while payment proof is waiting; a paid card needs `/reopen <id> confirm` |
| `/claimhours <hours>\|off` | admins | anywhere | how long claim-sales buyers have to send payment proof before the card goes back on sale (default 24) |
| `/giveaway <prize>` | admins | anywhere | start a giveaway with a Join button |
| `/draw <id>` | admins | anywhere | pick and announce a random giveaway winner |
| `/setup` | admins | in the group | link the bot to the group |
| `/settopic <type>` | admins | inside a topic | route posts of that type to the topic |
| `/postguides [type]` | admins | anywhere | post & pin a how-to guide in each assigned topic |

### Topic routing (forum groups)

If your group uses topics, send `/settopic <type>` **inside** the topic where that
kind of post belongs. Types: `claimsales`, `sell`, `buy`, `trade`, `welcome`,
`events`, `giveaway`, `invites`, `digest`. Example: open your *Claim Sales* topic and send
`/settopic claimsales`; `sell` is for a members' WTS topic.
`/settopic` alone shows current assignments; `/settopic sell off` resets one to General.

Members can also post **directly** in a buy/trade topic (text or photo) — the bot
auto-saves it as a numbered listing and replies with a "Mark as sold" button, so direct
posts show up in `/search` and `/listings` too. Short replies/chatter are ignored.
Turn this off with `/autolist off`. The daily post limit applies to direct posts as
well — a member's second post within 24 h is deleted with a self-deleting reminder.

**Editing a post edits its listing.** Fix a typo or change the price in your topic
post (or an admin edits a claim-sale caption) and the listing follows — no
duplicate, no daily-limit strike. A claim-sale card that's already paid for stays
as it was, a claimed one notifies its buyer, and a caption swapped for "SOLD" keeps
the card's price. Edits never re-claim or re-offer, and edited commands are ignored.
Posts made *as a channel* are removed from marketplace and locked topics.

### Claim sales (claimsales topic)

By default the claim-sales topic runs in **claims-only mode**: admins post cards/slabs,
and members may only reply "claim" — anything else they send there is deleted
(needs the bot to be a group admin). The first "claim" locks the listing and the
bot DMs the claimer the payment instructions set via `/setpayment`. The claimer
pays, sends proof to the seller, and the seller taps "Mark as sold". Admins can
release a backed-out claim with `/reopen <id>`. Turn the restriction off with
`/claimsonly off` (claims still work, members can also chat/post).

**Posting a batch without flooding the topic.** The bot can't slow down cards you post
by hand, so for several at once use `/schedulesale` and answer `now`: they start going
up immediately with the same interval between them.

**📈 Price links.** Every claim-sale card also has **eBay last sold** (sold items for
that card and grade, newest first) and **SNKRDUNK** (its trading-card search for the
card; sales history is on the card's page there). They're searches built from the
Card and Grade lines, so a precise name with its number (`Charizard ex 199/165`) finds
the right card. The bot doesn't fetch prices itself. Cards already in the topic get
the links about a minute after the update is deployed.

**Scheduled sales.** `/schedulesale` in DM: send each card as a photo with the usual
template caption — front and back sent together as an album count as one card — (up to 30; `/undo` drops the last), `/done`, then a time such as
`now`, `8pm`, `tomorrow 7:30pm`, `fri 8pm` or `25/12 8pm`. The bot shows the cards with the
exact prices buyers will be charged before you confirm. At that time it posts them to
the Claim Sales topic, 10 seconds apart (`/saleinterval <4–600>` changes it; Telegram
allows no faster), each with 🛒 Claim and
💰 Offer on its own post, then DMs you. Nothing is visible or searchable before then.
Sales survive restarts: one interrupted half way continues with the cards that hadn't
gone out and never repeats a card, and if the bot was offline for over 2 hours past the
time it asks you instead of posting late.

For front and back, send both photos together as one album with a single caption. It
goes up as an album followed by its buttons, since Telegram can't put buttons on an
album. Editing a caption in the DM before you confirm updates that card.

**Prices.** The Price line is what the buyer's cart and invoice charge. `S$110`,
`110`, `S$1,200`, `SGD 2,500` and `S$1.2k` all read correctly. A price the bot can't
read for certain (`1 200`, `S$1,2000`, `PM me`, `$0`) is refused when the card is
posted or edited, with the reason, rather than guessed. Offers accept the same
formats (`Offer 1,200`).

**Pay within 24 hours.** A claim-sales buyer has 24 hours from claiming to send
their payment screenshot. Four hours before the deadline they get a reminder DM;
at the deadline the card goes back on sale (its 🛒 Claim button returns), any unpaid
invoice for it is cancelled, the buyer is told, the topic gets one "back on sale"
post listing the released cards, and admins get a DM naming who let claims lapse.
Once a screenshot is sent the claim is safe while admins review it; a rejected
screenshot restarts the buyer's 24 hours. A screenshot that arrives after the
invoice was cancelled (a late payment) is never dropped: the buyer is told and
every admin gets it flagged as a payment for a cancelled invoice, to honour or refund. Claims already open when this shipped
started their clock at deploy. Change it with `/claimhours <2–168>` or turn it off
with `/claimhours off`.

**🛒 Claim and 💰 Make an offer buttons.** The bot's reply under every claim-sale
card carries two buttons, so members can buy without typing — this keeps the shop
working even if the group is set so members can't send messages. 🛒 Claim is the
same first-claim-wins as replying "claim" (same DM, same "✅ Claimed by" note); a
buyer the bot can't DM yet is opened straight into its chat and shown their cart.
💰 Make an offer opens a DM that asks for an amount and sends it for admin review.
The buttons disappear once the card is claimed and come back if `/reopen` (or a ban)
releases it. Replying "claim" / "Offer 90" keeps working alongside them. Cards
posted before the buttons existed get them automatically about a minute after the
bot restarts.

Admins may post with Telegram's "Remain anonymous" setting: those listings are
attributed to "Admin Team", claimers are told to send payment proof to any admin,
and any admin can tap "Mark as sold" or use `/reopen` on them.

Event reminders are posted to the group 24 hours and 2 hours before start,
and survive bot restarts.

A finished event is **unpinned automatically** — at its end time, or 6 hours after
the start if it has none — and a cancelled one straight away. An ended event given a
new date with `/editevent` is pinned again.

### Error alerts

When something in the bot crashes, the owner (whoever ran `/setup` first) gets a DM
with the error, where in the code it happened and what kind of action triggered it
(a command name, a button, a scheduled job) — not the member's message. The same
error is reported once an hour, at most 5 alerts an hour, and network hiccups are
ignored. Full details stay in Railway's logs.

## Data

Everything is stored in `tcgbot.db` (SQLite) next to the bot (or at `DB_PATH` if set).
Back that file up if you move to another machine. `config.json` holds your bot token —
don't share it, and never commit it.

## Cloud deploy (Railway)

The bot reads env vars when present, so no config.json is needed in the cloud:

- `BOT_TOKEN` — the bot token (required)
- `TIMEZONE` — optional, defaults to `Asia/Singapore`
- `DB_PATH` — set to `/data/tcgbot.db` with a volume mounted at `/data` so the
  database survives redeploys

Steps: create a Railway project from this GitHub repo → add a **volume** mounted at
`/data` → set the variables above → deploy. The `Procfile` makes it run as a worker.
Every push to `master` auto-redeploys. `requirements.txt` pins exact library
versions, so a deploy always installs what the tests ran against; the weekly audit
fails if a pinned version gets a known vulnerability, and upgrading is a deliberate
edit of that file. **Run only one instance at a time** — two
copies polling the same token conflict (stop the local PC bot once cloud is live).
