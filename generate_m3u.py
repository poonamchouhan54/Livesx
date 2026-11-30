import html
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://m.livetv.sx"
LIST_URL = f"{BASE_URL}/enx/"
ROOT_DIR = Path(__file__).resolve().parent
MY_IMG_DIR = ROOT_DIR / "myimg"
OUTPUT_M3U = ROOT_DIR / "live_events.m3u"
CRICKET_OUTPUT_M3U = ROOT_DIR / "cricket_events.m3u"

GROUP_NAME = "✨✦ʟɪᴠᴇ ꜱᴛʀᴇᴀᴍ✦✨"
CRICKET_GROUP_NAME = "✨✦ʟɪᴠᴇ ᴇᴠᴇɴᴛꜱ✦✨"

CRICKET_SPORT_ID = "41"

FALLBACK_IMG_URL = (
    "https://img.magnific.com/free-vector/"
    "webinar-live-stream-broadcast-label-design_1017-59935.jpg"
)

# GitHub Actions mein GITHUB_REPOSITORY automatically set hota hai,
# local par chalate waqt yahan "username/repo" likh sakte hain.
GITHUB_REPO = os.getenv("GITHUB_REPOSITORY", "YOUR_USERNAME/YOUR_REPO")
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")

USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)

DEFAULT_HEADERS = {
    "User-Agent": USER_AGENT,
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": f"{BASE_URL}/",
}


def normalize_url(raw_url: str | None, base_url: str = BASE_URL) -> str | None:
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned:
        return None
    if cleaned.startswith("//"):
        return "https:" + cleaned
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return urljoin(base_url.rstrip("/") + "/", cleaned.lstrip("/"))


def is_youtube_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    return any(
        domain in host
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    )


def is_cricket_event(sport_id: str, title: str, comp: str) -> bool:
    """data-sport='41' ya competition/title ke basis par cricket detect karta hai."""
    if sport_id.strip() == CRICKET_SPORT_ID:
        return True
    combined = f"{title} {comp}".lower()
    return any(
        kw in combined
        for kw in ("cricket", "odi", "t20", "test", "wbbl", "bbl", "ipl", "psl")
    )


def fetch_html(url: str, referer: str | None = None, timeout: int = 20) -> str | None:
    headers = dict(DEFAULT_HEADERS)
    if referer:
        headers["Referer"] = referer
    try:
        resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        if resp.status_code >= 400:
            return None
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text
    except requests.RequestException:
        return None


def find_custom_icon(safe_name: str, base_stem: str) -> str | None:
    """myimg/ folder mein usi naam ki file check karta hai; mile toh raw URL return karta hai."""
    if not MY_IMG_DIR.exists() or not MY_IMG_DIR.is_dir():
        return None

    exact_path = MY_IMG_DIR / safe_name
    if exact_path.is_file():
        return f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/myimg/{safe_name}"

    for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
        candidate = MY_IMG_DIR / f"{base_stem}{ext}"
        if candidate.is_file():
            return f"https://raw.githubusercontent.com/{GITHUB_REPO}/{GITHUB_BRANCH}/myimg/{candidate.name}"

    return None


def resolve_icon_url(img_url: str) -> str:
    """Pehle myimg/ check karta hai, nahi mile toh fallback URL return karta hai."""
    if not img_url:
        return FALLBACK_IMG_URL

    parsed_name = os.path.basename(urlparse(img_url).path) or "icon.png"
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", parsed_name)
    base_stem = Path(safe_name).stem or "icon"

    custom_url = find_custom_icon(safe_name, base_stem)
    if custom_url:
        return custom_url

    return FALLBACK_IMG_URL


def get_live_events(list_html: str) -> list[dict[str, str]]:
    soup = BeautifulSoup(list_html, "html.parser")
    events: list[dict[str, str]] = []
    seen_hrefs: set[str] = set()

    # Naya mobile layout: ul.m-match-list li.m-match--live
    match_items = soup.select("ul.m-match-list li.m-match--live")
    if not match_items:
        # Purana fallback agar kabhi purana layout aaye
        match_items = soup.select("ul#broadcasts li[data-search-item]")

    for li in match_items:
        # Naye layout mein class 'm-match--live' ya 'span.m-badge-live' hota hai
        classes = li.get("class") or []
        is_live = (
            "m-match--live" in classes
            or li.select_one("span.m-badge-live") is not None
            or li.select_one("span.live") is not None
        )
        if not is_live:
            continue

        link_tag = li.select_one("a.m-match__link[href]") or li.select_one("div.title a[href]")
        if not link_tag:
            continue

        title_el = (
            li.select_one("span.m-match__title .m-marquee__text")
            or li.select_one("span.m-match__title")
            or li.select_one("div.title")
        )
        comp_el = (
            li.select_one("span.m-match__comp .m-marquee__text")
            or li.select_one("span.m-match__comp")
        )

        raw_title = title_el.get_text(" ", strip=True) if title_el else ""
        comp_text = comp_el.get_text(" ", strip=True) if comp_el else ""
        title = re.sub(r"\s+", " ", html.unescape(raw_title)).strip()
        comp = re.sub(r"\s+", " ", html.unescape(comp_text)).strip()
        sport_id = (li.get("data-sport") or "").strip()

        href = normalize_url(link_tag.get("href"))
        if not title or not href or href in seen_hrefs:
            continue
        seen_hrefs.add(href)

        # Naye layout mein row img nahi hai, isliye seedha FALLBACK_IMG_URL
        img_tag = li.select_one("div.logo img[src]")
        raw_img = normalize_url(img_tag.get("src")) if img_tag else None
        img = raw_img or FALLBACK_IMG_URL

        events.append({
            "title": title,
            "comp": comp,
            "sport_id": sport_id,
            "href": href,
            "img": img,
        })

    return events


