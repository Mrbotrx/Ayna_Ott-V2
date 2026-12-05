"""
Ayna OTT V2 - FINAL FIX (Exact Field Mapping)
===============================================
✅ stream.url         → main m3u8 (stream.urls null ignore)
✅ images.poster_url  → logo (prepend https://web.aynaott.com if starts with /)
✅ title              → channel name
✅ taxonomies.category[].slug → group (e.g. "channel-bangla")
✅ Sequential ID : 01 (pinned), 02+ channels
✅ Deep-scan fallback for any .m3u8 anywhere
✅ Speed sort + Auto group + Dedupe by URL
"""

import os
import re
import sys
import time
import asyncio
import requests
import aiohttp
from datetime import datetime, timezone, timedelta

# ================= CONFIG =================
API_BASE = (os.environ.get("AYNA_API_BASE", "").strip()
            or "https://web.aynaott.com/api/v5").rstrip("/")
SLUG       = (os.environ.get("AYNA_SLUG", "").strip() or "live-tvs")
PER_PAGE   = int(os.environ.get("AYNA_PER_PAGE", "18"))
START_PAGE = int(os.environ.get("AYNA_START_PAGE", "1"))
END_PAGE   = int(os.environ.get("AYNA_END_PAGE", "18"))

OUTPUT      = "Playlist/mrbotrx_ayna.m3u8"
TIMEOUT     = 15
CONCURRENCY = 25
IMG_BASE    = "https://web.aynaott.com"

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

def http_get(url, params=None):
    try:
        r = requests.get(url, params=params, headers=HEADERS, timeout=TIMEOUT)
        if r.status_code in (403, 503) and USE_CFFI:
            r = cffi_requests.get(url, params=params, headers=HEADERS,
                                  timeout=TIMEOUT, impersonate="chrome120")
        return r
    except Exception as e:
        print(f"[!] http_get error: {e}")
        if USE_CFFI:
            try:
                return cffi_requests.get(url, params=params, headers=HEADERS,
                                         timeout=TIMEOUT, impersonate="chrome120")
            except Exception:
                pass
    return None

# ================= AUTO GROUP (fallback) =================
GROUP_RULES = [
    ("News", ["news", "somoy", "jamuna", "channel 24", "channel24", "dbc",
              "ekattor", "atn news", "independent", "r tv", "rtv",
              "bangla vision", "btv", "ntv", "gazi", "maasranga", "channel i",
              "desh", "samakal", "jugantor", "prothom", "abc", "cnn", "bbc",
              "aljazeera", "al jazeera", "sky news", "dw", "france 24"]),
    ("Sports", ["sports", "sport", "star sports", "sony ten", "sony sports",
                "espn", "tsports", "t sports", "eurosport", "willow", "cricket",
                "football", "ten sports", "bein", "supersport"]),
    ("Movies", ["movie", "cinema", "film", "hbo", "star movies", "sony pix",
                "zee cinema", "colors cineplex", "star gold", "max", "action",
                "thriller", "bollywood", "hollywood"]),
    ("Music", ["music", "mtv", "vh1", "9xm", "zoom", "b4u music", "trace",
               "stingray", "classic", "song", "gaan", "radio"]),
    ("Kids", ["kids", "cartoon", "disney", "nick", "pogo", "chhota bheem",
              "tom and jerry", "baby", "junior", "toon", "hungama"]),
    ("Religious", ["islam", "quran", "deen", "madani", "peace tv", "iqraa",
                   "hindu", "dharm", "sanatan", "krishna", "bhakti", "church",
                   "god", "spiritual", "aastha", "sanskar"]),
    ("Entertainment", ["entertainment", "star plus", "zee tv", "colors", "sony",
                       "star jalsha", "zee bangla", "sun", "vijay", "asianet",
                       "comedy", "serial", "drama", "reality"]),
    ("Lifestyle", ["food", "travel", "cooking", "fashion", "home", "garden",
                   "tlc", "discovery", "nat geo", "national geographic",
                   "animal planet"]),
]

def detect_group(name):
    n = (name or "").lower()
    for group, keys in GROUP_RULES:
        for k in keys:
            if k in n:
                return group
    return "General"

def prettify_slug(slug):
    """'channel-bangla' → 'Channel Bangla'"""
    if not slug:
        return "General"
    return " ".join(w.capitalize() for w in re.split(r"[-_]+", slug) if w)

# ================= REGEX =================
M3U8_RE = re.compile(r'https?://[^\s"\'<>\\]+?\.m3u8[^\s"\'<>\\]*', re.IGNORECASE)

def find_m3u8_deep(obj, depth=0, max_depth=12, seen=None):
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

