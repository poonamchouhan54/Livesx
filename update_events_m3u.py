import re
import urllib.request

CRICKET_M3U_URL = "https://raw.githubusercontent.com/poonamchouhan54/Livesx/main/cricket_events.m3u"
LIVE_M3U_URL = "https://raw.githubusercontent.com/poonamchouhan54/Livesx/refs/heads/main/live_events.m3u"
WORKER_BASE = "https://prtstream-sports-channel.poonamchouhan076.workers.dev/?"
TARGET_GROUP = "✨✦ʟɪᴠᴇ ᴇᴠᴇɴᴛꜱ✦✨"
OUTPUT_FILE = "combined_events.m3u"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}


def fetch_text(url, referer=None):
    clean_url = "https:" + url if url.startswith("//") else url
    req_headers = dict(HEADERS)
    if referer:
        req_headers["Referer"] = referer

    req = urllib.request.Request(clean_url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=15) as resp:
        html = resp.read().decode("utf-8", errors="ignore")
        final_url = resp.geturl()
    return html, final_url


def extract_redir_link(html):
    match = re.search(
        r'(?:https?:)?//[^"\'\s<>]*?/redir/c\.php\?[^"\'\s<>]+',
        html,
        re.IGNORECASE,
    )
    return match.group(0) if match else None


def extract_live_id(final_url):
    match = re.search(r"/live/([^/?#]+)", final_url, re.IGNORECASE)
    return match.group(1) if match else None


def set_group_title(extinf_line, group_name):
    if re.search(r'group-title="[^"]*"', extinf_line, re.IGNORECASE):
        return re.sub(
            r'group-title="[^"]*"',
            f'group-title="{group_name}"',
            extinf_line,
            flags=re.IGNORECASE,
        )
    if "," in extinf_line:
        left, right = extinf_line.split(",", 1)
        return f'{left} group-title="{group_name}",{right}'
    return f'{extinf_line} group-title="{group_name}"'


def parse_entries(m3u_text):
    entries = []
    current_extinf = None
    for raw in m3u_text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#EXTM3U"):
            continue
        if line.startswith("#EXTINF"):
            current_extinf = line
        elif not line.startswith("#"):
            entries.append(
                (
                    current_extinf or f'#EXTINF:-1 group-title="{TARGET_GROUP}",Event',
                    line,
                )
            )
            current_extinf = None
    return entries


def resolve_worker_url(stream_url):
    try:
        page_html, _ = fetch_text(stream_url)
        redir_link = extract_redir_link(page_html)
        if not redir_link:
            return stream_url

        _, final_url = fetch_text(redir_link, referer=stream_url)
        live_id = extract_live_id(final_url)
        if not live_id:
            return stream_url

        return f"{WORKER_BASE}{live_id}/index.m3u8"
    except Exception:
        return stream_url


def process_playlist(m3u_url):
    m3u_text, _ = fetch_text(m3u_url)
    entries = parse_entries(m3u_text)
    blocks = []
    for extinf, url in entries:
        updated_extinf = set_group_title(extinf, TARGET_GROUP)
        resolved_url = resolve_worker_url(url)
        blocks.append(f"{updated_extinf}\n{resolved_url}")
    return blocks


def main():
    cricket_blocks = process_playlist(CRICKET_M3U_URL)
    live_blocks = process_playlist(LIVE_M3U_URL)

    all_blocks = cricket_blocks + live_blocks
    output = "#EXTM3U\n" + "\n".join(all_blocks) + ("\n" if all_blocks else "")

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        f.write(output)


if __name__ == "__main__":
    main()
