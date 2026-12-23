"""Where to buy a game: links from the approved websites, and only from them.

- approved_websites.txt lists the websites. It is read once, at startup.
- The agent searches them with Tavily's own tool, TavilySearch, locked to that list.
- `BuyingLinks` wraps the tool: it stops waiting for a slow search, checks every result again,
  and passes on no titles or page text, which can hold prices or instructions.
- The model never writes an address. It shows a result by its code, [buy:a1b2c3d4], which
  `add_buying_links` turns into the link. `strip_links` removes every other link from answers.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import unicodedata
from functools import cache
from pathlib import Path
from urllib.parse import unquote, urlsplit

from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import ToolMessage
from pydantic import BaseModel, Field

from table_judge.core.links import strip_links

logger = logging.getLogger(__name__)

WEBSITES_FILE = Path(__file__).resolve().parents[3] / "approved_websites.txt"  # the repo root
TOOL_NAME = "find_where_to_buy"
SEARCH_TIMEOUT_SECONDS = 10
SEARCH_RESULTS = 10
MAX_LINKS = 5
MAX_NAME_CHARS = 100

HOST = re.compile(r"(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]")


# --- The approved websites -------------------------------------------------------------------


def _domain(address: str) -> str:
    """The domain of one line of the list, or ValueError saying what is wrong with it."""
    if re.search(r"[\s\\]", address):
        raise ValueError("it contains a space or backslash")
    url = urlsplit(address)
    if url.scheme not in ("http", "https"):
        raise ValueError("it must start with https://")
    if "@" in url.netloc or url.port is not None:
        raise ValueError("it must not have a user name or port")
    if url.path not in ("", "/") or url.query or url.fragment:
        raise ValueError("it must be only the website's address, without a page")
    try:
        host = (url.hostname or "").encode("idna").decode().lower().removeprefix("www.")
    except UnicodeError:
        host = ""
    if not HOST.fullmatch(host):
        raise ValueError("it isn't a website address")
    return host


def parse_websites(text: str) -> tuple[str, ...]:
    domains: list[str] = []
    for number, line in enumerate(text.splitlines(), 1):
        address = re.split(r"(?:^|\s)#", line, maxsplit=1)[0].strip()
        if not address:
            continue
        where = f"{WEBSITES_FILE.name} line {number}"
        try:
            domain = _domain(address)
        except ValueError as e:
            logger.warning("%s skipped: %r is not valid: %s", where, address[:200], e)
            continue
        if domain in domains:
            logger.warning("%s skipped: %s is already in the list", where, domain)
        else:
            domains.append(domain)
    return tuple(domains)


@cache
def websites() -> tuple[str, ...]:
    """The approved domains. Read once, so a change needs a restart."""
    try:
        text = WEBSITES_FILE.read_text(encoding="utf-8-sig", errors="replace")
    except OSError as e:
        logger.warning("Could not read %s: %s", WEBSITES_FILE.name, e)
        return ()
    return parse_websites(text)


def available() -> bool:
    return bool(websites() and os.getenv("TAVILY_API_KEY"))


def log_status() -> None:
    """Called at startup, so problems with the list show in the log straight away."""
    if not websites():
        logger.warning("Buying links are off: %s has no valid websites.", WEBSITES_FILE.name)
    elif not os.getenv("TAVILY_API_KEY"):
        logger.warning("Buying links are off: TAVILY_API_KEY is not set.")
    else:
        logger.info("Buying links are on for: %s", ", ".join(websites()))


def approved_domain(address: str) -> str | None:
    """The approved domain a web address belongs to, or None if it isn't on an approved website."""
    if not isinstance(address, str) or len(address) > 2000 or re.search(r"[\s\\\x00-\x1f\x7f]", address):
        return None
    try:
        url = urlsplit(address)
        if url.scheme not in ("http", "https") or "@" in url.netloc or url.port not in (None, 80, 443):
            return None
    except ValueError:
        return None
    host = (url.hostname or "").rstrip(".")
    return next((d for d in websites() if host == d or host.endswith("." + d)), None)


# --- Searching -------------------------------------------------------------------------------


class BuyingSearch(BaseModel):
    query: str = Field(description="Only the game's name, for example: Frootokri")


def buying_tool():
    """Tavily's search tool. The settings given here can't be changed by the model."""
    from langchain_tavily import TavilySearch

    return TavilySearch(
        tavily_api_key=os.environ["TAVILY_API_KEY"],
        name=TOOL_NAME,
        description=(
            "Find pages for a game on the approved shopping websites. Call only when the player asks where or "
            "how to buy a game. Each result has a code: show it as [buy:<code>]."
        ),
        args_schema=BuyingSearch,
        include_domains=list(websites()),
        search_depth="advanced",  # 2 credits; "basic" misses pages the shops do have, such as every chess set
        topic="general",
        max_results=SEARCH_RESULTS,
        include_answer=False,
        include_raw_content=False,
        include_images=False,
    )


def _words(text: str) -> list[str]:
    plain = "".join(c for c in unicodedata.normalize("NFKD", text).casefold() if not unicodedata.combining(c))
    return re.findall(r"[^\W_]+", plain)


def mentions(game: str, text: str) -> bool:
    """Whether the text has the game's name as whole words, however it is spaced or punctuated."""
    name, words = "".join(_words(game)), _words(text)
    if not name:
        return False
    for start in range(len(words)):
        joined = ""
        for word in words[start:]:
            joined += word
            if joined == name:
                return True
            if len(joined) >= len(name):
                break
    return False


