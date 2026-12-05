"""Render the pre-baked 3D NovaCoin coin as character frames.

The renderer is an offline tool: a tiny numpy ray tracer draws a silver
cylinder with a raised rim, a recessed field and a raised convex "N", shades it
with a fully metallic (environment + Fresnel + specular) model, then quantizes
the luminance into hard character bands without anti-aliasing.  The GUI only
loads the generated text asset, so the animation costs almost no CPU.

Usage:
    .venv\\Scripts\\python.exe tools/render_coin3d.py
    .venv\\Scripts\\python.exe tools/render_coin3d.py --preview frame.png
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ASSET = ROOT / "phoenix_gui" / "assets" / "coin3d.txt"
# Ordinary keyboard characters, darkest to brightest.  A single silver material
# is shaded purely by light; the ramp only quantizes luminance.
COIN_RAMP = " .:-=+*#%@"
RADIUS = 1.0
HALF_THICKNESS = 0.06          # slightly thicker, so the rim reads as a wall
CAMERA_Z = 3.4
TAN_HALF = 0.34                # coin fills most of the square canvas
# Rim / relief heights (world units).  The field is 0, the rim plateau and the
# N both stand clearly above it so the three levels read as one embossed coin.
H_RIM = 0.13
H_N = 0.16
RIM_INNER = 0.80
RIM_RAMP = 0.08
KEY = np.asarray([0.50, 0.72, 0.48], dtype=float)
KEY /= np.linalg.norm(KEY)


def _rotation(alpha_deg: float, beta_deg: float, spin_deg: float) -> np.ndarray:
    """Return the world rotation for a tilted coin spun around its own axis."""
    a = math.radians(alpha_deg)
    b = math.radians(beta_deg)
    s = math.radians(spin_deg)
    rx = np.asarray(
        [[1, 0, 0], [0, math.cos(a), -math.sin(a)], [0, math.sin(a), math.cos(a)]],
        dtype=float,
    )
    ry = np.asarray(
        [[math.cos(b), 0, math.sin(b)], [0, 1, 0], [-math.sin(b), 0, math.cos(b)]],
        dtype=float,
    )
    rz = np.asarray(
        [[math.cos(s), -math.sin(s), 0], [math.sin(s), math.cos(s), 0], [0, 0, 1]],
        dtype=float,
    )
    return ry @ rx @ rz


def _n_mask(size: int = 640) -> np.ndarray:
    """Rasterise a bold N with a generous, engraved-looking weight."""
    image = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(image)
    candidates = [
        Path("C:/Windows/Fonts/arialbd.ttf"),
        Path("C:/Windows/Fonts/ariblk.ttf"),
        Path("C:/Windows/Fonts/seguisb.ttf"),
        Path("C:/Windows/Fonts/verdanab.ttf"),
    ]
    font = None
    for path in candidates:
        if path.exists():
            font = ImageFont.truetype(str(path), int(size * 0.64))
            break
    if font is None:
        try:
            import matplotlib

            fallback = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans-Bold.ttf"
            font = ImageFont.truetype(str(fallback), int(size * 0.64))
        except Exception:  # pragma: no cover - defensive fallback
            font = ImageFont.load_default()
    draw.text((size / 2, size * 0.52), "N", font=font, fill=255, anchor="mm")
    mask = np.asarray(image, dtype=float) / 255.0
    return (mask >= 0.5).astype(float)


def _face_field(mask: np.ndarray, grid: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Build the coin-face height field and its gradient over [-RADIUS, RADIUS]^2.

    The field is 0; the rim rises to ``H_RIM`` as a flat plateau with a hard
    inner edge; the N rises to ``H_N`` as a convex plateau (a small blurred
    core makes its centre bulge).  Returns (height, gx, gy) grids.
    """
    ys, xs = np.mgrid[RADIUS : -RADIUS : grid * 1j, -RADIUS : RADIUS : grid * 1j]
    radius = np.hypot(xs, ys)

    # Rim: a crisp annular plateau, flat on top, hard inner edge.
    rim = H_RIM * np.clip((radius - RIM_INNER) / RIM_RAMP, 0.0, 1.0)

    # N: resample the hard letter mask onto the disc grid.
    mh, mw = mask.shape
    u = np.clip((xs / RADIUS + 1.0) * 0.5 * (mw - 1), 0, mw - 1).astype(int)
    v = np.clip((1.0 - ys / RADIUS) * 0.5 * (mh - 1), 0, mh - 1).astype(int)
    letter = mask[v, u]

    # Bevel + convex top.  A small blur gives the sloped edge, a larger one
    # makes the centre bulge so the plateau is convex, not a flat stamp.
    letter_img = Image.fromarray((np.clip(letter, 0, 1) * 255).astype(np.uint8), mode="L")
    bevel = np.asarray(letter_img.filter(ImageFilter.GaussianBlur(2.2)), dtype=float) / 255.0
    core = np.asarray(letter_img.filter(ImageFilter.GaussianBlur(7.0)), dtype=float) / 255.0
    n_height = H_N * (0.78 * bevel + 0.22 * core)

    height = np.where(radius <= RADIUS, rim + n_height, 0.0)

    gy, gx = np.gradient(height)
    cell = 2.0 * RADIUS / (grid - 1)
    gx /= cell
    gy /= cell
    return height, gx, gy


