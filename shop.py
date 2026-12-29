"""Claim-sales checkout: cart → address → PDF invoice → PayNow QR → screenshot
approval → history → shipping.

Members (all in DM):
  /cart      — claimed-but-unpaid items with subtotal
  /address   — save shipping details (used on invoices & shipping notices)
  /invoice   — pick delivery, get a PDF invoice + PayNow QR, pay, send screenshot
  /cancelpay — cancel the current invoice and pay later
  /history   — past paid invoices

Admins:
  /setpaynow <UEN or 8-digit mobile> <display name> — payment QR target
  /setdelivery Meetup:0 | Normal Mail:2 | Tracked Mailing:4 — delivery options
  /setshop <name>   — the name printed on invoices
  /orders           — recent invoices and their status
  /invoicepdf <id>  — a paid order's full invoice + shipping address (DM)
  /ship <invoice id> <tracking> [carrier] — mark shipped, buyer gets a DM
"""
import asyncio
import io
import logging
import re
from datetime import datetime
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    ConversationHandler,
    MessageHandler,
    filters,
)

import config
import db
import rep
import trading
from helpers import (
    admin_only_notice,
    claim_release_hours,
    display_name,
    dm_or_redirect,
    esc,
    get_admin_ids,
    group_cleanup_note,
    is_group_admin,
    local_time_label,
    mention,
    read_amount,
    topic_kwargs,
)

ADDRESS = 0  # conversation state

DELIVERY_DEFAULT = "Meetup:0|Normal Mail:2|Tracked Mailing:4"

RESUBMIT_COOLDOWN_SECONDS = 5 * 60  # between payment-proof notifications to admins

# stored beside the database so it survives redeploys on a mounted volume
LOGO_PATH = Path(db.DB_PATH).parent / "invoice_logo.png"

LOGO_MAX_HEIGHT_MM = 28  # a header band, not half the page

# /setlogo keeps a small, re-encoded copy: every invoice loads the logo, and a
# huge image (a 17 KB PNG can be 144 megapixels) cost ~250 MB per invoice
LOGO_MAX_SOURCE_PIXELS = 40_000_000   # refuse anything bigger, unread
LOGO_MAX_SIDE_PX = 1600               # plenty for a 28 mm print band


def normalise_logo(src: Path, dest: Path) -> str | None:
    """Checks an uploaded image and saves it as a small PNG at dest.
    Returns None on success, else the reason it was refused."""
    from PIL import Image
    try:
        with Image.open(src) as img:
            w, h = img.size  # header only — nothing decoded yet
            if w * h > LOGO_MAX_SOURCE_PIXELS:
                return (f"that image is {w}×{h} — far bigger than a logo needs. "
                        f"Please send one under about 6000×6000.")
            img.thumbnail((LOGO_MAX_SIDE_PX, LOGO_MAX_SIDE_PX))
            img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
            staged = dest.with_name(dest.name + ".new")
            img.save(staged, "PNG", optimize=True)
        staged.replace(dest)  # swap in whole, so a failure keeps the old logo
    except Exception:
        return "that doesn't look like an image I can read (try a PNG or JPG)."
    return None


def listing_price(listing) -> float | None:
    """What a buyer is charged for a card, or None when that can't be read for
    certain — the cart then shows "price TBC" and invoicing waits for an admin."""
    if "agreed_price" in listing.keys() and listing["agreed_price"] is not None:
        return float(listing["agreed_price"])  # negotiated via an accepted offer
    price_field = listing["price_or_want"] or ""
    if re.search(r"\d", price_field):
        # the price line has a number: it decides, even bare ("95" set via /stock)
        return read_amount(price_field, bare_ok=True)
    for field in (listing["card"], listing["details"]):
        value = read_amount(field)
        if value is not None:
            return value
    return None


def delivery_options() -> list[tuple[str, float]]:
    raw = db.get_setting("delivery_options", DELIVERY_DEFAULT)
    options = []
    for part in raw.split("|"):
        name, _, fee = part.strip().rpartition(":")
        try:
            options.append((name.strip(), float(fee)))
        except ValueError:
            continue
    return options or [("Meetup", 0.0)]


def invoice_no(invoice_id: int) -> str:
    return f"RJ-{invoice_id:05d}"


def _cart_lines(items):
    lines, subtotal, priced = [], 0.0, 0
    for l in items:
        price = listing_price(l)
        if price is None:
            lines.append(f"• #{l['id']} {esc(l['card'])} — price TBC")
        else:
            lines.append(f"• #{l['id']} {esc(l['card'])} — ${price:.2f}")
            subtotal += price
            priced += 1
    return lines, subtotal, priced


# ---------- /cart ----------

async def cart_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    user = update.effective_user
    items = db.unpaid_claims(user.id)
    if not items:
        await dm_or_redirect(
            update, context,
            "🛒 Your cart is empty — claim something in the Claim Sales topic first!",
        )
        return
    lines, subtotal, priced = _cart_lines(items)
    await dm_or_redirect(
        update, context,
        f"🛒 <b>Cart — {esc(display_name(user))}</b>\n\n" + "\n".join(lines) +
        f"\n\n<b>Subtotal:</b> ${subtotal:.2f} ({priced} item(s))\n\n"
        f"🧾 /invoice — choose delivery &amp; get your invoice\n"
        f"🏠 /address — save your shipping details\n"
        f"📖 /history — past paid invoices",
        parse_mode=ParseMode.HTML,
    )


# ---------- /address (tiny conversation) ----------

