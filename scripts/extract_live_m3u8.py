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


def pick_clean_image(img_el) -> str:
    if not img_el:
        return ""
    for attr in ("data-src", "data-lazy-src", "data-original", "src"):
        val = (img_el.get(attr) or "").strip()
        if val and not val.startswith("data:"):
            return urljoin(BASE_URL, val)
    return ""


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
        img_url = pick_clean_image(item.select_one(".thumb img"))

        posts.append({"title": title, "url": post_url, "img": img_url})

    return posts


def attach_m3u8_listeners(target_page, found_m3u8: set) -> None:
    def on_request(req):
        if ".m3u8" in req.url.lower():
            found_m3u8.add(req.url.strip())

    def on_response(res):
        if ".m3u8" in res.url.lower():
            found_m3u8.add(res.url.strip())

    target_page.on("request", on_request)
    target_page.on("response", on_response)


def inspect_target_page(target_page, found_m3u8: set) -> None:
    try:
        target_page.wait_for_timeout(8000)
        for selector in ["button", ".jw-icon-display", ".vjs-big-play-button", "video"]:
            try:
                loc = target_page.locator(selector).first
                if loc.is_visible(timeout=500):
                    loc.click(timeout=1000, force=True)
            except Exception:
                pass
        target_page.wait_for_timeout(5000)

        for frame in target_page.frames:
            try:
                html = frame.content()
                for match in M3U8_REGEX.findall(html):
                    found_m3u8.add(match.replace("\\/", "/").strip())
            except Exception:
                pass
    except Exception as exc:
        print(f"      [Inspect WARN] {exc}")


def extract_from_post_clicks(browser, post: dict, final_img: str) -> list[dict]:
    results = []
    context = browser.new_context(user_agent=USER_AGENT)
    page = context.new_page()

    try:
        page.goto(post["url"], wait_until="domcontentloaded", timeout=25000)
        btn_count = page.locator("a[data-src]").count()
        print(f"  [Buttons found] {btn_count}")

        for idx in range(btn_count):
            found_m3u8 = set()
            btn = page.locator("a[data-src]").nth(idx)
            label = (btn.inner_text() or f"Stream {idx + 1}").strip()

            popup = None
            try:
                with context.expect_page(timeout=8000) as popup_info:
                    btn.scroll_into_view_if_needed()
                    btn.click(force=True)
                popup = popup_info.value
                attach_m3u8_listeners(popup, found_m3u8)
                popup.wait_for_load_state("domcontentloaded", timeout=15000)
                inspect_target_page(popup, found_m3u8)
                print(f"    [{label}] popup -> {popup.url} | m3u8={len(found_m3u8)}")
            except Exception:
                attach_m3u8_listeners(page, found_m3u8)
                inspect_target_page(page, found_m3u8)
                print(f"    [{label}] same-page -> {page.url} | m3u8={len(found_m3u8)}")
            finally:
                if popup and not popup.is_closed():
                    try:
                        popup.close()
                    except Exception:
                        pass

            for m3u8_url in sorted(found_m3u8):
                results.append({
                    "title": post["title"],
                    "label": label,
                    "img": final_img,
                    "m3u8": m3u8_url,
                })

    except Exception as exc:
        print(f"  [Post Click WARN] {post['url']}: {exc}")
    finally:
        context.close()

    return results


def build_m3u_content(items: list[dict]) -> str:
    lines = ["#EXTM3U"]
    for idx, item in enumerate(items, start=1):
        safe_title = item["title"].replace(",", " ")
        safe_label = item["label"].replace(",", " ")
        logo = item["img"].replace('"', "")
        display_name = f"{safe_title} [{safe_label}]"
        lines.append(
            f'#EXTINF:-1 tvg-id="wrestling-{idx}" tvg-logo="{logo}" group-title="WatchWrestling Live",{display_name}'
        )
        lines.append(item["m3u8"])
    return "\n".join(lines) + "\n"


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
            final_img = pick_clean_image(soup.select_one("#thumb img")) or post["img"]

            items = extract_from_post_clicks(browser, post, final_img)
            for item in items:
                key = (item["title"], item["m3u8"])
                if key not in seen_entries:
                    seen_entries.add(key)
                    live_data.append(item)

        browser.close()

    output_path = os.path.join("output", "live_streams.m3u")
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(build_m3u_content(live_data))

    print(f"Saved {len(live_data)} items to {output_path}")


if __name__ == "__main__":
    main()
