"""Render Phosphor SVGs into Actualic-style 128px emoji PNGs (accent fill, dark enclosed details)."""
import subprocess, sys
from pathlib import Path
from PIL import Image, ImageDraw

CHROME = r"C:/Program Files/Google/Chrome/Application/chrome.exe"
SRC, OUT = Path(sys.argv[1]).resolve(), Path(sys.argv[2]).resolve()
DARK = (40, 37, 56, 255)
ICONS = {  # name: (svg, accent, fill enclosed holes)
    "lock_test": ("lock-fill", 0xFFD263, True),
    "voice_room": ("speaker-simple-high-fill", 0xDDD1FF, True),
    "voice_hide": ("eye-slash-fill", 0x60D9FA, True),
    "voice_reveal": ("eye-fill", 0x60D9FA, 5000),
    "voice_rename": ("pencil-simple-fill", 0xDDD1FF, True),
    "voice_limit": ("users-three-fill", 0xDDD1FF, True),
    "voice_permit": ("user-plus-fill", 0xCEFFE3, True),
    "voice_block": ("prohibit-bold", 0xFF718F, False),
    "voice_claim": ("crown-simple-fill", 0xFFD263, True),
    "voice_transfer": ("arrows-left-right-bold", 0xDDD1FF, False),
}
for name, (svg, accent, holes) in ICONS.items():
    colour = f"#{accent:06x}"
    body = (SRC / f"{svg}.svg").read_text().replace('fill="currentColor"', f'fill="{colour}" width="512" height="512"')
    page = OUT / f"{name}.html"
    page.write_text(f"<!doctype html><html><body style='margin:0;background:transparent'>{body}</body></html>")
    shot = OUT / f"{name}@4x.png"
    subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars", f"--screenshot={shot}",
                    "--window-size=512,512", "--default-background-color=00000000", page.as_uri()],
                   check=True, capture_output=True, timeout=60)
    image = Image.open(shot).convert("RGBA").resize((128, 128), Image.LANCZOS)
    if holes:
        # Transparent pockets fully enclosed by the icon become dark, like the existing keyhole,
        # unless they are large openings (e.g. the lock's shackle), which stay transparent.
        alpha = image.getchannel("A").point(lambda a: 255 if a > 40 else 0)
        mask = alpha.copy()
        ImageDraw.floodfill(mask, (0, 0), 128)
        hole = mask.point(lambda v: 255 if v == 0 else 0)
        from PIL import ImageFilter
        regions = hole.copy()
        # Label regions by flood filling each remaining seed.
        px = regions.load(); fills = []
        for y in range(128):
            for x in range(128):
                if px[x, y] == 255:
                    before = sum(1 for v in regions.getdata() if v == 255)
                    ImageDraw.floodfill(regions, (x, y), 100 + len(fills))
                    after = sum(1 for v in regions.getdata() if v == 255)
                    fills.append((100 + len(fills), before - after))
        keep = {tag for tag, area in fills if area <= (holes if holes is not True else 700)}
        dark = regions.point(lambda v: 255 if v in keep else 0).filter(ImageFilter.MaxFilter(3))
        under = Image.new("RGBA", image.size, (0, 0, 0, 0)); under.paste(Image.new("RGBA", image.size, DARK), mask=dark)
        image = Image.alpha_composite(under, image)
    image.save(OUT / f"{name}.png")
    print(name, image.getbbox(), [area for _, area in fills] if holes else "")
