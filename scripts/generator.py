# scripts/debug_structure.py
import os, json, requests
API_BASE = (os.environ.get("AYNA_API_BASE", "").strip()
            or "https://web.aynaott.com/api/v5").rstrip("/")
HEADERS = {"Referer": "https://web.aynaott.com/",
           "Origin":  "https://web.aynaott.com",
           "User-Agent": "Mozilla/5.0"}

url = f"{API_BASE}/pages/live-tvs/blocks"
seen_cursors = set()
page = 0
total_items = 0

while url and page < 50:
    page += 1
    r = requests.get(url, headers=HEADERS, timeout=20)
    data = r.json()
    blocks = data.get("blocks", [])
    
    page_items = 0
    for b in blocks:
        items = b.get("items") or []
        page_items += len(items)
        for it in items[:2]:
            print(f"  [{b.get('title')}] {it.get('title')} | slug={it.get('slug')} | stream={bool(it.get('stream',{}).get('url'))}")
    
    total_items += page_items
    print(f"PAGE {page}: items={page_items} | total={total_items}")
    
    pg = data.get("pagination", {})
    if not pg.get("has_more"):
        print("→ has_more=false, done")
        break
    nxt = pg.get("next_url")
    if not nxt:
        cur = pg.get("next_cursor")
        if not cur:
            print("→ no cursor, STOP (API bug!)")
            break
        nxt = f"{API_BASE}/pages/live-tvs/blocks?cursor={cur}"
    if nxt in seen_cursors:
        print("→ loop detected")
        break
    seen_cursors.add(nxt)
    url = nxt

print(f"\nTOTAL ITEMS: {total_items}")
