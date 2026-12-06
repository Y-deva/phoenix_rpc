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
COIN_RAMP = (" .`'\"^:;Il!i><~+_-?][}{1)(|\\/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$")
RADIUS = 1.0
HALF_THICKNESS = 0.08          # slightly thicker, so the rim reads as a wall
CAMERA_Z = 3.4
TAN_HALF = 0.32                # coin fills most of the square canvas
# Rim / relief heights (world units).  The field is 0, the rim plateau and the
# N both stand clearly above it so the three levels read as one embossed coin.
H_RIM = 1.10
H_N = 0.70
H_LOGO = 0.40
LOGO_SCALE = 0.84
RIM_EDGE = 0.90
LOGO_PATH = Path(__file__).resolve().parents[1] / "nvc_logo.png"
RIM_INNER = 0.88
# Side light from the upper right, slightly above the coin plane.  A grazing
# key makes the terminator cross the domed face, so only ~60% of the metal is
# visible and the rest falls into shadow.
KEY = np.asarray([0.18, 0.14, 0.97], dtype=float)
KEY /= np.linalg.norm(KEY)
DOME = 0.28                    # shallow convex face -> readable terminator
VISIBLE_PERCENT = 60.0

# Final character pass always reveals 20-60% of the coin silhouette.
MIN_VISIBLE_SHARE = 0.20
MAX_VISIBLE_SHARE = 0.60
TARGET_VISIBLE_SHARE = 0.45         # at most this share of the coin is lit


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


def _logo_mask(size: int = 640) -> np.ndarray:
    """Load the Phoenix coin-stack logo and return a square boolean mask.

    `nvc_logo.png` stores the shape in the alpha channel: RGB is always the
    copper colour and alpha is 255 inside the bars, 0 outside.
    """
    try:
        image = Image.open(LOGO_PATH).convert("RGBA")
    except OSError:
        return _n_mask(size)
    alpha = np.asarray(image)[:, :, 3] > 127
    if not alpha.any():
        return _n_mask(size)
    rows = np.where(alpha.any(axis=1))[0]
    columns = np.where(alpha.any(axis=0))[0]
    cropped = alpha[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1]
    height, width = cropped.shape
    side = max(height, width)
    canvas = np.zeros((side, side), dtype=bool)
    top = (side - height) // 2
    left = (side - width) // 2
    canvas[top : top + height, left : left + width] = cropped
    resized = Image.fromarray((canvas * 255).astype(np.uint8), mode="L").resize(
        (size, size), Image.Resampling.LANCZOS
    )
    return np.asarray(resized, dtype=float) / 255.0 >= 0.5