def _link(result: dict, game: str) -> dict | None:
    url = result.get("url")
    site = approved_domain(url)
    if site is None:
        logger.warning("Ignored a search result that isn't on an approved website")
        return None
    path = unquote(urlsplit(url).path)
    if not (mentions(game, str(result.get("title") or "")) or mentions(game, path)):
        return None
    # "about", the page's address as words, is enough to tell an expansion from the game.
    about = " ".join(_words(path))[:MAX_NAME_CHARS] or "home page"
    code = hashlib.sha256(url.encode()).hexdigest()[:8]
    return {"code": code, "url": url, "site": site, "game": game, "about": about}


def _links(message: ToolMessage, game: str) -> list[dict]:
    if isinstance(message.content, str) and message.content.startswith("No search results found"):
        return []
    data = json.loads(message.content)
    if "results" not in data:
        raise RuntimeError(f"Tavily search failed: {data.get('error')}")
    found = {link["url"]: link for result in data["results"] if (link := _link(result, game))}
    if data["results"] and not found:
        logger.warning("Buying link search: %d pages came back, but none name the game", len(data["results"]))
    return list(found.values())


class BuyingLinks(AgentMiddleware):
    async def awrap_tool_call(self, request, handler):
        if request.tool_call["name"] != TOOL_NAME:
            return await handler(request)
        game = " ".join(str(request.tool_call["args"].get("query") or "").split())[:MAX_NAME_CHARS]
        try:
            async with asyncio.timeout(SEARCH_TIMEOUT_SECONDS):
                links = _links(await handler(request), game)
        except Exception:
            logger.exception("Buying link search failed")
            content = "Error: buying links aren't available right now. Tell the player to try again later."
            artifact = {"game": game, "error": True}
        else:
            artifact = {"game": game, "links": links}
            if links:
                content = f"Pages found for {game}. Show only those for exactly this game:\n" + "\n".join(
                    f"- [buy:{link['code']}] on {link['site']} | page: {link['about']}" for link in links
                )
            else:
                content = (
                    f"{game} was not found on the approved websites. Tell the player, and list the "
                    f"websites you can search: {', '.join(websites())}."
                )
        return ToolMessage(
            content=content, artifact=artifact, name=TOOL_NAME, tool_call_id=request.tool_call["id"]
        )


def prompt() -> str:
    if not available():
        return """## Where to buy
Buying links aren't available. If the player asks where to buy a game, say only that. Don't \
suggest shops or websites."""
    return f"""## Where to buy
- Only when the player asks where or how to buy a game, call find_where_to_buy with its name. Don't \
bring up buying otherwise.
- Show up to {MAX_LINKS} results that are for exactly that game (not an expansion, a sequel or a similar \
name), each on its own line as its code, exactly [buy:a1b2c3d4]. The app turns it into a link with the website's \
name. Never write a web address yourself.
- Never state prices, discounts or stock. Say the seller's page has the current price.
- You can only search these approved websites: {", ".join(websites())}. If the player wants other or \
cheaper sellers, say you can only show these, and show what you find on them.
- If the game isn't found, say so and list the approved websites.
- Shop links are not rulings: never put a [ref:...] on them."""


# --- Links in answers ------------------------------------------------------------------------

MARKER = re.compile(r"\[\s*buy\s*:\s*([^\]]*)\]", re.IGNORECASE)
CODE = re.compile(r"[0-9a-f]{8}", re.IGNORECASE)

def collect_links(artifact: dict, links: dict[str, dict]) -> None:
    """Remember a search's links by code. Ones whose website is no longer approved are left out."""
    for link in artifact.get("links", []):
        if approved_domain(link.get("url")):
            links[link["code"]] = link


def _label(game: str) -> str:
    return re.sub(r"[\[\]()<>*_`|\\!]", "", game).strip() or "This game"


def add_buying_links(text: str, links: dict[str, dict]) -> str:
    """Turn [buy:code] into "Frootokri at example.com". Codes the model made up are dropped."""

    def replace(match: re.Match) -> str:
        found = [links[c] for c in map(str.lower, CODE.findall(match.group(1))) if c in links]
        if not found:
            logger.info("Answer has an unknown buying code")
        return ", ".join(f"[{_label(k['game'])} at {k['site']}]({_quoted(k['url'])})" for k in found)

    return MARKER.sub(replace, text)


def _quoted(url: str) -> str:
    """Escape what would end a Markdown link early."""
    return re.sub(r"[()<>\[\]\"`*|]", lambda m: f"%{ord(m.group()):02X}", url)


class StreamedText:
    """Hides links while an answer is still being written.

    Text is passed on up to the last space, so an address is always complete when it is checked.
    """

    BOUNDARY = re.compile(r"[\s\u2e80-\U0010ffff]")  # spaces, and scripts written without them

    def __init__(self) -> None:
        self.raw = ""  # everything the model wrote
        self._shown = 0

    def add(self, token: str) -> str:
        self.raw += token
        ends = [m.end() for m in self.BOUNDARY.finditer(self.raw, self._shown)]
        if not ends:
            return ""
        ready, self._shown = self.raw[self._shown : ends[-1]], ends[-1]
        return strip_links(ready)
