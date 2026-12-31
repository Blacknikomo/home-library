"""ISBN parsing. Everything is stored as ISBN-13 digits."""
import re

LANGUAGE_BY_GROUP = (("9785", "ru"), ("9783", "de"), ("9782", "fr"), ("9780", "en"), ("9781", "en"),
                     ("97888", "it"), ("97884", "es"), ("97883", "pl"))


def check13(first12):
    return str(-sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(first12)) % 10)


def normalize(text):
    """Return ISBN-13 digits, or None when the text is not a valid ISBN."""
    s = re.sub(r"[\s\-\u2010-\u2015]", "", text or "").upper()
    s = re.sub(r"^ISBN(1[03])?:?", "", s)
    s = s.replace("\u0425", "X")  # Cyrillic Ha typed for the check digit
    if re.fullmatch(r"97[89][0-9]{10}", s):
        return s if check13(s[:12]) == s[12] else None
    if re.fullmatch(r"[0-9]{9}[0-9X]", s):
        total = sum((10 - i) * (10 if c == "X" else int(c)) for i, c in enumerate(s))
        return "978" + s[:9] + check13("978" + s[:9]) if total % 11 == 0 else None
    return None


def guess_language(isbn13):
    return next((lang for prefix, lang in LANGUAGE_BY_GROUP if isbn13.startswith(prefix)), "")
