"""
Professional styling for SCADA Scout application.

Dynamic QSS stylesheet generation for the Epic Dark and Epic Bright themes.

Design rules applied here:
  * Window/panel colours come from the QPalette (see ``build_palette``), so plain
    container widgets stay transparent and labels never show "boxes" behind them.
  * Buttons are neutral by default.  Only the dialog's default button and
    buttons tagged ``class="primary"``/``"success"``/``"danger"`` get a colour,
    so the main action in every dialog stands out.
  * Borders never change width on hover/focus (no layout jitter); focus is shown
    by colour only.
  * All sizes come from ``UiMetrics`` (driven by Settings > Layout) so a theme
    toggle never loses the user's size preferences.
"""

from dataclasses import dataclass
from typing import Dict, Optional

from PySide6.QtGui import QColor, QPalette

from .theme_presets import ThemeType, ColorRole
from .theme_icons import glyph_path


@dataclass
class UiMetrics:
    """Control sizing, in device-independent pixels (Qt applies DPI scaling)."""
    button_height: int = 30      # total height of push buttons
    button_padding: int = 12     # horizontal padding inside push buttons
    input_height: int = 28       # total height of line edits / combos / spin boxes
    input_padding: int = 6       # horizontal padding inside inputs
    border_radius: int = 4
    style_variant: str = "Modern"  # Modern | Classic | Flat

    @classmethod
    def from_settings(cls, settings) -> "UiMetrics":
        """Build metrics from QSettings("ScadaScout", "UI"), clamped to sane ranges."""
        def _int(key, default, lo, hi):
            try:
                value = int(settings.value(key, default))
            except (TypeError, ValueError):
                value = default
            return max(lo, min(hi, value))

        return cls(
            button_height=_int("button_height", cls.button_height, 22, 48),
            button_padding=_int("button_padding", cls.button_padding, 4, 24),
            input_height=_int("input_height", cls.input_height, 22, 48),
            input_padding=_int("widget_padding", cls.input_padding, 2, 12),
            border_radius=_int("border_radius", cls.border_radius, 0, 12),
            style_variant=str(settings.value("style", cls.style_variant) or cls.style_variant),
        )


def _tokens(theme_type: ThemeType, colors: Dict[ColorRole, str]) -> Dict[str, str]:
    """Derive the surface hierarchy used by both the palette and the stylesheet."""
    dark = theme_type == ThemeType.DARK
    t = {
        "window": colors[ColorRole.SURFACE] if dark else colors[ColorRole.BACKGROUND],
        "base": colors[ColorRole.BACKGROUND] if dark else colors[ColorRole.SURFACE],
        "alt_base": "#131920" if dark else "#F6F8FA",
        "raised": colors[ColorRole.SURFACE_VARIANT] if dark else "#EEF1F4",
        "menu": "#1C2128" if dark else "#FFFFFF",
        "text": colors[ColorRole.TEXT_PRIMARY],
        "text_muted": colors[ColorRole.TEXT_SECONDARY],
        "text_disabled": colors[ColorRole.TEXT_DISABLED],
        "border": colors[ColorRole.BORDER],
        "border_strong": "#3D444D" if dark else "#BCC4CC",
        "focus": colors[ColorRole.INPUT_FOCUS_BORDER] if dark else colors[ColorRole.PRIMARY],
        "accent": colors[ColorRole.PRIMARY],
        "selection": colors[ColorRole.SELECTION],
        "selection_text": colors[ColorRole.SELECTION_TEXT],
        "hover": "#262C36" if dark else "#EAEEF2",
        "btn": colors[ColorRole.SURFACE_VARIANT] if dark else "#F6F8FA",
        "btn_hover": "#30363D" if dark else "#EEF1F4",
        "btn_pressed": "#282E36" if dark else "#E5E8EB",
        "primary_btn": colors[ColorRole.BUTTON_BACKGROUND],
        "primary_btn_hover": colors[ColorRole.BUTTON_HOVER],
        "primary_btn_pressed": colors[ColorRole.BUTTON_PRESSED],
        "danger": "#DA3633" if dark else colors[ColorRole.ERROR],
        "danger_hover": "#F85149" if dark else "#A40E26",
        "success": colors[ColorRole.SUCCESS],
        "warning": colors[ColorRole.WARNING],
        "error": colors[ColorRole.ERROR],
        "on_accent": colors[ColorRole.BACKGROUND] if dark else "#FFFFFF",
        "disabled_bg": colors[ColorRole.DISABLED_BACKGROUND],
    }
    return t


