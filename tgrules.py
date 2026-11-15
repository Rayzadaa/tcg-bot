"""The rules Telegram enforces on what a bot sends — for the test harnesses.

The fake Telegram in selftest.py / dispatchtest.py used to accept any text, so
a message the real one rejects (the weekly digest's "/search <card>" was
"unsupported start tag", every Sunday for months) sailed through the tests.
Both harnesses now pass everything the bot sends through check(), and fail if
it reports a problem.

Not used by the bot itself.
"""
import html
import json
import re

# https://core.telegram.org/bots/api#html-style
ALLOWED_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike", "del", "span",
                "tg-spoiler", "a", "code", "pre", "blockquote", "tg-emoji"}
_TAG_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)((?:\s[^<>]*)?)>")

MAX_TEXT, MAX_CAPTION, MAX_ALERT, MAX_CALLBACK_DATA = 4096, 1024, 200, 64

PROBLEMS = []  # (what, problem, start of the text) — filled by check()


def html_problem(text: str):
    """Why Telegram would refuse this HTML, or None if it parses."""
    stack, pos = [], 0
    while True:
        lt = text.find("<", pos)
        if lt < 0:
            break
        m = _TAG_RE.match(text, lt)
        if m is None:
            return f'unsupported start tag "{text[lt + 1:lt + 13].split()[0] if text[lt + 1:lt + 2].strip() else ""}"'
        closing, name = m.group(1), m.group(2).lower()
        if name not in ALLOWED_TAGS:
            return f'unsupported start tag "{name}"'
        if closing:
            if not stack or stack[-1] != name:
                return f'unmatched end tag "{name}"'
            stack.pop()
        else:
            if name == "a" and "href=" not in m.group(3):
                return 'tag "a" without href'
            stack.append(name)
        pos = m.end()
    if stack:
        return f'can\'t find end tag for "{stack[-1]}"'
    return None


def visible_length(text: str, is_html: bool) -> int:
    """Telegram counts the text after tags and entities are parsed."""
    if is_html:
        text = html.unescape(_TAG_RE.sub("", text))
    return len(text)


def looks_like_unparsed_html(text: str) -> bool:
    """Markup the member would see literally because no parse mode was set."""
    return bool(re.search(r"</?(b|i|u|code|pre)>|<a href=|&(lt|gt|amp|quot);", text))


def check(what: str, text=None, parse_mode=None, caption=False, markup=None, alert=None):
    """Records every way this send breaks Telegram's rules. Returns the first
    problem (or None) so a fake can also refuse the call like Telegram would."""
    found = []
    if text:
        is_html = str(parse_mode or "").upper().endswith("HTML")
        if is_html:
            problem = html_problem(text)
            if problem:
                found.append(f"can't parse entities: {problem}")
        elif looks_like_unparsed_html(text):
            found.append("HTML markup sent without parse_mode — shown literally")
        limit = MAX_CAPTION if caption else MAX_TEXT
        length = visible_length(text, is_html)
        if length > limit:
            found.append(f"{'caption' if caption else 'message'} is too long "
                         f"({length} > {limit})")
    if alert and len(alert) > MAX_ALERT:
        found.append(f"callback answer is too long ({len(alert)} > {MAX_ALERT})")
    for data in _callback_data(markup):
        if len(data.encode()) > MAX_CALLBACK_DATA:
            found.append(f"button data is too long ({len(data.encode())} bytes)")
    for problem in found:
        PROBLEMS.append((what, problem, (text or alert or "")[:70].replace("\n", " ")))
    return found[0] if found else None


def _callback_data(markup):
    if markup is None:
        return []
    if isinstance(markup, str):
        markup = json.loads(markup)
    if hasattr(markup, "to_dict"):
        markup = markup.to_dict()
    rows = markup.get("inline_keyboard", []) if isinstance(markup, dict) else []
    return [b["callback_data"] for row in rows for b in row if b.get("callback_data")]
