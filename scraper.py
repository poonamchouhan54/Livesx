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
    """
    Distinguish live stream pages ('Live Now!!!', 'Watch Live Streaming', 'Livestream 1/2/3',
    'watch.php', 'sawlive') from replay/VoD pages ('Full Show' with TopHd / Dailymotion / OK Video).
    """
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


def extract_candidate_links_from_post(post_html: str, post_url: str) -> list[str]:
    """
    Extract watch.php / embed / iframe / player links from post HTML, scripts, or hidden textareas.
    """
    found = []
    soup = BeautifulSoup(post_html, "html.parser")

    for tag in soup.find_all(["a", "iframe"]):
        for attr in ("href", "src", "data-src"):
            val = tag.get(attr)
            if val:
                full_url = urljoin(post_url, val.strip())
                if any(k in full_url.lower() for k in ("watch.php", "/embed/", "sawlive", "player")):
                    found.append(full_url)

    raw_matches = re.findall(
        r"""https?://[^\s"'<>()]+(?:watch\.php\?[^\s"'<>()]+|/embed/[^\s"'<>()]+)""",
        post_html,
        flags=re.IGNORECASE,
    )
    for m in raw_matches:
        found.append(m.strip())

    unique = []
    seen = set()
    for u in found:
        if u not in seen:
            seen.add(u)
            unique.append(u)
    return unique


async def sniff_m3u8_from_embed(browser, embed_url: str, referer_url: str, timeout_sec: int = 20):
    """
    Open an embed or watch page in background and capture .m3u8 URL + request headers.
    """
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
            captured.append({
                "url": req_url,
                "referer": headers.get("referer") or referer_url,
                "origin": headers.get("origin") or f"{urlparse(referer_url).scheme}://{urlparse(referer_url).netloc}",
                "user_agent": headers.get("user-agent") or DEFAULT_HEADERS["User-Agent"],
            })

    page.on("request", handle_request)

    try:
        await page.goto(embed_url, referer=referer_url, wait_until="domcontentloaded", timeout=timeout_sec * 1000)

        # Try clicking play/close-ad buttons if present to trigger player loading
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
    """
    Verify that the captured .m3u8 responds with HTTP 200 and contains valid HLS playlist tags.
    """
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
            return False
        body = r.text.strip()
        if "#EXTM3U" in body or "#EXT-X-STREAM-INF" in body or "#EXTINF" in body:
            return True
    except Exception:
        return False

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

    live_posts = []
    for p in posts:
        try:
            p_html = fetch_html(p["url"], referer=BASE_URL)
            if is_post_live(p_html, p["title"]):
                live_posts.append({**p, "html": p_html})
                print(f"[LIVE] {p['title']} -> {p['url']}")
            else:
                print(f"[SKIP/REPLAY] {p['title']}")
        except Exception as e:
            print(f"[WARN] Could not check post {p['url']}: {e}")

    if not live_posts:
        print("[INFO] No live posts detected right now. Exiting without overwriting playlist.")
        return

    playlist_entries = []

    async with async_playwright() as p_pw:
        browser = await p_pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        try:
            for lp in live_posts:
                candidates = extract_candidate_links_from_post(lp["html"], lp["url"])
                print(f"[INFO] {lp['title']} -> {len(candidates)} candidate links")

                picked_stream = None
                for link in candidates:
                    sub_links = [link]
                    try:
                        sub_html = fetch_html(link, referer=lp["url"])
                        nested = extract_candidate_links_from_post(sub_html, link)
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
                        "title": lp["title"],
                        "stream": picked_stream,
                    })
                    print(f"[OK] Selected 1 working stream for: {lp['title']}")
                else:
                    print(f"[MISS] No working .m3u8 found for: {lp['title']}")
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
