# SCADA Scout UI/UX review (Dec 2026)

Status: PRELIMINARY, review round 1. Base: `feature/native-core-protocol-audit` (PR 2).

## Update (14 Dec, after merging `new` ab60268)

Majid's own UI cleanup on `new` (UiMetrics-based stylesheet, palette, theme glyph
icons, FlowLayout, window_fit) overlapped with U4, U5, U6, U10, U11 and U12.
On merge his implementation was kept for styling, sizing, theme switching,
checkbox/arrow glyphs and the Event Log layout. This PR's
own SVG icons and the ThemeManager.set_overrides() mechanism were dropped.
This PR still adds: U1 (panels visible on a fresh start), U2 (Run/Stop removed,
Import SCD added, glyph icons for New/Open/Save/Add/Import), U3 (Online/Offline
status text), U7 (initial dock sizing), U8 (Live Data empty state and column menu)
and U13. The Event Log packet-capture fold (part of U9) was not kept. His
FlowLayout now wraps those controls instead.

## Method

The app was run headless in a cloud Linux container (PySide6 6.12, Qt `offscreen`
platform) with a fresh settings store and three sample devices (IEC 61850 IED
from `ABBK3A03A1.iid`, Modbus TCP, IEC 104). Screenshots were taken of the main
window in both themes and of the Add Device and Settings dialogs.

Limits: not run on Windows (PC-ENG-07). Fonts, DPI scaling and the Windows
desktop icon theme can differ. Not exercised against live devices, so the
connected and live-value states are covered by code reading only.

Classification: CRITICAL | MAJOR | MINOR | OBSERVATION.

## Findings fixed in this change

| ID | Class | Finding | Evidence | Fix |
|----|-------|---------|----------|-----|
| U1 | CRITICAL | On a fresh install (no saved layout) the **Event Log and Watch List panels never appear**. `removeDockWidget()` hides a dock and the later `addDockWidget()` does not show it again. Users with a saved layout from an older build may not see this. | FACT: dock visibility probe and screenshot | Docks shown explicitly. Regression test `tests/test_ui_layout.py` |
| U2 | MAJOR | Toolbar **Run** and **Stop** do nothing: they call `_start_runtime` / `_stop_runtime`, which do not exist. | FACT: `main_window.py` | Removed. "Import SCD" added in their place |
| U3 | MAJOR | Device status shows a **red dot for every device that is merely not connected**. On a SCADA screen red reads as a fault or alarm, and it is colour-only. | FACT: `device_tree.py` | Text plus colour: "● Online" (green) and "○ Offline" (grey), with a tooltip explaining that a double-click connects or disconnects |
| U4 | MAJOR | **Every push button is filled green**, including Clear and Export. No visual hierarchy, and destructive actions look like "go". | FACT: `styles.py` | Buttons are neutral by default. Only the dialog default button and `class="primary"` are filled, and `class="danger"` is red |
| U5 | MAJOR | Button labels and column headers are **clipped** ("Refresh Selecte", "lodbus Type", "ast Changed"). Fixed button widths plus 8-10 px padding on all sides. | FACT: screenshots | Fixed widths removed. Padding is now vertical/horizontal, and size defaults are smaller (widget padding 4, button/input height 26, icon 18). Saved user values are kept |
| U6 | MAJOR | A **theme toggle drops the Settings size/font overrides**, and every Apply in Settings appended another copy to the app stylesheet. | FACT: `theme_manager.py`, `_apply_settings` | ThemeManager now holds the overrides and re-applies them with each theme |
| U7 | MINOR | An **empty central area** sat between Device Explorer and Event Log. | FACT: screenshot | Central widget hidden, so the docks share the width. Initial sizes are applied on first show |
| U8 | MINOR | The Live Data empty state said "Select a node", but selecting a node does not load signals (you have to use "Add to Live Data"). The overlay also covered the column header, and the dark theme showed nothing. | FACT: `signals_view.py` | Message tells the real workflow. Overlay sits on the viewport only |
| U9 | MINOR | Event Log controls took **three rows**, and the emoji icons rendered as boxes or blanks. The filter-clear button was an empty green square. | FACT: screenshot | Emoji removed. Native clear button in the filter box. Packet-capture controls folded behind a "Packet capture ▸" toggle that shows "(running)" while a capture is active |
| U10 | MINOR | Checked checkboxes had **no tick** (a filled square only), and combo boxes and spin boxes had **no arrows**, so they looked like text fields. | FACT: screenshots | SVG tick, radio dot and chevrons, per theme |
| U11 | MINOR | Toolbar icons came from `QIcon.fromTheme`, which is empty on Windows. | INFERENCE: Qt behaviour on Windows | Falls back to Qt standard icons, and text is shown beside each icon |
| U12 | OBSERVATION | Labels and checkboxes painted grey bands across group boxes and dialogs. | FACT: screenshot | Transparent label/checkbox background |
| U13 | OBSERVATION | `styles_old.py` (about 2.2k lines) and `styles.py.backup` were unused. | FACT: no imports | Deleted |

## Remaining backlog (not changed here)

| ID | Class | Finding | Recommendation |
|----|-------|---------|----------------|
| B1 | MAJOR | Selecting a node in Device Explorer does not show its signals. Live Data only fills through "Add to Live Data" or drag. This is deliberate in the code (it avoids bulk adds on large SCDs), but it is the first thing a new user gets stuck on. | Add a "Browse" mode: the selection shows read-only signal metadata (no subscription, no polling), and Live Data stays the explicit polled list. **Decision for the user** |
| B2 | MAJOR | F13: the Modbus word-order label "Little-endian (CDAB)" is wrong. CDAB is big-endian with the words swapped. | Fix the display label without changing the persisted enum values (they are saved in project files), then migrate |
| B3 | MAJOR | F14: Modbus addresses are shown as 0-based PDU addresses with no Modicon (4xxxx / 40001) view. This is the usual off-by-one source on site. | Add an "Address" column format option: PDU (0-based) or Modicon (1-based, 5/6-digit), and always state which one is shown |
| B4 | MINOR | Live Data always shows the Modbus columns (Modbus Type, Endianness, Scale, Offset), also for IEC 61850-only work. | A header right-click menu to hide columns is added in this change. Next step: auto-hide the Modbus columns when no Modbus signal is in the table |
| B5 | MINOR | The Add Device dialog asks for IP and Port before Protocol, but the protocol decides the default port. | Put Protocol first and fill the default port from it (102 / 502 / 2404 / 4840) |
| B6 | MINOR | The status colour is set when a row is created, so it does not follow a later theme toggle. | Re-colour the status cells on `theme_changed` |
| B7 | OBSERVATION | `main_window.py` (about 2k lines) and `device_tree.py` (about 2.7k lines) mix layout, menus and business logic. | Split the menus/toolbar and context-menu builders into their own modules before adding more features |
| B8 | OBSERVATION | Settings "Layout" presets (Windows 11, iOS Style) override paddings in ways that bring the clipping back at larger values. | Keep the presets, but cap the padding the stylesheet uses |

## Verification

- `tests/test_ui_layout.py`: 4 tests pass. Reverting the dock fix makes `test_core_panels_visible_without_saved_layout` fail.
- Existing tests: same result as on the base branch (24 passed, and 1 failure that already exists in `test_control_dialog_formatting.py`).
- Before/after screenshots are in the project files under `scada_scout/ui_review/`.
- Needs a Windows check on PC-ENG-07: toolbar icons, DPI scaling, and a first start with `%APPDATA%`/registry layout keys cleared (`HKCU\Software\ScadaScout\Layout`).