# ================= ITEM LIST FINDER =================
def find_items(data, depth=0):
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
                for key in ("items", "data", "results", "contents",
                            "channels", "list", "records", "rows",
                            "videos", "live_tvs", "live-tvs", "related",
                            "entries", "media"):
                    v = b.get(key)
                    if isinstance(v, list):
                        collected.extend(x for x in v if isinstance(x, dict))
                    elif isinstance(v, dict):
                        collected.extend(find_items(v, depth + 1))
            if collected:
                return collected
        for k in ("data", "items", "results", "related", "streams",
                  "contents", "channels", "list", "records", "rows",
                  "videos", "live_tvs", "live-tvs", "entries", "media"):
            v = data.get(k)
            if isinstance(v, list):
                dicts = [x for x in v if isinstance(x, dict)]
                if dicts:
                    return dicts
            if isinstance(v, dict):
                r = find_items(v, depth + 1)
                if r:
                    return r
        for v in data.values():
            r = find_items(v, depth + 1)
            if r:
                return r
    return []

# ================= EXACT FIELD EXTRACTORS =================

def extract_name(it):
    """title → name → slug → ..."""
    for k in ("title", "name", "channel_name", "display_name",
              "tv_name", "label", "title_en", "title_bn", "slug"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, dict):
            for kk in ("en", "bn", "title", "name"):
                vv = v.get(kk)
                if isinstance(vv, str) and vv.strip():
                    return vv.strip()
    # translations
    tr = it.get("translations")
    if isinstance(tr, list):
        for t in tr:
            if isinstance(t, dict):
                vv = t.get("title") or t.get("name")
                if isinstance(vv, str) and vv.strip():
                    return vv.strip()
    return ""

