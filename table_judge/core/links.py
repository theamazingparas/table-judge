"""Removing web links from text the model wrote, so only links the app adds reach players."""

import re

ESCAPED = re.compile(r"\\(?=[:/.])|&(?:#0*(?:46|47|58)|#x0*(?:2e|2f|3a)|colon|sol|period);", re.IGNORECASE)
ENTITY = {"46": ".", "47": "/", "58": ":", "2e": ".", "2f": "/", "3a": ":", "colon": ":", "sol": "/", "period": "."}
ADDRESS = re.compile(r"<?(?:[a-z][a-z0-9+.-]*://|www\.)[^\s<>()\[\]]*[^\s<>()\[\].,;:!?*_\"']>?", re.IGNORECASE)
DEFINITION = re.compile(r"^[ \t]*\[(?!\s*(?:ref|buy)\s*:)[^\]]+\]:[ \t]*\S.*$", re.IGNORECASE | re.MULTILINE)


def _unescape(match: re.Match) -> str:
    return ENTITY.get(match.group().strip("&;#").lower().lstrip("x").lstrip("0"), "")


def strip_links(text: str) -> str:
    """The text without web links. A Markdown link keeps its words."""
    text = ESCAPED.sub(_unescape, text)  # Markdown would turn these back into : / and .
    text = DEFINITION.sub("", text)
    text = re.sub(r"!?\[([^\[\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\]\([^)]*\)?", "]", text)
    text = ADDRESS.sub("", text)
    return text
