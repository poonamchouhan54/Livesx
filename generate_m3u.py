import html
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

FULL_BASE_URL = "https://livetv.sx"
FULL_LIST_URL = f"{FULL_BASE_URL}/enx/"
MOBILE_BASE_URL = "https://m.livetv.sx"

ROOT_DIR = Path(__file__).resolve().parent
MY_IMG_DIR = ROOT_DIR / "myimg"
OUTPUT_M3U = ROOT_DIR / "live_events.m3u"
CRICKET_OUTPUT_M3U = ROOT_DIR / "cricket_events.m3u"

GROUP_NAME = "✨✦ʟɪᴠᴇ ꜱᴛʀᴇᴀᴍ✦✨"
CRICKET_GROUP_NAME = "✨✦ʟɪᴠᴇ ᴇᴠᴇɴᴛꜱ✦✨"

LIVE_IMG_URL = (
    "https://encrypted-tbn0.gstatic.com/images?"
    "q=tbn:ANd9GcQflWrcis31efacM8R_JLv6YHRC-GND9ctj1vbe184ZQOvOd2V4heknEsuo&s=10"
)
CRICKET_IMG_URL = (
    "https://play-lh.googleusercontent.com/"
    "6UdXS80c2Ro81aF2HRmtppJuu6o1IEC07II7QvwgXzldct4U7EhqykrGCRcF6QtWAalPnjDOYhnTQ9_ckE9W"
)
FALLBACK_IMG_URL = LIVE_IMG_URL

GITHUB_REPO = os.getenv("GITHUB_REPOSITORY", "YOUR_USERNAME/YOUR_REPO")
GITHUB_BRANCH = os.getenv("GITHUB_REF_NAME", "main")

DESKTOP_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
MOBILE_USER_AGENT = (
    "Mozilla/5.0 (Linux; Android 13; Mobile) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"
)

BLOCKED_URL_PATTERNS = (
    "getbanner.php",
    "zone_id=",
    "ads.livetv",
    "googletagmanager.com",
    "google-analytics.com",
    "doubleclick.net",
    "googlesyndication.com",
    "chateor.com",
    "live-tv.top",
    "facebook.com",
    "twitter.com",
    "x.com",
    "t.me/",
    "telegram.me",
    "instagram.com",
    "vk.com",
)


def normalize_url(raw_url: str | None, base_url: str = FULL_BASE_URL) -> str | None:
    if not raw_url:
        return None
    cleaned = raw_url.strip()
    if not cleaned or cleaned.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    if cleaned.startswith("//"):
        return "https:" + cleaned
    if cleaned.startswith(("http://", "https://")):
        return cleaned
    return urljoin(base_url.rstrip("/") + "/", cleaned.lstrip("/"))


def extract_event_id(url: str) -> str | None:
    match = re.search(r"/(?:eventinfo|event)/(\d+)", url)
    return match.group(1) if match else None


def is_blocked_url(url: str) -> bool:
    lowered = url.lower()
    host = (urlparse(url).hostname or "").lower()
    if any(
        domain in host
        for domain in ("youtube.com", "youtu.be", "youtube-nocookie.com")
    ):
        return True
    return any(pattern in lowered for pattern in BLOCKED_URL_PATTERNS)


def is_cricket_event(img_url: str, title: str, comp: str) -> bool:
    icon_name = os.path.basename(urlparse(img_url).path).lower()
    combined = f"{icon_name} {title} {comp}".lower()
    return any(
        kw in combined
        for kw in ("cricket", "odi", "t20", "test", "wbbl", "bbl", "ipl", "psl")
    )


def fetch_html(
    url: str,
    referer: str | None = None,
    user_agent: str = DESKTOP_USER_AGENT,
    timeout: int = 20,
) -> str | None:
    headers = {
        "User-Agent": user_agent,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Referer": referer or f"{FULL_BASE_URL}/",
    }
    try:
        resp = requests.get(url, headers=headers, timeout=timeout, allow_redirects=True)
        if resp.status_code >= 400:
            return None
        resp.encoding = resp.apparent_encoding or "utf-8"
        return resp.text
    except requests.RequestException:
        return None


def find_custom_icon(safe_name: str, base_stem: str) -> str | None:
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


