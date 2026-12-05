"""
Ayna OTT V2 - FINAL FIXED (Exact Field Mapping)
=================================================
Name     : item.slug → prettify ("channel-i" → "Channel I")
Logo     : images.thumbnail_url + prepend https://web.aynaott.com
Stream   : stream.url (urls null ignore) + deep-scan fallback
Category : item.type → prettify ("live-tvs" → "Live TVs")
ID       : auto (01 pinned, 02+ channels)
Pages    : next_url / next_cursor follow (all pages, loop-safe)
Only working m3u8, speed sort, dedupe by URL
"""

import os
import re
import time
import asyncio
import requests
import aiohttp
from datetime import datetime, timezone, timedelta

# ================= CONFIG =================
API_BASE = (os.environ.get("AYNA_API_BASE", "").strip()
            or "https://web.aynaott.com/api/v5").rstrip("/")
SLUG       = (os.environ.get("AYNA_SLUG", "").strip() or "live-tvs")
MAX_PAGES  = int(os.environ.get("AYNA_MAX_PAGES", "1000"))

OUTPUT        = "Playlist/mrbotrx_ayna.m3u8"
TIMEOUT       = 20
CONCURRENCY   = 30
IMG_BASE      = "https://web.aynaott.com"
DEFAULT_GROUP = "Live TV"

AUTHOR      = "Mrbotrx"
TELEGRAM    = "https://t.me/iptvlinksm3u8"
PLAYLIST_ID = "Mrbotrx_ayna.m3u8"

HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Linux; Android 13; SM-A536E) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/120.0.0.0 Mobile Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "en-US,en;q=0.9,bn;q=0.8",
    "Referer": "https://web.aynaott.com/",
    "Origin":  "https://web.aynaott.com",
}

PINNED_ENTRY = (
    '#EXTINF:-1 tvg-id="01" tvg-name="01 IPTV LINKS" '
    'tvg-logo="https://raw.githubusercontent.com/Mrbotrx/Mrbotrx/refs/heads/main/IPTV_LINKS_LOGO.jpg" '
    'group-title="IPTV",01 IPTV LINKS\n'
    'https://github.com/Mrbotrx/Mrbotrx/raw/refs/heads/main/IPTV_LINKS_VIDEO.mp4\n'
)

# ================= HTTP =================
try:
    from curl_cffi import requests as cffi_requests
    USE_CFFI = True
    print("[i] curl_cffi available")
except Exception:
    cffi_requests = None
    USE_CFFI = False
    print("[i] curl_cffi not installed")

def http_get(url):
    try:
        r = requests.get(url, headers=HEADERS, timeout=TIMEOUT)
        if r.status_code in (403, 503) and USE_CFFI:
            r = cffi_requests.get(url, headers=HEADERS,
                                  timeout=TIMEOUT, impersonate="chrome120")
        return r
    except Exception:
        if USE_CFFI:
            try:
                return cffi_requests.get(url, headers=HEADERS,
                                         timeout=TIMEOUT, impersonate="chrome120")
            except Exception:
                pass
    return None

# ================= HELPERS =================
def prettify_slug(slug):
    """'channel-i' → 'Channel I' | 'live-tvs' → 'Live TVs'"""
    if not slug or not isinstance(slug, str):
        return ""
    parts = [w for w in re.split(r"[-_]+", slug.strip()) if w]
    return " ".join(w.capitalize() for w in parts) if parts else ""

M3U8_RE = re.compile(r'https?://[^\s"\'<>\\]+?\.m3u8[^\s"\'<>\\]*', re.IGNORECASE)

def find_m3u8_deep(obj, depth=0, max_depth=15, seen=None):
    if seen is None:
        seen = set()
    if depth > max_depth:
        return seen
    if isinstance(obj, str):
        for m in M3U8_RE.findall(obj):
            seen.add(m)
        return seen
    if isinstance(obj, list):
        for x in obj:
            find_m3u8_deep(x, depth + 1, max_depth, seen)
        return seen
    if isinstance(obj, dict):
        for v in obj.values():
            find_m3u8_deep(v, depth + 1, max_depth, seen)
        return seen
    return seen

