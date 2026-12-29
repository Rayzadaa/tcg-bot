"""Price-check links for claim-sale cards: what the same card last sold for on
eBay, and its page on SNKRDUNK.

These are search links built from the card's own name, number and grade. The bot
doesn't fetch prices from either site, so there's nothing to go stale or break a
post if one of them is down.
"""
import re
from urllib.parse import urlencode

# "PSA 10", "BGS 9.5", "cgc10", "ARS 10+"
_GRADE_RE = re.compile(
    r"\b(PSA|BGS|BECKETT|CGC|SGC|TAG|ARS|ACE|AGS)\s*-?\s*(?:GEM\s*MINT\s*|MINT\s*)?"
    r"(10|[1-9](?:\.5)?)\b", re.I)
# keeps letters and digits of any language, card numbers (199/165) and hyphens
# inside a word; the rest means something to a search engine ("-word" excludes
# it, quotes and brackets group) or is decoration
_NOISE_RE = re.compile(r"[^\w/\s-]|_|(?<!\w)-|-(?!\w)")


def _clean(text: str) -> str:
    return " ".join(_NOISE_RE.sub(" ", text or "").split())


def card_terms(listing) -> tuple[str, str]:
    """(name and number, grade or '') as search words."""
    found = _GRADE_RE.search(f"{listing['card']} | {listing['details'] or ''}")
    grade = f"{found.group(1).upper()} {found.group(2)}" if found else ""
    name = _clean(_GRADE_RE.sub(" ", listing["card"] or ""))[:80].strip()
    return name, grade


def ebay_sold_url(listing) -> str | None:
    """eBay's sold items for this card in this grade, most recent first."""
    name, grade = card_terms(listing)
    if not name:
        return None
    return "https://www.ebay.com/sch/i.html?" + urlencode({
        "_nkw": f"{name} {grade}".strip(), "LH_Sold": 1, "LH_Complete": 1, "_sop": 13})


def snkrdunk_url(listing) -> str | None:
    """SNKRDUNK's trading cards matching the name. The grade is left out: its
    catalogue is by card, so "PSA 10" in the search could hide the right one."""
    name, _ = card_terms(listing)
    if not name:
        return None
    return "https://snkrdunk.com/en/search/result?" + urlencode(
        {"keyword": name, "category": 6})
