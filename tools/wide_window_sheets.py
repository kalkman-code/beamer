"""Compose WIDEWIN page matrices without changing their aspect ratios."""
from pathlib import Path
import sys
from PIL import Image, ImageDraw, ImageFont

root = Path(sys.argv[1])
font = ImageFont.truetype(str(Path(__file__).resolve().parents[1] / "win_app/assets/HankenGrotesk-Variable.ttf"), 22)
for phase in ("before", "after"):
    for platform in ("mac", "qt"):
        folder = root / phase / platform
        pages = sorted({p.stem.rsplit("-", 1)[0] for p in folder.glob("*-900.png")})
        if not pages:
            continue
        for width in (900, 1440, 1920, 2560):
            tile_w, tile_h = 900, 640
            sheet = Image.new("RGB", (2 * tile_w, ((len(pages)+1)//2) * tile_h + 42), "#292b27")
            draw = ImageDraw.Draw(sheet)
            draw.text((12, 5), f"{phase} / {platform} / {width} points / synthetic offscreen windows", font=font, fill="white")
            for index, page in enumerate(pages):
                source = folder / f"{page}-{width}.png"
                if not source.exists():
                    continue
                image = Image.open(source).convert("RGB")
                image.thumbnail((tile_w-12, tile_h-36), Image.Resampling.LANCZOS)
                x, y = (index % 2)*tile_w, (index // 2)*tile_h+42
                draw.text((x+6, y+2), page, font=font, fill="white")
                sheet.paste(image, (x+6, y+32))
            sheet.save(root / f"{phase}-{platform}-{width}-contact.jpg", quality=92)
            print(root / f"{phase}-{platform}-{width}-contact.jpg")
