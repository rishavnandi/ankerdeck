#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "httpcloak==1.7.4",
#   "requests==2.34.2",
# ]
# ///
"""Fetch AnkerGames charts via httpcloak and resolve CodeWeavers CrossOver slugs via sitemap.

Outputs data/weekly-snapshot.json and writes only unrated real CodeWeavers
slugs to data/crossover-slugs.json so browser checks skip 404 guesses.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote_plus, urlsplit

import requests

BASE_URL = "https://ankergames.net"
GAME_URL_HOST = "ankergames.net"
CODEWEAVERS_BASE = "https://www.codeweavers.com"
CODEWEAVERS_SITEMAP_URL = f"{CODEWEAVERS_BASE}/xml/sitemap-c4p"

TOP_GAMES_LIMIT = 500
MAX_TOP_PAGES = 21
REQUEST_DELAY_SECONDS = 1.0
REQUEST_TIMEOUT_SECONDS = 15
MAX_429_ATTEMPTS = 3
HTTP_CLOAK_PRESET = "chrome-latest"
MAX_HTTP_FINGERPRINT_ATTEMPTS = 3
SITE_USER_AGENT = "api-client/1.0"

REPO_ROOT = Path(__file__).resolve().parent.parent


class ClientError(RuntimeError):
    """Readable fetch or parse error."""


class Node:
    """Minimal HTML tree node for AnkerGames server-rendered cards."""

    def __init__(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.tag = tag
        self.attrs = {key: value or "" for key, value in attrs}
        self.children: list[Node | str] = []

    def walk(self) -> Iterable[Node]:
        yield self
        for child in self.children:
            if isinstance(child, Node):
                yield from child.walk()

    def text(self) -> str:
        parts = [c.text() if isinstance(c, Node) else c for c in self.children]
        return " ".join(" ".join(parts).split())

    def text_without(self, excluded_classes: set[str]) -> str:
        parts: list[str] = []
        for child in self.children:
            if isinstance(child, Node):
                if not any(child.has_class(name) for name in excluded_classes):
                    parts.append(child.text_without(excluded_classes))
            else:
                parts.append(child)
        return " ".join(" ".join(parts).split())

    def has_class(self, name: str) -> bool:
        return name in self.attrs.get("class", "").split()

    def first_class(self, name: str, tag: str | None = None) -> Node | None:
        for node in self.walk():
            if node.has_class(name) and (tag is None or node.tag == tag):
                return node
        return None


class HTMLTreeParser(HTMLParser):
    _VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
        "meta", "param", "source", "track", "wbr",
    }

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = Node("document", [])
        self.stack = [self.root]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        node = Node(tag, attrs)
        self.stack[-1].children.append(node)
        if tag not in self._VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack[-1].children.append(Node(tag, attrs))

    def handle_endtag(self, tag: str) -> None:
        for idx in range(len(self.stack) - 1, 0, -1):
            if self.stack[idx].tag == tag:
                del self.stack[idx:]
                return

    def handle_data(self, data: str) -> None:
        if data:
            self.stack[-1].children.append(data)


class PageFetcher:
    """Fetch public AnkerGames pages, switching to one httpcloak session on Cloudflare challenge."""

    def __init__(self) -> None:
        self.plain = requests.Session()
        self.plain.headers.update({
            "User-Agent": SITE_USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
        })
        self.cloak_session: Any | None = None
        self.last_request_at: float | None = None
        self._httpcloak: Any | None = None

    def _pace(self) -> None:
        if self.last_request_at is None:
            return
        remaining = REQUEST_DELAY_SECONDS - (time.monotonic() - self.last_request_at)
        if remaining > 0:
            time.sleep(remaining)

    @staticmethod
    def _is_challenge(response: Any) -> bool:
        if response.status_code in (403, 202) or "cf-mitigated" in response.headers:
            return True
        sample = response.text[:3000].lower()
        return "<title>just a moment" in sample or "enable javascript and cookies to continue" in sample

    @staticmethod
    def _retry_after_seconds(response: Any) -> float:
        value = response.headers.get("Retry-After")
        if value:
            try:
                return max(0.0, float(value))
            except ValueError:
                try:
                    dt = parsedate_to_datetime(value)
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    return max(0.0, (dt - datetime.now(timezone.utc)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
        return 30.0

    def _one_request(self, session: Any, url: str) -> Any:
        self._pace()
        try:
            response = session.get(url, timeout=REQUEST_TIMEOUT_SECONDS)
        except Exception as exc:
            raise ClientError(f"Request to {urlsplit(url).path} failed ({type(exc).__name__}).") from None
        self.last_request_at = time.monotonic()
        return response

    def _send_with_limits(self, session: Any, url: str) -> Any:
        server_retried = False
        rate_retries = 0
        while True:
            resp = self._one_request(session, url)
            if resp.status_code == 429:
                if rate_retries + 1 >= MAX_429_ATTEMPTS:
                    raise ClientError(f"HTTP 429 for {urlsplit(url).path} after {MAX_429_ATTEMPTS} attempts.")
                rate_retries += 1
                wait = self._retry_after_seconds(resp)
                print(f"Received 429; waiting {wait:.1f}s before retrying.", file=sys.stderr)
                time.sleep(wait)
                continue
            if 500 <= resp.status_code <= 599:
                if server_retried:
                    raise ClientError(f"HTTP {resp.status_code} twice for {urlsplit(url).path}.")
                server_retried = True
                print(f"HTTP {resp.status_code}; retrying once in 60s.", file=sys.stderr)
                time.sleep(60)
                continue
            return resp

    def _get_with_httpcloak(self, url: str) -> Any:
        if self._httpcloak is None:
            import httpcloak  # type: ignore[import-not-found]
            self._httpcloak = httpcloak
        for attempt in range(MAX_HTTP_FINGERPRINT_ATTEMPTS):
            session = self._httpcloak.Session(preset=HTTP_CLOAK_PRESET)
            resp = self._send_with_limits(session, url)
            if self._is_challenge(resp):
                print(f"Cloudflare refused {HTTP_CLOAK_PRESET} (attempt {attempt + 1}/{MAX_HTTP_FINGERPRINT_ATTEMPTS}).", file=sys.stderr)
                continue
            if resp.status_code != 200:
                raise ClientError(f"Unexpected HTTP {resp.status_code} for {urlsplit(url).path}.")
            self.cloak_session = session
            return resp
        raise ClientError(f"Blocked after {MAX_HTTP_FINGERPRINT_ATTEMPTS} httpcloak sessions.")

    def get(self, url: str) -> Any:
        if self.cloak_session is not None:
            resp = self._send_with_limits(self.cloak_session, url)
            if self._is_challenge(resp):
                self.cloak_session = None
                return self._get_with_httpcloak(url)
            if resp.status_code != 200:
                raise ClientError(f"Unexpected HTTP {resp.status_code} for {urlsplit(url).path}.")
            return resp
        resp = self._send_with_limits(self.plain, url)
        if self._is_challenge(resp):
            print("Plain HTTP hit Cloudflare; switching to httpcloak.", file=sys.stderr)
            return self._get_with_httpcloak(url)
        if resp.status_code != 200:
            raise ClientError(f"Unexpected HTTP {resp.status_code} for {urlsplit(url).path}.")
        return resp


def _tree(html: str) -> Node:
    parser = HTMLTreeParser()
    parser.feed(html)
    return parser.root


def _digits(value: str) -> int | None:
    match = re.search(r"\d[\d,]*", value)
    return int(match.group(0).replace(",", "")) if match else None


def parse_compact(value: str | None) -> int:
    """Parse rounded display strings like '1.5M', '25.2K', '8K+' into integers."""
    if not value:
        return 0
    s = value.upper().replace(",", "").replace("+", "").strip()
    match = re.search(r"(\d+(?:\.\d+)?)\s*([KMB])?", s)
    if not match:
        return 0
    num = float(match.group(1))
    mult = {"K": 1_000, "M": 1_000_000, "B": 1_000_000_000}.get(match.group(2) or "", 1)
    return int(round(num * mult))


def _year_from_text(value: str) -> int | None:
    matches = re.findall(r"\b(19\d{2}|20\d{2})\b", value)
    return int(matches[-1]) if matches else None


def _visible_genres(value: str) -> list[str]:
    parts = [part.strip() for part in re.split(r"\s*[·/]\s*", value) if part.strip()]
    return [part for part in parts if not re.fullmatch(r"(?:19|20)\d{2}", part)]


def _image_url(node: Node) -> str:
    source = next((c for c in node.walk() if c.tag == "source" and c.attrs.get("srcset")), None)
    if source is not None:
        candidate = source.attrs["srcset"].split(",", 1)[0].strip().split()[0]
    else:
        img = next((c for c in node.walk() if c.tag == "img" and c.attrs.get("src")), None)
        candidate = img.attrs["src"] if img is not None else ""
    parsed = urlsplit(candidate)
    if parsed.scheme != "https" or parsed.hostname != GAME_URL_HOST:
        return ""
    return candidate


def _game_url(node: Node) -> str:
    anchor = next(
        (
            c for c in node.walk()
            if c.tag == "a"
            and urlsplit(c.attrs.get("href", "")).hostname == GAME_URL_HOST
            and urlsplit(c.attrs.get("href", "")).path.startswith("/game/")
        ),
        None,
    )
    if anchor is None:
        raise ClientError("A game card did not contain a same-site game URL.")
    return anchor.attrs["href"]


def _find_text(node: Node, class_name: str, tag: str | None = None) -> str | None:
    found = node.first_class(class_name, tag)
    return found.text() if found is not None else None


def _size_from_text(value: str | None) -> str:
    if not value:
        return ""
    match = re.search(r"\b\d+(?:\.\d+)?\s*(?:TB|GB|MB|KB)\b", value, flags=re.I)
    return match.group(0) if match else ""


def _count_display(value: str | None) -> str | None:
    if not value:
        return None
    match = re.search(r"\d[\d,]*(?:\.\d+)?\s*[KMBT]?\+?", value, flags=re.I)
    return match.group(0).replace(" ", "") if match else None


def _podium_game(article: Node) -> dict[str, Any]:
    if article.has_class("tc-throne"):
        rank = 1
        title = _find_text(article, "tc-ttl", "h2")
        genre_label = _find_text(article, "tc-gen")
    else:
        rank = _digits(_find_text(article, "rk", "span") or "")
        title = _find_text(article, "t")
        genre_label = _find_text(article, "g")
    if rank is None or not title:
        raise ClientError("A podium card was missing its rank or title.")
    displayed_total = _find_text(article, "big", "span")
    exact_node = next((n for n in article.walk() if n.tag == "span" and n.attrs.get("data-count")), None)
    exact_total = _digits(exact_node.attrs["data-count"]) if exact_node is not None else None
    week_display = _count_display(_find_text(article, "tc-chip"))
    return {
        "rank": rank,
        "title": title,
        "url": _game_url(article),
        "image_url": _image_url(article),
        "genres": _visible_genres(genre_label or ""),
        "release_year": _year_from_text(genre_label or ""),
        "file_size": _size_from_text(_find_text(article, "tc-meta")),
        "all_time_downloads": exact_total,
        "all_time_downloads_display": displayed_total,
        "downloads_this_week": None,
        "downloads_this_week_display": week_display,
    }


def _chart_row_game(row: Node) -> dict[str, Any]:
    rank = _digits(row.attrs.get("data-rank", ""))
    title = _find_text(row, "ct", "a")
    genre_label = _find_text(row, "cg")
    if rank is None or not title:
        raise ClientError("A top-chart row was missing its rank or title.")
    bars = row.first_class("lb-bars")
    week = row.first_class("lb-week")
    b_nodes = [n for n in bars.walk() if n.tag == "b"] if bars else []
    w_nodes = [n for n in week.walk() if n.tag == "b"] if week else []
    return {
        "rank": rank,
        "title": title,
        "url": _game_url(row),
        "image_url": _image_url(row),
        "genres": _visible_genres(genre_label or ""),
        "release_year": _digits(row.attrs.get("data-year", "")),
        "file_size": _size_from_text(_find_text(row, "lb-csz")),
        "all_time_downloads": _digits(row.attrs.get("data-dl", "")),
        "all_time_downloads_display": b_nodes[0].text() if b_nodes else _find_text(row, "lb-bars", "div"),
        "downloads_this_week": _digits(row.attrs.get("data-wk", "")),
        "downloads_this_week_display": _count_display(w_nodes[0].text() if w_nodes else _find_text(row, "lb-week", "div")),
    }


def parse_top_page(html: str, page_number: int) -> list[dict[str, Any]]:
    root = _tree(html)
    games: list[dict[str, Any]] = []
    if page_number == 1:
        podium = [n for n in root.walk() if n.tag == "article" and (n.has_class("tc-throne") or n.has_class("tc-sec"))]
        games.extend(_podium_game(n) for n in podium)
    rows = [n for n in root.walk() if n.tag == "div" and n.has_class("lb-row") and n.attrs.get("data-rank")]
    games.extend(_chart_row_game(n) for n in rows)
    return sorted(games, key=lambda g: g["rank"])


def _trending_leader(anchor: Node) -> dict[str, Any]:
    title_node = next((n for n in anchor.walk() if n.tag == "h3"), None)
    downloads = _digits(_find_text(anchor, "st") or "")
    hold = _find_text(anchor, "hold") or ""
    streak = re.search(r"(\d+)\s+weeks?", hold, re.I)
    if title_node is None or not title_node.text() or downloads is None:
        raise ClientError("The trending leader card was missing its title or weekly count.")
    return {
        "rank": 1,
        "title": title_node.text(),
        "url": _game_url(anchor),
        "image_url": _image_url(anchor),
        "genres": [],
        "trend_band": None,
        "previous_rank": 1,
        "positions_gained": 0,
        "rank_change_display": _find_text(anchor, "crown"),
        "downloads_last_7_days": downloads,
        "weeks_on_chart": int(streak.group(1)) if streak else None,
        "peak_rank": 1,
        "weeks_at_number_1": int(streak.group(1)) if streak else None,
        "steam_agrees": False,
    }


def _trending_row(row: Node) -> dict[str, Any]:
    title_node = next((n for n in row.walk() if n.tag == "h3"), None)
    rank = _digits(_find_text(row, "to", "span") or "")
    previous_rank = _digits(_find_text(row, "from", "span") or "")
    title = title_node.text_without({"tw-steamy"}) if title_node is not None else ""
    if rank is None or title_node is None or not title:
        raise ClientError("A trending row was missing its rank or title.")
    downloads = _digits(_find_text(row, "n", "div") or "")
    if downloads is None:
        raise ClientError(f"Trending rank {rank} has no weekly download count.")
    meta = _find_text(row, "tw-meta") or ""
    weeks_match = re.search(r"Weeks\s*(\d+)", meta, re.I)
    peak_match = re.search(r"Peak\s*No\.?\s*(\d+)", meta, re.I)
    return {
        "rank": rank,
        "title": title,
        "url": _game_url(row),
        "image_url": _image_url(row),
        "genres": _visible_genres(_find_text(row, "gn") or ""),
        "trend_band": row.attrs.get("data-band") or None,
        "previous_rank": previous_rank,
        "positions_gained": previous_rank - rank if previous_rank is not None else None,
        "rank_change_display": _find_text(row, "tw-gain"),
        "downloads_last_7_days": downloads,
        "weeks_on_chart": int(weeks_match.group(1)) if weeks_match else None,
        "peak_rank": int(peak_match.group(1)) if peak_match else None,
        "weeks_at_number_1": None,
        "steam_agrees": "steam agrees" in row.text().lower(),
    }


def parse_trending_page(html: str) -> list[dict[str, Any]]:
    root = _tree(html)
    leader = next((n for n in root.walk() if n.tag == "a" and n.has_class("tw-throne")), None)
    if leader is None:
        raise ClientError("Trending page missing leader card.")
    rows = [n for n in root.walk() if n.tag == "a" and n.has_class("tw-row")]
    games = [_trending_leader(leader)] + [_trending_row(r) for r in rows]
    games.sort(key=lambda g: g["rank"])
    if len(games) != 20 or [g["rank"] for g in games] != list(range(1, 21)):
        raise ClientError(f"Expected 20 continuous trending ranks; got {len(games)}.")
    return games


def fetch_charts() -> dict[str, Any]:
    fetcher = PageFetcher()
    collected: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    next_rank = 1
    for page in range(1, MAX_TOP_PAGES + 1):
        suffix = "" if page == 1 else f"?page={page}"
        resp = fetcher.get(f"{BASE_URL}/top-games{suffix}")
        page_games = parse_top_page(resp.text, page)
        if not page_games:
            raise ClientError(f"Top-games page {page} contained no rows.")
        ranks = [g["rank"] for g in page_games]
        expected = list(range(next_rank, next_rank + len(page_games)))
        if ranks != expected:
            raise ClientError(f"Page {page} returned ranks {ranks[0]}-{ranks[-1]}, expected {expected[0]}-{expected[-1]}.")
        for g in page_games:
            if g["url"] in seen_urls:
                raise ClientError(f"Duplicate URL at rank {g['rank']}.")
            seen_urls.add(g["url"])
            collected.append(g)
        next_rank = collected[-1]["rank"] + 1
        if len(collected) >= TOP_GAMES_LIMIT:
            break
    if len(collected) < TOP_GAMES_LIMIT:
        raise ClientError(f"Only fetched {len(collected)} top games.")
    trending = parse_trending_page(fetcher.get(f"{BASE_URL}/trending").text)
    return {"top_games": collected[:TOP_GAMES_LIMIT], "trending_games": trending}


# --- CodeWeavers sitemap-backed slug resolution ---

def fetch_sitemap_slugs(local_path: Path | None = None) -> list[str]:
    if local_path is not None:
        xml = local_path.read_text(encoding="utf-8")
    else:
        resp = requests.get(CODEWEAVERS_SITEMAP_URL, timeout=30, headers={"User-Agent": SITE_USER_AGENT})
        if resp.status_code != 200:
            raise ClientError(f"CodeWeavers sitemap returned HTTP {resp.status_code}.")
        xml = resp.text
    urls = re.findall(r"<loc>(https://www\.codeweavers\.com/compatibility/crossover/[^<]+)</loc>", xml)
    if len(urls) < 1000:
        raise ClientError(f"CodeWeavers sitemap had unexpectedly few URLs ({len(urls)}).")
    return [u.rsplit("/", 1)[1] for u in urls]


def _norm(value: str) -> str:
    s = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode("ascii").lower()
    s = s.replace("&", " and ")
    s = re.sub(r"['’`´]", "", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def _strip_edition(norm_title: str) -> str:
    suffixes = (
        "game of the year edition",
        "game of the year",
        "goty edition",
        "definitive edition",
        "deluxe edition",
        "ultimate edition",
        "complete edition",
        "standard edition",
        "legacy edition",
        "gold edition",
        "anniversary edition",
        "komplete edition",
        "enhanced edition",
    )
    for suf in suffixes:
        if norm_title.endswith(" " + suf):
            return norm_title[: -(len(suf) + 1)].strip()
    return norm_title


def _roman_variants(norm_title: str) -> set[str]:
    variants = {norm_title}
    pairs = (("ii", "2"), ("iii", "3"), ("iv", "4"), ("vi", "6"), ("vii", "7"), ("viii", "8"), ("ix", "9"))
    for roman, digit in pairs:
        for cur in list(variants):
            if re.search(rf"\b{roman}\b", cur):
                variants.add(re.sub(rf"\b{roman}\b", digit, cur))
            if re.search(rf"\b{digit}\b", cur):
                variants.add(re.sub(rf"\b{digit}\b", roman, cur))
    return variants


class SitemapResolver:
    """Resolve AnkerGames titles/URLs strictly against CodeWeavers' live sitemap slugs."""

    def __init__(self, slugs: list[str], aliases: dict[str, str | None]) -> None:
        self.aliases = {k.lower(): v for k, v in aliases.items()}
        self.exact: dict[str, str] = {}
        self.by_norm: dict[str, str] = {}
        self.by_compact: dict[str, str] = {}
        for slug in slugs:
            self.exact[slug.lower()] = slug
            n = _norm(slug)
            self.by_norm.setdefault(n, slug)
            self.by_compact.setdefault(n.replace(" ", ""), slug)

    def has_slug(self, slug: str) -> str | None:
        return self.exact.get(slug.lower())

    def resolve(self, title: str, anker_url: str, year: int | None) -> str | None:
        anker_slug = anker_url.rstrip("/").rsplit("/", 1)[-1].lower()
        if anker_slug in self.aliases:
            target = self.aliases[anker_slug]
            return self.has_slug(target) if target else None

        # 1. Direct slug match (handles case and underscore slugs like Watch_Dogs_2).
        if anker_slug in self.exact:
            return self.exact[anker_slug]
        norm_slug = _norm(anker_slug)
        if norm_slug in self.by_norm:
            return self.by_norm[norm_slug]

        # 2. Exact title + release year (disambiguates reboots like DOOM 2016, Tomb Raider 2013, MW II 2022).
        norm_title = _norm(title)
        if year:
            for base in _roman_variants(norm_title):
                yr_key = f"{base} {year}"
                if yr_key in self.by_norm:
                    return self.by_norm[yr_key]

        # 3. Normalized title, apostrophe cleanup (garry-s-mod -> garrys-mod), Roman/Arabic numerals.
        candidates = set()
        for raw in (norm_title, _strip_edition(norm_title), re.sub(r"\bs\b", "", norm_slug)):
            if raw:
                candidates.update(_roman_variants(raw))
        # Also collapse AnkerGames "-s-" apostrophe splits ("garry s mod" -> "garrys mod").
        collapsed_s = re.sub(r"(\w) s\b", r"\1s", norm_slug)
        if collapsed_s:
            candidates.add(collapsed_s)

        for key in sorted(candidates, key=len, reverse=True):
            if key in self.by_norm:
                return self.by_norm[key]
        for key in sorted(candidates, key=len, reverse=True):
            compact = key.replace(" ", "")
            if len(compact) >= 4 and compact in self.by_compact:
                return self.by_compact[compact]
        return None


