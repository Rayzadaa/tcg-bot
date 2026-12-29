"""Top buyers: who has bought the most claim-sale cards from the shop.

/topbuyers [month|last]      — anyone, by DM. Admins also see what each spent
/posttopbuyers [month|last]  — admins: post it in the Claim Sales topic

A card counts once it's sold: its payment was approved, or an admin tapped Mark
as sold on a claimed card. One taken back with /reopen (a refund) stops counting.
What people spend is only ever shown to admins, by DM.
"""
from datetime import datetime, timedelta, timezone

from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CommandHandler, ContextTypes

import config
import db
import shop
from helpers import (
    admin_only_notice,
    dm_or_redirect,
    esc,
    get_admin_ids,
    is_group_admin,
    mention,
    topic_kwargs,
)

MEDALS = {1: "🥇", 2: "🥈", 3: "🥉"}
TOP = 10
PERIODS = {"": "all", "all": "all", "month": "month", "thismonth": "month",
           "last": "last", "lastmonth": "last"}
USAGE = "all time · month (this month) · last (last month)"


def period_bounds(period: str, now=None):
    """(label, start, end) — UTC strings, or None for open-ended. Months are the
    group's own, so a sale at 1am on the 1st counts for the new month."""
    if period == "all":
        return "all time", None, None
    now = now or datetime.now(config.TZ)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = None
    if period == "last":
        end = start
        start = (start - timedelta(days=1)).replace(day=1)

    def utc(moment):
        return moment and moment.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    return f"{start:%B %Y}", utc(start), utc(end)


async def ranking(context, start, end) -> list:
    """Every customer, best first: {rank, user_id, name, cards, spent}. Equal
    card counts share a rank. Admins and banned members aren't customers."""
    admins = await get_admin_ids(context)
    people = {}
    for card in db.sold_shop_cards(start, end):  # oldest first: latest name wins
        uid = card["claimed_by"]
        if uid in admins or db.is_banned(uid):
            continue
        row = people.setdefault(uid, {"user_id": uid, "cards": 0, "spent": 0.0})
        row["name"] = (card["claimed_by_name"] or "Member")[:40]
        row["cards"] += 1
        row["spent"] += shop.listing_price(card) or 0
    rows = sorted(people.values(), key=lambda r: -r["cards"])
    for i, row in enumerate(rows):
        tied = i and rows[i - 1]["cards"] == row["cards"]
        row["rank"] = rows[i - 1]["rank"] if tied else i + 1
    return rows


def _cards(n: int) -> str:
    return f"{n} card" + ("" if n == 1 else "s")


def _line(row, name_html: str, with_spend=False) -> str:
    badge = MEDALS.get(row["rank"], f"{row['rank']}.")
    spent = f" · S${row['spent']:,.2f}" if with_spend else ""
    return f"{badge} {name_html} — <b>{_cards(row['cards'])}</b>{spent}"


async def _period(update, context):
    word = "".join(context.args or []).lower()
    if word not in PERIODS:
        command = update.effective_message.text.split()[0].split("@")[0]
        await dm_or_redirect(update, context, f"Usage: {command} month\nPeriods: {USAGE}")
        return None
    return period_bounds(PERIODS[word])


async def topbuyers_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    period = await _period(update, context)
    if period is None:
        return
    label, start, end = period
    rows = await ranking(context, start, end)
    if not rows:
        await dm_or_redirect(update, context, f"🏆 No cards sold yet ({label}).")
        return
    user = update.effective_user
    admin = await is_group_admin(context, user.id)
    lines = [f"🏆 <b>Top buyers — {label}</b>\n"]
    lines += [_line(r, esc(r["name"]), with_spend=admin) for r in rows[:TOP]]
    if admin:
        cards, spent = sum(r["cards"] for r in rows), sum(r["spent"] for r in rows)
        lines.append(f"\n{len(rows)} customer(s) · {_cards(cards)} · S${spent:,.2f} "
                     f"excluding delivery\nOnly admins see amounts. /posttopbuyers shares "
                     f"the list in the group without them.")
    else:
        mine = next((r for r in rows if r["user_id"] == user.id), None)
        lines.append(f"\nYou: #{mine['rank']} with {_cards(mine['cards'])}" if mine else
                     "\nYou're not on the board yet — claim a card to join it!")
    await dm_or_redirect(update, context, "\n".join(lines), parse_mode=ParseMode.HTML)


async def posttopbuyers_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Posting the top buyers")
        return
    period = await _period(update, context)
    if period is None:
        return
    label, start, end = period
    rows = await ranking(context, start, end)
    group_id = db.get_group_id()
    if not rows or not group_id:
        await dm_or_redirect(update, context,
                             f"No cards sold yet ({label}), so there's nothing to post.")
        return
    lines = [_line(r, mention(r["user_id"], r["name"])) for r in rows[:TOP]]
    await context.bot.send_message(
        group_id,
        f"🏆 <b>TOP BUYERS — {label}</b>\n\n" + "\n".join(lines)
        + "\n\nThank you for your support! 🙌\nSee your own rank: /topbuyers",
        parse_mode=ParseMode.HTML, **topic_kwargs("claimsales"),
    )
    await dm_or_redirect(update, context, "🏆 Top buyers posted in Claim Sales ✅")


def register(application):
    application.add_handler(CommandHandler("topbuyers", topbuyers_cmd))
    application.add_handler(CommandHandler("posttopbuyers", posttopbuyers_cmd))