def get_event_embeds(event: dict[str, str]) -> list[str]:
    event_html = fetch_html(event["href"], referer=LIST_URL, timeout=15)
    if not event_html:
        return []

    soup = BeautifulSoup(event_html, "html.parser")
    selectors = [
        "ul.sp-sources li.sp-source a.sp-source__link[href]",
        "a.sp-source__link[href]",
        "[data-stream][data-stream]",
        "[data-src]",
        "iframe[src]",
    ]

    valid_embeds: list[str] = []
    for selector in selectors:
        for el in soup.select(selector):
            raw_link = (
                el.get("href")
                or el.get("data-stream")
                or el.get("data-src")
                or el.get("src")
            )
            embed_url = normalize_url(raw_link, base_url=event["href"])
            if not embed_url:
                continue
            if is_youtube_url(embed_url):
                continue
            if embed_url not in valid_embeds:
                valid_embeds.append(embed_url)

    return valid_embeds


def render_m3u(
    items: list[tuple[dict[str, str], list[str], str]],
    group_name: str,
) -> str:
    m3u_lines = ["#EXTM3U"]
    group_attr = f' group-title="{group_name}"'

    for event, embeds, final_logo in items:
        if not embeds:
            continue

        clean_logo = final_logo.replace('"', "")
        logo_attr = f' tvg-logo="{clean_logo}"' if clean_logo else ""

        for stream_num, embed_url in enumerate(embeds, start=1):
            channel_title = f"{event['title']} s-{stream_num}"
            m3u_lines.append(f"#EXTINF:-1{logo_attr}{group_attr},{channel_title}")
            m3u_lines.append(embed_url)

    return "\n".join(m3u_lines) + "\n"


def build_m3us() -> tuple[str, str]:
    list_html = fetch_html(LIST_URL, referer=f"{BASE_URL}/", timeout=25)
    if not list_html:
        raise RuntimeError("Failed to fetch main broadcast list page.")

    live_events = get_live_events(list_html)
    results_by_index: dict[int, list[str]] = {}

    with ThreadPoolExecutor(max_workers=10) as executor:
        future_to_idx = {
            executor.submit(get_event_embeds, event): idx
            for idx, event in enumerate(live_events)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            try:
                results_by_index[idx] = future.result()
            except Exception:
                results_by_index[idx] = []

    unique_imgs = {
        ev["img"] for idx, ev in enumerate(live_events)
        if results_by_index.get(idx)
    }
    logo_map: dict[str, str] = {}
    for src_img in unique_imgs:
        logo_map[src_img] = resolve_icon_url(src_img)

    main_items: list[tuple[dict[str, str], list[str], str]] = []
    cricket_items: list[tuple[dict[str, str], list[str], str]] = []

    for idx, event in enumerate(live_events):
        embeds = results_by_index.get(idx, [])
        if not embeds:
            continue

        final_logo = logo_map.get(event["img"], FALLBACK_IMG_URL)
        entry = (event, embeds, final_logo)

        if is_cricket_event(event.get("sport_id", ""), event.get("title", ""), event.get("comp", "")):
            cricket_items.append(entry)
        else:
            main_items.append(entry)

    main_m3u = render_m3u(main_items, GROUP_NAME)
    cricket_m3u = render_m3u(cricket_items, CRICKET_GROUP_NAME)
    return main_m3u, cricket_m3u


def main() -> None:
    main_m3u, cricket_m3u = build_m3us()
    OUTPUT_M3U.write_text(main_m3u, encoding="utf-8")
    CRICKET_OUTPUT_M3U.write_text(cricket_m3u, encoding="utf-8")
    print(f"Saved main M3U playlist to {OUTPUT_M3U}")
    print(f"Saved cricket M3U playlist to {CRICKET_OUTPUT_M3U}")


if __name__ == "__main__":
    main()
