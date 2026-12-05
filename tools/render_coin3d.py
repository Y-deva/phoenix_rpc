"""Render the pre-baked 3D NovaCoin coin as character frames.

The renderer is an offline tool: a tiny numpy ray tracer draws a shaded
silver cylinder with an engraved "N", the result is supersampled, sharpened
and finally converted to a luminance ramp of block characters.  The GUI only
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
COIN_RAMP = " .·░▒▓█"
RADIUS = 1.0
HALF_THICKNESS = 0.085
CAMERA_Z = 3.2
TAN_HALF = 0.42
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
    mask = np.asarray(Image.fromarray((mask * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.2)))
    return np.clip(mask.astype(float) / 255.0, 0.0, 1.0)


def _render_frame(angle_deg: float, size: int, mask: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Ray-trace one coin frame with silver metal, wide rim and convex N."""
    phase = math.radians(angle_deg)
    alpha_tilt = -55.0 + 10.0 * math.sin(phase * 1.1)
    beta_tilt = 7.0 * math.sin(phase * 0.6 + 0.35)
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
        # Wide polished rim (0.90..1.00) with a narrow groove at its inner edge.
        rim = np.clip((radius - (RADIUS - 0.10)) / 0.10, 0.0, 1.0)
        bevel = np.clip((radius - (RADIUS - 0.16)) / 0.06, 0.0, 1.0)
        groove = np.exp(-((radius - face_radius) ** 2) / (2.0 * 0.018 ** 2))
        albedo[top] = silver * (0.82 + 0.20 * rim) - 0.16 * groove
        normals[top] = np.stack(
            [normals[top][:, 0], normals[top][:, 1], normals[top][:, 2]], axis=-1
        )
        normals[top] = normals[top] * (1.0 - bevel[:, None]) + radial * (bevel[:, None] * 0.95)
        spec_strength[top] = 0.95 + 0.45 * rim

        # Convex N: a smooth dome with polished edges, same silver material.
        uv = np.stack(
            [(px[top] / RADIUS + 1.0) * 0.5, (1.0 - py[top] / RADIUS) * 0.5], axis=-1
        )
        u_index = np.clip((uv[:, 0] * (mask.shape[1] - 1)).astype(int), 0, mask.shape[1] - 1)
        v_index = np.clip((uv[:, 1] * (mask.shape[0] - 1)).astype(int), 0, mask.shape[0] - 1)
        values = mask[v_index, u_index]
        dome = np.clip(values * 1.35, 0.0, 1.0) ** 1.4
        gy, gx = np.gradient(mask)
        grad_x = gx[v_index, u_index]
        grad_y = gy[v_index, u_index]
        strength = 0.055
        normals[top][:, 0] -= grad_x * strength
        normals[top][:, 1] -= grad_y * strength
        normals[top][:, 2] += dome * 0.10
        albedo[top] += 0.16 * dome
        spec_strength[top] += 0.25 * dome

    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-6)
    world_normals = normals @ rotation.T
    view = -directions
    diffuse = np.clip(np.einsum("ij,j->i", world_normals, KEY), 0.0, 1.0)
    half = KEY[None, :] + view
    half /= np.maximum(np.linalg.norm(half, axis=1, keepdims=True), 1e-6)
    specular = (
        np.power(np.clip(np.einsum("ij,ij->i", world_normals, half), 0.0, 1.0), 52.0)
        * spec_strength
        * 0.75
    )
    fresnel = np.power(1.0 - np.clip(np.einsum("ij,ij->i", world_normals, view), 0.0, 1.0), 3.0)
    shade = 0.26 + 0.74 * diffuse + 0.12 * np.clip(np.einsum("ij,ij->i", world_normals, view), 0.0, 1.0)
    color = albedo * shade + specular + fresnel * 0.14
    color = np.clip(color, 0.0, 1.25)
    color = np.power(color / 1.25, 0.95) * 1.25

    out = np.zeros((directions.shape[0], 4), dtype=float)
    out[:, 0] = color
    out[:, 1] = color
    out[:, 2] = color * 1.01
    out[:, 3] = hit.astype(float)
    letter_top = np.zeros(directions.shape[0], dtype=float)
    return out.reshape(size, size, 4), letter_top.reshape(size, size)


def _sharpen(image: Image.Image) -> Image.Image:
    image = Image.fromarray(np.clip(image, 0, 255).astype(np.uint8))
    image = image.filter(ImageFilter.UnsharpMask(radius=2.0, percent=170, threshold=2))
    return Image.fromarray(np.clip(np.asarray(image, dtype=float), 0, 255).astype(np.uint8))


def _frame_to_chars(rgba: np.ndarray, columns: int, rows: int, letter: np.ndarray | None = None) -> list[str]:
    """Convert one shaded frame to a block-character grid."""
    alpha = rgba[:, :, 3]
    ys, xs = np.nonzero(alpha > 0.05)
    if ys.size == 0:
        return [""] * rows
    top, bottom = max(0, ys.min() - 2), min(alpha.shape[0], ys.max() + 3)
    left, right = max(0, xs.min() - 2), min(alpha.shape[1], xs.max() + 3)
    crop = rgba[top:bottom, left:right]
    luminance = (
        crop[:, :, 0] * 0.299 + crop[:, :, 1] * 0.587 + crop[:, :, 2] * 0.114
    ) * crop[:, :, 3]
    image = Image.fromarray(np.clip(luminance * 255.0, 0, 255).astype(np.uint8), mode="L")
    image = image.resize((columns, rows), Image.Resampling.LANCZOS)
    image = Image.fromarray(np.asarray(ImageOps.autocontrast(image), dtype=np.uint8))
    image = image.filter(ImageFilter.UnsharpMask(radius=1.0, percent=90, threshold=3))
    image = image.filter(ImageFilter.GaussianBlur(0.45))
    coverage_image = Image.fromarray((crop[:, :, 3] * 255.0).astype(np.uint8), mode="L").resize(
        (columns, rows), Image.Resampling.BOX
    )
    values = np.asarray(image, dtype=float) / 255.0
    coverage = np.asarray(coverage_image, dtype=float) / 255.0
    letter_values = np.zeros((rows, columns), dtype=float)
    if letter is not None:
        letter_crop = letter[top:bottom, left:right]
        letter_image = Image.fromarray((letter_crop * 255.0).astype(np.uint8), mode="L").resize(
            (columns, rows), Image.Resampling.BOX
        )
        letter_values = np.asarray(letter_image, dtype=float) / 255.0
    lines: list[str] = []
    for row in range(rows):
        chars = []
        for column in range(columns):
            if coverage[row, column] < 0.30:
                chars.append(" ")
                continue
            value = float(np.clip(values[row, column], 0.0, 1.0)) ** 0.85
            if columns <= 60:
                if value > 0.62:
                    chars.append("▓")
                elif value > 0.40:
                    chars.append("▒")
                elif value > 0.22:
                    chars.append("░")
                else:
                    chars.append("·")
                continue
            index = int(round(value * (len(COIN_RAMP) - 1)))
            chars.append(COIN_RAMP[index])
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
