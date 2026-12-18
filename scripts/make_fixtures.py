"""Generate the synthetic demo/test photos for job JOB-1042 into tests/fixtures/.

Usage: uv run --with pillow python scripts/make_fixtures.py

  plate.jpg              serial plate, SN-88421
  meter.jpg              meter MTR-55310 reading 04521.7
  form_signed.jpg        completion form, JOB-1042 / SN-88421 / MTR-55310, signed + stamped
  form_unsigned.jpg      same form, no signature, no stamp
  form_wrong_serial.jpg  signed + stamped, but serial SN-88412 (transposed digits)
  plate_blurry.jpg       the plate photo, heavily blurred
"""

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "tests" / "fixtures"
INK = (20, 30, 140)
STAMP = (180, 20, 30)


def font(size: int, bold: bool = False):
    names = ["Arial Bold.ttf", "Arial.ttf"] if bold else ["Arial.ttf"]
    for name in names:
        try:
            return ImageFont.truetype(f"/System/Library/Fonts/Supplemental/{name}", size)
        except OSError:
            pass
    try:
        return ImageFont.truetype("DejaVuSans.ttf", size)
    except OSError:
        return ImageFont.load_default()


def plate() -> Image.Image:
    im = Image.new("RGB", (1100, 800), (70, 74, 80))  # wall behind the plate
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((120, 140, 980, 660), 24, fill=(200, 203, 208), outline=(110, 112, 118), width=6)
    for x, y in ((150, 170), (950, 170), (150, 630), (950, 630)):
        d.ellipse((x - 12, y - 12, x + 12, y + 12), fill=(140, 140, 145))
    d.text((180, 200), "ACME POWER SYSTEMS", fill=(30, 30, 35), font=font(46, True))
    d.text((180, 290), "MODEL: XR-450 TRANSFORMER UNIT", fill=(30, 30, 35), font=font(34))
    d.text((180, 380), "S/N:", fill=(30, 30, 35), font=font(56, True))
    d.text((330, 380), "SN-88421", fill=(10, 10, 10), font=font(64, True))
    d.text((180, 500), "240V  50Hz  15kVA   MFD 2026-03", fill=(30, 30, 35), font=font(32))
    return im.rotate(2.5, fillcolor=(70, 74, 80))


def meter() -> Image.Image:
    im = Image.new("RGB", (1000, 1200), (215, 210, 200))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((180, 120, 820, 1080), 40, fill=(235, 236, 238), outline=(90, 90, 95), width=8)
    d.text((260, 190), "ELECTRICITY METER", fill=(20, 20, 25), font=font(40, True))
    d.rectangle((250, 300, 750, 450), fill=(25, 40, 30), outline=(10, 10, 10), width=6)
    d.text((290, 330), "04521.7", fill=(120, 255, 140), font=font(92, True))
    d.text((640, 410), "kWh", fill=(120, 255, 140), font=font(30))
    d.text((260, 520), "ID:  MTR-55310", fill=(20, 20, 25), font=font(48, True))
    d.text((260, 600), "Class 1   230V   10(60)A", fill=(40, 40, 45), font=font(30))
    d.text((260, 650), "1000 imp/kWh", fill=(40, 40, 45), font=font(30))
    d.ellipse((470, 820, 530, 880), fill=(200, 30, 30))
    return im.rotate(-1.5, fillcolor=(215, 210, 200))


def form(signed: bool, serial: str = "SN-88421") -> Image.Image:
    im = Image.new("RGB", (1000, 1300), "white")
    d = ImageDraw.Draw(im)
    d.text((60, 50), "JOB COMPLETION FORM", fill="black", font=font(44))
    rows = [
        ("Job No.", "JOB-1042"),
        ("Address", "12 Elm St"),
        ("Equipment Serial", serial),
        ("Meter ID", "MTR-55310"),
        ("Final Reading", "004521.7 kWh"),
        ("Date", "2026-12-18"),
    ]
    for i, (k, v) in enumerate(rows):
        y = 170 + i * 80
        d.text((60, y), k + ":", fill="black", font=font(30))
        d.text((420, y), v, fill="black", font=font(30))
        d.line((410, y + 40, 940, y + 40), fill="gray", width=2)
    d.text((60, 900), "Technician signature:", fill="black", font=font(28))
    d.line((60, 1060, 520, 1060), fill="black", width=2)
    if signed:
        pts = [(80 + t * 4, 1020 - 35 * math.sin(t / 6) * math.exp(-t / 120) - (t % 17)) for t in range(105)]
        d.line(pts, fill=INK, width=4)
        d.line([(110, 1040), (200, 990), (230, 1045), (300, 980), (330, 1030), (420, 1000)], fill=INK, width=4)
        cx, cy, r = 760, 1000, 120
        for w in (0, 18):
            d.ellipse((cx - r + w, cy - r + w, cx + r - w, cy + r - w), outline=STAMP, width=6)
        d.text((cx - 95, cy - 25), "ACME UTILITIES", fill=STAMP, font=font(24))
        d.text((cx - 60, cy + 10), "APPROVED", fill=STAMP, font=font(24))
        im = im.rotate(0.8, fillcolor="white")
    return im


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    images = {
        "plate.jpg": plate(),
        "meter.jpg": meter(),
        "form_signed.jpg": form(True),
        "form_unsigned.jpg": form(False),
        "form_wrong_serial.jpg": form(True, serial="SN-88412"),
        "plate_blurry.jpg": plate().filter(ImageFilter.GaussianBlur(14)),
    }
    for name, im in images.items():
        im.save(OUT / name, quality=88)
        print("wrote", OUT / name)


if __name__ == "__main__":
    main()
