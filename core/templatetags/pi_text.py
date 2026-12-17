"""Text filters shared by every PI app.

proper: the Proper Case rule for every page, screen, report and column heading.
The same rule is repeated in JavaScript in templates/admin/base_site.html (pop-up titles);
keep the two identical.
"""
from django import template

register = template.Library()

SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of", "on", "or", "the", "to", "vs", "with"}


def _proper_word(word, first):
    if not word or any(c.isupper() for c in word[1:]) or any(c.isdigit() for c in word):
        return word  # keep VAT, PAYE, MHSA, B-BBEE, FY26, #12 ... as they are
    if not first and word.lower() in SMALL_WORDS:
        return word.lower()
    return "-".join(p[:1].upper() + p[1:] for p in word.split("-"))


def proper_case(text):
    """'Select user to change' -> 'Select User to Change'.
    Small joining words stay lower case; words with capitals inside or digits are left alone.
    Anything after ': ' is a record's own name ('Change history: Sasol Mining FY26') and is
    left exactly as typed."""
    if not text:
        return text
    text = str(text)
    head, sep, tail = text.partition(": ")
    words = head.split(" ")
    return " ".join(_proper_word(w, i == 0) for i, w in enumerate(words)) + sep + tail


@register.filter
def proper(text):
    return proper_case(text)


@register.filter
def get_item(d, key):
    return d.get(key) if hasattr(d, "get") else None


@register.filter
def rand(value):
    """Rand amount, whole rands with a space between thousands: R 48 300."""
    if value is None or value == "":
        return "–"
    try:
        n = round(float(value))
    except (TypeError, ValueError):
        return value
    return "R " + f"{n:,}".replace(",", " ")
