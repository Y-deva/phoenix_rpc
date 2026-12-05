"""Render the pre-baked 3D NovaCoin coin as character frames.

The renderer is an offline tool: a tiny numpy ray tracer draws a thin
polished silver cylinder with a convex "N", then quantizes the luminance into
hard block-character bands without anti-aliasing or smoothing.  The GUI only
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
from PIL import Image, ImageDraw, ImageFilter, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_ASSET = ROOT / "phoenix_gui" / "assets" / "coin3d.txt"
RAMP = " .·:-=+*#%@"
# Ramp tuned for a metallic look: sparse highlights, dense mid-tones.
COIN_RAMP = " .:-=+*#%@"  # ordinary keyboard characters, darkest to brightest
RADIUS = 1.0
HALF_THICKNESS = 0.0425
CAMERA_Z = 3.2
TAN_HALF = 0.34
KEY = np.asarray([0.55, 0.62, 0.56], dtype=float)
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
            font = ImageFont.truetype(str(path), int(size * 0.66))
            break
    if font is None:
        try:
            import matplotlib

            fallback = Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans-Bold.ttf"
            font = ImageFont.truetype(str(fallback), int(size * 0.66))
        except Exception:  # pragma: no cover - defensive fallback
            font = ImageFont.load_default()
    draw.text((size / 2, size * 0.52), "N", font=font, fill=255, anchor="mm")
    mask = np.asarray(image, dtype=float) / 255.0
    # Hard edges: no blur, because the character conversion must stay crisp.
    return (mask >= 0.5).astype(float)


def _render_frame(angle_deg: float, size: int, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Ray-trace one coin frame with silver metal, wide rim and convex N."""
    phase = math.radians(angle_deg)
    # Slow tumble around all three axes: yaw is the angle, pitch/roll wobble
    # with different frequencies so the silhouette keeps changing.
    alpha_tilt = -52.0 + 20.0 * math.sin(phase * 0.9) + 7.0 * math.sin(phase * 2.3 + 1.1)
    beta_tilt = 17.0 * math.sin(phase * 0.55 + 0.4) + 8.0 * math.sin(phase * 1.7)
    rotation = _rotation(alpha_tilt, beta_tilt, angle_deg)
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
    pz = oz + t * dz

    normals = np.zeros_like(directions)
    normals[kind == 1] = np.stack([px, py, np.zeros_like(px)], axis=-1)[kind == 1]
    normals[kind == 2] = np.asarray([0.0, 0.0, 1.0])
    normals[kind == 3] = np.asarray([0.0, 0.0, -1.0])

    silver = 0.60
    albedo = np.full(directions.shape[0], silver)
    spec_strength = np.full(directions.shape[0], 1.0)
    face_radius = RADIUS * 0.78
    top = kind == 2
    if np.any(top):
        radius = np.sqrt(px[top] ** 2 + py[top] ** 2)
        radial = np.stack(
            [px[top] / np.maximum(radius, 1e-6), py[top] / np.maximum(radius, 1e-6), np.zeros_like(radius)],
            axis=-1,
        )
        # Flat rim: a crisp annular band with a hard inner groove, no rounding.
        rim = np.clip((radius - (RADIUS - 0.12)) / 0.12, 0.0, 1.0)
        groove = np.exp(-((radius - face_radius) ** 2) / (2.0 * 0.016 ** 2))
        albedo[top] = silver * (0.88 + 0.06 * rim) - 0.26 * groove
        spec_strength[top] = 0.9 + 0.2 * rim

        # Convex N: a smooth dome with polished edges, same silver material.
        uv = np.stack(
            [(px[top] / RADIUS + 1.0) * 0.5, (1.0 - py[top] / RADIUS) * 0.5], axis=-1
        )
        u_index = np.clip((uv[:, 0] * (mask.shape[1] - 1)).astype(int), 0, mask.shape[1] - 1)
        v_index = np.clip((uv[:, 1] * (mask.shape[0] - 1)).astype(int), 0, mask.shape[0] - 1)
        # Height field: steep bevel near the N edge, flat plateau inside.
        height = np.asarray(
            Image.fromarray((mask * 255).astype(np.uint8), mode="L").filter(
                ImageFilter.GaussianBlur(6.0)
            ),
            dtype=float,
        ) / 255.0
        inside = mask[v_index, u_index] >= 0.5
        height_values = height[v_index, u_index]
        gy, gx = np.gradient(height)
        bevel_x = gx[v_index, u_index]
        bevel_y = gy[v_index, u_index]
        normals[top][:, 0] -= np.where(inside, bevel_x * 3.4, 0.0)
        normals[top][:, 1] -= np.where(inside, bevel_y * 3.4, 0.0)
        normals[top][:, 2] += np.where(inside, height_values * 0.95, 0.0)
        albedo[top] += np.where(inside, 0.42 * height_values, 0.0)
        spec_strength[top] += np.where(inside, 1.20 * height_values, 0.0)

    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-6)
    world_normals = normals @ rotation.T
    view = -directions
    diffuse = np.clip(np.einsum("ij,j->i", world_normals, KEY), 0.0, 1.0)
    half = KEY[None, :] + view
    half /= np.maximum(np.linalg.norm(half, axis=1, keepdims=True), 1e-6)
    specular = (
        np.power(np.clip(np.einsum("ij,ij->i", world_normals, half), 0.0, 1.0), 220.0)
        * spec_strength
        * 2.30
    )
    fresnel = np.power(1.0 - np.clip(np.einsum("ij,ij->i", world_normals, view), 0.0, 1.0), 3.0)
    shade = 0.05 + 0.48 * diffuse + 0.12 * np.clip(np.einsum("ij,ij->i", world_normals, view), 0.0, 1.0)
    color = albedo * shade + specular + fresnel * 0.52
    color = np.clip(color, 0.0, 1.25)
    color = np.power(color / 1.25, 0.95) * 1.25

    out = np.zeros((directions.shape[0], 4), dtype=float)
    out[:, 0] = color
    out[:, 1] = color
    out[:, 2] = color
    out[:, 3] = hit.astype(float)
    letter_top = np.zeros(directions.shape[0], dtype=float)
    if np.any(top):
        letter_top[top] = mask[v_index, u_index]
    return out.reshape(size, size, 4), letter_top.reshape(size, size)


