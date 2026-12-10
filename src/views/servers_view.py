import customtkinter as ctk
import logging
import tkinter as tk
from tkinter import Menu

from views.tree_style import apply_tree_style, menu_kwargs, menu_icon, update_menu, palette, tk_color, hover_color, ctk_label, TOOLTIP_FONT


class ServersView(ctk.CTkFrame):
    """Server list rendered as widget rows — one CTkLabel/CTkButton per
    cell inside a canvas-backed scroll area, matching the Tunnels
    dashboard: shared column spec between header and rows, striped
    36px rows, colored per-row action buttons, ≡ context menu.

    Columns: Name | sep | Status | Address / Admin (elastic) | action | menu.
    The per-row action is semantic — 🔧 Provision while unprovisioned,
    ↻ Sync Routes once ready; double-click edits.
    """

    _STATUS_GLYPHS = {'ready': '✔', 'pending': '▲'}
    _STATUS_PAL = {'ready': 'status_ok', 'pending': 'status_warn'}
    _STATUS_RANK = {'pending': 0, 'ready': 1}
    _SORT_LABELS = {"name": "Server", "status": "Status",
                    "address": "Address / Admin"}

    def __init__(self, parent, controller):
        super().__init__(parent, fg_color="transparent")
        self.controller = controller
        self.images = getattr(controller, 'images', {}) or {}
        self.solid_images = (getattr(controller, 'solid_images', None)
                             or self.images)

        apply_tree_style()

        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=0)  # control frame
        self.grid_rowconfigure(1, weight=1)  # server list
        self.grid_rowconfigure(2, weight=0)  # legend

        # --- Top Control Frame ---
        self.control_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.control_frame.grid(row=0, column=0, padx=10, pady=(10, 0), sticky="ew")
        self._btn_font_lg = ctk.CTkFont(size=14)
        self._btn_font_sm = ctk.CTkFont(size=13)
        # (btn, wide_text, compact_text, icon_text, wide_w, compact_w, icon_w)
        self._toolbar_btns = []
        self._tier = None  # 2=wide, 1=compact, 0=icon-only
        self._legend_word_labels = []
        self._legend_title = None
        self._hint_lbl = None
        self._hovered_sid = None
        self._drag = None           # (col, start_x_root, start_w) mid-resize
        self._col_w = {2: 220, 3: 360}  # draggable status/address col widths

        add_img = self.solid_images.get("add")
        add_btn = self._role_button(
            self.control_frame, "Add Server", "info",
            self.controller.add_new_server, width=170,
            font=self._btn_font_lg,
            image=add_img, compound="left")
        add_btn.pack(side="left", padx=5, pady=5)
        self._toolbar_btns.append(
            (add_btn, "Add Server", "Add", "" if add_img else "+",
             170, 95, 46))

        self._summary_lbl = ctk_label(
            self.control_frame, text="", font=ctk.CTkFont(size=13))
        self._summary_lbl.pack(side="right", padx=10)

        # Live filter — the spacer (not the entry) absorbs slack and
        # shrinkage, so the box keeps a usable size at every width.
        self._filter_var = tk.StringVar()
        self._filter_var.trace_add("write", lambda *_: self.load_servers())
        self._search = ctk.CTkEntry(
            self.control_frame, textvariable=self._filter_var,
            placeholder_text="Filter servers…", width=240, height=40)
        self._search.pack(side="left", padx=(20, 10))
        self._toolbar_spacer = ctk.CTkFrame(
            self.control_frame, fg_color="transparent", height=1, width=1)
        self._toolbar_spacer.pack(side="left", fill="x", expand=True)

        self.bind("<Configure>", self._on_resize_compact)

        # --- Column header + scrollable row list ---
        list_frame = ctk.CTkFrame(self, fg_color=tk_color("bg"))
        list_frame.grid(row=1, column=0, padx=10, pady=5, sticky="nsew")
        list_frame.grid_rowconfigure(1, weight=1)
        list_frame.grid_columnconfigure(0, weight=1)

        self._name_font = ctk.CTkFont(size=15, weight="bold")
        self._cell_font = ctk.CTkFont(size=14)
        self._hdr_font = ctk.CTkFont(size=13, weight="bold")

        # Header shares the rows' column spec so columns stay aligned.
        self._header_row = ctk.CTkFrame(
            list_frame, fg_color=tk_color("bg_alt"), corner_radius=0, height=32)
        self._header_row.grid(row=0, column=0, sticky="ew")
        self._header_row.grid_propagate(False)
        self._grid_cols(self._header_row)
        self._hdr_labels = {}
        for c, key, label in ((0, "name", "Server"),
                              (2, "status", "Status"),
                              (3, "address", "Address / Admin")):
            b = ctk.CTkButton(
                self._header_row, text=label, anchor="w",
                font=self._hdr_font, fg_color="transparent",
                hover_color=tk_color("bg_header"),
                text_color=tk_color("fg_dim"), height=28,
                command=lambda k=key: self._sort_by(k))
            b.grid(row=0, column=c, sticky="nsew",
                   padx=(10 if c == 0 else 6, 0))
            self._hdr_labels[key] = b
            if c in (2, 3):  # grip pinned to the header cell's right edge
                grip = ctk.CTkFrame(
                    b, fg_color=tk_color("border"), width=4,
                    corner_radius=0, cursor="sb_h_double_arrow")
                grip.place(relx=1.0, rely=0.15, relheight=0.7,
                           anchor="ne")
                grip.bind("<Button-1>",
                          lambda e, col=c: self._grip_press(e, col))
                grip.bind("<B1-Motion>", self._grip_drag)
                grip.bind("<ButtonRelease-1>", self._grip_release)
        # Column rule between name and status — continues into the rows.
        tk.Frame(self._header_row, width=1, bd=0, highlightthickness=0,
                 bg=palette()["border"]).grid(row=0, column=1, sticky="ns")
        ctk.CTkLabel(
            self._header_row, text="Actions", font=self._hdr_font,
            text_color=tk_color("fg_dim"), anchor="w").grid(
            row=0, column=4, columnspan=2, sticky="ew", padx=6)

        self._canvas = tk.Canvas(
            list_frame, highlightthickness=0, bd=0, bg=palette()["bg"])
        self._vscroll = ctk.CTkScrollbar(
            list_frame, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vscroll.set)
        self._canvas.grid(row=1, column=0, sticky="nsew")
        self._vscroll.grid(row=1, column=1, sticky="ns")

        self._rows_frame = ctk.CTkFrame(self._canvas, fg_color="transparent")
        self._grid_cols(self._rows_frame)
        self._canvas_win = self._canvas.create_window(
            (0, 0), window=self._rows_frame, anchor="nw")
        self._rows_frame.bind(
            "<Configure>",
            lambda e: self._canvas.configure(
                scrollregion=self._canvas.bbox("all")))
        def _on_canvas_resize(e):
            self._canvas.itemconfigure(self._canvas_win, width=e.width)
            self._apply_col_widths()
        self._canvas.bind("<Configure>", _on_canvas_resize)

        for w in (self._canvas, self._rows_frame):
            w.bind("<MouseWheel>", self._on_wheel)

        self._sort_col = "name"
        self._sort_desc = False
        self._sync_sort_headings()

        # --- Context menu ---
        self._ctx_menu = Menu(self, tearoff=0, **menu_kwargs())
        self._ctx_fg = {}
        self._ctx_item("Provision / Re-run Setup", self._act_provision, "warning", "setup")
        self._ctx_item("Sync Routes", self._act_sync, "info", "sync")
        self._ctx_menu.add_separator()
        self._ctx_item("Edit", self._act_edit, None, "edit")
        self._ctx_item("Delete", self._act_delete, "status_err", "delete")

        # --- Legend ---
        self.legend_frame = ctk.CTkFrame(self, fg_color="transparent")
        self.legend_frame.grid(row=2, column=0, padx=10, pady=(0, 5), sticky="ew")
        self._legend_title = ctk_label(self.legend_frame, text="Legend:")
        self._legend_title.pack(side="left", padx=(5, 10))
        for color_key, glyph, text, short in (
                ("status_ok", "✔", "Ready", "Ready"),
                ("status_warn", "▲", "Setup Needed", "Setup")):
            item_frame = ctk.CTkFrame(self.legend_frame, fg_color="transparent")
            item_frame.pack(side="left", padx=(8, 4))
            ctk_label(item_frame, text=glyph, font=ctk.CTkFont(size=13),
                      text_color=tk_color(color_key), width=18,
                      ).pack(side="left")
            lbl = ctk_label(item_frame, text=text, font=ctk.CTkFont(size=12))
            lbl.pack(side="left", padx=(2, 0))
            self._legend_word_labels.append((lbl, text, short))

        self._hint_lbl = ctk_label(
            self.legend_frame,
            text="Double-click edits  ·  ≡ menu or right-click for actions",
            font=ctk.CTkFont(size=11),
            text_color=tk_color("fg_dim"))
        self._hint_lbl.pack(side="right", padx=10)

        self._rows = {}          # sid -> cell/widget map
        self._server_iids = set()
        self._selected_sid = None
        self._tooltip = None

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------

    def _role_button(self, parent, text, role, command, **kwargs):
        """Colored CTkButton with CTk internals opted out of
        ttkbootstrap's _theme_walk repaints (see DashboardView)."""
        btn = ctk.CTkButton(
            parent, text=text, command=command,
            height=36, corner_radius=8,
            fg_color=tk_color(role), hover_color=hover_color(role),
            text_color=("#DCE4EE", "#DCE4EE"),
            **kwargs)

        def _protect(tries=25):
            lbl = getattr(btn, '_text_label', None)
            if lbl is None:
                if tries:
                    self.after(50, lambda: _protect(tries - 1))
                return
            for w in (btn, getattr(btn, '_canvas', None), lbl,
                      getattr(btn, '_image_label', None)):
                if w is not None:
                    try:
                        w._tb_no_autostyle = True
                    except Exception:
                        pass
            try:
                lbl.configure(bg=btn._apply_appearance_mode(btn._fg_color))
            except Exception:
                pass
        _protect()
        return btn

    def _ctx_item(self, label, command, color_key, icon=None):
        """Menu entry with a real icon column and per-item color."""
        idx = self._ctx_menu.index("end")
        idx = 0 if idx is None else idx + 1
        fg = palette()[color_key] if color_key else palette()["fg"]
        kwargs = {}
        img = menu_icon(icon, color=fg) if icon else None
        if img is not None:
            kwargs.update(image=img, compound="left")
        self._ctx_menu.add_command(label=f"  {label}   ", command=command,
                                   foreground=fg, **kwargs)
        if color_key:
            self._ctx_fg[idx] = color_key

    @staticmethod
    def _blend(hex_a: str, hex_b: str, t: float) -> str:
        """Linear hex blend — theme-safe stripe/derived shades."""
        a = [int(hex_a[i:i + 2], 16) for i in (1, 3, 5)]
        b = [int(hex_b[i:i + 2], 16) for i in (1, 3, 5)]
        return "#{:02x}{:02x}{:02x}".format(
            *[int(x + (y - x) * t) for x, y in zip(a, b)])

    # Narrow-window column floors: fixed columns give ground before the
    # elastic address starves; action columns are never negotiable.
    _COL_CAPS = {2: {2: 600, 3: 600},
                 1: {2: 240, 3: 300},
                 0: {2: 170, 3: 160}}
    _NAME_W = {2: 320, 1: 260, 0: 160}

    def _eff_tier(self):
        return 2 if self._tier is None else self._tier

    def _resolved_col_widths(self):
        """Fits requested widths into the actual canvas width — the two
        action columns (44px each) stay full-size; address gives ground
        first, then status, then name."""
        tier = self._eff_tier()
        caps = self._COL_CAPS[tier]
        name_w = self._NAME_W[tier]
        status_w = min(self._col_w[2], caps[2])
        addr_w = min(self._col_w[3], caps[3])
        canvas = getattr(self, '_canvas', None)
        avail = canvas.winfo_width() if canvas is not None else 0
        if avail > 0:
            fixed = 88 + 9  # action columns + separator
            slack = avail - fixed - name_w - status_w - addr_w
            if slack < 0:
                addr_w = max(40, addr_w + slack)
                slack = avail - fixed - name_w - status_w - addr_w
            if slack < 0:
                status_w = max(120, status_w + slack)
                slack = avail - fixed - name_w - status_w - addr_w
            if slack < 0:
                name_w = max(100, name_w + slack)
        return name_w, status_w, addr_w

    def _grid_cols(self, frame):
        """Column spec shared by the header and every row:
        name | sep | status | address(elastic) | action | menu."""
        name_w, status_w, addr_w = self._resolved_col_widths()
        frame.grid_columnconfigure(0, weight=0, minsize=name_w)
        frame.grid_columnconfigure(1, weight=0, minsize=9)   # separator
        frame.grid_columnconfigure(2, weight=0, minsize=status_w)
        frame.grid_columnconfigure(3, weight=1, minsize=addr_w)
        frame.grid_columnconfigure(4, minsize=44)
        frame.grid_columnconfigure(5, minsize=44)

    def _apply_col_widths(self):
        for f in (self._header_row, self._rows_frame):
            self._grid_cols(f)

    def _grip_press(self, event, col):
        self._drag = (col, event.x_root, self._col_w[col])

    def _grip_drag(self, event):
        if not self._drag:
            return
        col, x0, w0 = self._drag
        w = max(80, min(self._COL_CAPS[self._eff_tier()][col],
                        w0 + event.x_root - x0))
        if w == self._col_w[col]:
            return
        self._col_w[col] = w
        self._apply_col_widths()

    def _grip_release(self, _event):
        self._drag = None

    def _on_wheel(self, event):
        try:
            self._canvas.yview_scroll(int(-event.delta / 120), "units")
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Sorting
    # ------------------------------------------------------------------

    def _sort_by(self, col):
        if self._sort_col == col:
            self._sort_desc = not self._sort_desc
        else:
            self._sort_col, self._sort_desc = col, False
        self._sync_sort_headings()
        self.load_servers()

    def _sync_sort_headings(self):
        for col, btn in self._hdr_labels.items():
            arrow = ("  ▼" if self._sort_desc else "  ▲") if col == self._sort_col else ""
            btn.configure(text=self._SORT_LABELS[col] + arrow)

    def _sort_key(self, server):
        if self._sort_col == "status":
            key = 'ready' if server.get('is_provisioned') else 'pending'
            return (self._STATUS_RANK[key], server.get('name', '').lower())
        if self._sort_col == "address":
            return (server.get('ip_address', '').lower(),
                    server.get('name', '').lower())
        return (server.get('name', '').lower(),)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_enter(self):
        self.load_servers()

    def on_leave(self):
        self._hide_tooltip()

    # ------------------------------------------------------------------
    # Data -> cells
    # ------------------------------------------------------------------

    def _status_key(self, server) -> str:
        return 'ready' if server.get('is_provisioned') else 'pending'

    def _status_text(self, server) -> str:
        key = self._status_key(server)
        msg = 'Ready' if key == 'ready' else 'Setup Needed'
        glyph = self._STATUS_GLYPHS[key]
        return f" {glyph} {msg} "

    def _status_tk(self, server):
        return tk_color(self._STATUS_PAL[self._status_key(server)])

    def _address_text(self, server) -> str:
        ip = server.get('ip_address', 'No IP')
        admin = server.get('admin_user')
        return f"{ip}   admin: {admin}" if admin else ip

    def _action_for(self, server):
        """Semantic primary action: provision until ready, then sync."""
        if server.get('is_provisioned'):
            return ("sync", "↻", "info", self._act_sync)
        return ("setup", "🔧", "warning", self._act_provision)

    # ------------------------------------------------------------------
    # Tooltips
    # ------------------------------------------------------------------

    def _hide_tooltip(self):
        if self._tooltip is not None:
            self._tooltip.destroy()
            self._tooltip = None

    def _show_tooltip(self, event, text):
        if self._tooltip is None:
            tip = self._tooltip = tk.Toplevel(self)
            tip.wm_overrideredirect(True)
            tip.wm_attributes("-topmost", True)
            pal = palette()
            self._tooltip_lbl = tk.Label(
                tip, justify="left", bg=pal["bg_header"], fg=pal["fg"],
                padx=10, pady=6, font=TOOLTIP_FONT, wraplength=320,
                highlightthickness=1, highlightbackground=pal["border"])
            self._tooltip_lbl.pack()
        self._tooltip_lbl.configure(text=text)
        self._tooltip.wm_geometry(f"+{event.x_root + 14}+{event.y_root + 12}")

    def _tooltip_move(self, event):
        if self._tooltip is not None:
            self._tooltip.wm_geometry(f"+{event.x_root + 14}+{event.y_root + 12}")

    def _hover_address(self, event, sid):
        server = self.controller.get_object_by_id(sid) or {}
        lines = [f"IP: {server.get('ip_address', '—')}"]
        if server.get('admin_user'):
            lines.append(f"Admin user: {server['admin_user']}")
        if server.get('certbot_email'):
            lines.append(f"Certbot: {server['certbot_email']}")
        if server.get('frp_transport'):
            lines.append(f"Transport: {server['frp_transport']}")
        self._show_tooltip(event, "\n".join(lines))

    # ------------------------------------------------------------------
    # Row construction / selection
    # ------------------------------------------------------------------

    _ROW_H = 36

    def _row_px(self):
        """tk.Frame heights don't follow CTk widget scaling."""
        try:
            return int(self._ROW_H *
                       ctk.ScalingTracker.get_widget_scaling(self))
        except Exception:
            return self._ROW_H

    def _build_row(self, sid, server, r, row_bg):
        # Every cell is a pack_propagate(False) tk.Frame so content can
        # never expand the column spec (same trick as the dashboard).
        name_wrap = tk.Frame(self._rows_frame, bg=row_bg,
                             height=self._row_px(), bd=0, highlightthickness=0)
        name_wrap.grid(row=r, column=0, sticky="nsew", padx=(10, 0))
        name_wrap.pack_propagate(False)
        name = ctk.CTkLabel(
            name_wrap, text=server.get('name', 'Unnamed'),
            font=self._name_font, text_color=tk_color("fg"),
            fg_color="transparent", anchor="w")
        name.pack(side="left", fill="y")

        sep = tk.Frame(self._rows_frame, width=1, bd=0,
                       highlightthickness=0, bg=palette()["border"])
        sep.grid(row=r, column=1, sticky="ns")

        status_wrap = tk.Frame(self._rows_frame, bg=row_bg,
                               height=self._row_px(), bd=0, highlightthickness=0)
        status_wrap.grid(row=r, column=2, sticky="nsew", padx=(6, 0))
        status_wrap.pack_propagate(False)
        pill = ctk.CTkLabel(
            status_wrap, text=self._status_text(server),
            font=self._cell_font, text_color=self._status_tk(server),
            fg_color="transparent", anchor="w")
        pill.pack(side="left", fill="y", padx=4)

        addr_wrap = tk.Frame(self._rows_frame, bg=row_bg,
                             height=self._row_px(), bd=0, highlightthickness=0)
        addr_wrap.grid(row=r, column=3, sticky="nsew", padx=(6, 0))
        addr_wrap.pack_propagate(False)
        addr = ctk.CTkLabel(
            addr_wrap, text=self._address_text(server),
            font=self._cell_font, text_color=tk_color("fg_dim"),
            fg_color="transparent", anchor="w")
        addr.pack(side="left", fill="y")

        icon_name, glyph, role, cmd = self._action_for(server)
        aimg = self.solid_images.get(icon_name)
        action_wrap = tk.Frame(self._rows_frame, bg=row_bg,
                               height=self._row_px(), bd=0,
                               highlightthickness=0)
        action_wrap.grid(row=r, column=4, sticky="nsew")
        action_wrap.pack_propagate(False)
        action = ctk.CTkButton(
            action_wrap,
            text=glyph if aimg is None else "",
            image=aimg,
            width=34, height=26, font=self._cell_font, corner_radius=6,
            fg_color=tk_color(role), hover_color=hover_color(role),
            text_color=("#DCE4EE", "#DCE4EE"),
            command=lambda s=sid: cmd(s))
        action.pack(expand=True)
        menu_wrap = tk.Frame(self._rows_frame, bg=row_bg,
                             height=self._row_px(), bd=0,
                             highlightthickness=0)
        menu_wrap.grid(row=r, column=5, sticky="nsew", padx=(0, 6))
        menu_wrap.pack_propagate(False)
        mimg = self.solid_images.get("menu")
        menu_btn = ctk.CTkButton(
            menu_wrap, text="" if mimg else "≡", image=mimg,
            width=34, height=26,
            font=self._cell_font, corner_radius=6,
            fg_color=tk_color("info"),
            hover_color=hover_color("info"),
            text_color=("#DCE4EE", "#DCE4EE"),
            command=lambda s=sid: self._row_menu(s))
        menu_btn.pack(expand=True)

        hover_widgets = (name_wrap, name, sep,
                         status_wrap, pill,
                         addr_wrap, addr, action_wrap, action,
                         menu_wrap, menu_btn)
        for w in hover_widgets:
            w.bind("<MouseWheel>", self._on_wheel)
        for w in hover_widgets:
            w.bind("<Button-1>", lambda e, s=sid: self._select(s))
            w.bind("<Double-1>", lambda e, s=sid: self._act_edit(s))
            w.bind("<Button-3>", lambda e, s=sid: self._row_menu(s, e))
            w.bind("<Enter>", lambda e, s=sid: self._row_enter(s))
            w.bind("<Leave>", lambda e, s=sid: self._row_leave(e, s))
        for w in (addr_wrap, addr):
            w.bind("<Enter>", lambda e, s=sid: (
                self._row_enter(s), self._hover_address(e, s)))
            w.bind("<Motion>", self._tooltip_move)
            w.bind("<Leave>", lambda e, s=sid: (
                self._hide_tooltip(), self._row_leave(e, s)))

        self._rows[sid] = {
            'name_wrap': name_wrap, 'name': name,
            'sep': sep,
            'status_wrap': status_wrap, 'pill': pill,
            'addr_wrap': addr_wrap, 'addr': addr,
            'action_wrap': action_wrap, 'menu_wrap': menu_wrap,
            'action': action, 'menu': menu_btn,
            'bg': row_bg, 'hover_widgets': hover_widgets}
        self._server_iids.add(sid)
        self._apply_row_bg(sid)

    def _rebuild_rows(self, servers: list):
        servers = [s for s in servers if s.get('id')]
        for child in self._rows_frame.winfo_children():
            child.destroy()
        self._rows.clear()
        self._server_iids.clear()
        visible_ids = {s['id'] for s in servers}
        if self._selected_sid not in visible_ids:
            self._selected_sid = None

        if not servers:
            empty = ("No servers match the filter"
                     if self._filter_var.get().strip()
                     else "No servers registered yet. Click 'Add Server' to begin.")
            ctk.CTkLabel(
                self._rows_frame, text=empty,
                font=self._cell_font,
                text_color=tk_color("fg_dim")).grid(
                row=0, column=0, columnspan=6, sticky="w",
                padx=10, pady=14)
            return

        pal = palette()
        stripe = self._blend(pal["bg"], pal["bg_header"], 0.30)
        for i, server in enumerate(sorted(servers, key=self._sort_key,
                                          reverse=self._sort_desc)):
            row_bg = pal["bg"] if i % 2 == 0 else stripe
            self._build_row(server['id'], server, i, row_bg)

    def _select(self, sid):
        if self._selected_sid == sid:
            return
        old = self._selected_sid
        self._selected_sid = sid
        for s in (old, sid):
            self._apply_row_bg(s)

    def _row_enter(self, sid):
        if self._hovered_sid != sid:
            self._hovered_sid = sid
            self._apply_row_bg(sid)

    def _row_leave(self, event, sid):
        w = self.winfo_containing(event.x_root, event.y_root)
        if w in self._rows.get(sid, {}).get('hover_widgets', ()):
            return
        if self._hovered_sid == sid:
            self._hovered_sid = None
            self._apply_row_bg(sid)

    def _row_effective_bg(self, sid) -> str:
        w = self._rows[sid]
        pal = palette()
        if sid == self._selected_sid:
            return self._blend(pal["bg"], pal["accent"], 0.55)
        if sid == self._hovered_sid:
            return self._blend(w['bg'], pal["bg_header"], 0.5)
        return w['bg']

    def _apply_row_bg(self, sid):
        w = self._rows.get(sid)
        if not w:
            return
        bg = self._row_effective_bg(sid)
        # Wraps are plain tk.Frame — bg not fg_color.
        w['name_wrap'].configure(bg=bg)
        w['status_wrap'].configure(bg=bg)
        w['addr_wrap'].configure(bg=bg)
        w['action_wrap'].configure(bg=bg)
        w['menu_wrap'].configure(bg=bg)

    def _filtered(self, servers: list) -> list:
        flt = self._filter_var.get().strip().lower()
        if not flt:
            return servers
        def hit(s):
            return any(flt in v for v in (
                str(s.get('name', '')).lower(),
                str(s.get('ip_address', '')).lower(),
                str(s.get('admin_user', '')).lower(),
            ))
        return [s for s in servers if hit(s)]

    # Tier thresholds in logical px (scaled by widget scaling — Configure
    # reports device px).
    _WIDE_NEED = 640
    _COMPACT_NEED = 420

    def _on_resize_compact(self, event=None):
        w = (event.width if event is not None else self.winfo_width()) - 20
        if w < 10:
            return
        try:
            s = ctk.ScalingTracker.get_widget_scaling(self)
        except Exception:
            s = 1.0
        tier = (2 if w >= self._WIDE_NEED * s
                else 1 if w >= self._COMPACT_NEED * s else 0)
        if tier != self._tier:
            self._set_density(tier)

    def _set_density(self, tier):
        self._tier = tier
        for btn, wide_t, sm_t, icon_t, wide_w, sm_w, icon_w in self._toolbar_btns:
            if tier == 2:
                btn.configure(text=wide_t, width=wide_w, height=36,
                              font=self._btn_font_lg)
            elif tier == 1:
                btn.configure(text=sm_t, width=sm_w, height=30,
                              font=self._btn_font_sm)
            else:
                btn.configure(text=icon_t, width=icon_w, height=30,
                              font=self._btn_font_lg)
        self._search.configure(
            height=36 if tier == 2 else 30,
            width=240 if tier == 2 else 200 if tier == 1 else 140,
            placeholder_text="Filter servers…" if tier == 2 else "Filter…")
        if hasattr(self, '_rows_frame'):
            self._apply_col_widths()
        for lbl, full, short in self._legend_word_labels:
            lbl.configure(text=short if tier == 0 else full)
        if self._legend_title is not None:
            self._legend_title.configure(text="" if tier == 0 else "Legend:")
        if self._hint_lbl is not None:
            self._hint_lbl.configure(
                text=("Double-click edits  ·  ≡ menu or right-click for actions" if tier == 2
                      else "Right-click for actions" if tier == 1
                      else "R-click menu"))
        self._update_summary()

    def _update_summary(self):
        servers = [self.controller.get_object_by_id(sid)
                   for sid in getattr(self, '_server_iids', ())]
        servers = [s for s in servers if s]
        total = len(servers)
        ready = sum(1 for s in servers if s.get('is_provisioned'))
        pending = total - ready
        if not total:
            text = ""
        elif self._tier == 0:
            text = f"{total} servers"
        elif self._tier == 1:
            parts = []
            if ready:
                parts.append(f"{ready} ready")
            if pending:
                parts.append(f"{pending} need setup")
            text = " · ".join(parts)
        else:
            parts = []
            if ready:
                parts.append(f"{ready} ready")
            if pending:
                parts.append(f"{pending} need setup")
            text = "  ·  ".join(parts) + f"  ({total} total)"
        if text != getattr(self, '_last_summary', None):
            self._summary_lbl.configure(text=text)
            self._last_summary = text

    def load_servers(self):
        """Full rebuild on config change; an identical sync degrades to
        a no-op (zero widget churn) via the fingerprint key."""
        try:
            servers = self.controller.get_servers()
            filtered = self._filtered(servers)
            key = (
                self._sort_col, self._sort_desc,
                tuple((s.get('id'), s.get('name'), s.get('ip_address'),
                       s.get('admin_user'), s.get('is_provisioned'),
                       s.get('certbot_email'), s.get('frp_transport'))
                      for s in filtered),
            )
            if key == getattr(self, '_rebuild_key', None):
                return
            self._rebuild_key = key
            self._rebuild_rows(filtered)
            self._update_summary()
        except Exception as e:
            logging.error(f"Critical error during load_servers: {e}", exc_info=True)

    # ------------------------------------------------------------------
    # Selection + actions
    # ------------------------------------------------------------------

    def _selected_server(self):
        return self._selected_sid if self._selected_sid in self._server_iids else None

    def _row_menu(self, sid, event=None):
        """Context menu from right-click or the ≡ button."""
        self._select(sid)
        self._update_ctx_provision(sid)
        if event is not None:
            x, y = event.x_root, event.y_root
        else:
            b = self._rows[sid]['menu']
            x = b.winfo_rootx() + b.winfo_width() - 4
            y = b.winfo_rooty() + b.winfo_height()
        self._ctx_menu.tk_popup(x, y)

    def on_theme_changed(self):
        update_menu(self._ctx_menu)
        for idx, key in self._ctx_fg.items():
            try:
                self._ctx_menu.entryconfigure(idx, foreground=palette()[key])
            except Exception:
                pass
        try:
            self._canvas.configure(bg=palette()["bg"])
            self._header_row.configure(fg_color=tk_color("bg_alt"))
        except Exception:
            pass
        self._hide_tooltip()
        # Force a real rebuild — the fingerprint key doesn't cover theme
        # or scale, and wrap bg colors/row heights were baked at build.
        self._rebuild_key = None
        self.load_servers()

    def _update_ctx_provision(self, sid):
        """Relabel entry 0 to the state-appropriate wording."""
        server = self.controller.get_object_by_id(sid)
        if not server:
            return
        pal = palette()
        try:
            if server.get('is_provisioned'):
                label, fg = "  Re-run Setup   ", pal["info"]
            else:
                label, fg = "  Provision Server   ", pal["warning"]
            img = menu_icon("setup", color=fg)
            kw = dict(image=img, compound="left") if img else {}
            self._ctx_menu.entryconfigure(
                0, label=label, foreground=fg, **kw)
        except Exception:
            pass

    def _act_provision(self, sid=None):
        sid = sid or self._selected_server()
        if not sid:
            return
        server = self.controller.get_object_by_id(sid)
        if server:
            self.controller.provision_server(server)

    def _act_sync(self, sid=None):
        sid = sid or self._selected_server()
        if sid:
            self.controller.sync_server_routes(sid)

    def _act_edit(self, sid=None):
        sid = sid or self._selected_server()
        if sid:
            self.controller.edit_server(sid)
            self.load_servers()

    def _act_delete(self, sid=None):
        sid = sid or self._selected_server()
        if sid:
            self.controller.delete_server(sid)
            self.load_servers()
