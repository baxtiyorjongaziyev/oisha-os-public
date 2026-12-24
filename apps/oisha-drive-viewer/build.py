"""Build the private viewer bundle and its five PNG icons."""
import json
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

root = Path(__file__).parent
sizes = {"main": (400, 272), "small": (108, 108), "": (130, 100),
         "medium": (240, 84), "min": (84, 84)}
manifest = {
    "widget": {
        "name": "widget.name", "description": "widget.description",
        "short_description": "widget.short_description", "version": "1.0.0",
        "interface_version": 2, "init_once": False, "locale": ["ru", "en"],
        "installation": True,
        "support": {"link": "https://jonbranding.uz", "email": "info@jonbranding.uz"},
    },
    "locations": ["ccard-1", "lcard-1", "comcard-1", "cucard-1", "settings"],
    "settings": {"label": {"name": "settings.label", "type": "text", "required": False}},
}
locales = {
    "ru": ("Просмотр файлов Google Диска в карточке без изменения прав доступа.", "Просмотр файлов в карточке", "Заметка"),
    "en": ("Preview Google Drive files inside the card with existing access rights.", "View files on the card", "Note"),
}
out = root / "dist"
out.mkdir(exist_ok=True)
with zipfile.ZipFile(out / "widget.zip", "w", zipfile.ZIP_DEFLATED) as z:
    z.write(root / "script.js", "script.js")
    z.writestr("manifest.json", json.dumps(manifest))
    for locale, (desc, short, label) in locales.items():
        strings = {"widget": {"name": "Oisha Drive Viewer", "description": desc,
                              "short_description": short}, "settings": {"label": label}}
        z.writestr(f"i18n/{locale}.json", json.dumps(strings, ensure_ascii=False))
    for key, (w, h) in sizes.items():
        im = Image.new("RGB", (4*w, 4*h), "#12534e")
        d = ImageDraw.Draw(im)
        cx, cy, r = 2*w, 2*h, int(1.36*min(w,h))
        d.rounded_rectangle((cx-r,cy-r*0.76,cx+r,cy+r*0.76),r*.2,fill="#f0f9f6")
        d.ellipse((cx-r*.53,cy-r*.53,cx+r*.53,cy+r*.53),fill="#12534e")
        d.ellipse((cx-r*.28,cy-r*.28,cx+r*.28,cy+r*.28),fill="#78e2bc")
        path = out / ("logo" + ("_" + key if key else "") + ".png")
        im.resize((w,h),Image.Resampling.LANCZOS).save(path)
        z.write(path, "images/" + path.name)