def _sample_grid(grid: np.ndarray, px: np.ndarray, py: np.ndarray) -> np.ndarray:
    """Nearest-neighbour sample of a ``[-RADIUS, RADIUS]`` grid at (px, py)."""
    fh = grid.shape[0]
    u = np.clip((px / RADIUS + 1.0) * 0.5 * (fh - 1), 0, fh - 1).astype(int)
    v = np.clip((1.0 - py / RADIUS) * 0.5 * (fh - 1), 0, fh - 1).astype(int)
    return grid[v, u]


def _render_frame(
    angle_deg: float,
    size: int,
    field: tuple[np.ndarray, np.ndarray, np.ndarray],
) -> np.ndarray:
    """Ray-trace one coin frame with a fully metallic shader."""
    phase = math.radians(angle_deg)
    alpha_tilt = -52.0 + 18.0 * math.sin(phase * 0.9) + 6.0 * math.sin(phase * 2.3 + 1.1)
    beta_tilt = 15.0 * math.sin(phase * 0.55 + 0.4) + 7.0 * math.sin(phase * 1.7)
    rotation = _rotation(alpha_tilt, beta_tilt, angle_deg)
    height_grid, gx_grid, gy_grid = field

    ys, xs = np.mgrid[1:-1:complex(size), -1:1:complex(size)]
    directions = np.stack(
        [xs * TAN_HALF, ys * TAN_HALF, -np.ones_like(xs)], axis=-1
    ).reshape(-1, 3)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    origins = np.tile(np.asarray([0.0, 0.0, CAMERA_Z]), (directions.shape[0], 1))

    local_o = origins @ rotation
    local_d = directions @ rotation
    ox, oy, oz = local_o.T
    dx, dy, dz = local_d.T

    a = dx * dx + dy * dy
    b = 2.0 * (ox * dx + oy * dy)
    c = ox * ox + oy * oy - RADIUS * RADIUS
    disc = b * b - 4.0 * a * c
    with np.errstate(invalid="ignore", divide="ignore"):
        sqrt_disc = np.sqrt(np.maximum(disc, 0.0))
        t_side = (-b - sqrt_disc) / (2.0 * a)
        z_side = oz + t_side * dz
        side_ok = (disc > 0) & (a > 1e-12) & (t_side > 0) & (np.abs(z_side) <= HALF_THICKNESS)

        t_top = (HALF_THICKNESS - oz) / dz
        top_x = ox + t_top * dx
        top_y = oy + t_top * dy
        top_ok = (t_top > 0) & (top_x * top_x + top_y * top_y <= RADIUS * RADIUS)

        t_bottom = (-HALF_THICKNESS - oz) / dz
        bottom_x = ox + t_bottom * dx
        bottom_y = oy + t_bottom * dy
        bottom_ok = (t_bottom > 0) & (bottom_x * bottom_x + bottom_y * bottom_y <= RADIUS * RADIUS)

    t = np.full(directions.shape[0], np.inf)
    kind = np.zeros(directions.shape[0], dtype=np.int8)  # 1 side, 2 top, 3 bottom
    t = np.where(side_ok, t_side, t)
    kind = np.where(side_ok, 1, kind)
    top_mask = top_ok & (t_top < t)
    t = np.where(top_mask, t_top, t)
    kind = np.where(top_mask, 2, kind)
    bottom_mask = bottom_ok & (t_bottom < t)
    t = np.where(bottom_mask, t_bottom, t)
    kind = np.where(bottom_mask, 3, kind)

    hit = np.isfinite(t) & (t > 0)
    px = ox + t * dx
    py = oy + t * dy

    normals = np.zeros_like(directions)
    side = kind == 1
    normals[side] = np.stack(
        [px[side], py[side], np.zeros_like(px[side])], axis=-1
    ) / RADIUS
    top = kind == 2
    if np.any(top):
        gx_s = _sample_grid(gx_grid, px[top], py[top])
        gy_s = _sample_grid(gy_grid, px[top], py[top])
        n_top = np.stack([-gx_s, -gy_s, np.ones_like(gx_s)], axis=-1)
        normals[top] = n_top
    normals[kind == 3] = np.asarray([0.0, 0.0, -1.0])

    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-6)
    world_normals = normals @ rotation.T
    view = -directions  # surface -> camera, unit

    ndv = np.clip(np.einsum("ij,ij->i", world_normals, view), 0.0, 1.0)
    reflect = 2.0 * ndv[:, None] * world_normals - view

    # Environment: a bright "sky" reflected from above, dark below.  Pure metal
    # has no diffuse term, so this plus Fresnel is what gives the material body.
    sky = np.clip((reflect[:, 1] + 0.15) / 0.85, 0.0, 1.0)
    env = 0.04 + 0.96 * sky

    # Tight key specular from the top-right.
    half = KEY[None, :] + view
    half /= np.maximum(np.linalg.norm(half, axis=1, keepdims=True), 1e-6)
    ndh = np.clip(np.einsum("ij,ij->i", world_normals, half), 0.0, 1.0)
    specular = np.power(ndh, 420.0) * 3.4

    # Fresnel: grazing angles blaze, exactly like polished silver.
    fresnel = 0.06 + 0.94 * np.power(1.0 - ndv, 5.0)

    # Relief: raised rim and N catch the key light and read brighter than the
    # recessed field, so the three height levels separate clearly.
    relief = np.zeros(directions.shape[0], dtype=float)
    if np.any(top):
        relief[top] = np.clip(_sample_grid(height_grid, px[top], py[top]) / H_N, 0.0, 1.0)

    color = env * (0.55 + 0.45 * fresnel) + specular + 0.38 * relief
    # High-contrast metal: crush shadows, let highlights clip slightly.
    color = np.clip((color - 0.18) * 1.8, 0.0, 1.15)

    out = np.zeros((directions.shape[0], 4), dtype=float)
    out[:, 0] = color
    out[:, 1] = color
    out[:, 2] = color
    out[:, 3] = hit.astype(float)
    return out.reshape(size, size, 4)


