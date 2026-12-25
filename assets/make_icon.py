"""アプリアイコンを描く。5 インチフロッピーに 98 の文字。"""
import os
import sys

from PIL import Image, ImageDraw, ImageFont

here = os.path.dirname(os.path.abspath(__file__))
S = 1024
im = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(im)
d.rounded_rectangle((64, 64, 960, 960), 70, fill="#2b3350")
d.rounded_rectangle((150, 120, 874, 380), 36, fill="#f3efe2")
d.rectangle((150, 330, 874, 380), fill="#e8743b")
d.text((512, 228), "98", font=ImageFont.truetype("Arial Bold.ttf" if sys.platform == "darwin" else "arialbd.ttf", 215), fill="#2b3350", anchor="mm")
d.ellipse((362, 470, 662, 770), fill="#11162a")
d.ellipse((417, 525, 607, 715), fill="#8f9bc4")
d.ellipse((452, 560, 572, 680), fill="#11162a")
d.rounded_rectangle((472, 800, 552, 930), 40, fill="#8f9bc4")
d.rectangle((900, 420, 960, 500), fill=(0, 0, 0, 0))
if sys.platform == "darwin":        # Mac 用は build に大きいまま作るだけで、Windows 用の画像は変えない
    im.save(os.path.join(here, "..", "build", "Disk98.icns"))
    sys.exit()
im = im.resize((256, 256), Image.LANCZOS)
im.save(os.path.join(here, "Disk98.png"))
im.save(os.path.join(here, "Disk98.ico"), sizes=[(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 128, 256)])
