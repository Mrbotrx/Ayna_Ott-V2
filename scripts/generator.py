#!/usr/bin/env python3
"""
Generate Playlist/Mrbotrx_ayna.m3u8 from the Ayna live-TV blocks API.

Pipeline
  1. Follow next_url through the top-level blocks API (loop-safe).
  2. Expand every block that has has_more=true (block-level pagination).
  3. Map each unique item: slug -> name, thumbnail_url -> logo,
     stream.url -> stream, type -> group, sequential id.
  4. Deep-scan every payload (depth <= 15) for extra .m3u8 URLs.
  5. Validate each stream: HEAD first, GET fallback, then a slower retry pass.
  6. Dedupe by URL, sort fastest first, write the playlist with a header.
  7. Save raw API pages and dropped streams to debug/ for troubleshooting.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator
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
DEBUG_DIR = ROOT_DIR / "debug"

AUTHOR = "Mrbotrx"
TELEGRAM = "https://t.me/iptvlinksm3u8"

# Entry 01 is always this pinned "IPTV LINKS" entry (not validated).
PINNED_NAME = "IPTV LINKS"
PINNED_GROUP = "Pinned"
PINNED_URL = TELEGRAM

MAX_PAGES = 200            # per pagination chain
MAX_BLOCKS = 500           # safety cap on block expansions
MAX_SCAN_DEPTH = 15
REQUEST_TIMEOUT = 20
VALIDATE_CONCURRENCY = 40
RETRY_CONCURRENCY = 10     # slower second pass for streams that failed once
RETRY_PAUSE_SECONDS = 3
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

# Endpoints tried for a block's remaining items, after any URL the block itself provides.
BLOCK_ENDPOINT_TEMPLATES = (
    "{base}/api/v5/pages/live-tvs/blocks/{id}",
    "{base}/api/v5/live-tvs/blocks/{id}",
)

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
    """Follow next_url only, resolved against the current page URL."""
    nxt = payload.get("next_url")
    if isinstance(nxt, str) and nxt.strip():
        return urljoin(current, nxt.strip())
    return None


def collect_chain(start: str) -> list[dict]:
    """Follow next_url from `start` until it runs out. Loop-safe, capped at MAX_PAGES."""
    pages: list[dict] = []
    seen: set[str] = set()
    url: str | None = start

    while url:
        if url in seen:
            log.warning("pagination loop detected at %s; stopping this chain", url)
            break
        if len(pages) >= MAX_PAGES:
            log.warning("reached MAX_PAGES=%d for this chain; stopping", MAX_PAGES)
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
            log.warning("unexpected payload type at %s; stopping this chain", url)
            break

        pages.append(payload)
        log.info("page %d fetched: %s", len(pages), url)
        url = next_page_url(payload, url)

    return pages


# --------------------------------------------------------------------------- #
# Block expansion (has_more=true)
# --------------------------------------------------------------------------- #

def iter_blocks(node: Any, depth: int = 0) -> Iterator[dict]:
    """Yield every dict that looks like a block: it carries an 'items' list."""
    if depth > MAX_SCAN_DEPTH:
        return
    if isinstance(node, dict):
        if isinstance(node.get("items"), list):
            yield node
        for value in node.values():
            yield from iter_blocks(value, depth + 1)
    elif isinstance(node, list):
        for value in node:
            yield from iter_blocks(value, depth + 1)


def block_candidate_urls(block: dict) -> list[str]:
    """URLs that may return the rest of a block's items, most specific first."""
    urls: list[str] = []

    for key in ("next_url", "more_url", "load_more_url", "items_url"):
        value = block.get(key)
        if isinstance(value, str) and value.strip():
            urls.append(urljoin(BASE_URL + "/", value.strip()))

    nav = block.get("nav_path")
    if isinstance(nav, str) and nav.startswith("/"):
        urls.append(f"{BASE_URL}/api/v5/pages{nav.strip()}")

    block_id = block.get("id")
    if block_id:
        for template in BLOCK_ENDPOINT_TEMPLATES:
            urls.append(template.format(base=BASE_URL, id=block_id))

    return list(dict.fromkeys(urls))