async def address_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    if update.effective_chat.type != "private":
        user = update.effective_user
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username} "
            f"and send /address there.",
        )
        return ConversationHandler.END
    current = db.get_address(update.effective_user.id)
    intro = (f"📮 Your saved address:\n{current}\n\nSend a new one to replace it, "
             f"/cancel to keep it, or /deleteaddress to remove it.\n\n") \
        if current else "📮 Please send your shipping details in this format:\n\n"
    await update.message.reply_text(
        intro +
        "Name:\nAddress:\nUnit No.:\nPostal:\nContact:"
    )
    return ADDRESS


async def address_got(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    text = update.message.text.strip()
    if len(text) < 10 or "\n" not in text:
        await update.message.reply_text(
            "That looks incomplete 😅 Please send name + address across several "
            "lines, or /cancel."
        )
        return ADDRESS
    db.save_address(update.effective_user.id, text[:500])
    await update.message.reply_text(
        "✅ Address saved! It'll appear on your invoices and shipping updates.\n"
        "Only you and the admins shipping your order see it — /deleteaddress "
        "removes it anytime."
    )
    return ConversationHandler.END


async def address_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> int:
    await update.message.reply_text("Cancelled.")
    return ConversationHandler.END


# ---------- PayNow QR ----------

def _crc16(payload: str) -> str:
    crc = 0xFFFF
    for byte in payload.encode():
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return f"{crc:04X}"


def _tlv(tag: str, value: str) -> str:
    return f"{tag}{len(value):02d}{value}"


def paynow_payload(proxy: str, name: str, amount: float, reference: str) -> str:
    """EMVCo/SGQR payload for a dynamic PayNow payment (UEN or +65 mobile)."""
    if re.fullmatch(r"[89]\d{7}", proxy):
        proxy_type, proxy_value = "0", f"+65{proxy}"
    else:
        proxy_type, proxy_value = "2", proxy
    account = (
        _tlv("00", "SG.PAYNOW") + _tlv("01", proxy_type)
        + _tlv("02", proxy_value) + _tlv("03", "0")
    )
    payload = (
        _tlv("00", "01") + _tlv("01", "12") + _tlv("26", account)
        + _tlv("52", "0000") + _tlv("53", "702") + _tlv("54", f"{amount:.2f}")
        + _tlv("58", "SG") + _tlv("59", name[:25]) + _tlv("60", "Singapore")
        + _tlv("62", _tlv("01", reference[:25]))
    )
    payload += "6304"
    return payload + _crc16(payload)


def paynow_qr_png(payload: str) -> bytes:
    import qrcode
    img = qrcode.make(payload)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------- PDF invoice ----------

# The built-in PDF fonts are Latin-1 only, which turns Japanese card names and
# non-Latin buyer names into "?". Embed a Unicode face when the system has one.
UNICODE_FONT_CANDIDATES = (
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/fonts-japanese-gothic.ttf",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",  # no CJK, but full Latin
)


def unicode_font_path() -> str | None:
    for path in UNICODE_FONT_CANDIDATES:
        if Path(path).exists():
            return path
    return None


def _latin(s: str) -> str:
    return (s or "").encode("latin-1", "replace").decode("latin-1")


def build_invoice_pdf(invoice, items, address_text: str | None, shop_name: str) -> bytes:
    from fpdf import FPDF
    pdf = FPDF()
    pdf.add_page()

    # logo banner across the top, when one has been set with /setlogo
    if LOGO_PATH.exists():
        try:
            from PIL import Image
            with Image.open(LOGO_PATH) as img:
                img_w, img_h = img.size
            usable = pdf.w - 2 * pdf.l_margin
            # keep it a header band: a tall logo would otherwise fill the page
            width = usable
            height = width * img_h / max(img_w, 1)
            if height > LOGO_MAX_HEIGHT_MM:
                height = LOGO_MAX_HEIGHT_MM
                width = height * img_w / max(img_h, 1)
            pdf.image(str(LOGO_PATH), x=pdf.l_margin + (usable - width) / 2,
                      y=pdf.t_margin, w=width, h=height)
            # image() with an explicit y does NOT advance the cursor, so move the
            # text below the banner ourselves or it prints on top of the logo
            pdf.set_y(pdf.t_margin + height + 6)
        except Exception:
            pass  # unreadable image shouldn't stop the invoice

    # a Unicode face keeps Japanese card names and non-Latin buyer names intact;
    # without one we fall back to the Latin-1 built-in as before
    font_path = unicode_font_path()
    family, txt = "Helvetica", _latin
    if font_path:
        try:
            pdf.add_font("shopuni", "", font_path)
            pdf.add_font("shopuni", "B", font_path)
            pdf.add_font("shopuni", "I", font_path)
            family, txt = "shopuni", (lambda s: s or "")
        except Exception:
            family, txt = "Helvetica", _latin  # unusable font file; degrade quietly

    pdf.set_font(family, "B", 20)
    pdf.cell(0, 12, txt(shop_name), new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, "", 11)
    pdf.cell(0, 7, f"Invoice {invoice_no(invoice['id'])}", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 7, txt(f"Date: {local_time_label(invoice['created_at'])}"),
             new_x="LMARGIN", new_y="NEXT")
    pdf.cell(0, 7, txt(f"Bill to: {invoice['user_name']}"), new_x="LMARGIN", new_y="NEXT")
    if address_text:
        pdf.set_font(family, "", 9)
        for line in address_text.splitlines()[:8]:
            pdf.cell(0, 5, txt(line), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(6)

    pdf.set_font(family, "B", 11)
    pdf.cell(150, 8, "Item", border="B")
    pdf.cell(40, 8, "Price", border="B", align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, "", 11)
    for l in items:
        price = listing_price(l)
        pdf.cell(150, 8, txt(f"#{l['id']} {l['card']}"))
        pdf.cell(40, 8, f"${price:.2f}" if price is not None else "TBC",
                 align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.cell(150, 8, "Subtotal")
    pdf.cell(40, 8, f"${invoice['subtotal']:.2f}", align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.cell(150, 8, txt(f"Delivery: {invoice['delivery']}"))
    pdf.cell(40, 8, f"+${invoice['delivery_fee']:.2f}", align="R",
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_font(family, "B", 13)
    pdf.cell(150, 10, "Total", border="T")
    pdf.cell(40, 10, f"${invoice['total']:.2f}", border="T", align="R",
             new_x="LMARGIN", new_y="NEXT")
    pdf.ln(8)
    pdf.set_font(family, "I", 10)
    pdf.cell(0, 6, "Thank you for your purchase!", new_x="LMARGIN", new_y="NEXT")
    return bytes(pdf.output())


# ---------- /invoice ----------

async def invoice_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        user = update.effective_user
        await group_cleanup_note(
            update, context,
            f"👋 {mention(user.id, display_name(user))} — tap @{context.bot.username} "
            f"and send /invoice there.",
        )
        return
    user = update.effective_user
    existing = db.open_invoice(user.id)
    if existing and existing["status"] == "submitted":
        await update.message.reply_text(
            f"🧾 Invoice {invoice_no(existing['id'])} is awaiting admin approval of "
            f"your payment — hang tight!"
        )
        return
    items = db.unpaid_claims(user.id)
    if not items:
        await update.message.reply_text(
            "🛒 Nothing to invoice — claim something in the Claim Sales topic first!"
        )
        return
    # never invoice an unpriced item: it would bill $0 and still be marked sold
    unpriced = [l for l in items if listing_price(l) is None]
    if unpriced:
        await update.message.reply_text(
            "⚠️ These items have no price yet, so I can't total your invoice:\n"
            + "\n".join(f"• #{l['id']} {esc(l['card'])}" for l in unpriced)
            + "\n\nPlease ask an admin to set the price (or agree one with /offer), "
              "then send /invoice again.",
            parse_mode=ParseMode.HTML,
        )
        return
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton(
            f"{name} (+${fee:.2f})" if fee else f"{name} (free)",
            callback_data=f"delv:{i}",
        )]
        for i, (name, fee) in enumerate(delivery_options())
    ])
    await update.message.reply_text("📮 Choose your delivery method:", reply_markup=keyboard)


async def delivery_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = query.from_user
    options = delivery_options()
    idx = int(query.data.split(":")[1])
    if idx >= len(options):
        await query.answer("That option changed — send /invoice again.", show_alert=True)
        return
    name, fee = options[idx]
    items = db.unpaid_claims(user.id)
    if not items:
        await query.answer("Your cart is empty.", show_alert=True)
        return
    if any(listing_price(l) is None for l in items):
        await query.answer(
            "One of your items has no price yet — send /invoice again for details.",
            show_alert=True,
        )
        return
    existing = db.open_invoice(user.id)
    if existing and existing["status"] == "submitted":
        # an old delivery menu tapped again: a second invoice for the same
        # cards would ask them to pay twice
        await query.answer(
            f"Your payment for {invoice_no(existing['id'])} is already being checked — "
            f"nothing more to pay.", show_alert=True,
        )
        return
    # no waiting on Telegram between that check and saving the new invoice: a
    # double tap would slip in and leave two live invoices for the same cards
    if existing:  # replace any previous unpaid invoice with a fresh one
        db.set_invoice_status(existing["id"], "cancelled", only_from=("unpaid",))

    _, subtotal, _ = _cart_lines(items)
    total = subtotal + fee
    ids = ",".join(str(l["id"]) for l in items)
    inv_id = db.add_invoice(user.id, display_name(user), ids, subtotal, name, fee, total)
    invoice = db.get_invoice(inv_id)
    ref = invoice_no(inv_id)
    await query.answer(f"{name} selected")

    try:
        await query.edit_message_text(
            f"🧾 {name} selected — generating invoice {ref}…"
        )
    except Exception:
        pass

    shop_name = db.get_setting("shop_name", "RYUJIN TCG")
    address = db.get_address(user.id)
    try:
        pdf = build_invoice_pdf(invoice, items, address, shop_name)
        stamp = datetime.now(config.TZ).strftime("%d%m%Y")
        await context.bot.send_document(
            user.id, document=pdf,
            filename=f"inv_{ref}_{stamp}.pdf",
            caption=f"🧾 Invoice {ref}\n📦 Delivery: {name}\n💵 Total: ${total:.2f}",
        )
    except Exception:
        pass  # the QR/text summary below still carries all the details

    lines, _, _ = _cart_lines(items)
    summary = (
        "\n".join(lines) +
        f"\n\n<b>Subtotal:</b> ${subtotal:.2f}\n"
        f"<b>{esc(name)}:</b> +${fee:.2f}\n"
        f"<b>Total: ${total:.2f}</b>"
    )
    proxy = db.get_setting("paynow_proxy")
    paynow_name = db.get_setting("paynow_name", shop_name)
    if proxy:
        caption = (
            f"💳 Scan to pay ${total:.2f}\n"
            f"👤 Name: {paynow_name}\n"
            f"📟 To: {proxy}\n"
            f"Reference: {ref}\n\n"
            f"📸 After paying, send your payment screenshot here.\n"
            f"Type /cancelpay to cancel and pay later."
        )
        try:
            png = paynow_qr_png(paynow_payload(proxy, paynow_name, total, ref))
            await context.bot.send_photo(user.id, photo=png, caption=caption)
        except Exception:
            await context.bot.send_message(user.id, caption)
        await context.bot.send_message(user.id, summary, parse_mode=ParseMode.HTML)
    else:
        payment = db.get_setting("payment", "Contact an admin for payment details.")
        await context.bot.send_message(
            user.id,
            summary + f"\n\n💳 <b>Payment:</b> {esc(payment)}\n"
            f"📸 After paying, send your payment screenshot here.\n"
            f"Type /cancelpay to cancel and pay later.",
            parse_mode=ParseMode.HTML,
        )


async def cancelpay_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        return
    invoice = db.open_invoice(update.effective_user.id)
    if invoice is None:
        await update.message.reply_text("You have no open invoice.")
        return
    # only an unpaid one: cancelling after the screenshot was sent would leave
    # the admins unable to approve money that has already arrived
    if not db.set_invoice_status(invoice["id"], "cancelled", only_from=("unpaid",)):
        await update.message.reply_text(
            f"🧾 Your payment for {invoice_no(invoice['id'])} is already with the admins, "
            f"so it can't be cancelled here. If you didn't mean to buy, message an "
            f"admin — they can reject it."
        )
        return
    await update.message.reply_text(
        f"🧾 Invoice {invoice_no(invoice['id'])} cancelled — your claims stay in "
        f"/cart, send /invoice whenever you're ready."
    )


# ---------- payment screenshot → admin approval ----------

async def payment_screenshot(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        return
    user = update.effective_user
    invoice = db.open_invoice(user.id)
    if invoice is None:
        lapsed = db.recently_cancelled_invoice(user.id)
        if lapsed is not None:
            await _late_payment(update, context, lapsed)
        return  # otherwise a random photo, not a payment
    # a re-send is fine (a wrong screenshot happens), but it must not let one
    # buyer flood every admin's DM
    elapsed = db.seconds_since_submitted(invoice["id"])
    if elapsed is not None and elapsed < RESUBMIT_COOLDOWN_SECONDS:
        await update.message.reply_text(
            f"✅ Already with the admins — invoice {invoice_no(invoice['id'])} is "
            f"waiting for approval. I'll DM you the moment it's approved."
        )
        return
    db.set_invoice_status(invoice["id"], "submitted", only_from=("unpaid", "submitted"))
    db.touch_invoice_submitted(invoice["id"])
    await update.message.reply_text("✅ Screenshot received and sent for approval!")

    ref = invoice_no(invoice["id"])
    keyboard = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Approve", callback_data=f"payok:{invoice['id']}:yes"),
        InlineKeyboardButton("❌ Reject", callback_data=f"payok:{invoice['id']}:no"),
    ]])
    admin_ids = set(await get_admin_ids(context))
    owner = db.get_setting("owner_id")
    if owner:
        admin_ids.add(int(owner))
    for admin_id in admin_ids:
        try:
            await context.bot.forward_message(
                admin_id, update.effective_chat.id, update.message.message_id
            )
            await context.bot.send_message(
                admin_id,
                f"💰 Payment screenshot from {mention(user.id, display_name(user))} "
                f"for invoice {ref} — ${invoice['total']:.2f} ({invoice['delivery']}).",
                parse_mode=ParseMode.HTML, reply_markup=keyboard,
            )
        except Exception:
            continue


