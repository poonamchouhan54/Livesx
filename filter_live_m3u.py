import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import requests

# Source playlist URL (combined_events.m3u)
SOURCE_M3U_URL = os.getenv(
    "SOURCE_M3U_URL",
    "https://raw.githubusercontent.com/poonamchouhan54/Livesx/refs/heads/main/combined_events.m3u",
)

# Cloudflare Checker Worker config
CHECKER_WORKER_URL = os.getenv(
    "CHECKER_WORKER_URL",
    "https://checking-recipe-59e3.prtstream.workers.dev/",
)
STREAM_REFERER = os.getenv("STREAM_REFERER", "https://tvope.com/")
STREAM_ORIGIN = os.getenv("STREAM_ORIGIN", "https://tvope.com")

# Output clean playlist file
OUTPUT_FILE = Path(os.getenv("OUTPUT_FILE", "combined_events_clean.m3u"))
MAX_WORKERS = int(os.getenv("MAX_WORKERS", "10"))


def strip_stream_suffix(title: str) -> str:
    """End se s-1, s-2, (s-1), [s-2] etc. hata kar clean channel name banata hai."""
    cleaned = re.sub(r"\s*[\(\[]?\bs-\d+\b[\)\]]?\s*$", "", title, flags=re.IGNORECASE)
    return re.sub(r"\s+", " ", cleaned).strip()


def parse_m3u(m3u_text: str) -> list[dict[str, str]]:
    """M3U text se #EXTINF line aur stream URL ka pair nikalta hai."""
    entries: list[dict[str, str]] = []
    current_extinf: str | None = None

    for raw_line in m3u_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#EXTM3U"):
            continue
        if line.startswith("#EXTINF:"):
            current_extinf = line
        elif not line.startswith("#") and current_extinf:
            parts = current_extinf.split(",", 1)
            meta_part = parts[0]
            raw_title = parts[1].strip() if len(parts) > 1 else "Unknown Channel"
            clean_title = strip_stream_suffix(raw_title)

            entries.append({
                "meta": meta_part,
                "raw_title": raw_title,
                "clean_title": clean_title,
                "url": line,
            })
            current_extinf = None

    return entries


def check_url_live(stream_url: str) -> bool:
    """Cloudflare Worker se check karta hai ki link LIVE hai ya DEAD."""
    base = CHECKER_WORKER_URL.rstrip("/") + "/"
    check_url = (
        f"{base}?url={quote(stream_url, safe='')}"
        f"&ref={quote(STREAM_REFERER, safe=':/')}"
        f"&origin={quote(STREAM_ORIGIN, safe=':/')}"
    )
    try:
        resp = requests.get(check_url, timeout=18)
        if resp.status_code != 200:
            return False
        data = resp.json()
        return bool(data.get("ok") is True and str(data.get("status", "")).upper() == "LIVE")
    except Exception:
        return False


def build_clean_playlist(m3u_text: str) -> tuple[str, int, int]:
    entries = parse_m3u(m3u_text)
    if not entries:
        return "#EXTM3U\n", 0, 0

    live_map: dict[int, bool] = {}
    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
        future_to_idx = {
            executor.submit(check_url_live, item["url"]): idx
            for idx, item in enumerate(entries)
        }
        for future in as_completed(future_to_idx):
            idx = future_to_idx[future]
            try:
                live_map[idx] = future.result()
            except Exception:
                live_map[idx] = False

    seen_titles: set[str] = set()
    out_lines: list[str] = ["#EXTM3U"]
    kept_count = 0

    for idx, item in enumerate(entries):
        if not live_map.get(idx):
            continue

        title_key = item["clean_title"].lower()
        if not title_key or title_key in seen_titles:
            continue

        seen_titles.add(title_key)
        out_lines.append(f"{item['meta']},{item['clean_title']}")
        out_lines.append(item["url"])
        kept_count += 1

    return "\n".join(out_lines) + "\n", len(entries), kept_count


def main() -> None:
    resp = requests.get(SOURCE_M3U_URL, timeout=25)
    resp.raise_for_status()
    clean_m3u, total_entries, kept_count = build_clean_playlist(resp.text)
    OUTPUT_FILE.write_text(clean_m3u, encoding="utf-8")
    print(f"Checked {total_entries} entries -> Saved {kept_count} LIVE channels to {OUTPUT_FILE}")


if __name__ == "__main__":
    main()
