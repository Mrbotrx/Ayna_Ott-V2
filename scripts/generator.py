#!/usr/bin/env python3
"""
Generate Playlist/Mrbotrx_ayna.m3u8 from the Ayna live-TV blocks API.

Pipeline
  1. Follow next_url through every page (loop-safe).
  2. Map each item: slug -> name, thumbnail_url -> logo, stream.url -> stream,
     type -> group, sequential id.
  3. Deep-scan every payload (depth <= 15) for extra .m3u8 URLs.
  4. Validate each stream: HEAD first, GET fallback. Keep working streams only.
  5. Dedupe by URL, sort fastest first, write the playlist with a header.
"""

from __future__ import annotations

import asyncio
import logging
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import aiohttp
import requests
from bs4 import BeautifulSoup

try:
    from curl_cffi import requests as cffi_requests
except ImportError:  # optional fallback for bot-protected responses
    cffi_requests = None


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #

BASE_URL = "https://web.aynaott.com"
API_URL = f"{BASE_URL}/api/v5/pages/live-tvs/blocks"

ROOT_DIR = Path(__file__).resolve().parent.parent
PLAYLIST_NAME = "Mrbotrx_ayna.m3u8"
OUTPUT_PATH = ROOT_DIR / "Playlist" / PLAYLIST_NAME

AUTHOR = "Mrbotrx"
TELEGRAM = "https://t.me/iptvlinksm3u8"

# Entry 01 is always this pinned "IPTV LINKS" entry (not validated).
PINNED_NAME = "IPTV LINKS"
PINNED_GROUP = "Pinned"
PINNED_URL = TELEGRAM  # change if the pinned entry should point elsewhere

MAX_PAGES = 200
MAX_SCAN_DEPTH = 15
REQUEST_TIMEOUT = 15
VALIDATE_CONCURRENCY = 40
LOCAL_TZ = timezone(timedelta(hours=6))  # Asia/Dhaka, no DST

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)
HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "application/json",
    "Referer": BASE_URL + "/",
}
TIMEOUT = aiohttp.ClientTimeout(total=REQUEST_TIMEOUT)

WORD_OVERRIDES = {"tv": "TV", "tvs": "TVs", "hd": "HD", "uhd": "UHD", "sd": "SD"}
FALLBACK_GROUP = "Live TV"

ABS_M3U8_RE = re.compile(r"https?://[^\s\"'<>]+?\.m3u8[^\s\"'<>]*", re.IGNORECASE)
REL_M3U8_RE = re.compile(r"(?<![\w/:])/(?!/)[^\s\"'<>]+?\.m3u8[^\s\"'<>]*", re.IGNORECASE)

log = logging.getLogger("ayna")


@dataclass
class Channel:
    name: str
    url: str
    group: str = FALLBACK_GROUP
    logo: str = ""
    latency: float = float("inf")


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #

def prettify(text: str) -> str:
    """'channel-i' -> 'Channel I', 'live-tvs' -> 'Live TVs'."""
    out = []
    for word in (w for w in re.split(r"[-_\s]+", text.strip()) if w):
        low = word.lower()
        if low in WORD_OVERRIDES:
            out.append(WORD_OVERRIDES[low])
        elif word.isupper():
            out.append(word)
        else:
            out.append(word[:1].upper() + word[1:])
    return " ".join(out)


def absolute(url: str) -> str:
    """Prepend the site origin to relative paths such as /storage/...; keep absolute URLs."""
    url = url.strip()
    if not url:
        return ""
    if url.startswith(("http://", "https://")):
        return url
    return f"{BASE_URL}/{url.lstrip('/')}"


def hint_to_name(hint: str | None) -> str:
    if not hint:
        return FALLBACK_GROUP
    if re.fullmatch(r"[a-z0-9_-]+", hint):
        return prettify(hint)
    return hint.strip()


# --------------------------------------------------------------------------- #
# Fetching and pagination
# --------------------------------------------------------------------------- #

def fetch_json(url: str) -> dict:
    """GET JSON with requests; fall back to curl_cffi if the site blocks plain clients."""
    try:
        resp = requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT)
        if resp.status_code in (403, 429) and cffi_requests is not None:
            raise requests.HTTPError(f"blocked with HTTP {resp.status_code}")
        resp.raise_for_status()
        return resp.json()
    except (requests.RequestException, ValueError) as exc:
        if cffi_requests is None:
            raise
        log.warning("requests failed for %s (%s); retrying with curl_cffi", url, exc)
        resp = cffi_requests.get(url, headers=HEADERS, timeout=REQUEST_TIMEOUT, impersonate="chrome")
        resp.raise_for_status()
        return resp.json()


def next_page_url(payload: dict, current: str) -> str | None:
    """Follow next_url only (resolved against the current page URL)."""
    nxt = payload.get("next_url")
    if isinstance(nxt, str) and nxt.strip():
        return urljoin(current, nxt.strip())
    return None


