"""Prepare only ephemeral input for the anonymous text scorer.

Accept a reply with its monitor footer already removed. Never return this text
to a client, persist it, or use it in place of the storage redaction policy.
"""

import re

from .ml.features import CJK, PRIVATE, _redact, sanitize
from .schema import reply_body

# Only simple inline links have an unambiguous end. Keep the visible caption
# and Markdown structure. Let the ordinary URL scrubber handle all other forms.
_LINK = re.compile(
    r"(?<!\\)(\[[^\[\]\\\r\n]{1,256}\])"
    r"\(https?://[^\s()\\\[\]<>]{1,2048}\)"
    rf"(?=$|\s|{CJK}|[，。！？、；：])",
    re.IGNORECASE,
)
# Never split a possible ID at digits, punctuation, or arbitrary script
# transitions. Permit only short alphabetic insertions *inside* Han prose.
_MIXED = re.compile(rf"{CJK}+(?:[a-zA-Z]{{2,8}}{CJK}+){{1,2}}")
_WORD = re.compile("[a-zA-Z]+")
# Match the entire family name before the default filter can remove only the
# "GPT 6.2" part of "GPT 6.2 Sol". Do not strip ordinary numbers.
_SHORT_NAME = re.compile(
    r"(?<![\w.-])(?:(?:(?:chat)?gpt[-_ ]?)?\d{1,2}(?:\.\d{1,2}){0,2}[-_ ]?"
    r"(?:astra|sol|luna|terra)(?:[-_ ]?healthcare)?|chat[-_]latest)(?![\w-])",
    re.ASCII | re.IGNORECASE,
)


def _separate(match: re.Match) -> str:
    token = match[0]
    if (
        match.lastgroup == "opaque"
        and _MIXED.fullmatch(token)
        and not re.search("eyJ|AKIA", token, re.IGNORECASE)
    ):
        return _WORD.sub(r" \g<0> ", token)
    return _redact(match)


def clean_rank_text(text: str) -> str:
    """Use before extracting features, not before logging or saving anything."""
    body = reply_body(_LINK.sub(r"\g<1>()", text))
    # Remove secrets before stripping model names. Otherwise a name inside a
    # secret could split the value and leave part of it outside the mask.
    clean = PRIVATE.sub(_separate, body)
    return sanitize(_SHORT_NAME.sub(" ", clean))