def build_palette(theme_type: ThemeType, colors: Dict[ColorRole, str]) -> QPalette:
    """QPalette matching the stylesheet so un-styled widgets (and Fusion) blend in."""
    t = _tokens(theme_type, colors)
    pal = QPalette()

    def setc(role, value, group=None):
        if group is None:
            pal.setColor(role, QColor(value))
        else:
            pal.setColor(group, role, QColor(value))

    setc(QPalette.Window, t["window"])
    setc(QPalette.WindowText, t["text"])
    setc(QPalette.Base, t["base"])
    setc(QPalette.AlternateBase, t["alt_base"])
    setc(QPalette.ToolTipBase, t["menu"])
    setc(QPalette.ToolTipText, t["text"])
    setc(QPalette.PlaceholderText, t["text_muted"])
    setc(QPalette.Text, t["text"])
    setc(QPalette.Button, t["btn"])
    setc(QPalette.ButtonText, t["text"])
    setc(QPalette.BrightText, t["error"])
    setc(QPalette.Highlight, t["selection"])
    setc(QPalette.HighlightedText, t["selection_text"])
    setc(QPalette.Link, t["accent"])
    setc(QPalette.LinkVisited, t["accent"])
    setc(QPalette.Light, t["btn_hover"])
    setc(QPalette.Midlight, t["raised"])
    setc(QPalette.Mid, t["border"])
    setc(QPalette.Dark, t["border_strong"])
    setc(QPalette.Shadow, "#000000")
    for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText):
        setc(role, t["text_disabled"], QPalette.Disabled)
    setc(QPalette.Base, t["disabled_bg"], QPalette.Disabled)
    setc(QPalette.Highlight, t["border"], QPalette.Disabled)
    return pal


