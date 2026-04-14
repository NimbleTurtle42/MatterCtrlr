import flet as ft
import sys
import io
import threading
import time
import logging

import matter_controller as mc

if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")

# ── File logger → app.log ──────────────────────────────────────────────────────
logging.basicConfig(
    filename="app.log",
    filemode="a",
    level=logging.DEBUG,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
    encoding="utf-8",
)
log = logging.getLogger("matterctrlr")
log.info("=== App start ===")

# ── Palette ────────────────────────────────────────────────────────────────────
BG        = "#0D0D0F"
SIDEBAR   = "#111115"
CARD      = "#1A1A20"
BORDER    = "#2A2A35"
CYAN      = "#00E5FF"
CYAN_DIM  = "#00E5FF44"
WHITE     = "#FFFFFF"
WHITE70   = "#FFFFFFB2"
WHITE40   = "#FFFFFF66"
WHITE15   = "#FFFFFF26"
RED       = "#FF4D6A"
GREEN     = "#00E676"
AMBER     = "#FFB300"


def main(page: ft.Page):
    page.title       = "Matter Hub Controller"
    page.theme_mode  = ft.ThemeMode.DARK

    def on_page_error(e):
        log.error("Flet page error: %s", e.data)

    page.on_error = on_page_error
    page.bgcolor     = BG
    page.window_width  = 1120
    page.window_height = 760
    page.window_min_width  = 900
    page.window_min_height = 600
    page.padding = 0
    page.spacing = 0

    # ── State ──────────────────────────────────────────────────────────────────
    devices: list[dict] = mc.load_devices()
    sel_id: list[int | None] = [devices[0]["node_id"] if devices else None]
    tab: list[int] = [0]   # 0 = control, 1 = schedule

    automations = [
        {"name": "Mode Lecture",  "time": "20:00", "brightness": 40,  "color": AMBER, "active": True},
        {"name": "Réveil Doux",   "time": "07:30", "brightness": 100, "color": "#FFFF66", "active": False},
    ]

    def get_dev() -> dict | None:
        for d in devices:
            if d.get("node_id") == sel_id[0]:
                return d
        return devices[0] if devices else None

    # ── Snack ──────────────────────────────────────────────────────────────────
    def snack(msg: str, color: str = RED):
        page.snack_bar = ft.SnackBar(
            content=ft.Text(msg, color=WHITE, size=13),
            bgcolor=color, duration=4000,
        )
        page.snack_bar.open = True
        page.update()

    # ── Shared controls (populated in build_control_view) ─────────────────────
    orb_ref         = ft.Ref[ft.Container]()
    power_icon_ref  = ft.Ref[ft.Icon]()
    power_btn_ref   = ft.Ref[ft.Container]()
    status_ref      = ft.Ref[ft.Text]()
    conn_ref        = ft.Ref[ft.Text]()
    br_slider_ref   = ft.Ref[ft.Slider]()
    sidebar_col_ref = ft.Ref[ft.Column]()
    view_ctrl_ref   = ft.Ref[ft.Container]()
    view_sched_ref  = ft.Ref[ft.Container]()
    tab_btn1_ref    = ft.Ref[ft.Container]()
    tab_btn2_ref    = ft.Ref[ft.Container]()

    # ── Helpers ────────────────────────────────────────────────────────────────
    def hex_to_hue_sat_label(c: str) -> str:
        names = {
            "#FF4444":"Rouge","#FFBB33":"Ambre","#FFEB3B":"Jaune",
            "#4CAF50":"Vert","#2196F3":"Bleu","#9C27B0":"Violet",
            "#FFFFFF":"Blanc", "#00FFFF":"Cyan",
        }
        return names.get(c, c)

    # ── Update the whole UI from state ────────────────────────────────────────
    def refresh():
        dev = get_dev()

        # Tab visibility
        if view_ctrl_ref.current:
            view_ctrl_ref.current.visible  = (tab[0] == 0)
        if view_sched_ref.current:
            view_sched_ref.current.visible = (tab[0] == 1)

        # Tab bar highlight
        if tab_btn1_ref.current:
            tab_btn1_ref.current.bgcolor = WHITE15 if tab[0] == 0 else "transparent"
        if tab_btn2_ref.current:
            tab_btn2_ref.current.bgcolor = WHITE15 if tab[0] == 1 else "transparent"

        # Sidebar list
        if sidebar_col_ref.current:
            sidebar_col_ref.current.controls = _sidebar_items()

        if dev is None:
            # Empty state
            if orb_ref.current:
                orb_ref.current.bgcolor = "#1A1A20"
                orb_ref.current.shadow  = None
            if status_ref.current:
                status_ref.current.value = "Aucun appareil"
                status_ref.current.color = WHITE40
            if conn_ref.current:
                conn_ref.current.value = ""
            if power_icon_ref.current:
                power_icon_ref.current.color = WHITE40
            if power_btn_ref.current:
                power_btn_ref.current.bgcolor = "transparent"
                power_btn_ref.current.border  = ft.Border.all(2, BORDER)
            if br_slider_ref.current:
                br_slider_ref.current.value = 1  # min=1, never set to 0
        else:
            on         = dev.get("on", False)
            connected  = dev.get("connected", False)
            color      = dev.get("color", WHITE)
            brightness = dev.get("brightness", 100)

            if orb_ref.current:
                orb_ref.current.bgcolor = color if on else "#1A1A20"
                orb_ref.current.shadow  = (
                    ft.BoxShadow(blur_radius=80, spread_radius=10, color=color + "88")
                    if on else None
                )
            if status_ref.current:
                status_ref.current.value = "ALLUMÉE" if on else "ÉTEINTE"
                status_ref.current.color = CYAN if on else WHITE40
            if conn_ref.current:
                conn_ref.current.value = "● EN LIGNE" if connected else "● HORS LIGNE"
                conn_ref.current.color = GREEN if connected else RED
            if power_icon_ref.current:
                power_icon_ref.current.color = CYAN if on else WHITE40
            if power_btn_ref.current:
                power_btn_ref.current.bgcolor = CYAN_DIM if on else "transparent"
                power_btn_ref.current.border  = ft.Border.all(
                    2, CYAN if on else BORDER
                )
            if br_slider_ref.current:
                br_slider_ref.current.value = brightness

        page.update()

    # ── Sidebar items factory ─────────────────────────────────────────────────
    def _sidebar_items() -> list:
        if not devices:
            return [
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Icon("lightbulb_outline_rounded",
                                    color=WHITE40, size=36),
                            ft.Text("Aucun appareil", color=WHITE40,
                                    size=13, text_align=ft.TextAlign.CENTER),
                            ft.Text("Cliquez sur + pour\najouter une ampoule",
                                    color=WHITE40, size=11,
                                    text_align=ft.TextAlign.CENTER),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=8,
                    ),
                    padding=ft.Padding.symmetric(vertical=30, horizontal=10),
                    alignment=ft.Alignment(0, 0),
                )
            ]
        items = []
        for d in devices:
            is_sel    = d.get("node_id") == sel_id[0]
            on        = d.get("on", False)
            connected = d.get("connected", False)
            dot_color = GREEN if connected else BORDER
            items.append(
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Container(
                                width=8, height=8,
                                border_radius=4,
                                bgcolor=dot_color,
                            ),
                            ft.Column(
                                [
                                    ft.Text(d.get("name", "Appareil"),
                                            size=13, weight="w600",
                                            color=WHITE if is_sel else WHITE70,
                                            no_wrap=True),
                                    ft.Text("En ligne" if connected else "Hors ligne",
                                            size=11, color=dot_color),
                                ],
                                spacing=1, expand=True,
                            ),
                            ft.Icon(
                                "light_mode_rounded" if on else "mode_night_rounded",
                                color=CYAN if on else WHITE40,
                                size=18,
                            ),
                        ],
                        spacing=12,
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.symmetric(horizontal=16, vertical=12),
                    border_radius=10,
                    bgcolor=WHITE15 if is_sel else "transparent",
                    border=ft.Border.all(1, CYAN_DIM if is_sel else "transparent"),
                    on_click=lambda _, nid=d.get("node_id"): _select(nid),
                    animate=ft.Animation(200, "easeOut"),
                )
            )
        return items

    def _select(nid):
        sel_id[0] = nid
        refresh()

    # ── Set active tab ────────────────────────────────────────────────────────
    def set_tab(idx: int):
        tab[0] = idx
        refresh()

    # ── Power toggle ──────────────────────────────────────────────────────────
    def toggle_power(_):
        dev = get_dev()
        if dev is None:
            snack("Aucun appareil sélectionné.")
            return
        dev["on"] = not dev.get("on", False)
        refresh()
        nid = dev.get("node_id")
        if nid and dev.get("connected"):
            def _t():
                ok, msg = mc.send_on_off(nid, dev["on"])
                if not ok:
                    snack(f"Erreur : {msg[:120]}")
                else:
                    mc.update_device_field(nid, on=dev["on"])
            page.run_thread(_t)

    # ── Brightness ────────────────────────────────────────────────────────────
    def on_brightness(e):
        dev = get_dev()
        if dev is None:
            return
        val = int(e.control.value)
        dev["brightness"] = val
        nid = dev.get("node_id")
        if nid and dev.get("connected"):
            def _t():
                ok, msg = mc.send_brightness(nid, val)
                if not ok:
                    snack(f"Erreur luminosité : {msg[:120]}")
                else:
                    mc.update_device_field(nid, brightness=val)
            page.run_thread(_t)

    # ── Color ─────────────────────────────────────────────────────────────────
    def set_color(col: str):
        dev = get_dev()
        if dev is None:
            snack("Aucun appareil sélectionné.")
            return
        dev["color"] = col
        dev["on"]    = True
        refresh()
        nid = dev.get("node_id")
        if nid and dev.get("connected"):
            h, s = mc.hex_to_hue_sat(col)
            def _t():
                ok, msg = mc.send_color(nid, h, s)
                if not ok:
                    snack(f"Erreur couleur : {msg[:120]}")
                else:
                    mc.update_device_field(nid, color=col, on=True)
            page.run_thread(_t)

    # ══════════════════════════════════════════════════════════════════════════
    # BUILD — Sidebar
    # ══════════════════════════════════════════════════════════════════════════
    status_info = mc.get_status()
    bridge_dot  = GREEN if status_info["bridge_ready"] else AMBER
    bridge_txt  = "matter.js OK" if status_info["bridge_ready"] else status_info["detail"]

    sidebar = ft.Container(
        width=250,
        bgcolor=SIDEBAR,
        content=ft.Column(
            [
                # ── Logo ──
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Icon("hub_rounded", color=CYAN, size=22),
                                    ft.Text("MATTER HUB", size=18,
                                            weight="bold", color=WHITE),
                                ],
                                spacing=10,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Row(
                                [
                                    ft.Container(
                                        width=6, height=6,
                                        border_radius=3,
                                        bgcolor=bridge_dot,
                                    ),
                                    ft.Text(bridge_txt, size=11, color=WHITE40),
                                ],
                                spacing=6,
                            ),
                        ],
                        spacing=4,
                    ),
                    padding=ft.Padding.only(left=20, top=24, right=20, bottom=20),
                ),

                ft.Divider(height=1, color=BORDER),

                # ── Section label ──
                ft.Container(
                    content=ft.Row(
                        [
                            ft.Text("APPAREILS", size=10, weight="bold",
                                    color=WHITE40, expand=True),
                            ft.IconButton(
                                icon="wifi_find_rounded",
                                icon_color=WHITE40,
                                icon_size=16,
                                tooltip="Scanner le réseau",
                                padding=ft.Padding.all(2),
                                on_click=lambda _: snack(
                                    "Scanner — pas encore disponible.", AMBER
                                ),
                            ),
                        ],
                        vertical_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                    padding=ft.Padding.only(left=20, top=16, right=8, bottom=4),
                ),

                # ── Device list ──
                ft.Container(
                    content=ft.Column(
                        controls=_sidebar_items(),
                        ref=sidebar_col_ref,
                        spacing=4,
                        scroll=ft.ScrollMode.AUTO,
                    ),
                    padding=ft.Padding.symmetric(horizontal=12),
                    expand=True,
                ),

                ft.Divider(height=1, color=BORDER),

                # ── Add button ──
                ft.Container(
                    content=ft.Container(
                        content=ft.Row(
                            [
                                ft.Icon("add_rounded", color=BG, size=18),
                                ft.Text("AJOUTER UN APPAREIL",
                                        size=12, weight="bold", color=BG),
                            ],
                            alignment=ft.MainAxisAlignment.CENTER,
                            spacing=8,
                        ),
                        bgcolor=CYAN,
                        border_radius=10,
                        height=42,
                        on_click=lambda _: open_commission_dlg(_),
                        tooltip="Ajouter via code Smart+",
                        animate=ft.Animation(150, "easeOut"),
                    ),
                    padding=ft.Padding.symmetric(horizontal=16, vertical=16),
                ),
            ],
            spacing=0,
            expand=True,
        ),
        border=ft.Border(right=ft.BorderSide(1, BORDER)),
    )

    # ══════════════════════════════════════════════════════════════════════════
    # BUILD — Header tab bar
    # ══════════════════════════════════════════════════════════════════════════
    def _tab_btn(label: str, icon: str, idx: int, ref):
        return ft.Container(
            ref=ref,
            content=ft.Row(
                [
                    ft.Icon(icon, size=15, color=WHITE),
                    ft.Text(label, size=12, weight="w600", color=WHITE),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
                spacing=6,
            ),
            bgcolor=WHITE15 if tab[0] == idx else "transparent",
            border_radius=8,
            padding=ft.Padding.symmetric(horizontal=20, vertical=10),
            on_click=lambda _, i=idx: set_tab(i),
            animate=ft.Animation(180, "easeOut"),
        )

    header = ft.Container(
        content=ft.Row(
            [
                _tab_btn("CONTRÔLE",    "tune_rounded",     0, tab_btn1_ref),
                _tab_btn("PROGRAMME",   "schedule_rounded", 1, tab_btn2_ref),
                ft.Container(expand=True),  # spacer
                # Device name label
                ft.Container(
                    content=ft.Text("", size=13, color=WHITE70, ref=ft.Ref[ft.Text]()),
                    padding=ft.Padding.symmetric(horizontal=16),
                ),
            ],
            spacing=4,
            vertical_alignment=ft.CrossAxisAlignment.CENTER,
        ),
        bgcolor=SIDEBAR,
        padding=ft.Padding.symmetric(horizontal=12, vertical=8),
        border=ft.Border(bottom=ft.BorderSide(1, BORDER)),
    )

    # ══════════════════════════════════════════════════════════════════════════
    # BUILD — Control view
    # ══════════════════════════════════════════════════════════════════════════
    # Color swatches
    swatch_colors = [
        ("#FF4444", "Rouge"), ("#FF8C00", "Orange"), ("#FFEB3B", "Jaune"),
        ("#4CAF50", "Vert"),  ("#2196F3", "Bleu"),   ("#9C27B0", "Violet"),
        ("#FF69B4", "Rose"),  ("#FFFFFF", "Blanc"),
    ]

    def swatch(col: str, label: str):
        return ft.Container(
            width=32, height=32,
            bgcolor=col,
            border_radius=16,
            tooltip=label,
            border=ft.Border.all(2, "#FFFFFF22"),
            on_click=lambda _, c=col: set_color(c),
            animate=ft.Animation(150, "easeOut"),
        )

    view_control = ft.Container(
        ref=view_ctrl_ref,
        visible=True,
        bgcolor=BG,
        expand=True,
        content=ft.Row(
            [
                # Left — Orb + Power
                ft.Container(
                    expand=3,
                    bgcolor=BG,
                    content=ft.Column(
                        [
                            ft.Container(height=20),
                            # Orb
                            ft.Row(
                                [
                                    ft.Container(
                                        ref=orb_ref,
                                        width=180, height=180,
                                        border_radius=90,
                                        bgcolor="#1A1A20",
                                        animate=ft.Animation(600, "easeInOut"),
                                    ),
                                ],
                                alignment=ft.MainAxisAlignment.CENTER,
                            ),
                            ft.Container(height=32),
                            # Power button
                            ft.Row(
                                [
                                    ft.Container(
                                        ref=power_btn_ref,
                                        content=ft.Icon(
                                            "power_settings_new_rounded",
                                            ref=power_icon_ref,
                                            size=44,
                                            color=WHITE40,
                                        ),
                                        width=100, height=100,
                                        border_radius=50,
                                        bgcolor="transparent",
                                        border=ft.Border.all(2, BORDER),
                                        alignment=ft.Alignment(0, 0),
                                        on_click=toggle_power,
                                        tooltip="Allumer / Éteindre",
                                        animate=ft.Animation(250, "easeOut"),
                                    ),
                                ],
                                alignment=ft.MainAxisAlignment.CENTER,
                            ),
                            ft.Container(height=16),
                            # Status texts
                            ft.Row(
                                [
                                    ft.Column(
                                        [
                                            ft.Text(
                                                ref=status_ref,
                                                value="Aucun appareil",
                                                size=20,
                                                weight="bold",
                                                color=WHITE40,
                                            ),
                                            ft.Text(
                                                ref=conn_ref,
                                                value="",
                                                size=12,
                                                color=WHITE40,
                                            ),
                                        ],
                                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                                        spacing=4,
                                    ),
                                ],
                                alignment=ft.MainAxisAlignment.CENTER,
                            ),
                        ],
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    ),
                ),

                # Divider
                ft.Container(
                    width=1, bgcolor=BORDER,
                    margin=ft.Margin.only(top=24, bottom=24),
                ),

                # Right — Sliders + Colors
                ft.Container(
                    expand=2,
                    bgcolor=BG,
                    padding=ft.Padding.symmetric(horizontal=32, vertical=28),
                    content=ft.Column(
                        [
                            # Brightness
                            ft.Text("LUMINOSITÉ", size=10, weight="bold",
                                    color=WHITE40),
                            ft.Container(height=8),
                            ft.Row(
                                [
                                    ft.Icon("brightness_low_rounded",
                                            color=WHITE40, size=18),
                                    ft.Slider(
                                        ref=br_slider_ref,
                                        min=1, max=100,
                                        value=100,
                                        active_color=CYAN,
                                        inactive_color=BORDER,
                                        expand=True,
                                        on_change=on_brightness,
                                    ),
                                    ft.Icon("brightness_high_rounded",
                                            color=WHITE, size=18),
                                ],
                                spacing=8,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),

                            ft.Container(height=28),

                            # Color palette
                            ft.Text("COULEUR", size=10, weight="bold",
                                    color=WHITE40),
                            ft.Container(height=14),
                            ft.Column(
                                [
                                    ft.Row(
                                        [swatch(c, l) for c, l in swatch_colors[:4]],
                                        spacing=12,
                                    ),
                                    ft.Container(height=10),
                                    ft.Row(
                                        [swatch(c, l) for c, l in swatch_colors[4:]],
                                        spacing=12,
                                    ),
                                ],
                                spacing=0,
                            ),

                            ft.Container(height=28),

                            # connection hint
                            ft.Container(
                                content=ft.Row(
                                    [
                                        ft.Icon("info_outline_rounded",
                                                color=WHITE40, size=14),
                                        ft.Text(
                                            "Connectez une ampoule pour\nactiver le contrôle réel.",
                                            size=11, color=WHITE40,
                                        ),
                                    ],
                                    spacing=8,
                                    vertical_alignment=ft.CrossAxisAlignment.START,
                                ),
                                padding=ft.Padding.all(14),
                                bgcolor=CARD,
                                border_radius=10,
                                border=ft.Border.all(1, BORDER),
                            ),
                        ],
                        scroll=ft.ScrollMode.AUTO,
                    ),
                ),
            ],
            spacing=0,
            expand=True,
        ),
    )

    # ══════════════════════════════════════════════════════════════════════════
    # BUILD — Schedule view
    # ══════════════════════════════════════════════════════════════════════════
    def _auto_card(a: dict):
        return ft.Container(
            content=ft.Row(
                [
                    ft.Container(
                        content=ft.Icon("schedule_rounded",
                                        color=a["color"], size=22),
                        width=44, height=44,
                        border_radius=22,
                        bgcolor=a["color"] + "22",
                        alignment=ft.Alignment(0, 0),
                    ),
                    ft.Column(
                        [
                            ft.Text(a["name"], size=14,
                                    weight="w600", color=WHITE),
                            ft.Text(f"{a['time']}  ·  {a['brightness']} %",
                                    size=12, color=WHITE40),
                        ],
                        spacing=2, expand=True,
                    ),
                    ft.Switch(value=a["active"], active_color=CYAN,
                              inactive_thumb_color=WHITE40),
                ],
                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                spacing=14,
            ),
            bgcolor=CARD,
            border_radius=12,
            padding=ft.Padding.symmetric(horizontal=18, vertical=14),
            border=ft.Border.all(1, BORDER),
            margin=ft.Margin.only(bottom=10),
        )

    view_schedule = ft.Container(
        ref=view_sched_ref,
        visible=False,
        bgcolor=BG,
        expand=True,
        content=ft.Column(
            [
                ft.Container(
                    content=ft.Column(
                        [
                            ft.Row(
                                [
                                    ft.Icon("schedule_rounded",
                                            color=CYAN, size=26),
                                    ft.Column(
                                        [
                                            ft.Text("PROGRAMME", size=20,
                                                    weight="bold", color=WHITE),
                                            ft.Text("Automatisez vos ampoules Matter",
                                                    size=13, color=WHITE40),
                                        ],
                                        spacing=2,
                                    ),
                                ],
                                spacing=14,
                                vertical_alignment=ft.CrossAxisAlignment.CENTER,
                            ),
                            ft.Container(height=24),
                            ft.Column(
                                [_auto_card(a) for a in automations],
                                spacing=0,
                            ),
                            ft.Container(height=20),
                            # Info box
                            ft.Container(
                                content=ft.Column(
                                    [
                                        ft.Row(
                                            [
                                                ft.Icon("add_link_rounded",
                                                        color=CYAN, size=16),
                                                ft.Text("Ajouter votre ampoule",
                                                        weight="bold", color=CYAN,
                                                        size=13),
                                            ],
                                            spacing=8,
                                        ),
                                        ft.Text(
                                            "Dans Smart+, ouvrez les paramètres de l'ampoule → "
                                            "Ajouter à une autre plateforme Matter → générez le code.\n"
                                            "Cliquez ensuite sur + AJOUTER UN APPAREIL "
                                            "dans le panneau latéral.",
                                            size=12, color=WHITE40,
                                        ),
                                    ],
                                    spacing=6,
                                ),
                                padding=ft.Padding.all(18),
                                bgcolor=CARD,
                                border_radius=12,
                                border=ft.Border.all(1, CYAN_DIM),
                            ),
                        ],
                    ),
                    padding=ft.Padding.all(36),
                    expand=True,
                ),
            ],
            scroll=ft.ScrollMode.AUTO,
            expand=True,
        ),
    )

    # ══════════════════════════════════════════════════════════════════════════
    # BUILD — Commissioning dialog
    # ══════════════════════════════════════════════════════════════════════════
    dlg_name  = ft.TextField(
        label="Nom de l'appareil",
        hint_text="ex. Ampoule Salon",
        bgcolor=CARD, border_color=BORDER,
        focused_border_color=CYAN, color=WHITE,
        label_style=ft.TextStyle(color=WHITE40),
        border_radius=8,
    )
    dlg_code  = ft.TextField(
        label="Code de configuration Smart+",
        hint_text="ex. 34970112332",
        bgcolor=CARD, border_color=BORDER,
        focused_border_color=CYAN, color=WHITE,
        label_style=ft.TextStyle(color=WHITE40),
        keyboard_type=ft.KeyboardType.NUMBER,
        border_radius=8,
    )
    dlg_status   = ft.Text("", size=12, color=AMBER)
    dlg_spinner  = ft.ProgressRing(width=18, height=18, stroke_width=2,
                                    color=CYAN, visible=False)
    dlg_countdown = ft.Text("", size=11, color=WHITE40)
    _cd_stop      = threading.Event()

    def _run_countdown():
        _cd_stop.clear()
        end = time.time() + 3 * 60
        while not _cd_stop.is_set():
            left = int(end - time.time())
            if left <= 0:
                dlg_countdown.value = "⚠ Code expiré — générez-en un nouveau."
                dlg_countdown.color = RED
                page.update()
                break
            m, s = divmod(left, 60)
            dlg_countdown.value = f"⏱ {m}:{s:02d} restantes"
            dlg_countdown.color = RED if left < 60 else WHITE40
            page.update()
            time.sleep(1)

    def open_commission_dlg(_=None):
        dlg_name.value = dlg_code.value = ""
        dlg_status.value = "Initialisation du bridge…"
        dlg_status.color = AMBER
        dlg_spinner.visible = True
        dlg_countdown.value = ""
        commission_dlg.open = True
        _cd_stop.set()
        page.update()

        def _warm():
            ok, err = mc.warm_up()
            dlg_spinner.visible = False
            if ok:
                dlg_status.value = "Bridge prêt — ouvrez Smart+ maintenant."
                dlg_status.color = GREEN
            else:
                dlg_status.value = f"Bridge indisponible : {err[:120]}"
                dlg_status.color = RED
            threading.Thread(target=_run_countdown, daemon=True).start()
            page.update()

        threading.Thread(target=_warm, daemon=True).start()

    def close_commission_dlg(_=None):
        _cd_stop.set()
        commission_dlg.open = False
        page.update()

    def do_pair(_=None):
        name = (dlg_name.value or "").strip()
        code = (dlg_code.value or "").strip()
        if not name:
            dlg_status.value = "Entrez un nom."; dlg_status.color = RED
            page.update(); return
        if not code:
            dlg_status.value = "Entrez le code."; dlg_status.color = RED
            page.update(); return
        dlg_status.value = "Appairage…"; dlg_status.color = CYAN
        dlg_spinner.visible = True
        page.update()

        def _t():
            ok, msg, nid = mc.commission(name, code)
            dlg_spinner.visible = False
            if ok:
                _cd_stop.set()
                dlg_status.value = f"✓ {msg}"; dlg_status.color = GREEN
                devices.clear()
                devices.extend(mc.load_devices())
                sel_id[0] = nid
                page.update()
                time.sleep(1.5)
                commission_dlg.open = False
                refresh()
            else:
                dlg_status.value = msg[:200]; dlg_status.color = RED
                page.update()
        page.run_thread(_t)

    commission_dlg = ft.AlertDialog(
        modal=True,
        bgcolor=CARD,
        title=ft.Row(
            [
                ft.Icon("add_link_rounded", color=CYAN, size=22),
                ft.Text("Ajouter un appareil Matter",
                        size=16, weight="bold", color=WHITE),
            ],
            spacing=10,
        ),
        content=ft.Container(
            width=400,
            content=ft.Column(
                [
                    ft.Container(
                        content=ft.Text(
                            "Dans Smart+  →  paramètres de l'ampoule  →  "
                            "Ajouter à une autre plateforme Matter  →  "
                            "copier le code à 11 chiffres (valable 3 min).",
                            size=12, color=WHITE40,
                        ),
                        bgcolor=BG, border_radius=8,
                        padding=ft.Padding.all(12),
                        border=ft.Border.all(1, BORDER),
                    ),
                    ft.Container(height=12),
                    dlg_name,
                    ft.Container(height=8),
                    dlg_code,
                    ft.Container(height=6),
                    dlg_countdown,
                    ft.Container(height=4),
                    ft.Row([dlg_spinner, dlg_status], spacing=10),
                ],
                tight=True,
            ),
            padding=ft.Padding.only(top=4),
        ),
        actions=[
            ft.TextButton("ANNULER", on_click=close_commission_dlg,
                          style=ft.ButtonStyle(color=WHITE40)),
            ft.FilledButton(
                "APPAIRER",
                on_click=do_pair,
                style=ft.ButtonStyle(
                    bgcolor=CYAN, color=BG,
                    shape=ft.RoundedRectangleBorder(radius=8),
                ),
            ),
        ],
        actions_alignment=ft.MainAxisAlignment.END,
    )
    page.overlay.append(commission_dlg)

    # ══════════════════════════════════════════════════════════════════════════
    # ASSEMBLE
    # ══════════════════════════════════════════════════════════════════════════
    main_area = ft.Container(
        bgcolor=BG,
        expand=True,
        content=ft.Column(
            [
                header,
                ft.Stack(
                    [view_control, view_schedule],
                    expand=True,
                ),
            ],
            spacing=0,
            expand=True,
        ),
    )

    page.add(
        ft.Row(
            [sidebar, main_area],
            spacing=0,
            expand=True,
        )
    )

    refresh()


if __name__ == "__main__":
    ft.app(target=main)