def _cw_slug_from_url(raw_url: str) -> str:
    parsed = urlsplit(raw_url or "")
    if parsed.hostname not in {"www.codeweavers.com", "codeweavers.com"}:
        return ""
    prefix = "/compatibility/crossover/"
    if not parsed.path.startswith(prefix):
        return ""
    return parsed.path[len(prefix):].strip("/")


def _no_compat(title: str) -> dict[str, Any]:
    return {
        "Status": "none",
        "Label": "No report",
        "Stars": 0,
        "MatchName": "",
        "URL": f"{CODEWEAVERS_BASE}/compatibility?name={quote_plus(title)}",
        "Tooltip": "No matching CrossOver report. Open CodeWeavers search.",
        "Checked": False,
        "CheckedAt": "0001-01-01T00:00:00Z",
        "MatchVersion": 5,
    }


def _pending_compat(cw_slug: str) -> dict[str, Any]:
    return {
        "Status": "none",
        "Label": "No report",
        "Stars": 0,
        "MatchName": "",
        "URL": f"{CODEWEAVERS_BASE}/compatibility/crossover/{cw_slug}",
        "Tooltip": "Matched on CodeWeavers. Rating check pending.",
        "Checked": False,
        "CheckedAt": "0001-01-01T00:00:00Z",
        "MatchVersion": 5,
    }


