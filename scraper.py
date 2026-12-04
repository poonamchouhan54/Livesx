import re
import asyncio
from datetime import datetime
from urllib.parse import urljoin, urlparse
from bs4 import BeautifulSoup
import requests
from playwright.async_api import async_playwright

BASE_URL = "https://watchwrestling.ae/"
OUTPUT_M3U = "wrestling_live.m3u"

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
    )
}


def fetch_html(url: str, referer: str | None = None) -> str:
    headers = dict(DEFAULT_HEADERS)
    if referer:
        headers["Referer"] = referer
    resp = requests.get(url, headers=headers, timeout=20)
    resp.raise_for_status()
    return resp.text


def is_post_live(html: str, title: str = "") -> bool:
    soup = BeautifulSoup(html, "html.parser")
    text_lower = soup.get_text(" ", strip=True).lower()
    html_lower = html.lower()

    has_live_ui = (
        "live now" in text_lower
        or "watch live streaming" in text_lower
        or "livestream 1" in text_lower
        or "watch.php" in html_lower
        or "sawlive" in html_lower
    )

    is_replay_only = (
        "full show" in text_lower
        and any(h in text_lower for h in ("tophd", "dailymotion", "ok video"))
        and not has_live_ui
    )

    if is_replay_only:
        return False

    if has_live_ui:
        return True

    countdown = soup.select_one("#demo-countdown[data-total]")
    if countdown and countdown.has_attr("data-total"):
        raw_dt = countdown["data-total"].strip()
        for fmt in ("%B %d %Y %H:%M:%S", "%b %d %Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                target_dt = datetime.strptime(raw_dt, fmt)
                if datetime.now() >= target_dt:
                    return True
                break
            except ValueError:
                continue

    return False


def extract_stream_links_from_html(html: str, page_url: str) -> list[str]:
    found = []
    soup = BeautifulSoup(html, "html.parser")

    for tag in soup.find_all(["a", "iframe", "source"]):
        for attr in ("href", "src", "data-src"):
            val = tag.get(attr)
            if val:
                full_url = urljoin(page_url, val.strip())
                low = full_url.lower()
                if any(k in low for k in ("watch.php", "/embed/", "sawlive", "afiyukent", ".m3u8")):
                    found.append(full_url)

    # Match URLs inside raw HTML, escaped slashes, or textareas
    unescaped = html.replace("\\/", "/")
    raw_matches = re.findall(
        r"""https?://[^\s"'<>\\()]+(?:watch\.php[^\s"'<>\\()]*|/embed/[^\s"'<>\\()]*|\.m3u8[^\s"'<>\\()]*)""",
        unescaped,
        flags=re.IGNORECASE,
    )
    for m in raw_matches:
        found.append(m.strip().rstrip("&quot;"))

    unique = []
    seen = set()
    for u in found:
        if u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


async def render_post_and_get_links(browser, post_url: str) -> tuple[bool, list[str]]:
    """
    Load post page in headless browser so JS-injected #displayContent / buttons appear.
    """
    context = await browser.new_context(
        user_agent=DEFAULT_HEADERS["User-Agent"],
        ignore_https_errors=True,
    )
    page = await context.new_page()
    links = []
    live_flag = False
    try:
        await page.goto(post_url, referer=BASE_URL, wait_until="networkidle", timeout=25000)
    except Exception:
        try:
            await page.goto(post_url, referer=BASE_URL, wait_until="domcontentloaded", timeout=25000)
            await page.wait_for_timeout(3000)
        except Exception as e:
            print(f"[WARN] Post page load failed {post_url}: {e}")
            await context.close()
            return False, []

    try:
        rendered_html = await page.content()
        live_flag = is_post_live(rendered_html, post_url)
        links = extract_stream_links_from_html(rendered_html, post_url)
    finally:
        await context.close()

    return live_flag, links


async def sniff_m3u8_from_embed(browser, embed_url: str, referer_url: str, timeout_sec: int = 20):
    context = await browser.new_context(
        user_agent=DEFAULT_HEADERS["User-Agent"],
        ignore_https_errors=True,
    )
    page = await context.new_page()
    captured = []

    async def handle_request(route_or_req):
        req = route_or_req.request if hasattr(route_or_req, "request") else route_or_req
        req_url = req.url
        if ".m3u8" in req_url.lower():
            headers = req.headers
            item = {
                "url": req_url,
                "referer": headers.get("referer") or referer_url,
                "origin": headers.get("origin") or f"{urlparse(referer_url).scheme}://{urlparse(referer_url).netloc}",
                "user_agent": headers.get("user-agent") or DEFAULT_HEADERS["User-Agent"],
            }
            captured.append(item)
            print(f"[SNIFFED] {req_url} | Referer={item['referer']}")

    page.on("request", handle_request)

    try:
        await page.goto(embed_url, referer=referer_url, wait_until="domcontentloaded", timeout=timeout_sec * 1000)

        for selector in ("button", ".jw-icon-display", ".vjs-big-play-button", "video"):
            try:
                loc = page.locator(selector).first
                if await loc.count() > 0 and await loc.is_visible():
                    await loc.click(timeout=1500)
                    break
            except Exception:
                pass

        for _ in range(10):
            if captured:
                break
            await page.wait_for_timeout(1500)

        if not captured:
            for frame in page.frames:
                if ".m3u8" in frame.url.lower():
                    captured.append({
                        "url": frame.url,
                        "referer": embed_url,
                        "origin": f"{urlparse(embed_url).scheme}://{urlparse(embed_url).netloc}",
                        "user_agent": DEFAULT_HEADERS["User-Agent"],
                    })
                    break
    except Exception as e:
        print(f"[WARN] Failed loading embed {embed_url}: {e}")
    finally:
        await context.close()

    return captured[0] if captured else None


def verify_m3u8_stream(stream_info: dict) -> bool:
    if not stream_info or not stream_info.get("url"):
        return False

    headers = {
        "User-Agent": stream_info.get("user_agent") or DEFAULT_HEADERS["User-Agent"],
        "Referer": stream_info.get("referer") or BASE_URL,
    }
    if stream_info.get("origin"):
        headers["Origin"] = stream_info["origin"]

    try:
        r = requests.get(stream_info["url"], headers=headers, timeout=12)
        if r.status_code != 200:
            print(f"[VERIFY_FAIL] HTTP {r.status_code} for {stream_info['url']}")
            return False
        body = r.text.strip()
        if "#EXTM3U" in body or "#EXT-X-STREAM-INF" in body or "#EXTINF" in body:
            return True
        print(f"[VERIFY_FAIL] Non-HLS body for {stream_info['url']}: {body[:120]}")
    except Exception as e:
        print(f"[VERIFY_ERR] {e}")

    return False


def parse_homepage_posts(home_html: str) -> list[dict]:
    soup = BeautifulSoup(home_html, "html.parser")
    posts = []
    seen_urls = set()

    for item in soup.select(".loop-content .item"):
        a_tag = item.select_one("h2.entry-title a") or item.select_one("a.clip-link")
        if not a_tag or not a_tag.has_attr("href"):
            continue
        href = urljoin(BASE_URL, a_tag["href"].strip())
        if href in seen_urls:
            continue
        seen_urls.add(href)
        title = (a_tag.get("title") or a_tag.get("data-original-title") or a_tag.get_text(" ", strip=True)).strip()
        posts.append({"title": title, "url": href})

    return posts


async def main():
    print("[1] Fetching homepage...")
    home_html = fetch_html(BASE_URL)
    posts = parse_homepage_posts(home_html)
    print(f"[INFO] Found {len(posts)} posts on homepage.")

    # Quick pre-filter with requests HTML, then confirm & extract rendered links in Playwright
    candidate_posts = []
    for p in posts:
        try:
            p_html = fetch_html(p["url"], referer=BASE_URL)
            if is_post_live(p_html, p["title"]):
                candidate_posts.append(p)
            else:
                print(f"[SKIP/REPLAY] {p['title']}")
        except Exception as e:
            print(f"[WARN] Could not check post {p['url']}: {e}")

    if not candidate_posts:
        print("[INFO] No live posts detected right now. Exiting without overwriting playlist.")
        return

    playlist_entries = []

    async with async_playwright() as p_pw:
        browser = await p_pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            for cp in candidate_posts:
                is_live, links = await render_post_and_get_links(browser, cp["url"])
                print(f"[POST] {cp['title']} | live={is_live} | links={len(links)}")
                for lk in links:
                    print(f"  [CANDIDATE] {lk}")

                picked_stream = None
                for link in links:
                    sub_links = [link]
                    try:
                        sub_html = fetch_html(link, referer=cp["url"])
                        nested = extract_stream_links_from_html(sub_html, link)
                        if nested:
                            sub_links = nested + [link]
                    except Exception:
                        pass

                    for target in sub_links:
                        info = await sniff_m3u8_from_embed(browser, target, referer_url=link)
                        if info and verify_m3u8_stream(info):
                            picked_stream = info
                            break

                    if picked_stream:
                        break

                if picked_stream:
                    playlist_entries.append({
                        "title": cp["title"],
                        "stream": picked_stream,
                    })
                    print(f"[OK] Selected 1 working stream for: {cp['title']}")
                else:
                    print(f"[MISS] No working .m3u8 found for: {cp['title']}")
        finally:
            await browser.close()

    if not playlist_entries:
        print("[INFO] No working streams found to write.")
        return

    lines = ["#EXTM3U"]
    for idx, entry in enumerate(playlist_entries, start=1):
        s = entry["stream"]
        clean_title = re.sub(r"\s+", " ", entry["title"]).strip()
        lines.append(f'#EXTINF:-1 tvg-id="wrestling_{idx}" group-title="Wrestling Live",{clean_title}')
        lines.append(f'#EXTVLCOPT:http-referrer={s["referer"]}')
        lines.append(f'#EXTVLCOPT:http-user-agent={s["user_agent"]}')
        lines.append(s["url"])

    with open(OUTPUT_M3U, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")

    print(f"[DONE] Wrote {len(playlist_entries)} channel(s) to {OUTPUT_M3U}")


if __name__ == "__main__":
    asyncio.run(main())
