"""
Theme-coloured vector glyphs for the application stylesheet.

Qt stylesheets can only draw arrows, check marks and tree branch indicators
from image files once a widget's sub-controls are restyled.  This module writes
small SVG files (coloured for the active theme) into a per-user cache folder
and returns paths that can be used in ``url(...)`` QSS expressions.
"""

import hashlib
import os
import tempfile
from typing import Dict

from PySide6.QtGui import QIcon

_SVG_HEADER = '<svg xmlns="http://www.w3.org/2000/svg" width="{s}" height="{s}" viewBox="0 0 16 16">'

# Each template receives {c} (colour) and is drawn on a 16x16 grid.
_TEMPLATES: Dict[str, str] = {
    "chevron-down": '<path d="M4 6l4 4 4-4" fill="none" stroke="{c}" stroke-width="1.6" '
                    'stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-up": '<path d="M4 10l4-4 4 4" fill="none" stroke="{c}" stroke-width="1.6" '
                  'stroke-linecap="round" stroke-linejoin="round"/>',
    "chevron-right": '<path d="M6 4l4 4-4 4" fill="none" stroke="{c}" stroke-width="1.6" '
                     'stroke-linecap="round" stroke-linejoin="round"/>',
    "check": '<path d="M3.5 8.5l3 3 6-7" fill="none" stroke="{c}" stroke-width="2" '
             'stroke-linecap="round" stroke-linejoin="round"/>',
    "dash": '<path d="M4 8h8" fill="none" stroke="{c}" stroke-width="2" stroke-linecap="round"/>',
    "dot": '<circle cx="8" cy="8" r="3.5" fill="{c}"/>',
    "close": '<path d="M4.5 4.5l7 7M11.5 4.5l-7 7" fill="none" stroke="{c}" stroke-width="1.6" '
             'stroke-linecap="round"/>',
    "float": '<rect x="3.5" y="5.5" width="7" height="7" rx="1" fill="none" stroke="{c}" stroke-width="1.3"/>'
             '<path d="M6 3.5h6.5V10" fill="none" stroke="{c}" stroke-width="1.3"/>',
    "gear": '<path d="M8 1.5l1.1 1.6 1.9-.4.4 1.9 1.6 1.1-.8 1.8.8 1.8-1.6 1.1-.4 1.9-1.9-.4L8 14.5l-1.1-1.6'
            '-1.9.4-.4-1.9-1.6-1.1.8-1.8-.8-1.8 1.6-1.1.4-1.9 1.9.4z" fill="none" stroke="{c}" '
            'stroke-width="1.2" stroke-linejoin="round"/><circle cx="8" cy="8" r="2.2" fill="none" '
            'stroke="{c}" stroke-width="1.2"/>',
    "contrast": '<circle cx="8" cy="8" r="6" fill="none" stroke="{c}" stroke-width="1.3"/>'
                '<path d="M8 2a6 6 0 0 1 0 12z" fill="{c}"/>',
    "file-new": '<path d="M4 1.5h5l3 3v10H4z" fill="none" stroke="{c}" stroke-width="1.3" stroke-linejoin="round"/>'
                '<path d="M9 1.5v3h3" fill="none" stroke="{c}" stroke-width="1.3" stroke-linejoin="round"/>',
    "folder-open": '<path d="M1.5 4h4.5l1.5 1.5h7v8h-13z" fill="none" stroke="{c}" stroke-width="1.3" '
                   'stroke-linejoin="round"/>',
    "save": '<path d="M2.5 2.5h9l2 2v9h-11z" fill="none" stroke="{c}" stroke-width="1.3" stroke-linejoin="round"/>'
            '<rect x="5" y="2.5" width="5" height="3.5" fill="none" stroke="{c}" stroke-width="1.2"/>'
            '<rect x="4.5" y="9" width="7" height="4.5" fill="none" stroke="{c}" stroke-width="1.2"/>',
    "plus": '<path d="M8 3v10M3 8h10" fill="none" stroke="{c}" stroke-width="1.8" stroke-linecap="round"/>',
    "import": '<path d="M8 2v8M4.5 6.5L8 10l3.5-3.5" fill="none" stroke="{c}" stroke-width="1.6" '
              'stroke-linecap="round" stroke-linejoin="round"/>'
              '<path d="M2.5 11v2.5h11V11" fill="none" stroke="{c}" stroke-width="1.4" stroke-linecap="round"/>',
    "layout-reset": '<rect x="2" y="2.5" width="12" height="11" rx="1.5" fill="none" stroke="{c}" '
                    'stroke-width="1.3"/><path d="M6 2.5v11M6 9h8" fill="none" stroke="{c}" stroke-width="1.3"/>',
}


def _cache_dir() -> str:
    base = os.path.join(tempfile.gettempdir(), "scada_scout_theme_icons")
    os.makedirs(base, exist_ok=True)
    return base


def glyph_path(name: str, color: str, size: int = 16) -> str:
    """Return a forward-slash path to an SVG glyph in ``color`` (written on first use)."""
    template = _TEMPLATES[name]
    svg = _SVG_HEADER.format(s=size) + template.format(c=color) + "</svg>"
    digest = hashlib.md5(svg.encode("utf-8")).hexdigest()[:10]
    path = os.path.join(_cache_dir(), f"{name}-{digest}.svg")
    if not os.path.exists(path):
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(svg)
    return path.replace("\\", "/")


def glyph_icon(name: str, color: str) -> QIcon:
    """Return a QIcon for a glyph (vector, so it stays crisp at any DPI)."""
    return QIcon(glyph_path(name, color, 24))
