"""
Ayna OTT V2 - FINAL ALL-IN-ONE
================================
✅ Name  : title / name / slug / channel_name / display_name / translations[]
✅ Logo  : images.* → top-level keys → regex fallback (jpg/png/webp/gif)
✅ Stream: deep-scan .m3u8 anywhere in item (12-level recursion)
✅ Sequential ID : 01, 02, 03, ... (pinned = 01, channels start from 02)
✅ Dedupe by URL (same stream never repeats)
✅ Speed sort (fastest first) + Auto group
✅ Fallback: items না পেলেও page-level m3u8 collect করে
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

# ================= AUTO GROUP =================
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

# ================= REGEX =================
M3U8_RE = re.compile(r'https?://[^\s"\'<>\\]+?\.m3u8[^\s"\'<>\\]*', re.IGNORECASE)
IMG_RE  = re.compile(r'https?://[^\s"\'<>\\]+?\.(?:jpg|jpeg|png|webp|gif|svg)[^\s"\'<>\\]*', re.IGNORECASE)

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

# ================= FIELD EXTRACTORS =================
NAME_KEYS = ["title", "name", "slug", "channel_name", "display_name",
             "tv_name", "label", "channel", "title_en", "title_bn",
             "original_title"]

LOGO_KEYS_TOP = ["logo", "logo_url", "icon", "icon_url", "poster",
                 "poster_url", "image", "image_url", "thumbnail",
                 "thumbnail_url", "cover", "cover_url", "avatar",
                 "channel_logo"]

LOGO_KEYS_IMG = ["poster_url", "thumbnail_url", "poster_wide_url",
                 "thumbnail_wide_url", "logo", "logo_url", "icon",
                 "icon_url", "image", "image_url", "src", "url", "path"]

def fix_url(u):
    if not u or not isinstance(u, str):
        return ""
    u = u.strip()
    if u.startswith("http"):
        return u
    if u.startswith("//"):
        return "https:" + u
    return IMG_BASE.rstrip("/") + "/" + u.lstrip("/")

def extract_name(it):
    for k in NAME_KEYS:
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, dict):
            for kk in ("en", "bn", "title", "name", "default"):
                vv = v.get(kk)
                if isinstance(vv, str) and vv.strip():
                    return vv.strip()
    tr = it.get("translations")
    if isinstance(tr, list):
        for t in tr:
            if isinstance(t, dict):
                vv = t.get("title") or t.get("name")
                if isinstance(vv, str) and vv.strip():
                    return vv.strip()
    return ""

def extract_logo(it):
    # 1) images object
    images = it.get("images") or {}
    if isinstance(images, dict):
        for k in LOGO_KEYS_IMG:
            v = images.get(k)
            if isinstance(v, str) and v.strip():
                return fix_url(v)
    if isinstance(images, list) and images:
        for im in images:
            if isinstance(im, dict):
                for k in ("url", "src", "poster_url", "thumbnail_url", "path"):
                    v = im.get(k)
                    if isinstance(v, str) and v.strip():
                        return fix_url(v)

    # 2) top-level keys
    for k in LOGO_KEYS_TOP:
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return fix_url(v)
        if isinstance(v, dict):
            for kk in ("url", "src", "poster_url", "thumbnail_url", "path"):
                vv = v.get(kk)
                if isinstance(vv, str) and vv.strip():
                    return fix_url(vv)

    # 3) regex fallback
    def scan(obj, d=0):
        if d > 5:
            return ""
        if isinstance(obj, str):
            m = IMG_RE.search(obj)
            return m.group(0) if m else ""
        if isinstance(obj, list):
            for x in obj:
                r = scan(x, d + 1)
                if r:
                    return r
        if isinstance(obj, dict):
            for v in obj.values():
                r = scan(v, d + 1)
                if r:
                    return r
        return ""
    return fix_url(scan(it))

def extract_group(it, name):
    tax = it.get("taxonomies") or {}
    if isinstance(tax, dict):
        for key in ("category", "categories", "genres", "genre"):
            cats = tax.get(key) or []
            if isinstance(cats, list):
                for c in cats:
                    if isinstance(c, dict):
                        t = (c.get("title") or c.get("name") or "").strip()
                        if t and t.lower() not in ("channels", "channel-channels"):
                            return t
                    elif isinstance(c, str) and c.strip():
                        if c.lower() not in ("channels", "channel-channels"):
                            return c.strip()
    for k in ("genre", "category", "categories"):
        v = it.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return detect_group(name)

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

        name = extract_name(it)
        logo = extract_logo(it)

        if not name:
            has_stream = bool(find_m3u8_deep(it))
            if not has_stream:
                continue
            name = f"Channel {idx+1}"

        group = extract_group(it, name)

        # stream candidates
        candidates = []
        st = it.get("stream") or {}
        if isinstance(st, dict):
            for k in ("url", "hls_url", "playlist_url", "src", "link"):
                v = st.get(k)
                if isinstance(v, str) and v:
                    candidates.append(v)
            if isinstance(st.get("urls"), list):
                for u in st["urls"]:
                    if isinstance(u, dict):
                        uu = u.get("url") or u.get("src")
                        if uu:
                            candidates.append(uu)
                    elif isinstance(u, str):
                        candidates.append(u)

        for k in ("url", "hls_url", "playlist_url", "stream_url", "src", "link"):
            v = it.get(k)
            if isinstance(v, str) and v:
                candidates.append(v)

        candidates.extend(find_m3u8_deep(it))

        for cand in candidates:
            if not isinstance(cand, str) or ".m3u8" not in cand.lower():
                continue
            if not cand.startswith("http"):
                continue
            if cand in seen_urls:
                continue
            seen_urls.add(cand)
            out.append({
                "name":  name,
                "logo":  logo,
                "url":   cand,
                "group": group,
            })
            break  # one URL per item (share name/logo)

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
    for x in out[:3]:
        print(f"    → {x['name']} | logo={'Y' if x['logo'] else 'N'} | {x['group']}")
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
        f.write(PINNED_ENTRY)   # ID 01 = pinned
        f.write("\n")
        for i, ch in enumerate(channels, start=2):   # channels start from 02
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