def _frame_to_chars(
    rgba: np.ndarray,
    columns: int,
    rows: int,
) -> list[str]:
    """Convert one shaded frame to a hard-contrast character grid.

    The full square canvas is used (no bounding-box crop), so a character grid
    with rows = columns / 2 keeps the coin proportions when the monospace font
    is about twice as tall as it is wide.
    """
    if np.issubdtype(rgba.dtype, np.floating):
        rgba_u8 = np.clip(rgba * 255.0, 0, 255).astype(np.uint8)
    else:
        rgba_u8 = rgba.astype(np.uint8)
    image = Image.fromarray(rgba_u8, mode="RGBA")
    image = image.resize((columns, rows), Image.Resampling.BOX)
    rgb = np.asarray(image, dtype=float) / 255.0
    values = np.clip(
        rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114, 0.0, 1.0
    )
    coverage = np.clip(rgb[:, :, 3], 0.0, 1.0)

    lit = values[coverage > 0.5]
    hi = float(np.percentile(lit, 98)) if lit.size else 1.0
    values = np.clip(values / max(hi, 0.2), 0.0, 1.0) ** 1.2
    values = np.clip((values - 0.06) * 1.1, 0.0, 1.0)
    ramp = COIN_RAMP

    lines: list[str] = []
    for row in range(rows):
        chars: list[str] = []
        for column in range(columns):
            if coverage[row, column] < 0.5:
                chars.append(" ")
                continue
            value = float(values[row, column])
            if value <= 0.03:
                chars.append(" ")
            else:
                index = int(round(value * (len(ramp) - 1)))
                chars.append(ramp[max(1, min(len(ramp) - 1, index))])
        lines.append("".join(chars).rstrip())
    return lines


def render(columns: int, rows: int, frames: int, render_size: int, output: Path) -> list[list[str]]:
    """Render all frames and write the text asset."""
    mask = _n_mask()
    field = _face_field(mask, render_size)
    all_frames: list[list[str]] = []
    for index in range(frames):
        angle = 360.0 * index / frames
        rgba = _render_frame(angle, render_size, field)
        all_frames.append(_frame_to_chars(rgba, columns, rows))
        print(f"frame {index + 1}/{frames} ({angle:.1f}°)", flush=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        handle.write(f"PHOENIX-COIN3D {columns} {rows} {frames}\n")
        for frame in all_frames:
            handle.write("# frame\n")
            for line in frame:
                handle.write(line + "\n")
    return all_frames


def save_preview(rgba: np.ndarray, path: Path) -> None:
    """Write one shaded still for visual inspection."""
    image = np.clip(rgba[:, :, :3] * rgba[:, :, 3:4], 0, 1) * 255.0
    Image.fromarray(image.astype(np.uint8), mode="RGB").save(path)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=DEFAULT_ASSET)
    parser.add_argument("--columns", type=int, default=120)
    parser.add_argument("--rows", type=int, default=60)
    parser.add_argument("--frames", type=int, default=48)
    parser.add_argument("--size", type=int, default=900)
    parser.add_argument("--preview", type=Path, default=None)
    args = parser.parse_args()

    mask = _n_mask()
    field = _face_field(mask, args.size)
    if args.preview:
        rgba = _render_frame(0, args.size, field)
        save_preview(rgba, args.preview)
        print(f"saved preview {args.preview}")
        return
    render(args.columns, args.rows, args.frames, args.size, args.out)
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