def collect_pages() -> list[dict]:
    """Follow next_url until it runs out. Stops on loops, MAX_PAGES, or a failed follow-up page."""
    pages: list[dict] = []
    seen: set[str] = set()
    url: str | None = API_URL

    while url:
        if url in seen:
            log.warning("pagination loop detected at %s; stopping", url)
            break
        if len(pages) >= MAX_PAGES:
            log.warning("reached MAX_PAGES=%d; stopping", MAX_PAGES)
            break
        seen.add(url)

        try:
            payload = fetch_json(url)
        except Exception as exc:
            if not pages:
                raise
            log.warning("page fetch failed at %s (%s); keeping %d page(s)", url, exc, len(pages))
            break

        if not isinstance(payload, dict):
            log.warning("unexpected payload type at %s; stopping", url)
            break

        pages.append(payload)
        log.info("page %d fetched: %s", len(pages), url)
        url = next_page_url(payload, url)

    return pages


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #

def iter_items(node: Any, depth: int = 0):
    """Yield every raw channel item: a dict that has a 'stream' key."""
    if depth > MAX_SCAN_DEPTH:
        return
    if isinstance(node, dict):
        if "stream" in node:
            yield node
            return
        for value in node.values():
            yield from iter_items(value, depth + 1)
    elif isinstance(node, list):
        for value in node:
            yield from iter_items(value, depth + 1)


def map_item(item: dict) -> Channel | None:
    """
    Field mapping:
      name  = slug prettified (fallback: title)
      logo  = images.thumbnail_url, origin prepended if relative
      url   = stream.url (stream.urls only when stream.url is empty and urls is not null)
      group = type prettified (fallback: "Live TV")
    """
    stream = item.get("stream")
    url: str | None = None
    if isinstance(stream, dict):
        url = stream.get("url")
        if not url and stream.get("urls") is not None:
            urls = stream["urls"]
            if isinstance(urls, str):
                url = urls
            elif isinstance(urls, list):
                url = next((u for u in urls if isinstance(u, str) and u.strip()), None)
            elif isinstance(urls, dict):
                url = next((u for u in urls.values() if isinstance(u, str) and u.strip()), None)
    if not isinstance(url, str) or not url.strip():
        return None

    slug = item.get("slug")
    title = item.get("title")
    if isinstance(slug, str) and slug.strip():
        name = prettify(slug)
    elif isinstance(title, str) and title.strip():
        name = title.strip()
    else:
        return None

    type_ = item.get("type")
    group = prettify(type_) if isinstance(type_, str) and type_.strip() else FALLBACK_GROUP

    images = item.get("images")
    thumb = images.get("thumbnail_url") if isinstance(images, dict) else None
    logo = absolute(thumb) if isinstance(thumb, str) else ""

    return Channel(name=name, url=url.strip(), group=group, logo=logo)


def extract_m3u8(text: str) -> list[str]:
    """Pull .m3u8 URLs from plain text, and from HTML attributes and text when present."""
    chunks = [text]
    if "<" in text:
        soup = BeautifulSoup(text, "html.parser")
        for tag in soup.find_all(True):
            for value in tag.attrs.values():
                chunks.append(" ".join(value) if isinstance(value, list) else str(value))
        chunks.append(soup.get_text(" "))

    found: list[str] = []
    for chunk in chunks:
        found.extend(m.group(0) for m in ABS_M3U8_RE.finditer(chunk))
        found.extend(urljoin(BASE_URL, m.group(0)) for m in REL_M3U8_RE.finditer(chunk))
    return list(dict.fromkeys(found))


def deep_scan(node: Any, depth: int = 0, hint: str | None = None,
              out: list[tuple[str, str | None]] | None = None) -> list[tuple[str, str | None]]:
    """Collect every .m3u8 URL up to MAX_SCAN_DEPTH, with the nearest title/slug as a name hint."""
    if out is None:
        out = []
    if depth > MAX_SCAN_DEPTH:
        return out

    if isinstance(node, dict):
        new_hint = node.get("title") or node.get("slug") or hint
        if not isinstance(new_hint, str):
            new_hint = hint
        for value in node.values():
            deep_scan(value, depth + 1, new_hint, out)
    elif isinstance(node, list):
        for value in node:
            deep_scan(value, depth + 1, hint, out)
    elif isinstance(node, str) and ".m3u8" in node.lower():
        for url in extract_m3u8(node):
            out.append((url, hint))
    return out