# ================= ITEM FINDER =================
def find_items(data, depth=0):
    """শুধু blocks[].items[] — block.title="Channels" ignore"""
    if depth > 8:
        return []
    if isinstance(data, list):
        dicts = [x for x in data if isinstance(x, dict)]
        return dicts if dicts else []
    if isinstance(data, dict):
        blocks = data.get("blocks")
        if isinstance(blocks, list):
            collected = []
            for b in blocks:
                if not isinstance(b, dict):
                    continue
                for key in ("items", "data"):
                    v = b.get(key)
                    if isinstance(v, list):
                        collected.extend(x for x in v if isinstance(x, dict))
            if collected:
                return collected
        for k in ("items", "data", "results", "related", "channels",
                  "list", "records", "rows", "videos"):
            v = data.get(k)
            if isinstance(v, list):
                dicts = [x for x in v if isinstance(x, dict)]
                if dicts:
                    return dicts
            if isinstance(v, dict):
                r = find_items(v, depth + 1)
                if r:
                    return r
        for k, v in data.items():
            if k == "blocks":
                continue
            r = find_items(v, depth + 1)
            if r:
                return r
    return []

# ================= NAME (from slug) =================
def extract_name(it):
    """
    Priority 1: slug → prettify  ("channel-i" → "Channel I")
    Priority 2: title  (fallback যদি slug খালি থাকে)
    NEVER from block.title="Channels" or category
    """
    # 1) slug (primary — আপনার নির্দেশনা)
    v = it.get("slug")
    if isinstance(v, str) and v.strip():
        p = prettify_slug(v.strip())
        if p:
            return p

    # 2) title (fallback)
    v = it.get("title")
    if isinstance(v, str) and v.strip():
        return v.strip()

    # 3) other name keys
    for k in ("name", "channel_name", "display_name", "tv_name", "label"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""

# ================= LOGO (thumbnail_url) =================
def fix_logo_url(url):
    if not url or not isinstance(url, str):
        return ""
    url = url.strip()
    if not url:
        return ""
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if url.startswith("//"):
        return "https:" + url
    return IMG_BASE.rstrip("/") + "/" + url.lstrip("/")

def extract_logo(it):
    """
    Primary: images.thumbnail_url
    Fallback: images.poster_url → other image keys
    """
    images = it.get("images")
    if isinstance(images, dict):
        # 1) thumbnail_url (আপনার নির্দেশনা)
        v = images.get("thumbnail_url")
        if isinstance(v, str) and v.strip():
            return fix_logo_url(v)
        # 2) poster_url
        v = images.get("poster_url")
        if isinstance(v, str) and v.strip():
            return fix_logo_url(v)
        # 3) other image keys
        for k in ("poster_wide_url", "thumbnail_wide_url",
                  "logo", "logo_url", "icon", "icon_url", "image", "url"):
            v = images.get(k)
            if isinstance(v, str) and v.strip():
                return fix_logo_url(v)
    if isinstance(images, list) and images:
        for im in images:
            if isinstance(im, dict):
                for k in ("thumbnail_url", "poster_url", "url", "src"):
                    v = im.get(k)
                    if isinstance(v, str) and v.strip():
                        return fix_logo_url(v)
    for k in ("thumbnail_url", "poster_url", "logo", "logo_url", "icon",
              "image", "image_url", "thumbnail", "cover_url"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return fix_logo_url(v)
    return ""

# ================= GROUP (from type) =================
def extract_group(it):
    """
    Primary: item.type → prettify ("live-tvs" → "Live TVs")
    Fallback: taxonomies.category[].slug/title
    Final fallback: "Live TV"
    """
    # 1) type field (আপনার নির্দেশনা)
    v = it.get("type")
    if isinstance(v, str) and v.strip():
        p = prettify_slug(v.strip())
        if p:
            return p

    # 2) taxonomies.category
    tax = it.get("taxonomies")
    if isinstance(tax, dict):
        cats = tax.get("category") or tax.get("categories") or []
        if isinstance(cats, list):
            for c in cats:
                if isinstance(c, dict):
                    slug = (c.get("slug") or "").strip()
                    if slug and slug.lower() not in ("channels", "channel-channels"):
                        p = prettify_slug(slug)
                        if p:
                            return p
                    t = (c.get("title") or c.get("name") or "").strip()
                    if t and t.lower() not in ("channels", "channel-channels"):
                        return t
                elif isinstance(c, str) and c.strip():
                    if c.lower() not in ("channels", "channel-channels"):
                        p = prettify_slug(c.strip())
                        if p:
                            return p

    # 3) genre/category fields
    for k in ("genre", "category", "categories"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            p = prettify_slug(v.strip())
            if p:
                return p

    return DEFAULT_GROUP

# ================= STREAMS (stream.url) =================
def extract_streams(it):
    """
    stream.url primary. stream.urls null → ignore.
    Deep-scan fallback.
    """
    urls = []
    st = it.get("stream")
    if isinstance(st, dict):
        # 1) stream.url (main)
        v = st.get("url")
        if isinstance(v, str) and ".m3u8" in v.lower() and v.startswith("http"):
            urls.append(v)
        # 2) stream.urls list (null হলে skip)
        if isinstance(st.get("urls"), list):
            for u in st["urls"]:
                if isinstance(u, dict):
                    uu = u.get("url") or u.get("src")
                    if isinstance(uu, str) and ".m3u8" in uu.lower():
                        urls.append(uu)
                elif isinstance(u, str) and ".m3u8" in u.lower():
                    urls.append(u)
        # 3) alternate keys
        for k in ("hls_url", "playlist_url", "src", "link"):
            v = st.get(k)
            if isinstance(v, str) and ".m3u8" in v.lower():
                urls.append(v)

    # top-level fallback
    for k in ("url", "hls_url", "playlist_url", "stream_url", "src", "link"):
        v = it.get(k)
        if isinstance(v, str) and ".m3u8" in v.lower() and v.startswith("http"):
            urls.append(v)

    # deep-scan
    urls.extend(find_m3u8_deep(it))
    return list(dict.fromkeys(urls))

# ================= PARSE =================
def parse_api_response(data):
    items = find_items(data)
    page_urls = list(find_m3u8_deep(data))
    print(f"[i] find_items → {len(items)} | page m3u8 → {len(page_urls)}")

    out = []
    seen_urls = set()

    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue

        urls_in_item = extract_streams(it)
        if not urls_in_item:
            continue

        name  = extract_name(it) or f"Channel {idx+1}"
        logo  = extract_logo(it)
        group = extract_group(it)

        for u in urls_in_item:
            if u in seen_urls:
                continue
            seen_urls.add(u)
            out.append({
                "name":  name,
                "logo":  logo,
                "url":   u,
                "group": group,
            })
            break  # one stream per item

    # page fallback (item-less)
    if not out and page_urls:
        for i, u in enumerate(page_urls):
            if u in seen_urls:
                continue
            seen_urls.add(u)
            out.append({
                "name":  f"Live {i+1}",
                "logo":  "",
                "url":   u,
                "group": DEFAULT_GROUP,
            })

    print(f"[i] Parsed {len(out)} m3u8 from page")
    for x in out[:3]:
        print(f"    → {x['name']} | logo={'Y' if x['logo'] else 'N'} | {x['group']}")
        if x['logo']:
            print(f"       logo: {x['logo'][:90]}")
    return out

# ================= FETCH =================
def fetch_page(url):
    r = http_get(url)
    if not r:
        print(f"[!] fetch fail: {url[:100]}")
        return None
    print(f"[i] status={r.status_code} size={len(r.content)}")
    if r.status_code != 200:
        print(f"[DEBUG] body = {r.text[:300]}")
        return None
    try:
        return r.json()
    except Exception as e:
        print(f"[!] json parse fail: {e}")
        return None

def get_next_url(data):
    if not isinstance(data, dict):
        return None
    pg = data.get("pagination")
    if not isinstance(pg, dict):
        return None
    if pg.get("has_more") is False:
        return None
    nxt = pg.get("next_url")
    if isinstance(nxt, str) and nxt.strip():
        return nxt.strip()
    cursor = pg.get("next_cursor")
    if isinstance(cursor, str) and cursor.strip():
        return f"{API_BASE}/pages/{SLUG}/blocks?cursor={cursor.strip()}"
    return None

# ================= VALIDATE =================
async def check_stream(session, url):
    try:
        t0 = time.perf_counter()
        async with session.head(url, timeout=TIMEOUT, allow_redirects=True) as r:
            dt = int((time.perf_counter() - t0) * 1000)
            if r.status in (200, 206, 301, 302, 403):
                return True, dt
    except Exception:
        pass
    try:
        t0 = time.perf_counter()
        async with session.get(url, timeout=TIMEOUT) as r:
            if r.status in (200, 206):
                chunk = await r.content.read(1024)
                dt = int((time.perf_counter() - t0) * 1000)
                if b"#EXTM3U" in chunk or len(chunk) > 0:
                    return True, dt
    except Exception:
        return False, 0
    return False, 0

async def validate_all(channels):
    sem = asyncio.Semaphore(CONCURRENCY)
    connector = aiohttp.TCPConnector(limit=CONCURRENCY, ssl=False)
    async with aiohttp.ClientSession(connector=connector, headers=HEADERS) as session:
        async def run(ch):
            async with sem:
                alive, ms = await check_stream(session, ch["url"])
                if alive:
                    ch["speed_ms"] = ms
                    print(f"[✓] {ch['name']} ({ms}ms) [{ch.get('group','?')}]")
                    return ch
                print(f"[✗] {ch['name']}")
                return None
        out = await asyncio.gather(*(run(c) for c in channels))
    return [r for r in out if r]

# ================= WRITE =================
def build_header(count, raw_count):
    now_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    bd = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%d %H:%M BST")
    return "\n".join([
        "#EXTM3U",
        "# ═══════════════════════════════════════",
        "#       ★ MRBOTRX AYNA PLAYLIST ★",
        "# ═══════════════════════════════════════",
        f"# 📺 Playlist : {PLAYLIST_ID}",
        f"# 👤 Author   : {AUTHOR}",
        f"# 📡 Telegram : {TELEGRAM}",
        f"# 🔢 Channels : {count} (raw: {raw_count})",
        f"# 🕒 Updated  : {now_utc}  |  {bd}",
        "# ═══════════════════════════════════════",
        "",
    ]) + "\n"

def write_playlist(channels, raw_count=0):
    out_dir = os.path.dirname(OUTPUT) or "."
    os.makedirs(out_dir, exist_ok=True)

    channels.sort(key=lambda c: (c.get("speed_ms", 999999),
                                 c.get("group", ""), c["name"]))

    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(build_header(len(channels), raw_count))
        f.write(PINNED_ENTRY)
        f.write("\n")
        for i, ch in enumerate(channels, start=2):
            num = f"{i:02d}"
            safe_name = ch["name"].replace(",", " ").replace('"', "").strip()
            display = f"{num} {safe_name}"
            f.write(
                f'#EXTINF:-1 tvg-id="{num}" tvg-name="{display}" '
                f'tvg-logo="{ch["logo"]}" group-title="{ch.get("group",DEFAULT_GROUP)}",{display}\n'
                f'{ch["url"]}\n'
            )
    print(f"[✓] Saved {len(channels)} channels → {OUTPUT}")

    from collections import Counter
    for g, cnt in Counter(c["group"] for c in channels).most_common():
        print(f"    • {g}: {cnt}")

# ================= MAIN =================
def main():
    print(f"[i] API_BASE = {API_BASE}")
    print(f"[i] SLUG     = {SLUG}")
    print(f"[i] MAX_PAGES= {MAX_PAGES}")

    all_channels = {}
    visited = set()
    next_url = f"{API_BASE}/pages/{SLUG}/blocks"
    page_no = 0
    dup_skipped = 0

    while next_url and page_no < MAX_PAGES:
        page_no += 1
        if next_url in visited:
            print("[!] loop detected → stop")
            break
        visited.add(next_url)

        print(f"\n[i] ===== PAGE {page_no} =====")
        data = fetch_page(next_url)
        if not data:
            print(f"[!] page {page_no} failed, stop")
            break

        items = parse_api_response(data)
        for ch in items:
            if ch["url"] in all_channels:
                dup_skipped += 1
                continue
            all_channels[ch["url"]] = ch
        print(f"[i] page {page_no} → unique={len(all_channels)} | dup={dup_skipped}")

        nxt = get_next_url(data)
        if not nxt:
            print("[i] no next → done")
            break
        next_url = nxt

    print(f"\n[i] ========== SUMMARY ==========")
    print(f"[i] Pages          : {page_no}")
    print(f"[i] Unique raw     : {len(all_channels)}")
    print(f"[i] Duplicates     : {dup_skipped}")

    if not all_channels:
        write_playlist([], 0)
        return

    valid = asyncio.run(validate_all(list(all_channels.values())))
    print(f"[i] Working        : {len(valid)} / {len(all_channels)}")
    print(f"[i] ==============================")
    write_playlist(valid, len(all_channels))

if __name__ == "__main__":
    main()
