import io
import os
import re
import urllib.parse
import requests
from PIL import Image, ImageDraw, ImageFont

M3U_URL = "https://raw.githubusercontent.com/poonamchouhan54/Livesx/main/combined_events.m3u"
OUTPUT_M3U = "combined_events.m3u"
LOGO_DIR = "logos"

RAW_BASE = os.environ.get(
    "RAW_LOGO_BASE",
    "https://raw.githubusercontent.com/poonamchouhan54/Livesx/main/logos",
)

COUNTRY_TO_ISO = {
    "india": "in", "ind": "in",
    "sri lanka": "lk", "srilanka": "lk", "sl": "lk",
    "australia": "au", "aus": "au",
    "england": "gb", "eng": "gb",
    "pakistan": "pk", "pak": "pk",
    "new zealand": "nz", "nz": "nz",
    "south africa": "za", "sa": "za",
    "bangladesh": "bd", "ban": "bd",
    "afghanistan": "af", "afg": "af",
    "zimbabwe": "zw", "zim": "zw",
    "ireland": "ie", "ire": "ie",
    "west indies": "jm", "wi": "jm",
    "nepal": "np", "uae": "ae", "oman": "om", "scotland": "gb",
    "netherlands": "nl", "namibia": "na",
}

def extract_teams(title: str):
    cleaned = re.sub(r"\[[^\]]*\]|\([^\)]*\)", " ", title)
    cleaned = re.sub(r"\b(live|hd|fhd|4k|t20|odi|test|match|stream|cricket)\b", " ", cleaned, flags=re.I)
    m = re.search(r"([a-zA-Z .'-]{2,25}?)\s+(?:vs?\.?|v|@|-|–|—)\s+([a-zA-Z .'-]{2,25})(?:\s|$|:|\|)", cleaned, flags=re.I)
    if not m:
        return None
    t1 = re.sub(r"\s+", " ", m.group(1)).strip().lower()
    t2 = re.sub(r"\s+", " ", m.group(2)).strip().lower()
    return t1, t2

def to_iso(team: str):
    if team in COUNTRY_TO_ISO:
        return COUNTRY_TO_ISO[team]
    parts = team.split()
    for size in (2, 1):
        if len(parts) >= size:
            key = " ".join(parts[-size:])
            if key in COUNTRY_TO_ISO:
                return COUNTRY_TO_ISO[key]
    return None

def fetch_flag(iso: str) -> Image.Image:
    url = f"https://flagcdn.com/w640/{iso}.png"
    r = requests.get(url, timeout=20)
    r.raise_for_status()
    return Image.open(io.BytesIO(r.content)).convert("RGBA")

def fit_half(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
    scale = max(target_w / img.width, target_h / img.height)
    nw, nh = int(img.width * scale), int(img.height * scale)
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    left = (nw - target_w) // 2
    top = (nh - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))

def build_vs_logo(iso1: str, iso2: str, out_file: str, size: int = 512):
    f1 = fetch_flag(iso1)
    f2 = fetch_flag(iso2)

    canvas = Image.new("RGBA", (size, size), (11, 12, 16, 255))
    half_w = size // 2
    canvas.paste(fit_half(f1, half_w, size), (0, 0))
    canvas.paste(fit_half(f2, size - half_w, size), (half_w, 0))

    draw = ImageDraw.Draw(canvas)
    cx, cy = size // 2, size // 2
    draw.line([(cx, 0), (cx, size)], fill=(255, 255, 255, 220), width=max(3, size // 140))

    r = max(28, size // 11)
    draw.ellipse(
        (cx - r, cy - r, cx + r, cy + r),
        fill=(11, 12, 16, 255),
        outline=(255, 204, 0, 255),
        width=max(3, size // 150),
    )
    font = ImageFont.load_default()
    bbox = draw.textbbox((0, 0), "VS", font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    draw.text((cx - tw / 2, cy - th / 2), "VS", fill=(255, 255, 255, 255), font=font)

    os.makedirs(os.path.dirname(out_file), exist_ok=True)
    canvas.save(out_file)

def main():
    resp = requests.get(M3U_URL, timeout=30)
    resp.raise_for_status()
    lines = resp.text.splitlines()

    updated_lines = []
    logo_re = re.compile(r'tvg-logo="([^"]*cricket\.(?:jpg|png))"', re.IGNORECASE)

    for line in lines:
        if line.startswith("#EXTINF"):
            m_logo = logo_re.search(line)
            title = line.split(",", 1)[1].strip() if "," in line else ""
            teams = extract_teams(title) if m_logo else None

            if m_logo and teams:
                t1, t2 = teams
                iso1, iso2 = to_iso(t1), to_iso(t2)
                if iso1 and iso2:
                    slug = re.sub(r"[^a-z0-9]+", "-", f"{t1}-vs-{t2}").strip("-")
                    filename = f"{slug}.png"
                    out_path = os.path.join(LOGO_DIR, filename)

                    if not os.path.exists(out_path):
                        try:
                            build_vs_logo(iso1, iso2, out_path)
                        except Exception as e:
                            print(f"Failed logo for {title}: {e}")

                    if os.path.exists(out_path):
                        new_url = f"{RAW_BASE}/{urllib.parse.quote(filename)}"
                        line = logo_re.sub(f'tvg-logo="{new_url}"', line)

        updated_lines.append(line)

    with open(OUTPUT_M3U, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(updated_lines) + ("\n" if lines else ""))

if __name__ == "__main__":
    main()