def extract_candidates(pages: list[dict]) -> tuple[list[Channel], list[Channel], int]:
    """Return (mapped channels, deep-scan extras, raw item count)."""
    mapped: list[Channel] = []
    scanned: list[Channel] = []
    raw = 0

    for payload in pages:
        for item in iter_items(payload):
            raw += 1
            channel = map_item(item)
            if channel:
                mapped.append(channel)
        for url, hint in deep_scan(payload):
            scanned.append(Channel(name=hint_to_name(hint), url=url))

    return mapped, scanned, raw


def dedupe(channels: list[Channel]) -> list[Channel]:
    """Keep the first occurrence of each URL."""
    seen: set[str] = set()
    unique: list[Channel] = []
    for channel in channels:
        key = channel.url.strip()
        if key in seen:
            continue
        seen.add(key)
        unique.append(channel)
    return unique


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #

async def probe(session: aiohttp.ClientSession, method: str, url: str) -> float | None:
    """Return response time in seconds if the URL answers as playable, else None."""
    start = time.perf_counter()
    async with session.request(method, url, allow_redirects=True, timeout=TIMEOUT) as resp:
        if resp.status >= 400:
            return None
        ctype = resp.headers.get("Content-Type", "").lower()

        if method == "HEAD":
            if "text/html" in ctype:
                return None
            return time.perf_counter() - start

        head = await resp.content.read(512)
        if head.lstrip().startswith(b"#EXTM3U") or "mpegurl" in ctype:
            return time.perf_counter() - start
        return None


async def check_stream(session: aiohttp.ClientSession, sem: asyncio.Semaphore, url: str) -> float | None:
    async with sem:
        for method in ("HEAD", "GET"):
            try:
                latency = await probe(session, method, url)
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError):
                latency = None
            if latency is not None:
                return latency
        return None


async def validate(channels: list[Channel]) -> list[Channel]:
    if not channels:
        return []
    sem = asyncio.Semaphore(VALIDATE_CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=VALIDATE_CONCURRENCY)
    async with aiohttp.ClientSession(headers=HEADERS, connector=connector) as session:
        latencies = await asyncio.gather(*(check_stream(session, sem, c.url) for c in channels))

    working: list[Channel] = []
    for channel, latency in zip(channels, latencies):
        if latency is not None:
            channel.latency = latency
            working.append(channel)
    return working


# --------------------------------------------------------------------------- #
# Output
# --------------------------------------------------------------------------- #

def _attr(value: str) -> str:
    return value.replace('"', "'").replace("\n", " ").strip()


def build_header(channel_count: int, raw: int) -> list[str]:
    now_utc = datetime.now(timezone.utc)
    now_local = now_utc.astimezone(LOCAL_TZ)
    return [
        "#EXTM3U",
        "# ═══════════════════════════════════════",
        "#       ★ MRBOTRX AYNA PLAYLIST ★",
        "# ═══════════════════════════════════════",
        f"# 📺 Playlist : {PLAYLIST_NAME}",
        f"# 👤 Author   : {AUTHOR}",
        f"# 📡 Telegram : {TELEGRAM}",
        f"# 🔢 Channels : {channel_count} (raw: {raw})",
        f"# 🕒 Updated  : {now_utc:%Y-%m-%d %H:%M} UTC  |  {now_local:%Y-%m-%d %H:%M} BST",
        "# ════════════════════════════════════════",
    ]


def write_playlist(channels: list[Channel], raw: int) -> None:
    lines = build_header(len(channels), raw)
    entries = [Channel(name=PINNED_NAME, url=PINNED_URL, group=PINNED_GROUP)] + channels

    for index, channel in enumerate(entries, start=1):
        cid = f"{index:02d}"
        name = _attr(channel.name)
        lines.append(
            f'#EXTINF:-1 tvg-id="{cid}" tvg-name="{name}" '
            f'tvg-logo="{_attr(channel.logo)}" group-title="{_attr(channel.group)}",{name}'
        )
        lines.append(channel.url)

    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUTPUT_PATH.with_name(OUTPUT_PATH.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    tmp.replace(OUTPUT_PATH)  # atomic swap


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    pages: list[dict] = []
    raw = 0
    working: list[Channel] = []
    status = 0

    try:
        pages = collect_pages()
        mapped, scanned, raw = extract_candidates(pages)
        candidates = dedupe(mapped + scanned)
        log.info(
            "candidates=%d (mapped=%d, deep-scan extras=%d) — validating",
            len(candidates), len(mapped), len(scanned),
        )

        working = dedupe(asyncio.run(validate(candidates)))
        working.sort(key=lambda c: c.latency)  # fastest first

        if working:
            write_playlist(working, raw)
            log.info("wrote %s", OUTPUT_PATH)
        else:
            log.error("no working streams found; existing playlist left untouched")
            status = 1
    except Exception:
        log.exception("generation failed; existing playlist left untouched")
        status = 1

    log.info("SUMMARY pages=%d raw=%d working=%d", len(pages), raw, len(working))
    return status


if __name__ == "__main__":
    sys.exit(main())
