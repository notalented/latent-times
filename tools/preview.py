#!/usr/bin/env python3
"""Render full.liquid with a news.json at TRMNL X size (1040x780 @1.8x) and quantize to 16 grays."""
import json, re, sys, base64
from pathlib import Path
from liquid import parse
from playwright.sync_api import sync_playwright
from PIL import Image

tpl_path, data_path, out_png, font_dir = sys.argv[1:5]
data = json.loads(Path(data_path).read_text())
html_body = parse(Path(tpl_path).read_text()).render(data)

# swap Google Fonts for local copies (the sandbox can't reach fonts.gstatic.com)
fd = Path(font_dir)
faces = [("UnifrakturMaguntia", 400, "normal", "unifrakturmaguntia-latin-400-normal.woff2")]
faces += [("Playfair Display", w, st, f"playfair-display-latin-{w}-{st}.woff2") for w, st in [(700,"normal"),(900,"normal"),(400,"italic"),(700,"italic")]]
faces += [("Libre Caslon Text", w, st, f"libre-caslon-text-latin-{w}-{st}.woff2") for w, st in [(400,"normal"),(700,"normal"),(400,"italic")]]
css = ""
for fam, w, st, fn in faces:
    p = next(fd.rglob(fn))
    css += f"@font-face{{font-family:'{fam}';font-weight:{w};font-style:{st};src:url(data:font/woff2;base64,{base64.b64encode(p.read_bytes()).decode()})}}\n"
html_body = re.sub(r"<link[^>]+fonts\.g[^>]+>", "", html_body)
page = f"""<!doctype html><html><head><meta charset="utf-8"><style>{css}
html,body{{margin:0;background:#fff}} .screen{{width:1040px;height:780px;overflow:hidden}}
.layout{{width:100%;height:100%;padding:16px 18px;box-sizing:border-box}}</style></head>
<body><div class="screen"><div class="view view--full">{html_body}</div></div></body></html>"""
Path(out_png).with_suffix(".html").write_text(page)

with sync_playwright() as p:
    b = p.chromium.launch(executable_path="/usr/bin/google-chrome", args=["--no-sandbox"])
    pg = b.new_page(viewport={"width": 1040, "height": 780}, device_scale_factor=1.8)
    pg.set_content(page, wait_until="networkidle")
    pg.evaluate("document.fonts.ready")
    pg.screenshot(path=out_png)
    # overflow report: any clamped/overflowing block
    print(pg.evaluate("""() => {
      const r=[]; document.querySelectorAll('.lead,.side article,.sec,.brief,.np').forEach(e=>{
        if (e.scrollHeight > e.clientHeight+1) r.push(e.className+': '+e.scrollHeight+'>'+e.clientHeight)});
      return r.join('\\n') || 'no overflow'; }"""))
    b.close()

im = Image.open(out_png).convert("L").quantize(16, dither=Image.Dither.FLOYDSTEINBERG).convert("L")
im.save(out_png)
print(out_png, im.size)