def extract_logo(it):
    """
    images.poster_url  → main source
    If starts with '/' → prepend IMG_BASE
    Fallback: any image key
    """
    # 1) EXACT: images.poster_url
    images = it.get("images")
    if isinstance(images, dict):
        poster = images.get("poster_url")
        if isinstance(poster, str) and poster.strip():
            return fix_logo_url(poster)
        # other image fields
        for k in ("thumbnail_url", "poster_wide_url", "thumbnail_wide_url",
                  "logo", "logo_url", "icon", "icon_url", "image", "url"):
            v = images.get(k)
            if isinstance(v, str) and v.strip():
                return fix_logo_url(v)
    if isinstance(images, list) and images:
        for im in images:
            if isinstance(im, dict):
                for k in ("poster_url", "url", "src", "thumbnail_url"):
                    v = im.get(k)
                    if isinstance(v, str) and v.strip():
                        return fix_logo_url(v)

    # 2) top-level image keys
    for k in ("poster_url", "logo", "logo_url", "icon", "icon_url",
              "image", "image_url", "thumbnail", "thumbnail_url", "cover_url"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return fix_logo_url(v)

    return ""

def fix_logo_url(url):
    """'/storage/...' → 'https://web.aynaott.com/storage/...'"""
    if not url or not isinstance(url, str):
        return ""
    url = url.strip()
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if url.startswith("//"):
        return "https:" + url
    # prepend base
    return IMG_BASE.rstrip("/") + "/" + url.lstrip("/")

def extract_group(it, name):
    """
    taxonomies.category[].slug → group  (e.g. 'channel-bangla')
    Then fallback to .title
    Then fallback to name detection
    """
    tax = it.get("taxonomies")
    if isinstance(tax, dict):
        cats = tax.get("category") or tax.get("categories") or []
        if isinstance(cats, list):
            for c in cats:
                if isinstance(c, dict):
                    # priority: slug
                    slug = (c.get("slug") or "").strip()
                    if slug and slug.lower() not in ("channels", "channel-channels"):
                        return prettify_slug(slug)
                    # fallback: title
                    t = (c.get("title") or c.get("name") or "").strip()
                    if t and t.lower() not in ("channels", "channel-channels"):
                        return t
                elif isinstance(c, str) and c.strip():
                    if c.lower() not in ("channels", "channel-channels"):
                        return prettify_slug(c.strip())
    # direct genre/category
    for k in ("genre", "category", "categories"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return prettify_slug(v.strip())
    return detect_group(name)

def extract_stream(it):
    """
    stream.url → main source
    If stream.urls is a list → check each
    Fallback: deep-scan whole item
    """
    st = it.get("stream")
    if isinstance(st, dict):
        # 1) stream.url (main)
        url = st.get("url")
        if isinstance(url, str) and ".m3u8" in url.lower() and url.startswith("http"):
            return url
        # 2) stream.urls list (if not null)
        urls = st.get("urls")
        if isinstance(urls, list):
            for u in urls:
                if isinstance(u, dict):
                    uu = u.get("url") or u.get("src")
                    if isinstance(uu, str) and ".m3u8" in uu.lower():
                        return uu
                elif isinstance(u, str) and ".m3u8" in u.lower():
                    return u
        # 3) other stream keys
        for k in ("hls_url", "playlist_url", "src", "link"):
            v = st.get(k)
            if isinstance(v, str) and ".m3u8" in v.lower():
                return v

    # top-level url
    for k in ("url", "hls_url", "playlist_url", "stream_url", "src", "link"):
        v = it.get(k)
        if isinstance(v, str) and ".m3u8" in v.lower() and v.startswith("http"):
            return v

    # deep-scan fallback
    deep = find_m3u8_deep(it)
    if deep:
        return next(iter(deep))

    return ""

# ================= PARSE =================
def parse_api_response(data):
    items = find_items(data)
    print(f"[i] find_items → {len(items)} items")

    page_urls = list(find_m3u8_deep(data))
    if page_urls:
        print(f"[i] page-level deep scan → {len(page_urls)} m3u8")

    out = []
    seen_urls = set()

    for idx, it in enumerate(items):
        if not isinstance(it, dict):
            continue

        stream = extract_stream(it)
        if not stream:
            continue

        name = extract_name(it) or f"Channel {idx+1}"
        logo = extract_logo(it)
        group = extract_group(it, name)

        if stream in seen_urls:
            continue
        seen_urls.add(stream)

        out.append({
            "name":  name,
            "logo":  logo,
            "url":   stream,
            "group": group,
        })

    # fallback: items না থাকলে page-level URL
    if not out and page_urls:
        for i, u in enumerate(page_urls):
            out.append({
                "name":  f"Live {i+1}",
                "logo":  "",
                "url":   u,
                "group": "General",
            })

    print(f"[i] Parsed {len(out)} channels from page")
    for x in out[:5]:
        logo_flag = "Y" if x['logo'] else "N"
        print(f"    → {x['name']} | logo={logo_flag} | {x['group']}")
        if x['logo']:
            print(f"       logo: {x['logo'][:80]}")
    return out

# ================= FETCH =================
def fetch_page(page):
    url = f"{API_BASE}/pages/{SLUG}/blocks"
    params = {"per_page": PER_PAGE, "page": page, "sort": "similarity"}
    r = http_get(url, params=params)
    if not r:
        print(f"[!] page={page} network fail")
        return None
    print(f"[i] page={page} status={r.status_code} size={len(r.content)}")
    if r.status_code != 200:
        print(f"[DEBUG] body = {r.text[:300]}")
        return None
    try:
        return r.json()
    except Exception as e:
        print(f"[!] page={page} json parse fail: {e}")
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
def build_header(count):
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
        f"# 🔢 Channels : {count}",
        f"# 🕒 Updated  : {now_utc}  |  {bd}",
        "# ═══════════════════════════════════════",
        "",
    ]) + "\n"

def write_playlist(channels):
    out_dir = os.path.dirname(OUTPUT) or "."
    os.makedirs(out_dir, exist_ok=True)

    channels.sort(key=lambda c: (c.get("speed_ms", 999999),
                                 c.get("group", ""), c["name"]))

    with open(OUTPUT, "w", encoding="utf-8") as f:
        f.write(build_header(len(channels)))
        f.write(PINNED_ENTRY)
        f.write("\n")
        for i, ch in enumerate(channels, start=2):
            num = f"{i:02d}"
            safe_name = ch["name"].replace(",", " ").replace('"', "").strip()
            display = f"{num} {safe_name}"
            f.write(
                f'#EXTINF:-1 tvg-id="{num}" tvg-name="{display}" '
                f'tvg-logo="{ch["logo"]}" group-title="{ch.get("group","General")}",{display}\n'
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

    all_channels = {}
    for page in range(START_PAGE, END_PAGE + 1):
        data = fetch_page(page)
        if not data:
            continue
        items = parse_api_response(data)
        if not items:
            print(f"[!] page={page} no channel, continue")
            continue
        for ch in items:
            if ch["url"] not in all_channels:
                all_channels[ch["url"]] = ch
        print(f"[i] page={page} → total unique={len(all_channels)}")

    print(f"[i] Total unique (raw): {len(all_channels)}")
    if not all_channels:
        write_playlist([])
        return

    valid = asyncio.run(validate_all(list(all_channels.values())))
    print(f"[i] Working channels: {len(valid)}")
    write_playlist(valid)

if __name__ == "__main__":
    main()
