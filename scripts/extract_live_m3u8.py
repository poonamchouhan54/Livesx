import base64
import json
import os
import re
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://watchwrestling.re/"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Mobile) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Mobile Safari/537.36"
    ),
    "Referer": BASE_URL,
}

M3U8_REGEX = re.compile(r"""https?://[^\s"'<>\\]+\.m3u8[^\s"'<>\\]*""", re.IGNORECASE)


def decode_triple_base64(value: str) -> str:
    """Page ke JS logic ke mutabik 3 baar base64 decode karta hai."""
    data = value.strip()
    for _ in range(3):
        # Missing padding handle karein
        padded = data + "=" * ((4 - len(data) % 4) % 4)
        data = base64.b64decode(padded).decode("utf-8", errors="ignore").strip()
    return data


def fetch_html(url: str, referer: str = BASE_URL) -> str:
    hdrs = dict(HEADERS)
    hdrs["Referer"] = referer
    resp = requests.get(url, headers=hdrs, timeout=20)
    resp.raise_for_status()
    return resp.text


def is_live_post(post_html: str) -> bool:
    """Check karta hai ki post mein live stream section/buttons hain ya nahi."""
    lower = post_html.lower()
    has_source_label = "live stream source" in lower
    has_data_src = "data-src=" in lower
    return has_source_label and has_data_src


def extract_m3u8_from_embed(embed_url: str, post_url: str) -> list[str]:
    """Embed URL ko Referer ke saath open karke .m3u8 links nikalta hai."""
    found = set()
    try:
        html = fetch_html(embed_url, referer=post_url)
        for match in M3U8_REGEX.findall(html):
            cleaned = match.replace("\\/", "/").strip()
            found.add(cleaned)
    except Exception as exc:
        print(f"[WARN] Embed fetch failed ({embed_url}): {exc}")
    return sorted(found)


def get_homepage_posts(home_html: str) -> list[dict]:
    soup = BeautifulSoup(home_html, "html.parser")
    posts = []
    seen_urls = set()

    for item in soup.select(".item-post"):
        link_el = item.select_one("h2.entry-title a[href]") or item.select_one("a[href]")
        if not link_el:
            continue
        post_url = urljoin(BASE_URL, link_el.get("href", "").strip())
        if not post_url or post_url in seen_urls:
            continue
        seen_urls.add(post_url)

        title = link_el.get_text(strip=True)
        img_el = item.select_one(".thumb img")
        img_url = ""
        if img_el:
            img_url = img_el.get("src") or img_el.get("data-src") or ""
            img_url = urljoin(BASE_URL, img_url.strip())

        posts.append({
            "title": title,
            "url": post_url,
            "img": img_url,
        })

    return posts


def process_post(post: dict) -> list[dict]:
    results = []
    try:
        post_html = fetch_html(post["url"], referer=BASE_URL)
    except Exception as exc:
        print(f"[WARN] Post fetch failed ({post['url']}): {exc}")
        return results

    if not is_live_post(post_html):
        return results

    soup = BeautifulSoup(post_html, "html.parser")
    # Post ke andar final image agar available ho to use karein
    thumb_img = soup.select_one("#thumb img")
    final_img = post["img"]
    if thumb_img and thumb_img.get("src"):
        final_img = urljoin(BASE_URL, thumb_img.get("src").strip())

    buttons = soup.select("a[data-src]")
    for btn in buttons:
        raw_src = (btn.get("data-src") or "").strip()
        if not raw_src:
            continue
        btn_label = btn.get_text(" ", strip=True)
        try:
            embed_url = decode_triple_base64(raw_src)
        except Exception as exc:
            print(f"[WARN] Decode failed for button '{btn_label}': {exc}")
            continue

        if not embed_url.startswith(("http://", "https://")):
            continue

        m3u8_links = extract_m3u8_from_embed(embed_url, post["url"])
        for m3u8_url in m3u8_links:
            results.append({
                "title": post["title"],
                "img": final_img,
                "m3u8": m3u8_url,
                "stream_name": btn_label,
            })

    return results


def main() -> None:
    os.makedirs("output", exist_ok=True)
    home_html = fetch_html(BASE_URL, referer=BASE_URL)
    posts = get_homepage_posts(home_html)
    print(f"Found {len(posts)} posts on homepage.")

    live_data = []
    seen_entries = set()

    for post in posts:
        items = process_post(post)
        for item in items:
            dedup_key = (item["title"], item["m3u8"])
            if dedup_key not in seen_entries:
                seen_entries.add(dedup_key)
                live_data.append(item)

    output_path = os.path.join("output", "live_streams.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(live_data, f, indent=2, ensure_ascii=False)

    print(f"Saved {len(live_data)} live stream entries to {output_path}")


if __name__ == "__main__":
    main()