async def _late_payment(update: Update, context: ContextTypes.DEFAULT_TYPE, invoice):
    """A screenshot for an invoice that was cancelled — the claim ran out, or an
    admin changed the card — while the buyer still had its PayNow QR. Silently
    dropping it would leave real money with no trail, so the admins get it,
    flagged, and decide: honour it or refund. Nothing is approved here."""
    user = update.effective_user
    ref = invoice_no(invoice["id"])
    elapsed = db.seconds_since_submitted(invoice["id"])
    if elapsed is not None and elapsed < RESUBMIT_COOLDOWN_SECONDS:
        await update.message.reply_text(
            f"✅ Already with the admins — they'll get back to you about {ref}."
        )
        return
    db.touch_invoice_submitted(invoice["id"])
    await update.message.reply_text(
        f"⚠️ Invoice {ref} had already been cancelled (its claim ran out of time, or "
        f"the card changed), so I can't approve this one automatically.\n\n"
        f"I've sent your screenshot to the admins — they'll sort out your card or a "
        f"refund with you directly."
    )
    cards = ", ".join(f"#{l['id']} {esc(l['card'])}" for l in invoice_items(invoice))
    admin_ids = set(await get_admin_ids(context))
    owner = db.get_setting("owner_id")
    if owner:
        admin_ids.add(int(owner))
    for admin_id in admin_ids:
        try:
            await context.bot.forward_message(
                admin_id, update.effective_chat.id, update.message.message_id
            )
            await context.bot.send_message(
                admin_id,
                f"⚠️ <b>Payment for a CANCELLED invoice</b> — {ref}, "
                f"${invoice['total']:.2f}, from {mention(user.id, display_name(user))}.\n"
                f"🃏 {cards or 'cards no longer listed'}\n\n"
                f"The claim was released or the invoice cancelled before this "
                f"arrived. Check whether the card is still free — /reopen or "
                f"/stock — and honour it or refund the buyer.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            continue


async def pay_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    _, inv_id, answer = query.data.split(":")
    if not await is_group_admin(context, query.from_user.id):
        await query.answer("Admins only.", show_alert=True)
        return
    invoice = db.get_invoice(int(inv_id))
    if invoice is None:
        await query.answer("Invoice not found.", show_alert=True)
        return
    ref = invoice_no(invoice["id"])

    if answer == "no":
        if not db.set_invoice_status(invoice["id"], "unpaid", only_from=("submitted",)):
            await query.answer("Already handled.")
            return
        db.restart_claim_clock(invoice)  # a fresh window to fix it, not an instant release
        await query.answer("Rejected.")
        try:
            await query.edit_message_text(f"❌ {ref} rejected — buyer notified.")
        except Exception:
            pass
        try:
            await context.bot.send_message(
                invoice["user_id"],
                f"⚠️ Your payment for invoice {ref} wasn't approved. Please check "
                f"the amount/reference and send a new screenshot, or contact an admin."
                + (f"\n⏰ You have {claim_release_hours()} hours before the card goes "
                   f"back on sale." if claim_release_hours() else ""),
            )
        except Exception:
            pass
        return

    if not db.set_invoice_status(invoice["id"], "paid"):
        await query.answer("Already handled.")
        return
    await query.answer("Approved!")
    # mark every listing on the invoice sold + record deals (builds rep)
    count, missing = 0, []
    for lid in invoice["listing_ids"].split(","):
        if not lid.strip().isdigit():
            continue
        listing = db.get_listing(int(lid))
        # only close what this buyer still holds — the item may have been
        # reopened and re-claimed by someone else since the invoice was made
        if (
            listing is None
            or listing["status"] != "claimed"
            or listing["claimed_by"] != invoice["user_id"]
        ):
            missing.append(f"#{int(lid)}")
            continue
        db.close_listing(listing["id"])
        rep.record_claimed_deal(listing)
        await trading._edit_group_post_done(context, listing)
        count += 1
    try:
        await query.edit_message_text(
            f"✅ {ref} approved — {count} item(s) marked sold."
            + (f"\n⚠️ Not held by this buyer any more: {', '.join(missing)}. They paid "
               f"for it, so refund that part or sort out a replacement."
               if missing else "")
        )
    except Exception:
        pass
    try:
        await context.bot.send_message(
            invoice["user_id"],
            f"🎉 <b>Payment Approved!</b>\n\nInvoice {ref} is paid — {count} item(s) "
            f"are yours. You can claim more anytime!\n📖 /history shows your past invoices."
            + (f"\n\n⚠️ {', '.join(missing)} is no longer reserved for you — an admin "
               f"will be in touch about a refund for that part." if missing else ""),
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        pass


# ---------- /history, /orders, /ship ----------

async def history_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    rows = db.user_invoices(update.effective_user.id)
    if not rows:
        await dm_or_redirect(update, context, "📖 No paid invoices yet.")
        return
    lines = []
    for inv in rows:
        line = (f"🧾 <b>{invoice_no(inv['id'])}</b> — ${inv['total']:.2f} "
                f"({inv['delivery']}, {local_time_label(inv['created_at'])})")
        if inv["tracking"]:
            line += f"\n   📦 {esc(inv['tracking'])} ({esc(inv['carrier'] or 'courier')})"
        lines.append(line)
    await dm_or_redirect(
        update, context,
        "📖 <b>Your paid invoices</b>\n" + "\n".join(lines),
        parse_mode=ParseMode.HTML,
    )


async def orders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Viewing orders")
        return
    rows = db.recent_invoices()
    if not rows:
        await dm_or_redirect(update, context, "No invoices yet.")
        return
    marks = {"unpaid": "🕐", "submitted": "💰", "paid": "✅"}
    lines = [
        f"{marks.get(inv['status'], '•')} <b>{invoice_no(inv['id'])}</b> "
        f"{esc(inv['user_name'])} — ${inv['total']:.2f} ({inv['status']}"
        + (", shipped" if inv["tracking"] else "") + ")"
        for inv in rows
    ]
    await dm_or_redirect(
        update, context,
        "📋 <b>Recent invoices</b>\n" + "\n".join(lines) +
        "\n\n/invoicepdf &lt;id&gt; — full invoice + shipping address (paid orders)\n"
        "/ship &lt;id&gt; &lt;tracking&gt; [carrier] — mark one shipped.",
        parse_mode=ParseMode.HTML,
    )


def invoice_items(invoice):
    """The listings an invoice covers, skipping any that were since deleted."""
    items = []
    for lid in (invoice["listing_ids"] or "").split(","):
        if lid.strip().isdigit():
            listing = db.get_listing(int(lid))
            if listing is not None:
                items.append(listing)
    return items


async def invoicepdf_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Admins: pull a paid order's invoice PDF, including the shipping address."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Invoice documents")
        return
    args = context.args or []
    if not args or not args[0].lstrip("RJ-rj").isdigit():
        await dm_or_redirect(
            update, context,
            "Usage: /invoicepdf 4\nSends you the full invoice for a <b>paid</b> order — "
            "items, totals and the buyer's shipping address, so you can post it.\n"
            "See /orders for the list.",
            parse_mode=ParseMode.HTML,
        )
        return
    inv_id = int(args[0].lstrip("RJ-rj"))
    invoice = db.get_invoice(inv_id)
    if invoice is None:
        await dm_or_redirect(update, context, f"No invoice #{inv_id}.")
        return
    if invoice["status"] != "paid":
        await dm_or_redirect(
            update, context,
            f"🧾 {invoice_no(inv_id)} is <b>{invoice['status']}</b>, not paid yet — "
            f"invoice documents are only available once payment is approved.",
            parse_mode=ParseMode.HTML,
        )
        return

    items = invoice_items(invoice)
    address = db.get_address(invoice["user_id"])
    try:
        pdf = build_invoice_pdf(invoice, items, address,
                                db.get_setting("shop_name", "RYUJIN TCG"))
    except Exception:
        await dm_or_redirect(update, context, "⚠️ I couldn't rebuild that invoice.")
        return

    posted = "already shipped" if invoice["tracking"] else "not shipped yet"
    caption = (
        f"🧾 {invoice_no(inv_id)} — {esc(invoice['user_name'])}\n"
        f"💵 ${invoice['total']:.2f} · 📦 {esc(invoice['delivery'])} · {posted}"
        + ("" if address else "\n⚠️ This buyer hasn't saved an address yet.")
    )
    # the PDF carries the buyer's address, so it only ever goes to the admin's DM
    try:
        await context.bot.send_document(
            update.effective_user.id, document=pdf,
            filename=f"{invoice_no(inv_id)}.pdf", caption=caption,
            parse_mode=ParseMode.HTML,
        )
    except Exception:
        await dm_or_redirect(
            update, context,
            f"⚠️ I couldn't DM you the invoice — tap @{context.bot.username}, press "
            f"<b>Start</b>, then try again.",
            parse_mode=ParseMode.HTML,
        )
        return
    if update.effective_chat.type != "private":
        await group_cleanup_note(
            update, context,
            f"🧾 {mention(update.effective_user.id, display_name(update.effective_user))} "
            f"— sent {invoice_no(inv_id)} to your DM.",
        )


async def ship_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Marking parcels shipped")
        return
    args = context.args or []
    if len(args) < 2 or not args[0].lstrip("RJ-rj").isdigit():
        await update.effective_message.reply_text(
            "Usage: /ship 93 PP071349386SG Singpost\n(invoice id, tracking number, carrier)"
        )
        return
    inv_id = int(args[0].lstrip("RJ-rj"))
    invoice = db.get_invoice(inv_id)
    if invoice is None or invoice["status"] != "paid":
        await update.effective_message.reply_text(f"No paid invoice #{inv_id}.")
        return
    tracking = args[1]
    carrier = " ".join(args[2:]) or "courier"
    db.set_invoice_tracking(inv_id, tracking, carrier)
    address = db.get_address(invoice["user_id"])
    sent_to = f"\n📍 Sent to:\n{esc(address)}" if address else ""
    try:
        await context.bot.send_message(
            invoice["user_id"],
            f"📦 <b>Your parcel has shipped!</b>\n"
            f"Tracking: {esc(tracking)}\n"
            f"Carrier: {esc(carrier)}{sent_to}",
            parse_mode=ParseMode.HTML,
        )
        note = "buyer notified ✅"
    except Exception:
        note = "buyer couldn't be reached by DM ⚠️"
    await update.effective_message.reply_text(
        f"📦 Invoice {invoice_no(inv_id)} marked shipped ({tracking}) — {note}"
    )


# ---------- admin config ----------

async def setpaynow_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Setting the PayNow QR")
        return
    args = context.args or []
    if not args:
        proxy = db.get_setting("paynow_proxy", "(not set)")
        await update.effective_message.reply_text(
            f"PayNow target: {proxy}\n"
            f"Usage: /setpaynow 53513698J Ryan Slab Vault  (UEN or 8-digit mobile, "
            f"then the account name)"
        )
        return
    proxy = args[0]
    name = " ".join(args[1:]) or db.get_setting("shop_name", "TCG Shop")
    db.set_setting("paynow_proxy", proxy)
    db.set_setting("paynow_name", name)
    await update.effective_message.reply_text(
        f"✅ PayNow QR set: {proxy} ({name}). Invoices now include a scan-to-pay QR."
    )


async def setdelivery_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Setting delivery options")
        return
    raw = " ".join(context.args) if context.args else ""
    if not raw:
        opts = " | ".join(f"{n}:{f:g}" for n, f in delivery_options())
        await update.effective_message.reply_text(
            f"Delivery options: {opts}\n"
            f"Usage: /setdelivery Meetup:0 | Normal Mail:2 | Tracked Mailing:4"
        )
        return
    db.set_setting("delivery_options", raw)
    opts = " · ".join(f"{n} (+${f:.2f})" for n, f in delivery_options())
    await update.effective_message.reply_text(f"✅ Delivery options: {opts}")


async def setlogo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Send the logo as a photo with /setlogo as its caption (or reply to one)."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Setting the invoice logo")
        return
    msg = update.effective_message
    if context.args and context.args[0].lower() in ("off", "remove", "clear"):
        LOGO_PATH.unlink(missing_ok=True)
        await msg.reply_text("🗑 Logo removed — invoices will show the shop name only.")
        return

    source = msg if msg.photo or msg.document else msg.reply_to_message
    file_id = None
    if source is not None:
        if source.photo:
            file_id = source.photo[-1].file_id
        elif source.document and (source.document.mime_type or "").startswith("image/"):
            file_id = source.document.file_id
    if file_id is None:
        await msg.reply_text(
            "🖼 To set the invoice logo, send me the image with <b>/setlogo</b> as its "
            "caption — or reply /setlogo to an image you've already sent.\n"
            "Send /setlogo off to remove it.\n\n"
            "Tip: a wide banner works best (it spans the top of the invoice).",
            parse_mode=ParseMode.HTML,
        )
        return
    upload = LOGO_PATH.with_name("invoice_logo.upload")
    try:
        tg_file = await context.bot.get_file(file_id)
        LOGO_PATH.parent.mkdir(parents=True, exist_ok=True)
        await tg_file.download_to_drive(custom_path=str(upload))
        refused = normalise_logo(upload, LOGO_PATH)
    except Exception:
        await msg.reply_text("⚠️ I couldn't save that image — please try again.")
        return
    finally:
        upload.unlink(missing_ok=True)
    if refused:
        await msg.reply_text(f"⚠️ Logo not changed: {refused}")
        return
    await msg.reply_text(
        f"✅ Logo saved — it'll appear at the top of every invoice.\n"
        f"Send /invoice on a test claim to preview it, or /setlogo off to remove."
    )


async def setshop_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Setting the shop name")
        return
    name = " ".join(context.args) if context.args else ""
    if not name:
        await update.effective_message.reply_text(
            f"Shop name on invoices: {db.get_setting('shop_name', 'RYUJIN TCG')}\n"
            f"Usage: /setshop Ryan Slab Vault"
        )
        return
    db.set_setting("shop_name", name[:40])
    await update.effective_message.reply_text(f"✅ Invoices will show: {name[:40]}")


# ---------- payment reminder job ----------

async def reminder_job(context: ContextTypes.DEFAULT_TYPE):
    for invoice in db.invoices_needing_reminder():
        db.touch_invoice_reminder(invoice["id"])
        try:
            await context.bot.send_message(
                invoice["user_id"],
                f"👋 Hi {esc(invoice['user_name'])}!\n\n"
                f"Just a friendly reminder that invoice "
                f"{invoice_no(invoice['id'])} (${invoice['total']:.2f}) is still "
                f"pending payment.\n\nUse /invoice in this chat to see the payment "
                f"details, or /cancelpay to cancel.\n\nThank you! 😊",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            continue


# ---------- deleting saved addresses ----------

def address_keep_months():
    """Saved addresses are removed after this many months without an order
    (default 12). None when /addresskeep off."""
    val = db.get_setting("address_keep_months", "12")
    if val == "off":
        return None
    try:
        return max(1, int(val))
    except ValueError:
        return 12


async def deleteaddress_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/deleteaddress — a member removes their own saved shipping details."""
    user = update.effective_user
    if db.get_address(user.id) is None:
        await dm_or_redirect(update, context, "🏠 I don't have an address saved for you.")
        return
    waiting = db.orders_needing_address(user.id)
    confirmed = bool(context.args) and context.args[0].lower() == "confirm"
    if waiting and not confirmed:
        refs = ", ".join(invoice_no(i["id"]) for i in waiting)
        await dm_or_redirect(
            update, context,
            f"⚠️ You have an order in progress ({refs}) — the admins need your "
            f"address to send it.\n\n"
            f"To delete it anyway, send <b>/deleteaddress confirm</b>. You'd then "
            f"need to arrange delivery with an admin directly.",
            parse_mode=ParseMode.HTML,
        )
        return
    db.delete_address(user.id)
    await dm_or_redirect(
        update, context,
        "🗑 Your saved address is deleted — I no longer hold it.\n"
        "Send /address again before your next order ships.",
    )


async def address_cleanup_job(context: ContextTypes.DEFAULT_TYPE):
    """Daily: addresses nobody has needed for months aren't kept around."""
    months = address_keep_months()
    if months is None:
        return
    removed = db.purge_stale_addresses(months)
    if removed:
        logging.info("Removed %d saved address(es) unused for %d months", removed, months)


async def addresskeep_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/addresskeep 12 | off — how long unused saved addresses are kept."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Changing how long addresses are kept")
        return
    arg = context.args[0].lower() if context.args else ""
    if arg == "off":
        db.set_setting("address_keep_months", "off")
        text = ("Saved addresses are now kept until the member deletes them "
                "(/deleteaddress) ✅")
    elif arg.isdigit() and 1 <= int(arg) <= 60:
        db.set_setting("address_keep_months", arg)
        text = (f"✅ A saved address is now deleted after {arg} months without an "
                f"order. Members with an order in progress are never affected.")
    else:
        months = address_keep_months()
        state = f"{months} months without an order" if months else "off (kept until deleted)"
        text = f"Saved addresses are deleted after: {state}. Usage: /addresskeep 12 (1–60) | off"
    await dm_or_redirect(update, context, text)


# ---------- pay within 24 hours, or the card goes back on sale ----------

CLAIM_WARN_BEFORE_HOURS = 4


async def claim_release_job(context: ContextTypes.DEFAULT_TYPE):
    """Every 15 minutes: remind buyers whose claim is close to its deadline,
    then put claims with no payment proof past it back on sale."""
    hours = claim_release_hours()
    if hours is None:
        return
    warn_before = min(CLAIM_WARN_BEFORE_HOURS, hours / 2)
    for listing in db.claims_needing_pay_reminder(hours, warn_before):
        db.mark_claim_warned(listing["id"])
        invoice = db.open_invoice(listing["claimed_by"])
        step = (f"Pay invoice {invoice_no(invoice['id'])} and send your payment "
                f"screenshot here." if invoice and invoice["status"] == "unpaid" else
                "Send /invoice, pay, then send your payment screenshot here.")
        try:
            await context.bot.send_message(
                listing["claimed_by"],
                f"⏰ <b>About {warn_before:g} hours left to pay</b> for "
                f"#{listing['id']} {esc(listing['card'])} "
                f"({esc(listing['price_or_want'] or 'see the post')}).\n{step}\n\n"
                f"If no payment screenshot arrives by then, the card goes back on sale.",
                parse_mode=ParseMode.HTML,
            )
        except Exception:
            pass  # never started the bot; the release still happens on time

    released = []
    for listing in db.stale_unpaid_claims(hours):
        buyer, name = listing["claimed_by"], listing["claimed_by_name"]
        cancelled = db.release_unpaid_claim(listing["id"], buyer, hours)
        if cancelled is None:
            continue  # payment proof arrived in the meantime
        released.append((listing, name))
        await trading.refresh_group_post(context, db.get_listing(listing["id"]))
        note = (f"⌛ <b>Your claim on #{listing['id']} {esc(listing['card'])} was "
                f"released</b> — no payment screenshot within {hours} hours, so it's "
                f"back on sale.")
        if cancelled:
            note += (f"\nInvoice {', '.join(invoice_no(i) for i in cancelled)} was "
                     f"cancelled. Already paid? Send your screenshot here and an admin "
                     f"will sort it out.")
            if db.unpaid_claims(buyer):
                note += " Your other claimed cards are still in /cart — send /invoice again."
        try:
            await context.bot.send_message(buyer, note, parse_mode=ParseMode.HTML)
        except Exception:
            pass
        await asyncio.sleep(3)  # Telegram allows ~20 messages a minute per group
    if not released:
        return

    group_id = db.get_group_id()
    cards = [f"• #{l['id']} {esc(l['card'])} — {esc(l['price_or_want'] or 'see post')}"
             for l, _ in released[:10]]
    if len(released) > 10:
        cards.append(f"…and {len(released) - 10} more — see /listings")
    if group_id:
        try:
            await context.bot.send_message(
                group_id,
                "🔓 <b>Back on sale</b> — unpaid claims released:\n" + "\n".join(cards)
                + "\n\nTap 🛒 Claim on the card to grab it!",
                parse_mode=ParseMode.HTML, **topic_kwargs("claimsales"),
            )
        except Exception:
            pass
    # admins see who let claims lapse — repeat offenders can get /strike or /ban
    summary = "⌛ <b>Released unpaid claims</b>\n" + "\n".join(
        f"• #{l['id']} {esc(l['card'])} — {mention(l['claimed_by'], n or 'buyer')}"
        for l, n in released
    )
    for admin_id in set(await get_admin_ids(context)):
        try:
            await context.bot.send_message(admin_id, summary, parse_mode=ParseMode.HTML)
        except Exception:
            continue


async def claimhours_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/claimhours 24 | off — how long buyers have to send payment proof."""
    if not await is_group_admin(context, update.effective_user.id):
        await admin_only_notice(update, context, "Changing the payment deadline")
        return
    arg = context.args[0].lower() if context.args else ""
    if arg == "off":
        db.set_setting("claim_release_hours", "off")
        text = ("Claims no longer auto-release — unpaid ones stay until you /reopen "
                "them ✅")
    elif arg.isdigit() and 2 <= int(arg) <= 168:
        db.set_setting("claim_release_hours", arg)
        text = (f"✅ Buyers now have {arg} hours to send payment proof; after that the "
                f"card goes back on sale. They're reminded "
                f"{min(CLAIM_WARN_BEFORE_HOURS, int(arg) / 2):g} hours before.")
    else:
        hours = claim_release_hours()
        state = f"{hours} hours" if hours else "off"
        text = f"Pay-or-release deadline: {state}. Usage: /claimhours 24 (2–168) | off"
    await dm_or_redirect(update, context, text)


def register(application):
    application.add_handler(CommandHandler("claimhours", claimhours_cmd))
    application.add_handler(CommandHandler("addresskeep", addresskeep_cmd))

    async def delete_from_prompt(update, context) -> int:
        # /deleteaddress sent at the /address prompt also closes the prompt, so
        # their next message isn't taken as a new address
        await deleteaddress_cmd(update, context)
        return ConversationHandler.END

    address_conv = ConversationHandler(
        entry_points=[CommandHandler("address", address_cmd)],
        states={
            ADDRESS: [MessageHandler(filters.TEXT & ~filters.COMMAND, address_got)],
        },
        fallbacks=[
            CommandHandler("cancel", address_cancel),
            CommandHandler("deleteaddress", delete_from_prompt),
            MessageHandler(filters.COMMAND, address_cancel),
        ],
        conversation_timeout=15 * 60,
    )
    application.add_handler(address_conv)
    application.add_handler(CommandHandler("deleteaddress", deleteaddress_cmd))
    application.add_handler(CommandHandler("cart", cart_cmd))
    application.add_handler(CommandHandler("invoice", invoice_cmd))
    application.add_handler(CommandHandler("cancelpay", cancelpay_cmd))
    application.add_handler(CommandHandler("history", history_cmd))
    application.add_handler(CommandHandler("orders", orders_cmd))
    application.add_handler(CommandHandler("ship", ship_cmd))
    application.add_handler(CommandHandler("invoicepdf", invoicepdf_cmd))
    application.add_handler(CommandHandler("setpaynow", setpaynow_cmd))
    application.add_handler(CommandHandler("setdelivery", setdelivery_cmd))
    application.add_handler(CommandHandler("setshop", setshop_cmd))
    application.add_handler(CommandHandler("setlogo", setlogo_cmd))
    # a photo captioned /setlogo arrives as a caption entity, not a text command
    application.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.PHOTO | filters.Document.IMAGE)
            & filters.CaptionRegex(r"^/setlogo"),
            setlogo_cmd,
        ),
        group=6,
    )
    application.add_handler(CallbackQueryHandler(delivery_callback, pattern=r"^delv:\d+$"))
    application.add_handler(CallbackQueryHandler(pay_callback, pattern=r"^payok:\d+:(yes|no)$"))
    # after the conversations in group 0, so /sell photo steps keep priority
    application.add_handler(
        MessageHandler(
            filters.ChatType.PRIVATE & (filters.PHOTO | filters.Document.IMAGE),
            payment_screenshot,
        )
    )
