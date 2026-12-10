import base64
import json
import os
import re
from urllib.parse import urljoin
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

BASE_URL = "https://watchwrestling.re/"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0.0.0 Safari/537.36"
)
M3U8_REGEX = re.compile(r"""https?://[^\s"'<>\\]+\.m3u8[^\s"'<>\\]*""", re.IGNORECASE)


def decode_triple_base64(value: str) -> str:
    data = value.strip()
    for _ in range(3):
        padded = data + "=" * ((4 - len(data) % 4) % 4)
        data = base64.b64decode(padded).decode("utf-8", errors="ignore").strip()
    return data


def fetch_html(url: str, referer: str = BASE_URL) -> str:
    resp = requests.get(
        url,
        headers={"User-Agent": USER_AGENT, "Referer": referer},
        timeout=20,
    )
    resp.raise_for_status()
    return resp.text


def is_live_post(post_html: str) -> bool:
    lower = post_html.lower()
    return ("live stream source" in lower) and ("data-src=" in lower)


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


def sniff_m3u8_with_browser(browser, embed_url: str, post_url: str) -> list[str]:
    """Asli Chromium browser mein embed kholkar network traffic aur DOM se .m3u8 pakadta hai."""
    found_m3u8 = set()
    context = browser.new_context(
        user_agent=USER_AGENT,
        extra_http_headers={"Referer": post_url},
    )
    page = context.new_page()

    # Har network request aur response mein .m3u8 monitor karein
    def on_request(req):
        if ".m3u8" in req.url.lower():
            found_m3u8.add(req.url)

    def on_response(res):
        if ".m3u8" in res.url.lower():
            found_m3u8.add(res.url)

    page.on("request", on_request)
    page.on("response", on_response)

    try:
        page.goto(embed_url, referer=post_url, wait_until="domcontentloaded", timeout=25000)
        # JS redirects aur player load hone ke liye wait
        page.wait_for_timeout(8000)

        # Agar koi play button / overlay ho to click try karein
        for selector in ["button", ".jw-icon-display", ".vjs-big-play-button", "video"]:
            try:
                loc = page.locator(selector).first
                if loc.is_visible(timeout=500):
                    loc.click(timeout=1000, force=True)
            except Exception:
                pass

        page.wait_for_timeout(5000)

        # Main page aur sabhi frames ke HTML mein bhi .m3u8 regex check karein
        for frame in page.frames:
            try:
                html = frame.content()
                for match in M3U8_REGEX.findall(html):
                    found_m3u8.add(match.replace("\\/", "/").strip())
            except Exception:
                pass

        print(f"    [Browser] {embed_url} -> final: {page.url} | m3u8 count: {len(found_m3u8)}")
    except Exception as exc:
        print(f"    [Browser WARN] {embed_url}: {exc}")
    finally:
        context.close()

    return sorted(found_m3u8)


def main() -> None:
    os.makedirs("output", exist_ok=True)
    home_html = fetch_html(BASE_URL, referer=BASE_URL)
    posts = get_homepage_posts(home_html)
    print(f"Total homepage posts: {len(posts)}")

    live_data = []
    seen_entries = set()

    with sync_playwright() as p:
        browser = p.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )

        for post in posts:
            try:
                post_html = fetch_html(post["url"], referer=BASE_URL)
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

            seen_embeds = set()
            for btn in soup.select("a[data-src]"):
                raw_src = (btn.get("data-src") or "").strip()
                if not raw_src:
                    continue
                try:
                    embed_url = decode_triple_base64(raw_src)
                except Exception:
                    continue

                if not embed_url.startswith(("http://", "https://")) or embed_url in seen_embeds:
                    continue
                seen_embeds.add(embed_url)

                m3u8_links = sniff_m3u8_with_browser(browser, embed_url, post["url"])
                for m3u8_url in m3u8_links:
                    key = (post["title"], m3u8_url)
                    if key not in seen_entries:
                        seen_entries.add(key)
                        live_data.append({
                            "title": post["title"],
                            "img": final_img,
                            "m3u8": m3u8_url,
                        })

        browser.close()

    output_path = os.path.join("output", "live_streams.json")
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(live_data, f, indent=2, ensure_ascii=False)

    print(f"Saved {len(live_data)} items to {output_path}")


if __name__ == "__main__":
    main()
