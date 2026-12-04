"""Render ASCII coin frames into PNG files for quick visual checks.

Usage:
    .venv\\Scripts\\python.exe tools\\ascii_preview.py --out docs\\screenshots
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter
from PyQt6.QtWidgets import QApplication

from phoenix_gui.core.ascii_art import build_frames


def render_frame(frame: tuple[str, ...], width: int, height: int, color: QColor) -> QImage:
    """Paint one frame onto a dark image."""
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#0A0C10"))
    rows = len(frame)
    columns = len(frame[0])
    font = QFont("Consolas")
    font.setStyleHint(QFont.StyleHint.Monospace)
    size = max(5, min(18, int(min(width / columns / 0.72, height / rows / 1.45))))
    font.setPixelSize(size)
    metrics = QFontMetrics(font)
    advance = max(1, metrics.horizontalAdvance("█"))
    line_height = max(size + 2, metrics.height())
    painter = QPainter(image)
    painter.setFont(font)
    painter.setPen(color)
    left = (width - advance * columns) / 2.0
    top = (height - line_height * rows) / 2.0
    for row, text in enumerate(frame):
        painter.drawText(
            QRectF(left, top + row * line_height, advance * columns, line_height),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            text,
        )
    painter.end()
    return image


def main() -> None:
    """Write preview images for several rotation angles."""
    parser = argparse.ArgumentParser(description="Render ASCII coin previews")
    parser.add_argument("--out", default="docs/screenshots", help="output directory")
    parser.add_argument("--width", type=int, default=900)
    parser.add_argument("--height", type=int, default=640)
    args = parser.parse_args()
    app = QApplication.instance() or QApplication([])  # noqa: F841 - needs QGuiApplication
    output = Path(args.out)
    output.mkdir(parents=True, exist_ok=True)
    frames = build_frames()
    for index in (0, 8, 16, 24, 32):
        image = render_frame(
            frames[index], args.width, args.height, QColor(167, 177, 194, 150)
        )
        target = output / f"ascii-coin-{index:02d}.png"
        image.save(str(target))
        print(target)


if __name__ == "__main__":
    main()