def _sharpen(image: Image.Image) -> Image.Image:
    image = Image.fromarray(np.clip(image, 0, 255).astype(np.uint8))
    image = image.filter(ImageFilter.UnsharpMask(radius=2.0, percent=170, threshold=2))
    return Image.fromarray(np.clip(np.asarray(image, dtype=float), 0, 255).astype(np.uint8))


def _frame_to_chars(
    rgba: np.ndarray,
    columns: int,
    rows: int,
    letter: np.ndarray | None = None,
) -> list[str]:
    """Convert one shaded frame to a hard-contrast block-character grid.

    The full square canvas is used (no bounding-box crop), so a character grid
    with rows = columns / 2 keeps the coin proportions when the monospace font
    is about twice as tall as it is wide.
    """
    del letter  # the silhouette and the N are shaded by luminance only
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

    # Deep-metal contrast: normalize against the brightest 3% so every frame
    # uses the full keyboard ramp, push midtones down, and let the shadow half
    # fall into the background.
    lit = values[coverage > 0.5]
    hi = float(np.percentile(lit, 97)) if lit.size else 1.0
    values = np.clip(values / max(hi, 0.2), 0.0, 1.0) ** 2.0
    values = np.clip((values - 0.14) * 1.15, 0.0, 1.0)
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
    all_frames: list[list[str]] = []
    for index in range(frames):
        angle = 360.0 * index / frames
        rgba, letter = _render_frame(angle, render_size, mask)
        all_frames.append(_frame_to_chars(rgba, columns, rows, letter))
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
    parser.add_argument("--columns", type=int, default=94)
    parser.add_argument("--rows", type=int, default=52)
    parser.add_argument("--frames", type=int, default=48)
    parser.add_argument("--size", type=int, default=520)
    parser.add_argument("--preview", type=Path, default=None)
    args = parser.parse_args()

    mask = _n_mask()
    if args.preview:
        rgba, _letter = _render_frame(0, args.size, mask)
        save_preview(rgba, args.preview)
        print(f"saved preview {args.preview}")
        return
    render(args.columns, args.rows, args.frames, args.size, args.out)
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