def resolve_icon_url(img_url: str, default_url: str = FALLBACK_IMG_URL) -> str:
    if not img_url:
        return default_url

    parsed_name = os.path.basename(urlparse(img_url).path) or "icon.png"
    safe_name = re.sub(r"[^A-Za-z0-9._-]", "_", parsed_name)
    base_stem = Path(safe_name).stem or "icon"

    custom_url = find_custom_icon(safe_name, base_stem)
    if custom_url:
        return custom_url

    return default_url


def get_live_events_from_full_site(list_html: str) -> list[dict[str, str]]:
    """Full site (livetv.sx/enx/) ke #upcoming se sirf live.gif wale live matches uthata hai."""
    soup = BeautifulSoup(list_html, "html.parser")
    events: list[dict[str, str]] = []
    seen_ids: set[str] = set()

    upcoming_root = soup.select_one("#upcoming") or soup
    live_links = upcoming_root.select("a.live[href*='/eventinfo/'], a.live[href*='/event/']")

    for a in live_links:
        full_href = normalize_url(a.get("href"), base_url=FULL_BASE_URL)
        if not full_href:
            continue

        container = a.find_parent("tr") or a.find_parent("td") or a.parent
        # Strict check: sirf wahi match jo sach mein LIVE ho (live.gif present)
        if not container or container.select_one("img[src*='live.gif']") is None:
            continue

        event_id = extract_event_id(full_href)
        if not event_id or event_id in seen_ids:
            continue

        raw_title = a.get_text(" ", strip=True)
        title = re.sub(r"\s+", " ", html.unescape(raw_title)).strip()
        if not title:
            continue

        seen_ids.add(event_id)

        sport_icon = ""
        comp_text = ""

        icon_tag = container.select_one("img[src*='/img/icons/']") or container.select_one("img[src]")
        if icon_tag:
            src = icon_tag.get("src") or ""
            if "live.gif" not in src.lower():
                sport_icon = normalize_url(src, base_url=FULL_BASE_URL) or ""

        evdesc = container.select_one("span.evdesc")
        if evdesc:
            comp_text = re.sub(r"\s+", " ", html.unescape(evdesc.get_text(" ", strip=True))).strip()

        mobile_event_url = f"{MOBILE_BASE_URL}/enx/event/{event_id}/"

        events.append({
            "event_id": event_id,
            "title": title,
            "comp": comp_text,
            "href": mobile_event_url,
            "full_href": full_href,
            "img": sport_icon,
        })

    return events


def get_event_embeds(event: dict[str, str]) -> list[str]:
    """Mobile event page se sp-sources embed href links uthata hai."""
    event_url = event["href"]
    event_html = fetch_html(
        event_url,
        referer=f"{MOBILE_BASE_URL}/enx/",
        user_agent=MOBILE_USER_AGENT,
        timeout=15,
    )
    if not event_html:
        return []

    soup = BeautifulSoup(event_html, "html.parser")
    anchors = soup.select("ul.sp-sources li.sp-source a.sp-source__link[href]")
    if not anchors:
        anchors = soup.select("a.sp-source__link[href]")

    valid_embeds: list[str] = []
    for a in anchors:
        embed_url = normalize_url(a.get("href"), base_url=event_url)
        if not embed_url:
            continue
        if is_blocked_url(embed_url):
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
    list_html = fetch_html(
        FULL_LIST_URL,
        referer=f"{FULL_BASE_URL}/",
        user_agent=DESKTOP_USER_AGENT,
        timeout=25,
    )
    if not list_html:
        raise RuntimeError("Failed to fetch full broadcast list page.")

    live_events = get_live_events_from_full_site(list_html)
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

    main_items: list[tuple[dict[str, str], list[str], str]] = []
    cricket_items: list[tuple[dict[str, str], list[str], str]] = []

    for idx, event in enumerate(live_events):
        embeds = results_by_index.get(idx, [])
        if not embeds:
            continue

        is_cricket = is_cricket_event(
            event.get("img", ""),
            event.get("title", ""),
            event.get("comp", ""),
        )
        default_logo = CRICKET_IMG_URL if is_cricket else LIVE_IMG_URL
        final_logo = resolve_icon_url(event.get("img", ""), default_url=default_logo)
        entry = (event, embeds, final_logo)

        if is_cricket:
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
