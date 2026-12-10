import base64
import json
import os
import re
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup

BASE_URL = "https://watchwrestling.re/"
M3U8_REGEX = re.compile(r"""https?://[^\s"'<>\\]+\.m3u8[^\s"'<>\\]*""", re.IGNORECASE)


def make_headers(referer: str) -> dict:
    return {
        "User-Agent": (
            "Mozilla/5.0 (Linux; Android 13; Mobile) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/124.0.0.0 Mobile Safari/537.36"
        ),
        "Referer": referer,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }


def decode_triple_base64(value: str) -> str:
    data = value.strip()
    for _ in range(3):
        padded = data + "=" * ((4 - len(data) % 4) % 4)
        data = base64.b64decode(padded).decode("utf-8", errors="ignore").strip()
    return data


def fetch_page(url: str, referer: str) -> tuple[str, str]:
    """Returns (final_url, html_text)."""
    resp = requests.get(url, headers=make_headers(referer), timeout=20, allow_redirects=True)
    resp.raise_for_status()
    return resp.url, resp.text


def is_live_post(post_html: str) -> bool:
    lower = post_html.lower()
    return ("live stream source" in lower) and ("data-src=" in lower)


def extract_m3u8_recursive(url: str, referer: str, depth: int = 0, visited: set | None = None) -> list[str]:
    if visited is None:
        visited = set()
    if depth > 2 or not url or url in visited:
        return []
    visited.add(url)

    found = set()
    try:
        final_url, html = fetch_page(url, referer=referer)
        print(f"    [Embed d={depth}] {url} -> final: {final_url} (len={len(html)})")

        for match in M3U8_REGEX.findall(html):
            found.add(match.replace("\\/", "/").strip())

        # Agar seedha .m3u8 nahi mila to iframes check karein
        if not found and depth < 2:
            soup = BeautifulSoup(html, "html.parser")
            for iframe in soup.select("iframe[src]"):
                src = (iframe.get("src") or "").strip()
                if not src or "habman.com" in src:
                    continue
                iframe_url = urljoin(final_url, src)
                found.update(extract_m3u8_recursive(iframe_url, referer=final_url, depth=depth + 1, visited=visited))

    except Exception as exc:
        print(f"    [WARN] {url}: {exc}")

    return sorted(found)


def get_homepage_posts(home_html: str) -> list[dict]:
    soup = BeautifulSoup(home_html, "html.parser")
    posts = []
    seen = set()

    for item in soup.select(".item-post"):
        link_el = item.select_one("h2.entry-title a[href]") or item.select_one("a[href]")
        if not link_el:
            continue
        post_url = urljoin(BASE_URL, link_el.get("href", "").strip())
        if not post_url or post_url in seen:
            continue
        seen.add(post_url)

        title = link_el.get_text(strip=True)
        img_el = item.select_one(".thumb img")
        img_url = ""
        if img_el:
            raw_img = img_el.get("src") or img_el.get("data-src") or ""
            img_url = urljoin(BASE_URL, raw_img.strip())

        posts.append({"title": title, "url": post_url, "img": img_url})

    return posts


def main() -> None:
    os.makedirs("output", exist_ok=True)
    _, home_html = fetch_page(BASE_URL, referer=BASE_URL)
    posts = get_homepage_posts(home_html)
    print(f"Total homepage posts: {len(posts)}")

    live_data = []
    seen_entries = set()

    for post in posts:
        try:
            _, post_html = fetch_page(post["url"], referer=BASE_URL)
        except Exception as exc:
            print(f"[WARN] Post error ({post['url']}): {exc}")
            continue

        if not is_live_post(post_html):
            continue

        print(f"[LIVE POST] {post['title']} -> {post['url']}")
        soup = BeautifulSoup(post_html, "html.parser")
        thumb_img = soup.select_one("#thumb img")
        final_img = post["img"]
        if thumb_img and thumb_img.get("src"):
            final_img = urljoin(BASE_URL, thumb_img.get("src").strip())

        for btn in soup.select("a[data-src]"):
            raw_src = (btn.get("data-src") or "").strip()
            if not raw_src:
                continue
            try:
                embed_url = decode_triple_base64(raw_src)
            except Exception as exc:
                print(f"  [WARN] Decode error: {exc}")
                continue

            if not embed_url.startswith(("http://", "https://")):
                continue

            m3u8_links = extract_m3u8_recursive(embed_url, referer=post["url"])
            for m3u8_url in m3u8_links:
                key = (post["title"], m3u8_url)
                if key not in seen_entries:
                    seen_entries.add(key)
                    live_data.append({
                        "title": post["title"],
                        "img": final_img,
                        "m3u8": m3u8_url,
                    })

    output_path = os.path.join("output", "live_streams.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(live_data, f, indent=2, ensure_ascii=False)

    print(f"Saved {len(live_data)} items to {output_path}")


if __name__ == "__main__":
    main()