def _trending_move(entry: dict[str, Any]) -> tuple[str, str]:
    if entry["rank"] == 1:
        return "No.1", "crown"
    band = (entry.get("trend_band") or "").lower()
    display = (entry.get("rank_change_display") or "").strip()
    gain = entry.get("positions_gained")
    if band == "rediscovered" or display.upper() == "NEW":
        return "NEW", "new"
    if band == "climbing" or (isinstance(gain, int) and gain > 0):
        return display or f"▲ {gain}", "up"
    if band == "slipping" or (isinstance(gain, int) and gain < 0):
        return display or f"▼ {abs(gain)}", "down"
    return "—", "same"


def build_snapshot(
    raw: dict[str, Any],
    resolver: SitemapResolver,
    prior_snapshot: dict[str, Any] | None,
    captured_at: str,
) -> tuple[dict[str, Any], list[str]]:
    prior_by_url: dict[str, dict[str, Any]] = {}
    prior_by_cw_slug: dict[str, dict[str, Any]] = {}
    if prior_snapshot:
        for game in prior_snapshot.get("Top", []) + prior_snapshot.get("Trending", []):
            compat = game.get("Compat") or {}
            status = compat.get("Status") or ""
            cw_slug = _cw_slug_from_url(compat.get("URL") or "")
            if status not in ("", "none") and cw_slug and resolver.has_slug(cw_slug):
                canonical = resolver.has_slug(cw_slug) or cw_slug
                fixed = dict(compat)
                fixed["URL"] = f"{CODEWEAVERS_BASE}/compatibility/crossover/{canonical}"
                prior_by_url[game["URL"]] = fixed
                prev = prior_by_cw_slug.get(canonical.lower())
                if prev is None or (fixed.get("CheckedAt", "") > prev.get("CheckedAt", "")):
                    prior_by_cw_slug[canonical.lower()] = fixed

    unrated_slugs: list[str] = []
    seen_unrated: set[str] = set()

    def resolve_compat(title: str, anker_url: str, year: int | None) -> dict[str, Any]:
        cw_slug = resolver.resolve(title, anker_url, year)
        if cw_slug:
            cached = prior_by_cw_slug.get(cw_slug.lower())
            if cached is not None:
                return dict(cached)
            if cw_slug not in seen_unrated:
                seen_unrated.add(cw_slug)
                unrated_slugs.append(cw_slug)
            return _pending_compat(cw_slug)
        if anker_url in prior_by_url:
            return dict(prior_by_url[anker_url])
        return _no_compat(title)

    top_games: list[dict[str, Any]] = []
    top_by_url: dict[str, dict[str, Any]] = {}
    for item in raw["top_games"]:
        dl = item.get("all_time_downloads")
        if dl is None:
            dl = parse_compact(item.get("all_time_downloads_display"))
        wk = item.get("downloads_this_week")
        if wk is None:
            wk = parse_compact(item.get("downloads_this_week_display"))
        year = item.get("release_year") or 0
        game = {
            "Rank": item["rank"],
            "Title": item["title"],
            "URL": item["url"],
            "Image": item.get("image_url") or "",
            "Genres": item.get("genres") or [],
            "Year": year,
            "Size": item.get("file_size") or "",
            "Downloads": dl,
            "Week": wk,
            "Move": "",
            "MoveClass": "",
            "Weeks": 0,
            "Peak": "",
            "Compat": resolve_compat(item["title"], item["url"], year or None),
        }
        top_games.append(game)
        top_by_url[game["URL"]] = game

    trending_games: list[dict[str, Any]] = []
    for item in raw["trending_games"]:
        ref = top_by_url.get(item["url"], {})
        move, move_class = _trending_move(item)
        peak_rank = item.get("peak_rank") or (1 if item["rank"] == 1 else None)
        weeks = item.get("weeks_on_chart") or item.get("weeks_at_number_1") or 0
        genres = item.get("genres") or ref.get("Genres") or []
        year = ref.get("Year") or 0
        size = ref.get("Size") or ""
        weekly = item["downloads_last_7_days"]
        game = {
            "Rank": item["rank"],
            "Title": item["title"],
            "URL": item["url"],
            "Image": item.get("image_url") or ref.get("Image") or "",
            "Genres": genres,
            "Year": year,
            "Size": size,
            "Downloads": weekly,
            "Week": weekly,
            "Move": move,
            "MoveClass": move_class,
            "Weeks": weeks,
            "Peak": f"No.{peak_rank}" if peak_rank else "",
            "Compat": resolve_compat(item["title"], item["url"], year or None),
        }
        if item.get("steam_agrees"):
            game["SteamAgrees"] = True
        trending_games.append(game)

    snapshot = {
        "Top": top_games,
        "Trending": trending_games,
        "UpdatedAt": captured_at,
        "TopUpdatedAt": captured_at,
        "TrendingUpdatedAt": captured_at,
    }
    return snapshot, unrated_slugs


