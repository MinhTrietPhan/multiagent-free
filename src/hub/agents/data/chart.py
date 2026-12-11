"""Bar and line charts as standalone SVG files (no plotting library). Open them in a browser or VS Code."""
from __future__ import annotations

import re
import time
from html import escape
from pathlib import Path

from ...memory.store import data_dir
from .table import fmt

WIDTH, BAR_H, LINE_H = 760, 26, 360
INK, MUTED, GRID, ACCENT = "#1f2933", "#6b7785", "#e4e7eb", "#2f6fdb"
FONT = "font-family='Segoe UI, Arial, sans-serif'"


def charts_dir() -> Path:
    path = data_dir() / "charts"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _numbers(rows: list[list], index: int) -> list[float]:
    return [float(r[index]) if isinstance(r[index], (int, float)) and not isinstance(r[index], bool) else 0.0
            for r in rows]


def bar_svg(title: str, labels: list[str], values: list[float], unit: str) -> str:
    left, right, top = 200, 90, 56
    height = top + BAR_H * len(values) + 30
    span = max((abs(v) for v in values), default=1) or 1
    plot = WIDTH - left - right
    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{WIDTH}' height='{height}' viewBox='0 0 {WIDTH} {height}'>",
             "<rect width='100%' height='100%' fill='white'/>",
             f"<text x='16' y='28' {FONT} font-size='16' font-weight='600' fill='{INK}'>{escape(title)}</text>",
             f"<text x='16' y='46' {FONT} font-size='12' fill='{MUTED}'>{escape(unit)}</text>"]
    for i, (label, value) in enumerate(zip(labels, values)):
        y = top + i * BAR_H
        width = max(1.0, plot * abs(value) / span)
        parts += [f"<text x='{left - 8}' y='{y + 17}' {FONT} font-size='12' fill='{INK}' text-anchor='end'>"
                  f"{escape(label[:28])}</text>",
                  f"<rect x='{left}' y='{y + 4}' width='{width:.1f}' height='{BAR_H - 8}' rx='3' fill='{ACCENT}'/>",
                  f"<text x='{left + width + 6:.1f}' y='{y + 17}' {FONT} font-size='12' fill='{MUTED}'>"
                  f"{escape(fmt(value))}</text>"]
    parts.append("</svg>")
    return "\n".join(parts)


def line_svg(title: str, labels: list[str], values: list[float], unit: str) -> str:
    left, right, top, bottom = 70, 30, 56, 60
    plot_w, plot_h = WIDTH - left - right, LINE_H - top - bottom
    low, high = min(values + [0.0]), max(values + [0.0])
    span = (high - low) or 1
    step = plot_w / max(1, len(values) - 1)

    def y(v):
        return top + plot_h - (v - low) / span * plot_h

    points = " ".join(f"{left + i * step:.1f},{y(v):.1f}" for i, v in enumerate(values))
    parts = [f"<svg xmlns='http://www.w3.org/2000/svg' width='{WIDTH}' height='{LINE_H}' viewBox='0 0 {WIDTH} {LINE_H}'>",
             "<rect width='100%' height='100%' fill='white'/>",
             f"<text x='16' y='28' {FONT} font-size='16' font-weight='600' fill='{INK}'>{escape(title)}</text>",
             f"<text x='16' y='46' {FONT} font-size='12' fill='{MUTED}'>{escape(unit)}</text>"]
    for k in range(5):
        value = low + span * k / 4
        parts += [f"<line x1='{left}' x2='{WIDTH - right}' y1='{y(value):.1f}' y2='{y(value):.1f}' stroke='{GRID}'/>",
                  f"<text x='{left - 6}' y='{y(value) + 4:.1f}' {FONT} font-size='11' fill='{MUTED}' "
                  f"text-anchor='end'>{escape(fmt(value))}</text>"]
    parts.append(f"<polyline points='{points}' fill='none' stroke='{ACCENT}' stroke-width='2.5'/>")
    every = max(1, len(labels) // 12)
    for i, (label, value) in enumerate(zip(labels, values)):
        x = left + i * step
        parts.append(f"<circle cx='{x:.1f}' cy='{y(value):.1f}' r='3' fill='{ACCENT}'/>")
        if i % every == 0:
            parts.append(f"<text x='{x:.1f}' y='{LINE_H - bottom + 18}' {FONT} font-size='11' fill='{MUTED}' "
                         f"text-anchor='middle'>{escape(label[:10])}</text>")
    parts.append("</svg>")
    return "\n".join(parts)


def save_chart(kind: str, title: str, columns: list[str], rows: list[list], groups: int) -> Path | None:
    """First group column as labels, first metric as values. None when there is nothing to draw."""
    if not rows or groups < 1 or len(columns) <= groups:
        return None
    labels = [" / ".join(fmt(v) for v in r[:groups]) for r in rows]
    values = _numbers(rows, groups)
    svg = (line_svg if kind == "line" else bar_svg)(title, labels[:40], values[:40], columns[groups])
    import unicodedata
    ascii_title = unicodedata.normalize("NFD", title.replace("đ", "d").replace("Đ", "D"))
    ascii_title = "".join(c for c in ascii_title if unicodedata.category(c) != "Mn").casefold()
    name = re.sub(r"[^a-z0-9]+", "-", ascii_title).strip("-")[:40] or "chart"
    path = charts_dir() / f"{name}-{time.strftime('%Y%m%d-%H%M%S')}.svg"
    path.write_text(svg, encoding="utf-8")
    return path
