import os
import urllib.request

FONTS_DIR = r"C:\Users\Kaan\Desktop\shorts_pipeline\fonts"
os.makedirs(FONTS_DIR, exist_ok=True)

headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}

urls = [
    ("https://raw.githubusercontent.com/AeroAndZero/Name-Fact-Generator/master/theboldfont.ttf", os.path.join(FONTS_DIR, "TheBoldFont.ttf")),
]

for url, dest in urls:
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req) as resp, open(dest, "wb") as f:
            f.write(resp.read())
        size = os.path.getsize(dest)
        print(f"Downloaded {dest} ({size} bytes)")
    except Exception as e:
        print(f"Failed {url}: {e}")