def _self_test() -> None:
    assert parse_compact("1.5M") == 1_500_000
    assert parse_compact("25.2K") == 25_200
    assert parse_compact("8K+") == 8_000
    resolver = SitemapResolver(
        ["Watch_Dogs_2", "garrys-mod", "doom-2016", "beamng", "tomb-raider-2013"],
        {"beamng-drive": "beamng"},
    )
    assert resolver.resolve("Watch Dogs 2", "https://ankergames.net/game/watch-dogs-2", 2016) == "Watch_Dogs_2"
    assert resolver.resolve("Garry’s Mod", "https://ankergames.net/game/garry-s-mod", 2006) == "garrys-mod"
    assert resolver.resolve("DOOM", "https://ankergames.net/game/doom", 2016) == "doom-2016"
    assert resolver.resolve("BeamNG.drive", "https://ankergames.net/game/beamng-drive", 2013) == "beamng"
    assert resolver.resolve("Grand Theft Auto VI", "https://ankergames.net/game/grand-theft-auto-vi", 2026) is None

    raw = {
        "top_games": [
            {
                "rank": 1,
                "title": "BeamNG.drive",
                "url": "https://ankergames.net/game/beamng-drive",
                "image_url": "https://ankergames.net/poster.webp",
                "genres": ["Racing"],
                "release_year": 2013,
                "file_size": "40 GB",
                "all_time_downloads": None,
                "all_time_downloads_display": "1.5M",
                "downloads_this_week": None,
                "downloads_this_week_display": "12.5K",
            }
        ],
        "trending_games": [
            {
                "rank": 1,
                "title": "BeamNG.drive",
                "url": "https://ankergames.net/game/beamng-drive",
                "image_url": "https://ankergames.net/poster.webp",
                "genres": [],
                "trend_band": None,
                "previous_rank": 1,
                "positions_gained": 0,
                "rank_change_display": "★ Still No.1",
                "downloads_last_7_days": 12500,
                "weeks_on_chart": None,
                "peak_rank": None,
                "weeks_at_number_1": 5,
                "steam_agrees": True,
            }
        ],
    }
    snap, unrated = build_snapshot(raw, resolver, None, "2026-12-31T00:00:00Z")
    assert snap["Top"][0]["Downloads"] == 1_500_000
    assert snap["Top"][0]["Week"] == 12_500
    assert snap["Trending"][0]["Genres"] == ["Racing"]
    assert snap["Trending"][0]["Move"] == "No.1" and snap["Trending"][0]["MoveClass"] == "crown"
    assert snap["Trending"][0]["SteamAgrees"] is True
    assert unrated == ["beamng"]
    print("refresh-snapshot self-test passed")


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh AnkerDeck snapshot and CodeWeavers slug list.")
    parser.add_argument("--snapshot", type=Path, default=REPO_ROOT / "data/weekly-snapshot.json")
    parser.add_argument("--aliases", type=Path, default=REPO_ROOT / "data/crossover-aliases.json")
    parser.add_argument("--slugs-out", type=Path, default=REPO_ROOT / "data/crossover-slugs.json")
    parser.add_argument("--from-json", type=Path, help="Read pre-fetched AnkerGames JSON instead of fetching live")
    parser.add_argument("--sitemap", type=Path, help="Read local CodeWeavers sitemap XML instead of fetching live")
    parser.add_argument("--self-test", action="store_true", help="Run built-in unit assertions and exit")
    args = parser.parse_args()

    if args.self_test:
        _self_test()
        return 0

    try:
        raw = json.loads(args.from_json.read_text(encoding="utf-8")) if args.from_json else fetch_charts()
        slugs = fetch_sitemap_slugs(args.sitemap)
        aliases = json.loads(args.aliases.read_text(encoding="utf-8")) if args.aliases.exists() else {}
        prior = json.loads(args.snapshot.read_text(encoding="utf-8")) if args.snapshot.exists() else None
        captured_at = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
        resolver = SitemapResolver(slugs, aliases)
        snapshot, unrated = build_snapshot(raw, resolver, prior, captured_at)

        args.snapshot.write_text(json.dumps(snapshot, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        args.slugs_out.write_text(json.dumps(unrated, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        rated_top = sum(1 for g in snapshot["Top"] if g["Compat"].get("Stars", 0) > 0)
        print(
            f"Wrote {args.snapshot.relative_to(REPO_ROOT)}: {len(snapshot['Top'])} top ({rated_top} rated), "
            f"{len(snapshot['Trending'])} trending, {len(unrated)} unrated sitemap slugs in {args.slugs_out.relative_to(REPO_ROOT)}.",
            file=sys.stderr,
        )
        return 0
    except ClientError as exc:
        print(f"refresh-snapshot: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