def _face_field(
    mask: np.ndarray, grid: int
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Build the coin-face height field and its gradient over [-RADIUS, RADIUS]^2.

    The field is 0; the rim rises to ``H_RIM`` as a flat plateau with a hard
    inner edge; the Phoenix logo rises to ``H_N`` as a convex plateau (a small
    blurred core makes its bars bulge).  Returns (height, gx, gy) grids.
    """
    ys, xs = np.mgrid[RADIUS : -RADIUS : grid * 1j, -RADIUS : RADIUS : grid * 1j]
    radius = np.hypot(xs, ys)

    # Rim: a hard annular plateau — no rounding at the inner or outer edge.
    rim = H_RIM * (radius >= RIM_INNER).astype(float)
    # A raised outer lip gives the edge a clear, bright border line.
    rim = rim + 0.45 * H_RIM * (radius >= 0.975).astype(float)

    # N: a convex raised letter.  The hard mask is lightly blurred so each
    # stroke becomes a domed profile whose normals fan outward; the fixed side
    # light then carves a bright crescent on the lit edge and a dark one on the
    # shadow edge — the classic embossed / convex "N".
    letter_img = Image.fromarray((mask * 255.0).astype(np.uint8), mode="L")
    letter_soft = np.asarray(
        letter_img.filter(ImageFilter.GaussianBlur(radius=4.5)), dtype=float
    ) / 255.0
    mh, mw = letter_soft.shape
    logo_r = RADIUS * LOGO_SCALE
    u = np.clip((xs / logo_r + 1.0) * 0.5 * (mw - 1), 0, mw - 1).astype(int)
    v = np.clip((1.0 - ys / logo_r) * 0.5 * (mh - 1), 0, mh - 1).astype(int)
    inside = (np.abs(xs) <= logo_r) & (np.abs(ys) <= logo_r)
    letter = np.where(inside, letter_soft[v, u], 0.0)
    n_height = H_LOGO * letter

    # Flat field with a gentle convex dome: the field height stays near 0 while
    # the dome gives the face a slight curvature so a fixed side light carves a
    # terminator — about 60% of the coin is lit, the rest falls to shadow.
    dome = DOME * np.maximum(1.0 - (radius / RADIUS) ** 2, 0.0)
    height = np.where(radius <= RADIUS, dome + rim + n_height, 0.0)

    gy, gx = np.gradient(height)
    cell = 2.0 * RADIUS / (grid - 1)
    gx /= cell
    gy /= cell
    return height, gx, gy, letter


def _sample_grid(grid: np.ndarray, px: np.ndarray, py: np.ndarray) -> np.ndarray:
    """Nearest-neighbour sample of a ``[-RADIUS, RADIUS]`` grid at (px, py)."""
    fh = grid.shape[0]
    u = np.clip((px / RADIUS + 1.0) * 0.5 * (fh - 1), 0, fh - 1).astype(int)
    v = np.clip((1.0 - py / RADIUS) * 0.5 * (fh - 1), 0, fh - 1).astype(int)
    return grid[v, u]


def _render_frame(
    angle_deg: float,
    size: int,
    field: tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray],
) -> np.ndarray:
    """Ray-trace one coin frame with a fully metallic shader."""
    theta = math.radians(angle_deg)
    # Donut-style rotation, copied from the a1k0n / Denbergvanthijs gist: two
    # angles accumulate linearly.  A turns the coin around world X, so the face
    # tumbles through edge-on to the back side and back again (you see BOTH
    # sides); B spins the coin around its own Z axis so the N rotates.  The two
    # rates differ (1 vs 2 turns per loop), so the fixed world light visibly
    # sweeps across the metal instead of rotating with it.  Both complete whole
    # turns over 48 frames, so the loop is seamless.
    # Slow tumble around all three axes: 1, 2 and 3 full turns per loop keep
    # the cycle seamless while every axis advances at its own rate.
    ax = theta
    ay = 2.0 * theta
    az = 3.0 * theta
    cx, sx = math.cos(ax), math.sin(ax)
    cy, sy = math.cos(ay), math.sin(ay)
    cz, sz = math.cos(az), math.sin(az)
    rx = np.asarray([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]], dtype=float)
    ry = np.asarray([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]], dtype=float)
    rz = np.asarray([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]], dtype=float)
    rotation = rz @ ry @ rx
    height_grid, gx_grid, gy_grid, relief_grid = field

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
    bottom = kind == 3
    if np.any(bottom):
        # Mirror X so the embossed N reads correctly when the coin shows its
        # reverse side; the relief protrudes downward, so Z is flipped.
        gx_b = _sample_grid(gx_grid, -bottom_x[bottom], bottom_y[bottom])
        gy_b = _sample_grid(gy_grid, -bottom_x[bottom], bottom_y[bottom])
        n_bottom = np.stack([-gx_b, gy_b, -np.ones_like(gx_b)], axis=-1)
        normals[bottom] = n_bottom

    normals /= np.maximum(np.linalg.norm(normals, axis=1, keepdims=True), 1e-6)

    # Metallic silver: the fixed world light produces a sharp Blinn-Phong
    # highlight plus a Fresnel rim, so the specular spot sweeps across the coin
    # as it spins (the light never rotates with the geometry).  The shadow side
    # falls to black; the char pass below applies the hard contrast bands.
    world_normals = normals @ rotation.T
    view = np.asarray([0.0, 0.0, 1.0], dtype=float)          # camera looks along +z
    # The reverse face is lit from the same screen-side direction: mirror the
    # light's Z for bottom hits so the back logo is not under a back-light.
    key_back = np.asarray([KEY[0], KEY[1], -KEY[2]], dtype=float)
    key_back /= np.linalg.norm(key_back)
    hit_light = np.broadcast_to(KEY[None, :], world_normals.shape)
    half = hit_light + view
    half /= np.maximum(np.linalg.norm(half, axis=1, keepdims=True), 1e-6)
    ndotl = np.clip(np.einsum("ij,ij->i", world_normals, hit_light), 0.0, 1.0)
    ndoth = np.clip(np.einsum("ij,ij->i", world_normals, half), 0.0, 1.0)
    ndotv = np.clip(np.einsum("ij,j->i", world_normals, view), 0.0, 1.0)
    specular = np.power(ndoth, 220.0) * 1.2
    fresnel = np.power(1.0 - ndotv, 4.0) * 0.35
    # Adaptive terminator: pick the iso-luminance contour that leaves exactly
    # VISIBLE_PERCENT of the coin lit, so the metal never reads brighter than
    # the requested share and the rest stays in deep shadow.
    # The visibility terminator follows the smooth dome, not the fine relief:
    # otherwise the wide, flat logo bars would occupy the median normal and the
    # 60% cap would push the entire face into shadow.
    dome_gx = -2.0 * DOME * px / (RADIUS * RADIUS)
    dome_gy = -2.0 * DOME * py / (RADIUS * RADIUS)
    dome_normals = np.stack(
        [-dome_gx, -dome_gy, np.ones_like(px)], axis=-1
    )
    with np.errstate(invalid="ignore", divide="ignore"):
        dome_normals /= np.maximum(
            np.linalg.norm(dome_normals, axis=1, keepdims=True), 1e-6
        )
        dome_normals = np.nan_to_num(dome_normals, nan=0.0, posinf=0.0, neginf=0.0)
    world_dome = dome_normals @ rotation.T
    if np.any(bottom):
        world_dome = np.where(
            bottom[:, None], -(dome_normals @ rotation.T), world_dome
        )
    dome_ndotl = np.clip(
        np.einsum("ij,ij->i", world_dome, hit_light), 0.0, 1.0
    )
    lit_threshold = 0.0
    if np.any(hit):
        lit_threshold = float(
            np.percentile(dome_ndotl[hit], 100.0 - VISIBLE_PERCENT)
        )
    lit = np.clip((dome_ndotl - lit_threshold) / 0.05, 0.0, 1.0)
    # The camera-facing cap is fully lit so the embossed logotype is always
    # readable; only the side wall and the rim keep the directional shading.
    lit[top] = 1.0
    # Light the camera-facing cap with the smooth dome normal: the relief
    # gradients alone would tilt the field normals away from the key light and
    # leave the logotype on a dim plate.
    ndotl[top] = dome_ndotl[top]
    relief = np.zeros_like(ndotl)
    ink = np.zeros_like(ndotl)
    if np.any(top):
        relief[top] = _sample_grid(relief_grid, px[top], py[top])
        ink[top] = relief[top]
    if np.any(bottom):
        ink[bottom] = _sample_grid(relief_grid, -bottom_x[bottom], bottom_y[bottom])
    radius_px = np.hypot(px, py)
    rim_glow = 0.45 * (radius_px >= RADIUS * 0.93)
    # Polished silver: a studio environment gradient reflected along the
    # normal, a broad diffuse floor and a tight white highlight, mixed so the
    # metal reads bright on the lit side and falls into deep shadow on the
    # other.  The environment is fixed in world space, hence it sweeps across
    # the surface while the coin tumbles.
    env_up = np.clip(np.einsum("ij,j->i", world_normals, np.asarray([0.0, 1.0, 0.0])), 0.0, 1.0)
    env_side = np.clip(np.einsum("ij,j->i", world_normals, np.asarray([0.85, 0.25, 0.45])), 0.0, 1.0)
    studio = 0.55 * env_up ** 1.3 + 0.35 * env_side ** 2.2
    diffuse = np.clip(ndotl, 0.0, 1.0) ** 0.9
    color = 0.06 + 0.42 * diffuse + 0.55 * studio + 1.35 * specular + 0.55 * fresnel
    color = np.clip(color, 0.0, 1.0)
    # Embossed logotype: the bar walls catch less light than their tops.
    color = np.clip(color * 0.86 + 0.34 * relief, 0.0, 1.0)
    # Keep the rim wall readable at every angle.
    color = np.clip(color + 0.20 * (kind == 1), 0.0, 1.0)

    # Only the logotype and the rim ring survive: the flat field of the coin
    # is removed, so the coin reads as a logotype inside a hoop with a
    # rectangular cross-section (the side wall).
    cap = (kind == 2) | (kind == 3)
    ring = radius_px >= RIM_EDGE * RADIUS * 0.97
    bars = ink > 0.5
    keep = (kind == 1) | (cap & (ring | bars))
    hit = hit & keep
    color = np.where(hit, color, 0.0)

    out = np.zeros((directions.shape[0], 4), dtype=float)
    out[:, 0] = color
    out[:, 1] = color
    out[:, 2] = color
    out[:, 3] = hit.astype(float)
    ink_image = np.where(hit, ink, 0.0).reshape(size, size)
    return out.reshape(size, size, 4), ink_image


def _frame_to_halfblocks(
    rgba: np.ndarray,
    ink: np.ndarray | None,
    columns: int,
    rows: int,
) -> list[str]:
    """Convert a frame to two-vertical-pixel half-block characters.

    Every character cell covers two vertical samples, so a 64x32 character grid
    resolves 64x64 detail: the embossed logo bars and the rim stay readable.
    """
    if np.issubdtype(rgba.dtype, np.floating):
        rgba_u8 = np.clip(rgba * 255.0, 0, 255).astype(np.uint8)
    else:
        rgba_u8 = rgba.astype(np.uint8)
    image = Image.fromarray(rgba_u8, mode="RGBA")
    image = image.resize((columns, rows * 2), Image.Resampling.BOX)
    ink_cells = None
    if ink is not None:
        ink_image = Image.fromarray(np.clip(ink * 255.0, 0, 255).astype(np.uint8), mode="L")
        ink_cells = np.asarray(ink_image.resize((columns, rows * 2), Image.Resampling.BOX), dtype=float) / 255.0 >= 0.5
    rgb = np.asarray(image, dtype=float) / 255.0
    values = np.clip(
        rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114, 0.0, 1.0
    )
    coverage = np.clip(rgb[:, :, 3], 0.0, 1.0)

    covered = coverage >= 0.5
    stretched = np.clip((values - 0.10) * 1.55, 0.0, 1.0)
    visible = covered & (stretched > 0.05)
    covered_count = int(covered.sum())
    if covered_count:
        share = float(visible.sum()) / covered_count
        if share > 0.97:
            flat = values[covered]
            cut = float(np.quantile(flat, 0.55))
            visible = covered & (values > cut)
            stretched = np.clip((values - cut) * 2.2, 0.0, 1.0)

    def level(index: int, column: int) -> int:
        if not visible[index, column]:
            return 0
        if ink_cells is not None and ink_cells[index, column]:
            return 0
        value = float(stretched[index, column])
        return 1 + min(2, int(value * 2.999))

    lines: list[str] = []
    for row in range(rows):
        top = row * 2
        bottom = top + 1
        chars: list[str] = []
        for column in range(columns):
            a = level(top, column)
            b = level(bottom, column)
            if not a and not b:
                chars.append(" ")
            elif a and b:
                peak = max(a, b)
                chars.append("█" if peak >= 3 else ("▓" if peak == 2 else "▒"))
            elif a:
                chars.append("▀")
            else:
                chars.append("▄")
        lines.append("".join(chars).rstrip())
    return lines


def _frame_to_ascii(
    rgba: np.ndarray,
    ink: np.ndarray | None,
    columns: int,
    rows: int,
) -> list[str]:
    """Convert a frame to keyboard-only ASCII characters.

    Uses the ramp ``" .:-=+*#%@"``: every glyph is reachable from a normal
    keyboard.  Logo cells are cut out (space) so the embossed logotype stays
    readable on both faces.
    """
    if np.issubdtype(rgba.dtype, np.floating):
        rgba_u8 = np.clip(rgba * 255.0, 0, 255).astype(np.uint8)
    else:
        rgba_u8 = rgba.astype(np.uint8)
    image = Image.fromarray(rgba_u8, mode="RGBA").resize(
        (columns, rows), Image.Resampling.BOX
    )
    rgb = np.asarray(image, dtype=float) / 255.0
    values = np.clip(
        rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114, 0.0, 1.0
    )
    coverage = np.clip(rgb[:, :, 3], 0.0, 1.0)
    ink_cells = None
    if ink is not None:
        ink_image = Image.fromarray(
            np.clip(ink * 255.0, 0, 255).astype(np.uint8), mode="L"
        )
        ink_cells = (
            np.asarray(ink_image.resize((columns, rows), Image.Resampling.BOX), dtype=float)
            / 255.0
            >= 0.5
        )
        # The sampled mask marks the gaps between the raised bars; cutting its
        # inverse keeps the bars themselves as crisp slots in the lit disc.
        pass

    ramp = COIN_RAMP
    covered = coverage >= 0.5
    # Autocontrast so the lit face always uses the full ramp: the embossed
    # logotype then differs from the field by several glyphs, not one.
    if covered.any():
        flat = values[covered]
        lo = float(np.percentile(flat, 3))
        hi = float(np.percentile(flat, 97))
        span = max(0.08, hi - lo)
        stretched = np.clip((values - lo) / span * 1.15 - 0.03, 0.0, 1.0)
    else:
        stretched = np.zeros_like(values)
    visible = covered
    covered_count = int(covered.sum())
    if covered_count:
        share = float(visible.sum()) / covered_count
        if share > 0.97:
            flat = values[covered]
            cut = float(np.quantile(flat, 0.55))
            visible = covered & (values > cut)
            stretched = np.clip((values - cut) * 2.2, 0.0, 1.0)

    lines: list[str] = []
    for row in range(rows):
        chars: list[str] = []
        for column in range(columns):
            if logo[row, column]:
                chars.append("=")
            elif rim[row, column]:
                chars.append("%" if hotspot[row, column] > 0.55 else "#")
            else:
                chars.append(" ")
        lines.append("".join(chars))
    return lines


def _logo_bands(mask: np.ndarray) -> list[tuple[float, float, int]]:
    """Group the logo rows into bars and merge pairs into thicker bands.

    The real logo has eight thin bars; at 28 character rows eight bars plus
    gaps cannot be resolved.  Merging adjacent bars keeps the notched
    silhouette while giving each visible bar 2-3 rows of height.
    """
    profile = mask.mean(axis=1) > 0.35
    bands: list[tuple[int, int]] = []
    row = 0
    height = profile.size
    while row < height:
        if not profile[row]:
            row += 1
            continue
        start = row
        while row < height and profile[row]:
            row += 1
        bands.append((start, row))
    merged: list[tuple[float, float, int]] = []
    for index in range(0, len(bands) - 1, 2):
        top = bands[index][0]
        bottom = bands[index + 1][1]
        merged.append((top / height, bottom / height, (top + bottom) // 2))
    if len(bands) % 2:
        top, bottom = bands[-1]
        merged.append((top / height, bottom / height, (top + bottom) // 2))
    return merged


def _frame_to_logo_projected(
    mask: np.ndarray,
    angle: float,
    columns: int,
    rows: int,
    tilt_deg: float = 18.0,
) -> list[str]:
    """Render a wide metal plate: a circular rim with the logotype inside."""
    spin = np.radians(angle)
    tilt = np.radians(tilt_deg)
    cos_spin, sin_spin = np.cos(spin), np.sin(spin)
    squash = max(0.35, np.cos(tilt))

    xs = (np.arange(columns) + 0.5) / columns * 2.0 - 1.0
    ys = 1.0 - (np.arange(rows) + 0.5) / rows * 2.0
    grid_x, grid_y = np.meshgrid(xs, ys)
    v = grid_y / squash
    radius = np.sqrt(grid_x * grid_x + v * v)
    inside = radius <= 1.0
    rim = inside & (radius >= RIM_EDGE)

    lu = cos_spin * grid_x + sin_spin * v
    lv = -sin_spin * grid_x + cos_spin * v
    logo_u = lu / (LOGO_SCALE * RADIUS)
    logo_v = lv / (LOGO_SCALE * RADIUS)
    inside_logo = (np.abs(logo_u) <= 1.0) & (np.abs(logo_v) <= 1.0)

    samples = []
    for du, dv in ((-0.2, -0.2), (0.2, -0.2), (-0.2, 0.2), (0.2, 0.2)):
        su = np.clip((logo_u + du * 2.0 / columns + 1.0) * 0.5 * (mask.shape[1] - 1), 0, mask.shape[1] - 1).astype(int)
        sv = np.clip((1.0 - (logo_v + dv * 2.0 / rows)) * 0.5 * (mask.shape[0] - 1), 0, mask.shape[0] - 1).astype(int)
        samples.append(mask[sv, su])
    coverage = np.mean(np.stack(samples), axis=0)
    logo = inside & inside_logo & (coverage >= 0.5)

    # Crisp two-tone drawing: at 3 px per glyph mid-tones turn into noise, so
    # the ring is a solid glyph with a brighter sparkle and the bars are "=".
    hotspot = np.exp(-(((grid_x - 0.42) ** 2 + (v - 0.52) ** 2) / 0.16))
    lines: list[str] = []
    for row in range(rows):
        chars: list[str] = []
        for column in range(columns):
            if logo[row, column]:
                chars.append("=")
            elif rim[row, column]:
                chars.append("%" if hotspot[row, column] > 0.55 else "#")
            else:
                chars.append(" ")
        lines.append("".join(chars).rstrip())
    return lines


def _erode(mask: np.ndarray, iterations: int) -> np.ndarray:
    """Binary erosion with a 4-neighbour kernel (no SciPy dependency)."""
    core = mask.copy()
    for _ in range(max(0, iterations)):
        padded = np.pad(core, 1, mode="constant", constant_values=False)
        core = (
            padded[1:-1, 1:-1]
            & padded[:-2, 1:-1]
            & padded[2:, 1:-1]
            & padded[1:-1, :-2]
            & padded[1:-1, 2:]
        )
    return core


def _frame_to_logo_ascii(
    rgba: np.ndarray,
    ink: np.ndarray | None,
    columns: int,
    rows: int,
) -> list[str]:
    """Keep only the logotype bars and the rim; everything else is space.

    The user asked for a radical look: the coin field is removed, the bars and
    the outer board float on an empty background.
    """
    if np.issubdtype(rgba.dtype, np.floating):
        rgba_u8 = np.clip(rgba * 255.0, 0, 255).astype(np.uint8)
    else:
        rgba_u8 = rgba.astype(np.uint8)
    image = Image.fromarray(rgba_u8, mode="RGBA").resize(
        (columns, rows), Image.Resampling.BOX
    )
    rgb = np.asarray(image, dtype=float) / 255.0
    values = np.clip(
        rgb[:, :, 0] * 0.299 + rgb[:, :, 1] * 0.587 + rgb[:, :, 2] * 0.114, 0.0, 1.0
    )
    covered = rgb[:, :, 3] >= 0.35
    bars = np.zeros_like(covered)
    if ink is not None:
        ink_image = Image.fromarray(
            np.clip(ink * 255.0, 0, 255).astype(np.uint8), mode="L"
        )
        bars = (
            np.asarray(
                ink_image.resize((columns, rows), Image.Resampling.BOX), dtype=float
            )
            / 255.0
            >= 0.45
        )
        if bars.sum() > 0.55 * max(1, int(covered.sum())):
            bars = ~bars & covered
    rim = covered & ~_erode(covered, 2)
    keep = rim | bars
    ramp = COIN_RAMP
    lines: list[str] = []
    for row in range(rows):
        chars: list[str] = []
        for column in range(columns):
            if not keep[row, column]:
                chars.append(" ")
                continue
            value = float(values[row, column])
            if rim[row, column]:
                index = 7
            else:
                index = 8
            chars.append(ramp[index])
        lines.append("".join(chars).rstrip())
    return lines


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

    ramp = COIN_RAMP

    # Show a controlled share of the coin: always between 20% and 60% of its
    # silhouette, aimed at 45%.  A per-frame luminance quantile makes the share
    # independent of rotation, so the coin never turns into a thin sliver or a
    # fully lit disc.
    covered = coverage >= 0.5
    stretched = np.clip((values - 0.10) * 1.55, 0.0, 1.0)
    visible = covered & (stretched > 0.05)
    covered_count = int(covered.sum())
    if covered_count:
        share = float(visible.sum()) / covered_count
        if share < MIN_VISIBLE_SHARE or share > MAX_VISIBLE_SHARE:
            # Clamp the revealed share into the 20-60% band by revealing the
            # brightest 45% of the silhouette by rank (works even for a nearly
            # black frame, so the coin never disappears completely).
            flat = values[covered]
            count = max(1, int(round(TARGET_VISIBLE_SHARE * covered_count)))
            order = np.argsort(flat)[::-1][:count]
            picked = np.zeros(covered_count, dtype=bool)
            picked[order] = True
            visible = np.zeros_like(covered)
            visible[covered] = picked
            cut = float(flat[order[-1]])
            stretched = np.clip((values - cut) * 2.2, 0.0, 1.0)

    lines: list[str] = []
    for row in range(rows):
        chars: list[str] = []
        for column in range(columns):
            if not visible[row, column]:
                chars.append(" ")
                continue
            # Lift the midtones so the lit metal reads as dense glyphs.
            value = float(stretched[row, column]) ** 0.55
            index = int(round(value * (len(ramp) - 1)))
            chars.append(ramp[max(1, min(len(ramp) - 1, index))])
        lines.append("".join(chars).rstrip())
    return lines


def _schematic_pieces() -> list[tuple[float, float, float, float]]:
    """Ten logotype plates, proportions traced from the reference artwork.

    Units are coin radii; the rim is 0.912..1.0, every plate is 0.14 high with
    a 0.042 vertical gap, and the two top rows are single bars shifted right.
    """
    rows = (
        (-0.160, 0.556, None, None),
        (-0.160, 0.556, None, None),
        (-0.552, 0.156, 0.228, 0.556),
        (-0.508, 0.196, 0.268, 0.556),
        (-0.460, 0.240, 0.316, 0.556),
        (-0.552, 0.156, 0.228, 0.556),
    )
    height = 0.140
    gap = 0.042
    step = height + gap
    top = 0.572 - height * 0.5
    pieces: list[tuple[float, float, float, float]] = []
    for index, (left0, left1, right0, right1) in enumerate(rows):
        y = top - index * step
        pieces.append(((left0 + left1) * 0.5, y, (left1 - left0) * 0.5, height * 0.5))
        if right0 is not None:
            pieces.append(((right0 + right1) * 0.5, y, (right1 - right0) * 0.5, height * 0.5))
    return pieces


def _render_schematic_frame(angle_deg: float, size: int) -> np.ndarray:
    """Ray-cast the eleven extruded plates with a metallic shader."""
    theta = math.radians(angle_deg)
    ax, ay, az = theta, 2.0 * theta, 3.0 * theta
    cx, sx = math.cos(ax), math.sin(ax)
    cy, sy = math.cos(ay), math.sin(ay)
    cz, sz = math.cos(az), math.sin(az)
    rx = np.asarray([[1.0, 0.0, 0.0], [0.0, cx, -sx], [0.0, sx, cx]])
    ry = np.asarray([[cy, 0.0, sy], [0.0, 1.0, 0.0], [-sy, 0.0, cy]])
    rz = np.asarray([[cz, -sz, 0.0], [sz, cz, 0.0], [0.0, 0.0, 1.0]])
    rotation = rz @ ry @ rx

    ys, xs = np.mgrid[1:-1:complex(size), -1:1:complex(size)]
    directions = np.stack([xs * TAN_HALF, ys * TAN_HALF, -np.ones_like(xs)], axis=-1).reshape(-1, 3)
    directions /= np.linalg.norm(directions, axis=1, keepdims=True)
    local_o = np.asarray([0.0, 0.0, CAMERA_Z]) @ rotation
    local_d = directions @ rotation

    best = np.full(directions.shape[0], np.inf)
    normal = np.zeros_like(directions)
    kind = np.zeros(directions.shape[0], dtype=np.int8)

    # World-space normals for the shading of each face (axis aligned locally).
    axes_world = rotation.T

    def trace(center_x, center_y, half_x, half_y):
        nonlocal best, normal, kind
        half_z = 0.10 * 0.5
        origin = local_o - np.asarray([center_x, center_y, 0.0])
        with np.errstate(divide="ignore", invalid="ignore"):
            inv = 1.0 / local_d
            t1 = (-np.asarray([half_x, half_y, half_z]) - origin) * inv
            t2 = (np.asarray([half_x, half_y, half_z]) - origin) * inv
        tmin = np.nanmax(np.minimum(t1, t2), axis=1)
        tmax = np.nanmin(np.maximum(t1, t2), axis=1)
        hit = (tmax >= np.maximum(tmin, 0.0)) & (tmin > 0.0) & np.isfinite(tmin)
        better = hit & (tmin < best)
        if not np.any(better):
            return
        best[better] = tmin[better]
        pick = np.argmax(np.minimum(t1, t2), axis=1)
        sign = np.where((t1[np.arange(hit.size), pick] > t2[np.arange(hit.size), pick]), 1.0, -1.0)
        local_n = np.zeros((int(better.sum()), 3))
        local_n[np.arange(local_n.shape[0]), pick[better]] = sign[better]
        # Rounded bevel: tilt the face normal towards the piece edges, so the
        # key highlight runs along every plate border like polished metal.
        hit_local = origin + tmin[:, None] * local_d
        ex = np.clip((np.abs(hit_local[:, 0]) / half_x - 0.68) / 0.32, 0.0, 1.0)
        ey = np.clip((np.abs(hit_local[:, 1]) / half_y - 0.68) / 0.32, 0.0, 1.0)
        bevel = np.stack(
            [np.sign(hit_local[:, 0]) * ex, np.sign(hit_local[:, 1]) * ey, np.zeros_like(ex)],
            axis=1,
        ) * 0.55
        caps = pick[better] == 2
        local_n[caps] += bevel[better][caps]
        norm = np.linalg.norm(local_n, axis=1, keepdims=True)
        local_n /= np.maximum(norm, 1e-6)
        normal[better] = local_n @ axes_world.T
        kind[better] = 1

    # The hoop is a rectangular-section annulus: two flat caps plus an
    # implicit side wall.  Caps are analytic planes, so the ring stays crisp.
    half_z = 0.10 * 0.5
    for sign in (1.0, -1.0):
        with np.errstate(divide="ignore", invalid="ignore"):
            t_cap = (sign * half_z - local_o[2]) / local_d[:, 2]
        hx = local_o[0] + t_cap * local_d[:, 0]
        hy = local_o[1] + t_cap * local_d[:, 1]
        rr = np.hypot(hx, hy)
        ok = (t_cap > 0.0) & np.isfinite(t_cap) & (rr >= 0.912) & (rr <= 1.004)
        better = ok & (t_cap < best)
        if np.any(better):
            best[better] = t_cap[better]
            radial = np.stack([hx, hy, np.zeros_like(hx)], axis=1)
            radial /= np.maximum(np.linalg.norm(radial, axis=1, keepdims=True), 1e-6)
            # The ring is slightly domed: highlight rolls around the band.
            dome = ((rr - 0.958) / 0.046) * 0.55
            local_n = radial * dome[:, None] + np.stack(
                [np.zeros_like(hx), np.zeros_like(hx), np.full_like(hx, sign)], axis=1
            )
            local_n /= np.maximum(np.linalg.norm(local_n, axis=1, keepdims=True), 1e-6)
            normal[better] = local_n[better] @ axes_world.T
            kind[better] = 1
    # Outer wall of the rim: it connects the front and the back caps into
    # one solid band with a rectangular cross-section.
    a = local_d[:, 0] ** 2 + local_d[:, 1] ** 2
    b = 2.0 * (local_o[0] * local_d[:, 0] + local_o[1] * local_d[:, 1])
    c = local_o[0] ** 2 + local_o[1] ** 2 - 1.0
    with np.errstate(divide="ignore", invalid="ignore"):
        disc = b * b - 4.0 * a * c
        root = np.sqrt(np.maximum(disc, 0.0))
        t_wall = (-b - root) / (2.0 * a)
    wz = local_o[2] + t_wall * local_d[:, 2]
    wall_ok = (disc > 0.0) & (a > 1e-9) & (t_wall > 0.0) & (np.abs(wz) <= half_z)
    better = wall_ok & (t_wall < best)
    if np.any(better):
        best[better] = t_wall[better]
        wx = local_o[0] + t_wall * local_d[:, 0]
        wy = local_o[1] + t_wall * local_d[:, 1]
        local_n = np.stack([wx, wy, np.zeros_like(wx)], axis=-1)
        local_n /= np.maximum(np.linalg.norm(local_n, axis=1, keepdims=True), 1e-6)
        normal[better] = local_n[better] @ axes_world.T
        kind[better] = 1
    for piece in _schematic_pieces():
        trace(*piece)

    hit = np.isfinite(best)
    view = np.asarray([0.0, 0.0, 1.0])
    light = np.asarray([0.45, 0.65, 0.62])
    light /= np.linalg.norm(light)
    half_v = light + view
    half_v /= np.linalg.norm(half_v)
    ndotl = np.clip(normal @ light, 0.0, 1.0)
    ndoth = np.clip(normal @ half_v, 0.0, 1.0)
    ndotv = np.clip(normal @ view, 0.0, 1.0)
    # Polished silver: a dark metal body, a hard key highlight from the upper
    # right, a soft fill from the lower left and a Fresnel rim that brightens
    # every silhouette edge.
    key = np.array([0.55, 0.62, 0.56], dtype=float)
    key /= np.linalg.norm(key)
    fill = np.array([-0.62, 0.12, 0.42], dtype=float)
    fill /= np.linalg.norm(fill)
    half_key = key + np.array([0.0, 0.0, 1.0])
    half_key /= np.linalg.norm(half_key)
    half_fill = fill + np.array([0.0, 0.0, 1.0])
    half_fill /= np.linalg.norm(half_fill)
    ndotl_key = np.clip(normal @ key, 0.0, 1.0)
    ndoth_key = np.clip(normal @ half_key, 0.0, 1.0)
    ndoth_fill = np.clip(normal @ half_fill, 0.0, 1.0)
    colour = (
        0.06
        + 0.20 * ndotl_key
        + 2.30 * ndoth_key**42
        + 0.30 * ndoth_fill**14
        + 0.45 * (1.0 - ndotv) ** 2.6
    )
    colour = np.clip(colour, 0.0, 1.0) * hit

    out = np.zeros((size * size, 4), dtype=float)
    out[:, 0] = colour
    out[:, 1] = colour
    out[:, 2] = colour
    out[:, 3] = hit.astype(float)
    return out.reshape(size, size, 4)


def render(columns: int, rows: int, frames: int, render_size: int, output: Path) -> list[list[str]]:
    """Render all frames and write the text asset."""
    mask = _logo_mask()
    field = _face_field(mask, render_size)
    all_frames: list[list[str]] = []
    for index in range(frames):
        angle = 360.0 * index / frames
        rgba = _render_schematic_frame(angle, max(columns * 8, 320))
        all_frames.append(_frame_to_ascii_wide(rgba, columns, rows))
        print(f"frame {index + 1}/{frames} ({angle:.1f}°)", flush=True)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as handle:
        handle.write(f"PHOENIX-COIN3D {columns} {rows} {frames}\n")
        for frame in all_frames:
            handle.write("# frame\n")
            for line in frame:
                handle.write(line + "\n")
    return all_frames


def _frame_to_ascii_wide(
    rgba: np.ndarray, columns: int, rows: int, ink: np.ndarray | None = None
) -> list[str]:
    """Map a metallic 3D frame onto the wide character ramp.

    The luminance is tone-mapped with a slight gamma lift so the dark side
    still shows the silhouette, then indexed into a ~70-character ramp of
    typable symbols.  Alpha below the coverage threshold stays transparent.
    """
    lum = np.clip(rgba[:, :, 0], 0.0, 1.0)
    alpha = rgba[:, :, 3]
    image = Image.fromarray((lum * 255.0).astype(np.uint8), mode="L")
    cover = Image.fromarray(((alpha > 0.5) * 255).astype(np.uint8), mode="L")
    small = np.asarray(image.resize((columns, rows), Image.Resampling.LANCZOS), dtype=float) / 255.0
    covered = (
        np.asarray(cover.resize((columns, rows), Image.Resampling.BOX), dtype=float) / 255.0
        >= 0.35
    )
    ramp = COIN_RAMP
    value = np.clip((small - 0.03) * 1.15, 0.0, 1.0) ** 0.82
    if np.any(covered):
        # Keep the geometry intact but compress the tonal range so the lit
        # metal stays inside a 20-60% band of the model instead of blowing out.
        low = float(np.percentile(value[covered], 25.0))
        high = float(np.percentile(value[covered], 75.0))
        span = max(0.08, high - low)
        value = np.clip((value - low) / span * 0.55 + 0.18, 0.0, 1.0)
    if ink is not None:
        ink_small = np.asarray(
            Image.fromarray(((ink > 0.5) * 255).astype(np.uint8), mode="L").resize(
                (columns, rows), Image.Resampling.BOX
            ),
            dtype=float,
        ) / 255.0
        value = np.where(ink_small >= 0.5, 0.72, value)
    levels = 12
    slots = np.linspace(1, len(ramp) - 1, levels).astype(int)
    index = np.clip((value * (levels - 1)).astype(int), 0, levels - 1)
    index = slots[index]
    lines: list[str] = []
    for row in range(rows):
        chars = [
            ramp[index[row, column]] if covered[row, column] else " "
            for column in range(columns)
        ]
        lines.append("".join(chars))
    return lines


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

    mask = _logo_mask()
    field = _face_field(mask, args.size)
    if args.preview:
        rgba, _ink = _render_frame(0, args.size, field)
        save_preview(rgba, args.preview)
        print(f"saved preview {args.preview}")
        return
    render(args.columns, args.rows, args.frames, args.size, args.out)
    print(f"saved {args.out}")


if __name__ == "__main__":
    main()