def generate_stylesheet(theme_type: ThemeType,
                        colors: Dict[ColorRole, str],
                        metrics: Optional[UiMetrics] = None) -> str:
    """
    Generate the complete QSS stylesheet for the application.

    Args:
        theme_type: Active theme type
        colors: Dictionary of ColorRole to hex colour mappings
        metrics: Control sizing; defaults to ``UiMetrics()``

    Returns:
        Complete QSS stylesheet string
    """
    m = metrics or UiMetrics()
    t = _tokens(theme_type, colors)
    dark = theme_type == ThemeType.DARK

    # --- sizing -----------------------------------------------------------
    radius = m.border_radius
    if m.style_variant == "Classic":
        radius = max(0, radius // 2)
    elif m.style_variant == "Flat":
        radius = radius + 2
    btn_vpad = 3
    btn_min_h = max(14, m.button_height - 2 * btn_vpad - 2)
    in_vpad = 2
    in_min_h = max(14, m.input_height - 2 * in_vpad - 2)
    btn_border = "none" if m.style_variant == "Flat" else f"1px solid {t['border']}"

    # --- glyphs -----------------------------------------------------------
    g_down = glyph_path("chevron-down", t["text_muted"])
    g_up = glyph_path("chevron-up", t["text_muted"])
    g_right = glyph_path("chevron-right", t["text_muted"])
    g_down_dis = glyph_path("chevron-down", t["text_disabled"])
    g_up_dis = glyph_path("chevron-up", t["text_disabled"])
    g_check = glyph_path("check", t["on_accent"])
    g_check_menu = glyph_path("check", t["accent"])
    g_dash = glyph_path("dash", t["on_accent"])
    g_dot = glyph_path("dot", t["accent"])
    g_close = glyph_path("close", t["text_muted"])
    g_float = glyph_path("float", t["text_muted"])

    return f"""
/* ==================== Global ==================== */
QToolTip {{
    background-color: {t['menu']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    padding: 4px 8px;
}}

/* ==================== Menu bar & menus ==================== */
QMenuBar {{
    background-color: {t['window']};
    color: {t['text']};
    padding: 2px 4px;
    border-bottom: 1px solid {t['border']};
}}
QMenuBar::item {{
    background: transparent;
    padding: 4px 10px;
    border-radius: {radius}px;
}}
QMenuBar::item:selected {{ background-color: {t['hover']}; }}
QMenuBar::item:pressed {{ background-color: {t['raised']}; }}

QMenu {{
    background-color: {t['menu']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    padding: 4px;
}}
QMenu::item {{
    padding: 5px 24px 5px 10px;
    border-radius: {radius}px;
    background: transparent;
}}
QMenu::item:selected {{ background-color: {t['selection']}; color: {t['selection_text']}; }}
QMenu::item:disabled {{ color: {t['text_disabled']}; }}
QMenu::separator {{ height: 1px; background-color: {t['border']}; margin: 4px 6px; }}
QMenu::indicator {{ width: 14px; height: 14px; margin-left: 4px; }}
QMenu::indicator:checked {{ image: url("{g_check_menu}"); }}
QMenu::right-arrow {{ image: url("{g_right}"); width: 12px; height: 12px; }}

/* ==================== Tool bars ==================== */
QToolBar {{
    background-color: {t['window']};
    border: none;
    border-bottom: 1px solid {t['border']};
    padding: 2px 6px;
    spacing: 2px;
}}
QToolBar::separator {{ width: 1px; background-color: {t['border']}; margin: 6px 6px; }}

QToolButton {{
    background-color: transparent;
    color: {t['text']};
    border: 1px solid transparent;
    border-radius: {radius}px;
    padding: 4px;
}}
QToolButton:hover {{ background-color: {t['hover']}; border-color: {t['border']}; }}
QToolButton:pressed {{ background-color: {t['btn_pressed']}; }}
QToolButton:checked {{ background-color: {t['raised']}; border-color: {t['focus']}; }}
QToolButton:disabled {{ color: {t['text_disabled']}; }}
QToolButton[popupMode="1"] {{ padding-right: 14px; }}
QToolButton::menu-button {{ border: none; width: 12px; }}
QToolButton::menu-arrow, QToolButton::menu-indicator {{ image: url("{g_down}"); width: 10px; height: 10px; }}

/* ==================== Push buttons ==================== */
QPushButton {{
    background-color: {t['btn']};
    color: {t['text']};
    border: {btn_border};
    border-radius: {radius}px;
    padding: {btn_vpad}px {m.button_padding}px;
    min-height: {btn_min_h}px;
}}
QPushButton:hover {{ background-color: {t['btn_hover']}; border-color: {t['border_strong']}; }}
QPushButton:pressed {{ background-color: {t['btn_pressed']}; }}
QPushButton:focus {{ border-color: {t['focus']}; }}
QPushButton:checked {{ background-color: {t['raised']}; border-color: {t['focus']}; color: {t['text']}; }}
QPushButton:disabled {{
    background-color: {t['disabled_bg']};
    color: {t['text_disabled']};
    border-color: {t['border']};
}}
QPushButton::menu-indicator {{
    image: url("{g_down}");
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 10px; height: 10px;
    right: 4px;
}}

/* Primary action: dialog default button or explicitly tagged buttons */
QPushButton:default, QPushButton[class="primary"], QPushButton[class="success"] {{
    background-color: {t['primary_btn']};
    color: #FFFFFF;
    border: 1px solid {t['primary_btn']};
}}
QPushButton:default:hover, QPushButton[class="primary"]:hover, QPushButton[class="success"]:hover {{
    background-color: {t['primary_btn_hover']};
    border-color: {t['primary_btn_hover']};
}}
QPushButton:default:pressed, QPushButton[class="primary"]:pressed, QPushButton[class="success"]:pressed {{
    background-color: {t['primary_btn_pressed']};
}}
QPushButton:default:focus, QPushButton[class="primary"]:focus, QPushButton[class="success"]:focus {{
    border-color: {t['focus']};
}}
QPushButton[class="danger"] {{
    background-color: {t['danger']};
    color: #FFFFFF;
    border: 1px solid {t['danger']};
}}
QPushButton[class="danger"]:hover {{ background-color: {t['danger_hover']}; border-color: {t['danger_hover']}; }}
QPushButton[class="secondary"] {{
    background-color: {t['btn']};
    color: {t['text']};
    border: 1px solid {t['border']};
}}
QPushButton:default:disabled, QPushButton[class="primary"]:disabled,
QPushButton[class="success"]:disabled, QPushButton[class="danger"]:disabled {{
    background-color: {t['disabled_bg']};
    color: {t['text_disabled']};
    border-color: {t['border']};
}}
/* Compact square buttons for glyphs such as ✕ … ↻ */
QPushButton[class="icon"] {{
    padding: {btn_vpad}px 4px;
    min-width: {btn_min_h}px;
}}

/* ==================== Inputs ==================== */
QLineEdit, QSpinBox, QDoubleSpinBox, QDateTimeEdit, QTimeEdit, QDateEdit {{
    background-color: {t['base']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    padding: {in_vpad}px {m.input_padding}px;
    min-height: {in_min_h}px;
    selection-background-color: {t['selection']};
    selection-color: {t['selection_text']};
}}
QTextEdit, QPlainTextEdit {{
    background-color: {t['base']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    padding: 2px;
    selection-background-color: {t['selection']};
    selection-color: {t['selection_text']};
}}
QLineEdit:hover, QSpinBox:hover, QDoubleSpinBox:hover, QDateTimeEdit:hover,
QTextEdit:hover, QPlainTextEdit:hover {{ border-color: {t['border_strong']}; }}
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus, QDateTimeEdit:focus,
QTextEdit:focus, QPlainTextEdit:focus {{ border-color: {t['focus']}; }}
QLineEdit:disabled, QSpinBox:disabled, QDoubleSpinBox:disabled, QDateTimeEdit:disabled,
QTextEdit:disabled, QPlainTextEdit:disabled {{
    background-color: {t['disabled_bg']};
    color: {t['text_disabled']};
}}
QLineEdit:read-only {{ background-color: {t['alt_base']}; }}

QSpinBox, QDoubleSpinBox, QDateTimeEdit {{ padding-right: 20px; }}
QSpinBox::up-button, QDoubleSpinBox::up-button, QDateTimeEdit::up-button {{
    subcontrol-origin: border;
    subcontrol-position: top right;
    width: 18px;
    border: none;
    border-left: 1px solid {t['border']};
    border-top-right-radius: {radius}px;
    background: transparent;
}}
QSpinBox::down-button, QDoubleSpinBox::down-button, QDateTimeEdit::down-button {{
    subcontrol-origin: border;
    subcontrol-position: bottom right;
    width: 18px;
    border: none;
    border-left: 1px solid {t['border']};
    border-bottom-right-radius: {radius}px;
    background: transparent;
}}
QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover, QDateTimeEdit::up-button:hover,
QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover, QDateTimeEdit::down-button:hover {{
    background-color: {t['hover']};
}}
QSpinBox::up-arrow, QDoubleSpinBox::up-arrow, QDateTimeEdit::up-arrow {{
    image: url("{g_up}"); width: 10px; height: 10px;
}}
QSpinBox::down-arrow, QDoubleSpinBox::down-arrow, QDateTimeEdit::down-arrow {{
    image: url("{g_down}"); width: 10px; height: 10px;
}}
QSpinBox::up-arrow:disabled, QDoubleSpinBox::up-arrow:disabled {{ image: url("{g_up_dis}"); }}
QSpinBox::down-arrow:disabled, QDoubleSpinBox::down-arrow:disabled {{ image: url("{g_down_dis}"); }}

/* ==================== Combo boxes ==================== */
QComboBox {{
    background-color: {t['base']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    padding: {in_vpad}px 24px {in_vpad}px {m.input_padding}px;
    min-height: {in_min_h}px;
}}
QComboBox:hover {{ border-color: {t['border_strong']}; }}
QComboBox:focus, QComboBox:on {{ border-color: {t['focus']}; }}
QComboBox:disabled {{ background-color: {t['disabled_bg']}; color: {t['text_disabled']}; }}
QComboBox::drop-down {{
    subcontrol-origin: padding;
    subcontrol-position: center right;
    width: 22px;
    border: none;
}}
QComboBox::down-arrow {{ image: url("{g_down}"); width: 12px; height: 12px; }}
QComboBox::down-arrow:disabled {{ image: url("{g_down_dis}"); }}
QComboBox QAbstractItemView {{
    background-color: {t['menu']};
    color: {t['text']};
    border: 1px solid {t['border']};
    selection-background-color: {t['selection']};
    selection-color: {t['selection_text']};
    outline: none;
    padding: 2px;
}}

/* ==================== Check boxes & radio buttons ==================== */
QCheckBox, QRadioButton {{ color: {t['text']}; spacing: 6px; background: transparent; }}
QCheckBox:disabled, QRadioButton:disabled {{ color: {t['text_disabled']}; }}
QCheckBox::indicator, QRadioButton::indicator, QGroupBox::indicator {{
    width: 14px;
    height: 14px;
    border: 1px solid {t['border_strong']};
    background-color: {t['base']};
}}
QCheckBox::indicator, QGroupBox::indicator {{ border-radius: 3px; }}
QRadioButton::indicator {{ border-radius: 8px; }}
QCheckBox::indicator:hover, QRadioButton::indicator:hover, QGroupBox::indicator:hover {{ border-color: {t['focus']}; }}
QCheckBox::indicator:checked, QGroupBox::indicator:checked {{
    background-color: {t['accent']};
    border-color: {t['accent']};
    image: url("{g_check}");
}}
QCheckBox::indicator:indeterminate {{
    background-color: {t['accent']};
    border-color: {t['accent']};
    image: url("{g_dash}");
}}
QRadioButton::indicator:checked {{ border-color: {t['accent']}; image: url("{g_dot}"); }}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background-color: {t['disabled_bg']};
    border-color: {t['border']};
}}

/* ==================== Sliders & progress ==================== */
QSlider::groove:horizontal {{ height: 4px; background-color: {t['raised']}; border-radius: 2px; }}
QSlider::sub-page:horizontal {{ background-color: {t['accent']}; border-radius: 2px; }}
QSlider::handle:horizontal {{
    background-color: {t['accent']};
    width: 14px; height: 14px;
    margin: -5px 0;
    border-radius: 7px;
}}
QProgressBar {{
    background-color: {t['raised']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    text-align: center;
    color: {t['text']};
    min-height: 14px;
}}
QProgressBar::chunk {{ background-color: {t['accent']}; border-radius: {max(0, radius - 1)}px; }}

/* ==================== Item views ==================== */
QTreeView, QTableView, QListView, QTreeWidget, QTableWidget, QListWidget {{
    background-color: {t['base']};
    alternate-background-color: {t['alt_base']};
    color: {t['text']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    gridline-color: {t['border']};
    selection-background-color: {t['selection']};
    selection-color: {t['selection_text']};
    outline: none;
}}
QTreeView::item, QListView::item {{ padding: 2px 2px; border: none; }}
QTableView::item {{ padding: 0px 4px; border: none; }}
QTreeView::item:hover, QTableView::item:hover, QListView::item:hover {{ background-color: {t['hover']}; }}
QTreeView::item:selected, QTableView::item:selected, QListView::item:selected {{
    background-color: {t['selection']};
    color: {t['selection_text']};
}}
QTreeView::item:selected:!active, QTableView::item:selected:!active, QListView::item:selected:!active {{
    background-color: {t['raised']};
    color: {t['text']};
}}
QTreeView::branch {{ background: transparent; }}
QTreeView::branch:selected {{ background-color: {t['selection']}; }}
QTreeView::branch:has-children:!has-siblings:closed,
QTreeView::branch:closed:has-children:has-siblings {{
    border-image: none;
    image: url("{g_right}");
}}
QTreeView::branch:open:has-children:!has-siblings,
QTreeView::branch:open:has-children:has-siblings {{
    border-image: none;
    image: url("{g_down}");
}}

QHeaderView {{ background-color: {t['raised']}; border: none; }}
QHeaderView::section {{
    background-color: {t['raised']};
    color: {t['text']};
    padding: 4px 8px;
    border: none;
    border-right: 1px solid {t['border']};
    border-bottom: 1px solid {t['border']};
    font-weight: 600;
}}
QHeaderView::section:hover {{ background-color: {t['btn_hover']}; }}
QHeaderView::up-arrow {{ image: url("{g_up}"); width: 10px; height: 10px; }}
QHeaderView::down-arrow {{ image: url("{g_down}"); width: 10px; height: 10px; }}
QTableCornerButton::section {{ background-color: {t['raised']}; border: none; }}

/* ==================== Tabs ==================== */
QTabWidget::pane {{
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    background-color: {t['window']};
    top: -1px;
}}
QTabBar {{ qproperty-drawBase: 0; }}
QTabBar::tab {{
    background: transparent;
    color: {t['text_muted']};
    padding: 6px 14px;
    border: none;
    border-bottom: 2px solid transparent;
    margin-right: 2px;
}}
QTabBar::tab:hover {{ color: {t['text']}; background-color: {t['hover']}; }}
QTabBar::tab:selected {{ color: {t['text']}; border-bottom: 2px solid {t['accent']}; }}
QTabBar::tab:disabled {{ color: {t['text_disabled']}; }}
QTabBar::close-button {{ image: url("{g_close}"); subcontrol-position: right; }}
QTabBar::close-button:hover {{ background-color: {t['btn_hover']}; border-radius: 3px; }}
QTabBar QToolButton {{ background-color: {t['window']}; border: none; }}

/* ==================== Scroll bars ==================== */
QScrollBar:vertical {{ background: transparent; width: 10px; margin: 0; }}
QScrollBar:horizontal {{ background: transparent; height: 10px; margin: 0; }}
QScrollBar::handle:vertical {{ background-color: {t['border_strong']}; border-radius: 4px; min-height: 24px; margin: 1px; }}
QScrollBar::handle:horizontal {{ background-color: {t['border_strong']}; border-radius: 4px; min-width: 24px; margin: 1px; }}
QScrollBar::handle:hover {{ background-color: {t['text_muted']}; }}
QScrollBar::add-line, QScrollBar::sub-line {{ width: 0px; height: 0px; }}
QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}

/* ==================== Group boxes ==================== */
QGroupBox {{
    border: 1px solid {t['border']};
    border-radius: {radius + 2}px;
    margin-top: 10px;
    padding: 10px 8px 8px 8px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 10px;
    padding: 0 4px;
    background-color: {t['window']};
    color: {t['text']};
}}

/* ==================== Splitters & dock separators ==================== */
QSplitter::handle {{ background-color: {t['border']}; }}
QSplitter::handle:horizontal {{ width: 1px; }}
QSplitter::handle:vertical {{ height: 1px; }}
QSplitter::handle:hover {{ background-color: {t['accent']}; }}
QMainWindow::separator {{ background-color: {t['border']}; width: 3px; height: 3px; }}
QMainWindow::separator:hover {{ background-color: {t['accent']}; }}

/* ==================== Dock widgets ==================== */
QDockWidget {{
    color: {t['text']};
    titlebar-close-icon: url("{g_close}");
    titlebar-normal-icon: url("{g_float}");
}}
QDockWidget::title {{
    background-color: {t['raised']};
    text-align: left;
    padding: 5px 8px;
    border-bottom: 1px solid {t['border']};
    font-weight: 600;
}}
QDockWidget::close-button, QDockWidget::float-button {{
    background: transparent;
    border: none;
    padding: 1px;
    width: 16px;
    height: 16px;
}}
QDockWidget::close-button:hover, QDockWidget::float-button:hover {{
    background-color: {t['btn_hover']};
    border-radius: 3px;
}}

/* ==================== Status bar ==================== */
QStatusBar {{
    background-color: {t['window']};
    color: {t['text_muted']};
    border-top: 1px solid {t['border']};
}}
QStatusBar::item {{ border: none; }}
QStatusBar QLabel {{ color: {t['text_muted']}; padding: 0 6px; }}

/* ==================== Labels by role ==================== */
QLabel {{ background: transparent; }}
QLabel:disabled {{ color: {t['text_disabled']}; }}
QLabel[class="heading"], QLabel[class="title"] {{ font-weight: 600; }}
QLabel[class="subheading"] {{ color: {t['text_muted']}; font-weight: 600; }}
QLabel[class="note"] {{ color: {t['text_muted']}; }}
QLabel[class="status"] {{ color: {t['text']}; font-weight: 600; }}
QLabel[class="code"], QLabel[class="code-strong"],
QTextEdit[class="code"], QPlainTextEdit[class="code"] {{
    font-family: "Consolas", "Cascadia Mono", "DejaVu Sans Mono", monospace;
    background-color: {t['alt_base']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
    padding: 3px 6px;
}}
QLabel[class="code-strong"] {{ font-weight: 600; }}

/* SCADA status colouring */
QLabel[device_status="connected"] {{ color: {colors[ColorRole.DEVICE_CONNECTED]}; font-weight: 600; }}
QLabel[device_status="disconnected"] {{ color: {colors[ColorRole.DEVICE_DISCONNECTED]}; font-weight: 600; }}
QLabel[device_status="connecting"] {{ color: {colors[ColorRole.DEVICE_CONNECTING]}; font-weight: 600; }}
QLabel[device_status="error"] {{ color: {colors[ColorRole.DEVICE_ERROR]}; font-weight: 600; }}
QLabel[quality="good"] {{ color: {colors[ColorRole.QUALITY_GOOD]}; font-weight: 600; }}
QLabel[quality="bad"] {{ color: {colors[ColorRole.QUALITY_BAD]}; font-weight: 600; }}
QLabel[quality="questionable"] {{ color: {colors[ColorRole.QUALITY_QUESTIONABLE]}; font-weight: 600; }}
QLabel[alarm="critical"] {{ color: {colors[ColorRole.ALARM_CRITICAL]}; font-weight: 600; }}
QLabel[alarm="high"] {{ color: {colors[ColorRole.ALARM_HIGH]}; font-weight: 600; }}
QLabel[alarm="medium"] {{ color: {colors[ColorRole.ALARM_MEDIUM]}; font-weight: 600; }}
QLabel[status="success"] {{ color: {t['success']}; font-weight: 600; }}
QLabel[status="warning"] {{ color: {t['warning']}; font-weight: 600; }}
QLabel[status="error"] {{ color: {t['error']}; font-weight: 600; }}
QLabel[status="info"] {{ color: {t['accent']}; font-weight: 600; }}

/* ==================== Specific widgets ==================== */
QTextEdit#eventLog {{
    font-family: "Consolas", "Cascadia Mono", "DejaVu Sans Mono", monospace;
}}
QWidget[class="chart_widget"], QWidget[class="ladder_rung"] {{
    background-color: {t['base']};
    border: 1px solid {t['border']};
    border-radius: {radius}px;
}}
QGraphicsView {{ background-color: {t['base']}; border: 1px solid {t['border']}; }}
QDialogButtonBox {{ dialogbuttonbox-buttons-have-icons: 0; }}
"""


# Legacy support - export PROFESSIONAL_STYLE as the default dark theme
def _get_default_stylesheet() -> str:
    """Get default stylesheet for backward compatibility."""
    from .theme_presets import get_theme_colors
    colors = get_theme_colors(ThemeType.DARK)
    return generate_stylesheet(ThemeType.DARK, colors)


def __getattr__(name):
    # Lazily build PROFESSIONAL_STYLE so importing this module never needs a QApplication.
    if name == "PROFESSIONAL_STYLE":
        return _get_default_stylesheet()
    raise AttributeError(name)