def expand_blocks(blocks: list[dict]) -> tuple[list[dict], int]:
    """Fetch the remaining items of every block with has_more=true."""
    extra_pages: list[dict] = []
    expanded = 0

    for block in blocks[:MAX_BLOCKS]:
        if not block.get("has_more"):
            continue
        label = block.get("id") or block.get("title") or "?"

        got_pages: list[dict] | None = None
        got_url: str | None = None
        for url in block_candidate_urls(block):
            try:
                pages = collect_chain(url)
            except Exception as exc:
                log.info("block %s: %s failed (%s)", label, url, exc)
                continue
            if any(True for page in pages for _ in iter_items(page)):
                got_pages, got_url = pages, url
                break
            log.info("block %s: %s returned no items", label, url)

        if got_pages is not None:
            extra_pages.extend(got_pages)
            expanded += 1
            log.info("block %s expanded via %s (%d page(s))", label, got_url, len(got_pages))
        else:
            log.warning("block %s has has_more=true but no endpoint returned items", label)

    log.info("blocks expanded: %d of %d with has_more", expanded,
             sum(1 for b in blocks if b.get("has_more")))
    return extra_pages, expanded


# --------------------------------------------------------------------------- #
# Extraction
# --------------------------------------------------------------------------- #

def iter_items(node: Any, depth: int = 0) -> Iterator[dict]:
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
    """Return (mapped channels, deep-scan extras, unique raw item count)."""
    mapped: list[Channel] = []
    scanned: list[Channel] = []
    seen_ids: set[str] = set()
    raw = 0

    for payload in pages:
        for item in iter_items(payload):
            item_id = item.get("id")
            if item_id is not None:
                key = str(item_id)
                if key in seen_ids:
                    continue
                seen_ids.add(key)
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


async def validate_pass(channels: list[Channel], concurrency: int) -> tuple[list[Channel], list[Channel]]:
    if not channels:
        return [], []
    sem = asyncio.Semaphore(concurrency)
    connector = aiohttp.TCPConnector(limit=concurrency)
    async with aiohttp.ClientSession(headers=HEADERS, connector=connector) as session:
        latencies = await asyncio.gather(*(check_stream(session, sem, c.url) for c in channels))

    working: list[Channel] = []
    failed: list[Channel] = []
    for channel, latency in zip(channels, latencies):
        if latency is None:
            failed.append(channel)
        else:
            channel.latency = latency
            working.append(channel)
    return working, failed


def run_validation(candidates: list[Channel]) -> tuple[list[Channel], list[Channel]]:
    """Fast pass, then a slower retry pass for streams that failed (often just load or timeouts)."""
    working, failed = asyncio.run(validate_pass(candidates, VALIDATE_CONCURRENCY))
    log.info("first validation pass: %d working, %d failed", len(working), len(failed))

    if failed:
        time.sleep(RETRY_PAUSE_SECONDS)
        recovered, failed = asyncio.run(validate_pass(failed, RETRY_CONCURRENCY))
        log.info("retry pass recovered %d stream(s); %d still failing", len(recovered), len(failed))
        working.extend(recovered)

    return dedupe(working), failed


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


def save_debug(pages: list[dict], dropped: list[Channel]) -> None:
    """Write raw API pages and dropped streams so failures can be inspected."""
    try:
        DEBUG_DIR.mkdir(parents=True, exist_ok=True)
        (DEBUG_DIR / "raw_pages.json").write_text(
            json.dumps(pages, ensure_ascii=False, indent=2), encoding="utf-8")
        (DEBUG_DIR / "dropped.txt").write_text(
            "\n".join(f"{c.name} | {c.url}" for c in dropped) + "\n", encoding="utf-8")
    except OSError as exc:
        log.warning("could not write debug files: %s", exc)


# --------------------------------------------------------------------------- #
# Entry point
# --------------------------------------------------------------------------- #

def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        stream=sys.stdout,
    )

    all_pages: list[dict] = []
    blocks: list[dict] = []
    raw = 0
    working: list[Channel] = []
    dropped: list[Channel] = []
    status = 0

    try:
        top_pages = collect_chain(API_URL)
        blocks = list(iter_blocks(top_pages))
        log.info("top-level pages=%d, blocks found=%d", len(top_pages), len(blocks))

        extra_pages, _ = expand_blocks(blocks)
        all_pages = top_pages + extra_pages

        mapped, scanned, raw = extract_candidates(all_pages)
        candidates = dedupe(mapped + scanned)
        log.info("candidates=%d (mapped=%d, deep-scan extras=%d) — validating",
                 len(candidates), len(mapped), len(scanned))

        working, dropped = run_validation(candidates)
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

    save_debug(all_pages, dropped)
    log.info("SUMMARY pages=%d blocks=%d raw=%d working=%d dropped=%d",
             len(all_pages), len(blocks), raw, len(working), len(dropped))
    return status


if __name__ == "__main__":
    sys.exit(main())
