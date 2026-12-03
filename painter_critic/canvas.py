"""The 200x200 canvas and the drawing tools the Painter can use.

All tools draw many pixels at once (shapes, lines, gradients, fills), so the
picture changes visibly with every call. If the model sends a wrong argument,
the tool doesn't crash. It returns an error message, so the model can read
it and try again.

The docstrings of the tool functions are important: ADK sends them to the
model as the tool descriptions, so they are written for the model.
"""

from __future__ import annotations

import io
from PIL import Image, ImageColor, ImageDraw, ImageFont

CANVAS_SIZE = 200
MAX_UNDO = 20


class Canvas:
    """The picture being drawn, plus a background layer and an undo history.

    The background layer is something I added after my first full run. It
    stores everything drawn with fill_background and draw_gradient. The
    eraser (erase_region) copies these pixels back, so when the painter
    removes an object, the sky behind it comes back. Before this, the painter
    tried to hide things by painting flat purple rectangles over them, which
    looked terrible on a gradient sky.
    """

    def __init__(self, size: int = CANVAS_SIZE, background: str = "white"):
        self.size = size
        self.image = Image.new("RGB", (size, size), background)
        self.background = self.image.copy()
        self._history: list[tuple[Image.Image, Image.Image]] = []

    def reset(self, background: str = "white") -> None:
        self.image = Image.new("RGB", (self.size, self.size), background)
        self.background = self.image.copy()
        self._history.clear()

    def snapshot(self) -> None:
        """Saves a copy before each drawing action, so it can be undone."""
        self._history.append((self.image.copy(), self.background.copy()))
        if len(self._history) > MAX_UNDO:
            self._history.pop(0)

    def undo(self) -> bool:
        if not self._history:
            return False
        self.image, self.background = self._history.pop()
        return True

    def save(self, path: str) -> None:
        self.image.save(path, format="PNG")

    def png_bytes(self, scale: int = 1) -> bytes:
        """The canvas as PNG bytes, optionally made bigger (for the models)."""
        img = self.image
        if scale > 1:
            img = img.resize((self.size * scale, self.size * scale), Image.NEAREST)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    def gridded_png_bytes(self, scale: int = 3, step: int = 20) -> bytes:
        """The canvas enlarged, with a grid and coordinate labels on top.

        The painter has to give exact (x, y) coordinates for everything it
        draws. With a grid every 20 px, labelled 0-200, it can read the
        positions from the picture instead of guessing. The grid is only in
        this image, not on the real canvas.
        """
        margin = 28
        big = self.image.resize(
            (self.size * scale, self.size * scale), Image.NEAREST
        ).convert("RGBA")

        # see-through magenta grid lines (the 0/100/200 lines a bit stronger)
        overlay = Image.new("RGBA", big.size, (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        for v in range(0, self.size + 1, step):
            p = min(v * scale, big.size[0] - 1)
            alpha = 150 if v % 100 == 0 else 80
            od.line([(p, 0), (p, big.size[1])], fill=(255, 0, 255, alpha), width=1)
            od.line([(0, p), (big.size[0], p)], fill=(255, 0, 255, alpha), width=1)
        big = Image.alpha_composite(big, overlay).convert("RGB")

        sheet = Image.new(
            "RGB", (big.size[0] + margin, big.size[1] + margin), "white"
        )
        sheet.paste(big, (margin, margin))
        d = ImageDraw.Draw(sheet)
        font = _font(11)
        for v in range(0, self.size + 1, step):
            p = margin + min(v * scale, big.size[0] - 1)
            d.text((p - 6, 4), str(v), fill="black", font=font)  # x labels
            d.text((1, p - 6), str(v), fill="black", font=font)  # y labels
        buf = io.BytesIO()
        sheet.save(buf, format="PNG")
        return buf.getvalue()


def _font(size: int):
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # older Pillow versions have no size argument
        return ImageFont.load_default()


# There is one canvas for the whole program. main.py clears it at the start.
CANVAS = Canvas()


# ----------------------------------------------------------------- helpers --


def _color(value: str) -> tuple[int, int, int]:
    """Turns '#RRGGBB', '#RGB' or a colour name like 'skyblue' into RGB.

    Gemma often sends colours with extra quotes, like "'#FF0000'". In my
    first two runs this made 100+ tool calls fail, so I remove the quotes first.
    """
    return ImageColor.getrgb(str(value).strip().strip("'\"` ").strip())[:3]


def _clamp(v: float) -> int:
    return int(max(0, min(CANVAS_SIZE - 1, round(v))))


def _err(msg: str) -> dict:
    return {"status": "error", "message": msg}


def _ok(msg: str) -> dict:
    return {"status": "ok", "message": msg}


# ------------------------------------------------------------------ tools --
# These are normal Python functions. ADK turns them into tools automatically,
# using the parameter names, type hints and docstrings.


def fill_background(color: str) -> dict:
    """Fills the WHOLE canvas with one colour, erasing everything on it.

    Use this once at the start for a plain background.

    Args:
        color: Colour as hex '#RRGGBB' or a CSS name (e.g. 'skyblue').
    """
    try:
        c = _color(color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    CANVAS.snapshot()
    ImageDraw.Draw(CANVAS.image).rectangle(
        [0, 0, CANVAS_SIZE - 1, CANVAS_SIZE - 1], fill=c
    )
    CANVAS.background = CANVAS.image.copy()
    return _ok(f"Canvas filled with {color} (also stored as the background layer).")


def draw_gradient(
    x1: int, y1: int, x2: int, y2: int, start_color: str, end_color: str,
    direction: str = "vertical",
) -> dict:
    """Fills a rectangle with a smooth colour gradient (good for skies, water).

    Gradients are background: they are also stored in the background layer
    that erase_region restores.

    Args:
        x1: Left edge (0-199).
        y1: Top edge (0-199).
        x2: Right edge (0-199).
        y2: Bottom edge (0-199).
        start_color: Colour at the top (vertical) or left (horizontal).
        end_color: Colour at the bottom (vertical) or right (horizontal).
        direction: 'vertical' (top to bottom) or 'horizontal' (left to right).
    """
    try:
        c1, c2 = _color(start_color), _color(end_color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    x1, x2 = sorted((_clamp(x1), _clamp(x2)))
    y1, y2 = sorted((_clamp(y1), _clamp(y2)))
    CANVAS.snapshot()
    horizontal = str(direction).lower().startswith("h")
    n = (x2 - x1) if horizontal else (y2 - y1)
    # draw it on the canvas and also on the background layer,
    # so the eraser can bring the gradient back later
    for target in (CANVAS.image, CANVAS.background):
        d = ImageDraw.Draw(target)
        for i in range(n + 1):
            t = i / n if n else 0.0
            c = tuple(round(a + (b - a) * t) for a, b in zip(c1, c2))
            if horizontal:
                d.line([(x1 + i, y1), (x1 + i, y2)], fill=c)
            else:
                d.line([(x1, y1 + i), (x2, y1 + i)], fill=c)
    return _ok(
        f"{'Horizontal' if horizontal else 'Vertical'} gradient {start_color}"
        f" -> {end_color} in box ({x1},{y1})-({x2},{y2})."
    )


def draw_rectangle(
    x1: int, y1: int, x2: int, y2: int, color: str, filled: bool = True,
    outline_width: int = 1,
) -> dict:
    """Draws an axis-aligned rectangle given two opposite corners.

    Args:
        x1: Left x (0-199).
        y1: Top y (0-199).
        x2: Right x (0-199).
        y2: Bottom y (0-199).
        color: Colour as hex '#RRGGBB' or a CSS name.
        filled: True for a solid rectangle, False for an outline only.
        outline_width: Outline thickness in pixels when filled is False.
    """
    try:
        c = _color(color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    x1, x2 = sorted((_clamp(x1), _clamp(x2)))
    y1, y2 = sorted((_clamp(y1), _clamp(y2)))
    CANVAS.snapshot()
    d = ImageDraw.Draw(CANVAS.image)
    if filled:
        d.rectangle([x1, y1, x2, y2], fill=c)
    else:
        d.rectangle([x1, y1, x2, y2], outline=c, width=max(1, int(outline_width)))
    return _ok(f"Rectangle ({x1},{y1})-({x2},{y2}) in {color}, filled={filled}.")


def draw_ellipse(
    center_x: int, center_y: int, radius_x: int, radius_y: int, color: str,
    filled: bool = True, outline_width: int = 1,
) -> dict:
    """Draws an ellipse or circle (set radius_x == radius_y for a circle).

    Args:
        center_x: Centre x (0-199).
        center_y: Centre y (0-199).
        radius_x: Horizontal radius in pixels.
        radius_y: Vertical radius in pixels.
        color: Colour as hex '#RRGGBB' or a CSS name.
        filled: True for a solid shape, False for an outline only.
        outline_width: Outline thickness in pixels when filled is False.
    """
    try:
        c = _color(color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    rx, ry = abs(int(radius_x)), abs(int(radius_y))
    if rx == 0 and ry == 0:
        return _err("Radius must be at least 1.")
    box = [center_x - rx, center_y - ry, center_x + rx, center_y + ry]
    CANVAS.snapshot()
    d = ImageDraw.Draw(CANVAS.image)
    if filled:
        d.ellipse(box, fill=c)
    else:
        d.ellipse(box, outline=c, width=max(1, int(outline_width)))
    return _ok(
        f"Ellipse centre ({center_x},{center_y}) radii ({rx},{ry}) in {color},"
        f" filled={filled}."
    )


def draw_polygon(points: list[int], color: str, filled: bool = True) -> dict:
    """Draws a polygon (triangle, roof, mountain, cliff...) from its corners.

    Args:
        points: Flat list of corner coordinates [x1, y1, x2, y2, x3, y3, ...];
            at least 3 corners (6 numbers).
        color: Colour as hex '#RRGGBB' or a CSS name.
        filled: True for a solid polygon, False for an outline only.
    """
    try:
        c = _color(color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    try:
        nums = [int(round(float(v))) for v in points]
    except (TypeError, ValueError):
        return _err("points must be a flat list of numbers [x1, y1, x2, y2, ...].")
    if len(nums) < 6 or len(nums) % 2:
        return _err("Need an even count of at least 6 numbers (3 corners).")
    pts = [(_clamp(nums[i]), _clamp(nums[i + 1])) for i in range(0, len(nums), 2)]
    CANVAS.snapshot()
    d = ImageDraw.Draw(CANVAS.image)
    if filled:
        d.polygon(pts, fill=c)
    else:
        d.polygon(pts, outline=c)
    return _ok(f"Polygon with {len(pts)} corners {pts} in {color}, filled={filled}.")


def draw_line(
    x1: int, y1: int, x2: int, y2: int, color: str, width: int = 2,
) -> dict:
    """Draws a straight line (good for outlines, birds, masts, rays, grass).

    Args:
        x1: Start x (0-199).
        y1: Start y (0-199).
        x2: End x (0-199).
        y2: End y (0-199).
        color: Colour as hex '#RRGGBB' or a CSS name.
        width: Line thickness in pixels (1-20).
    """
    try:
        c = _color(color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    w = max(1, min(20, int(width)))
    CANVAS.snapshot()
    ImageDraw.Draw(CANVAS.image).line(
        [(_clamp(x1), _clamp(y1)), (_clamp(x2), _clamp(y2))], fill=c, width=w
    )
    return _ok(f"Line ({x1},{y1})->({x2},{y2}) width {w} in {color}.")


def flood_fill(x: int, y: int, color: str, tolerance: int = 30) -> dict:
    """Paint-bucket fill: recolours the area of similar colour around (x, y).

    Args:
        x: Seed x (0-199) inside the area to fill.
        y: Seed y (0-199) inside the area to fill.
        color: New colour as hex '#RRGGBB' or a CSS name.
        tolerance: How different a pixel may be and still be filled (0-255).
    """
    try:
        c = _color(color)
    except ValueError as e:
        return _err(f"Bad colour: {e}")
    CANVAS.snapshot()
    ImageDraw.floodfill(
        CANVAS.image, (_clamp(x), _clamp(y)), c,
        thresh=max(0, min(255, int(tolerance))),
    )
    return _ok(f"Flood-filled area around ({x},{y}) with {color}.")


def erase_region(x1: int, y1: int, x2: int, y2: int) -> dict:
    """Eraser: removes everything drawn in a rectangle and brings back the
    original background (the sky/sea gradients and background fill) behind it.

    Use this to delete or move an object. NEVER cover an unwanted object with
    a flat colour, because it will not match the gradient behind it.

    Args:
        x1: Left x (0-199).
        y1: Top y (0-199).
        x2: Right x (0-199).
        y2: Bottom y (0-199).
    """
    x1, x2 = sorted((_clamp(x1), _clamp(x2)))
    y1, y2 = sorted((_clamp(y1), _clamp(y2)))
    CANVAS.snapshot()
    box = (x1, y1, x2 + 1, y2 + 1)
    CANVAS.image.paste(CANVAS.background.crop(box), box)
    return _ok(f"Erased ({x1},{y1})-({x2},{y2}) back to the background.")


def pick_color(x: int, y: int) -> dict:
    """Colour picker: tells you the exact colour at a pixel, and the
    background colour there, so new shapes can match what is already drawn.

    Args:
        x: Pixel x (0-199).
        y: Pixel y (0-199).
    """
    x, y = _clamp(x), _clamp(y)
    r, g, b = CANVAS.image.getpixel((x, y))[:3]
    br, bg, bb = CANVAS.background.getpixel((x, y))[:3]
    return {
        "status": "ok",
        "x": x, "y": y,
        "color": f"#{r:02X}{g:02X}{b:02X}",
        "background_color": f"#{br:02X}{bg:02X}{bb:02X}",
    }


def undo_last_action() -> dict:
    """Undoes the most recent drawing action (up to 20 steps back)."""
    if CANVAS.undo():
        return _ok("Last action undone.")
    return _err("Nothing to undo.")


# the 10 tools the painter gets
PAINTER_TOOLS = [
    fill_background,
    draw_gradient,
    draw_rectangle,
    draw_ellipse,
    draw_polygon,
    draw_line,
    flood_fill,
    erase_region,
    pick_color,
    undo_last_action,
]
