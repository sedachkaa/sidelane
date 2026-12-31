"""Окно Sidelane: экран входа в лобби, участники, чат и панель раздачи портов."""

from __future__ import annotations

import queue
import sys
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox, ttk

from . import config as cfg
from .friends_dialog import FriendsDialog
from .invite_dialog import InviteDialog, InvitePrompt
from .port_picker import PortPicker
from .single_instance import SingleInstance, show_already_running_message
from .tunnel import SidelaneEngine, human_bytes
from .ui import (
    ACCENT, ACCENT_SOFT, ACCENT_TEXT, BG, BORDER, Button, CARD, DIM, FG, GREEN, MONO,
    MUTED, PANEL, PANEL_2, RED, ScrollFrame, YELLOW, ask_password, clip, draw_logo,
    font, info_dialog, make_avatar, make_avatar_photo, setup_style,
)


class App:
    def __init__(self, root: tk.Tk, engine: SidelaneEngine) -> None:
        self.root = root
        self.engine = engine
        self.cfg = cfg.load()
        self.friends: list[dict] = []
        self.presence: dict[int, dict] = {}
        self.avatars: dict[int, tuple] = {}
        self._avatar_photos: dict[tuple[int, int], tk.PhotoImage] = {}
        self.steamid = 0
        self.steam_name = ""
        self.ready = False
        self.relay = 0
        self.waiting_relay = False
        self.status: dict = {}
        self.active_join: dict | None = None
        self.lobby: dict | None = None
        self.friends_dialog: FriendsDialog | None = None
        self.invite_dialog: InviteDialog | None = None
        self.invite_prompt: InvitePrompt | None = None
        self._invite_status: dict[int, dict] = {}
        self._pending_invite: dict | None = None
        self._steam_note = "подключение…"

        self._log_lines = 0
        self._closing = False
        self._polling = False
        self._tray_icon = None
        self._tray_actions: queue.Queue = queue.Queue()
        self._tray_notified = False
        self._restore_maximized = True
        self._join_attempt: dict | None = None
        self._code_visible = False
        self.member_rows: dict[int, dict] = {}
        self._members_sig: tuple = ()
        self._chat_sig_value: tuple = ()
        self._sharing_sig_value: tuple | None = None
        self._rate_prev: dict[int, tuple[int, int, float]] = {}
        self._rates: dict[int, tuple[float, float]] = {}
        self._welcome_buttons: list[Button] = []
        self._welcome_error: tk.Label | None = None
        self._welcome_join: tk.Label | None = None
        self.welcome_status: tk.Label | None = None
        self.welcome_dot: tk.Canvas | None = None
        self._welcome_dot = 0
        self.welcome_code_var: tk.StringVar | None = None
        self.chat_text: tk.Text | None = None
        self.chat_entry: tk.Entry | None = None
        self.share_scroll = None
        self.share_summary: tk.Label | None = None
        self.configure_btn: Button | None = None
        self.code_label: tk.Label | None = None
        self.code_eye: Button | None = None
        self.code_copy: Button | None = None
        self.members_scroll = None
        self.members_count: tk.Label | None = None
        self.members_foot: tk.Label | None = None
        self.header_dot: tk.Canvas | None = None
        self._header_dot = 0
        self.header_role: tk.Label | None = None
        self.header_sub: tk.Label | None = None

        root.title("Sidelane")
        root.geometry("1120x800")
        root.minsize(980, 680)
        root.configure(background=BG)
        self._maximize()
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        setup_style()
        self._build_shell()
        self._show_welcome()
        self._start_tray()
        root.after(60, self._poll)

    def _avatar_photo(self, sid: int, size: int) -> tk.PhotoImage | None:
        key = (int(sid), int(size))
        if key in self._avatar_photos:
            return self._avatar_photos[key]
        data = self.avatars.get(int(sid))
        if data is None:
            return None
        photo = make_avatar_photo(data, int(size))
        if photo is not None:
            self._avatar_photos[key] = photo
        return photo

    # ------------------------------------------------------------------ каркас
    def _build_shell(self) -> None:
        self.root.grid_columnconfigure(0, weight=1)
        self.root.grid_rowconfigure(0, weight=1)
        self.view = tk.Frame(self.root, bg=BG)
        self.view.grid(row=0, column=0, sticky="nsew")
        self._build_log()
        self._build_footer()
        self._update_footer()

    def _build_footer(self) -> None:
        footer = tk.Frame(self.root, bg=BG)
        footer.grid(row=2, column=0, sticky="ew", padx=18, pady=(2, 8))
        self.footer_dot = tk.Canvas(footer, width=9, height=9, bg=BG, highlightthickness=0)
        self.footer_dot.pack(side="left", padx=(0, 6))
        self._footer_dot = self.footer_dot.create_oval(1, 1, 8, 8, fill=YELLOW, outline="")
        self.footer_status = tk.Label(footer, text="Steam: подключение…", bg=BG, fg=MUTED,
                                      font=font(8))
        self.footer_status.pack(side="left")
        self.footer_traffic = tk.Label(footer, text="", bg=BG, fg=MUTED, font=(MONO, 8))
        self.footer_traffic.pack(side="right")
        self.log_toggle_btn = Button(footer, "Журнал", self._toggle_log, kind="quiet",
                                     size=7, padx=8, pady=2)
        self.log_toggle_btn.pack(side="right", padx=(0, 10))

    def _build_log(self) -> None:
        self.log_wrap = tk.Frame(self.root, bg="#070b11", highlightbackground=BORDER,
                                 highlightthickness=1)
        self.log_text = tk.Text(self.log_wrap, height=5, wrap="word", state="disabled",
                                background="#070b11", foreground="#aebbd0", bd=0,
                                insertbackground=FG, font=(MONO, 9), padx=10, pady=6,
                                selectbackground="#22314a", highlightthickness=0)
        scroll = ttk.Scrollbar(self.log_wrap, command=self.log_text.yview,
                               style="Dark.Vertical.TScrollbar")
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.log_text.tag_configure("info", foreground="#aebbd0")
        self.log_text.tag_configure("ok", foreground=GREEN)
        self.log_text.tag_configure("warn", foreground=YELLOW)
        self.log_text.tag_configure("error", foreground=RED)
        self.log_wrap.grid(row=1, column=0, sticky="ew", padx=18, pady=(0, 2))
        self.log_wrap.grid_remove()

    def _toggle_log(self) -> None:
        if self.log_wrap.winfo_ismapped():
            self.log_wrap.grid_remove()
            self.log_toggle_btn.set_kind("quiet")
        else:
            self.log_wrap.grid()
            self.log_toggle_btn.set_kind("soft")

    def _log(self, level: str, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n", level)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")
        self._log_lines += 1
        if self._log_lines > 2000:
            self.log_text.delete("1.0", "400.0")
            self._log_lines -= 399

    def _clear_view(self) -> None:
        for child in self.view.winfo_children():
            child.destroy()

    def _reset_view_refs(self) -> None:
        self.member_rows = {}
        self._members_sig = ()
        self._chat_sig_value = ()
        self._sharing_sig_value = None
        self._rate_prev = {}
        self._rates = {}
        self.chat_text = None
        self.chat_entry = None
        self.share_scroll = None
        self.share_summary = None
        self.configure_btn = None
        self.invite_btn = None
        self.code_label = None
        self.code_eye = None
        self.code_copy = None
        self.members_scroll = None
        self.members_count = None
        self.members_foot = None
        self.header_dot = None
        self.header_role = None
        self.header_sub = None
        self._welcome_buttons = []
        self._welcome_error = None
        self._welcome_join = None
        self.welcome_status = None
        self.welcome_dot = None
        self.welcome_code_var = None

    # ------------------------------------------------------------------ экран входа
    def _show_welcome(self) -> None:
        self._clear_view()
        self._reset_view_refs()
        self.lobby = None
        self._code_visible = False
        self._invite_status = {}

        wrap = tk.Frame(self.view, bg=BG)
        wrap.pack(fill="both", expand=True)
        card = tk.Frame(wrap, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        card.pack(anchor="center", expand=True, padx=24, pady=24)
        inner = tk.Frame(card, bg=PANEL)
        inner.pack(padx=34, pady=24)

        top = tk.Frame(inner, bg=PANEL)
        top.pack(fill="x")
        draw_logo(top, 56, PANEL).pack(side="left", padx=(0, 14))
        titles = tk.Frame(top, bg=PANEL)
        titles.pack(side="left")
        tk.Label(titles, text="Sidelane", bg=PANEL, fg=FG,
                 font=font(24, "bold")).pack(anchor="w")
        tk.Label(titles, text="Локальные порты через Steam",
                 bg=PANEL, fg=MUTED, font=font(9)).pack(anchor="w", pady=(2, 0))

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=(14, 14))

        create_btn = Button(inner, "Создать лобби", self._on_create_lobby, kind="primary",
                            size=11, weight="bold", padx=16, pady=10)
        create_btn.pack(fill="x")

        tk.Label(inner, text="Войти по коду", bg=PANEL, fg=MUTED,
                 font=font(8, "bold")).pack(anchor="w", pady=(14, 4))
        code_row = tk.Frame(inner, bg=PANEL)
        code_row.pack(fill="x")
        self.welcome_code_var = tk.StringVar()
        entry = tk.Entry(code_row, textvariable=self.welcome_code_var, bg="#0b1421", fg=FG,
                         insertbackground=FG, relief="flat", highlightthickness=1,
                         highlightbackground=BORDER, highlightcolor=ACCENT,
                         font=(MONO, 11), width=24)
        entry.pack(side="left", fill="x", expand=True, ipady=7)
        entry.bind("<Return>", lambda _e: self._on_join_code())
        join_btn = Button(code_row, "Войти", self._on_join_code, kind="soft", size=9,
                          weight="bold", padx=18, pady=6)
        join_btn.pack(side="left", padx=(8, 0))

        friend_btn = Button(inner, "Друзья в сети", self._open_friends,
                            kind="ghost", size=10, padx=14, pady=8)
        friend_btn.pack(fill="x", pady=(12, 0))

        self._welcome_error = tk.Label(inner, text="", bg=PANEL, fg=RED, font=font(8),
                                       wraplength=420, justify="left")
        self._welcome_error.pack(anchor="w", pady=(8, 0))
        self._welcome_join = tk.Label(inner, text="", bg=PANEL, fg=ACCENT_TEXT,
                                      font=(MONO, 8), wraplength=420, justify="left")
        self._welcome_join.pack(anchor="w")

        tk.Frame(inner, bg=BORDER, height=1).pack(fill="x", pady=(14, 10))
        status_row = tk.Frame(inner, bg=PANEL)
        status_row.pack(fill="x")
        self.welcome_dot = tk.Canvas(status_row, width=9, height=9, bg=PANEL,
                                     highlightthickness=0)
        self.welcome_dot.pack(side="left", padx=(0, 6))
        self._welcome_dot = self.welcome_dot.create_oval(1, 1, 8, 8, fill=YELLOW, outline="")
        self.welcome_status = tk.Label(status_row, text="Steam: подключение…", bg=PANEL,
                                       fg=MUTED, font=font(8))
        self.welcome_status.pack(side="left")

        self._welcome_buttons = [create_btn, join_btn, friend_btn]
        self._set_welcome_enabled(self.ready)
        self._update_welcome_status()

    def _set_welcome_enabled(self, enabled: bool) -> None:
        for button in self._welcome_buttons:
            try:
                button.set_enabled(enabled)
            except tk.TclError:
                pass

    def _set_welcome_error(self, text: str, color: str = RED) -> None:
        if self._welcome_error is not None:
            try:
                self._welcome_error.configure(text=text, fg=color)
            except tk.TclError:
                pass

    def _busy(self) -> bool:
        if not self.ready:
            if self._welcome_error is not None:
                self._set_welcome_error("Steam ещё подключается…", YELLOW)
            else:
                messagebox.showinfo("Sidelane", "Steam ещё подключается…",
                                    parent=self.root)
            return True
        return False

    def _on_create_lobby(self) -> None:
        if self._busy():
            return
        password = ask_password(
            self.root,
            "Создать лобби",
            "Пароль (необязательно)",
            ok_text="Создать лобби",
            allow_empty=True,
        )
        if password is None:
            return
        self._join_attempt = None
        self._set_welcome_error("Создаю лобби…", ACCENT_TEXT)
        self.engine.create_lobby(password=password)

    def _on_join_code(self) -> None:
        if self._busy():
            return
        code = (self.welcome_code_var.get() if self.welcome_code_var else "").strip()
        if not code:
            self._set_welcome_error("Введите код лобби, например ABC123.", YELLOW)
            return
        self._join_attempt = {
            "kind": "code", "code": code.upper(), "host_id": 0,
            "host_name": "", "password": "",
        }
        self._set_welcome_error(f"Подключаюсь к лобби {code.upper()}…", ACCENT_TEXT)
        self.engine.join_lobby_by_code(code)

    def _join_lobby_by_friend(self, sid: int, lobby: dict) -> None:
        if self._busy():
            return
        code = str(lobby.get("code") or "")
        self._join_attempt = {
            "kind": "friend", "code": code, "host_id": int(sid),
            "host_name": str(lobby.get("host_name") or ""), "password": "",
        }
        self._set_welcome_error(f"Подключаюсь к лобби {code}…", ACCENT_TEXT)
        self.engine.join_lobby(sid, code=code,
                               host_name=str(lobby.get("host_name") or ""), password="")

    def _join_direct(self, sid: int, share: dict) -> None:
        if self._busy():
            return
        info = self.presence.get(int(sid)) or {}
        try:
            self.engine.start_join(sid, share["proto"], int(share["port"]),
                                   int(share.get("virtual_port") or 0),
                                   direct=info.get("direct"))
        except Exception as exc:  # noqa: BLE001
            self._set_welcome_error(str(exc))

    def _open_friends(self) -> None:
        if not self.ready:
            if self._busy():
                return
        old = self.friends_dialog
        if old is not None:
            try:
                if old.winfo_exists():
                    old.lift()
                    return
            except tk.TclError:
                pass
            self.friends_dialog = None
        FriendsDialog(self)
        self.engine.refresh_friends()
        self.engine.refresh_presence()

    def _refresh_friends_dialog(self) -> None:
        dlg = self.friends_dialog
        if dlg is None:
            return
        try:
            if dlg.winfo_exists():
                dlg.rebuild()
            else:
                self.friends_dialog = None
        except tk.TclError:
            self.friends_dialog = None

    # ------------------------------------------------------------------ экран лобби
    def _show_lobby(self) -> None:
        self._clear_view()
        self._reset_view_refs()
        self._code_visible = False
        self._invite_status = {}
        self._build_lobby_header()
        self._build_sharing_bar()
        body = tk.Frame(self.view, bg=BG)
        body.pack(fill="both", expand=True, padx=18)
        body.grid_columnconfigure(0, weight=5, uniform="lobby")
        body.grid_columnconfigure(1, weight=6, uniform="lobby")
        body.grid_rowconfigure(0, weight=1)
        self._build_members_panel(body)
        self._build_chat_panel(body)
        self._update_lobby(rebuild_members=True, rebuild_sharing=True)

    def _build_lobby_header(self) -> None:
        header = tk.Frame(self.view, bg=BG)
        header.pack(fill="x", padx=18, pady=(12, 8))
        draw_logo(header, 40, BG).pack(side="left", padx=(0, 10))

        info = tk.Frame(header, bg=BG)
        info.pack(side="left")
        line1 = tk.Frame(info, bg=BG)
        line1.pack(anchor="w")
        self.header_dot = tk.Canvas(line1, width=9, height=9, bg=BG, highlightthickness=0)
        self.header_dot.pack(side="left", padx=(0, 6))
        self._header_dot = self.header_dot.create_oval(1, 1, 8, 8, fill=GREEN, outline="")
        self.header_role = tk.Label(line1, text="Хостинг", bg=BG, fg=FG,
                                    font=font(12, "bold"))
        self.header_role.pack(side="left")
        self.header_sub = tk.Label(line1, text="", bg=BG, fg=MUTED, font=font(8))
        self.header_sub.pack(side="left", padx=(8, 0))

        line2 = tk.Frame(info, bg=BG)
        line2.pack(anchor="w", pady=(2, 0))
        tk.Label(line2, text="Код лобби", bg=BG, fg=DIM, font=font(8)).pack(
            side="left", padx=(0, 6))
        self.code_label = tk.Label(line2, text="", bg=BG, fg=ACCENT_TEXT,
                                   font=(MONO, 10, "bold"))
        self.code_label.pack(side="left")
        self.code_eye = Button(line2, "Показать", self._toggle_code, kind="quiet",
                               size=7, padx=7, pady=2)
        self.code_eye.pack(side="left", padx=(8, 0))
        self.code_copy = Button(line2, "Копировать", self._copy_code, kind="quiet",
                                size=7, padx=7, pady=2)
        self.code_copy.pack(side="left", padx=(4, 0))

        actions = tk.Frame(header, bg=BG)
        actions.pack(side="right")
        Button(actions, "Поддержать", self._support, kind="quiet", size=8,
               padx=10, pady=5).pack(side="left", padx=(0, 6))
        Button(actions, "Стоп", self._leave_lobby_click, kind="stop", size=8,
               weight="bold", padx=12, pady=5).pack(side="left", padx=(0, 6))
        if self.lobby is not None and self.lobby.get("is_host"):
            self.invite_btn = Button(actions, "Пригласить", self._open_invite,
                                     kind="primary", size=8, weight="bold",
                                     padx=12, pady=5)
            self.invite_btn.pack(side="left", padx=(0, 6))
        Button(actions, "Друзья", self._open_friends, kind="ghost", size=8,
               padx=12, pady=5).pack(side="left")
        tk.Frame(self.view, bg=BORDER, height=1).pack(fill="x", padx=18, pady=(0, 10))

    def _build_members_panel(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        panel.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        head = tk.Frame(panel, bg=PANEL)
        head.pack(fill="x", padx=14, pady=(12, 8))
        tk.Label(head, text="Участники", bg=PANEL, fg=FG,
                 font=font(12, "bold")).pack(side="left")
        self.members_count = tk.Label(head, text="(1 / 8)", bg=PANEL, fg=MUTED,
                                      font=font(10))
        self.members_count.pack(side="left", padx=(6, 0))
        tk.Frame(panel, bg=BORDER, height=1).pack(fill="x", padx=12)
        self.members_scroll = ScrollFrame(panel, bg=PANEL)
        self.members_scroll.pack(fill="both", expand=True, padx=(6, 2), pady=(6, 6))

    def _build_chat_panel(self, parent: tk.Frame) -> None:
        panel = tk.Frame(parent, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        panel.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        head = tk.Frame(panel, bg=PANEL)
        head.pack(fill="x", padx=14, pady=(12, 8))
        tk.Label(head, text="Чат", bg=PANEL, fg=FG, font=font(12, "bold")).pack(side="left")
        tk.Frame(panel, bg=BORDER, height=1).pack(fill="x", padx=12)

        row = tk.Frame(panel, bg=PANEL)
        row.pack(side="bottom", fill="x", padx=10, pady=(8, 10))
        self.chat_entry = tk.Entry(row, bg="#0b1421", fg=FG, insertbackground=FG,
                                   relief="flat", highlightthickness=1,
                                   highlightbackground=BORDER, highlightcolor=ACCENT,
                                   font=font(9))
        self.chat_entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.chat_entry.bind("<Return>", lambda _e: self._send_chat())
        Button(row, "Отправить", self._send_chat, kind="primary", size=9, weight="bold",
               padx=14, pady=6).pack(side="left", padx=(8, 0))

        body = tk.Frame(panel, bg=PANEL)
        body.pack(fill="both", expand=True, padx=10, pady=(8, 0))
        self.chat_text = tk.Text(body, wrap="word", state="disabled", background="#0b111c",
                                 foreground=FG, bd=0, highlightthickness=0, padx=12, pady=10,
                                 insertbackground=FG, selectbackground="#22314a",
                                 font=font(9), cursor="arrow", height=6)
        scroll = ttk.Scrollbar(body, command=self.chat_text.yview,
                               style="Dark.Vertical.TScrollbar")
        self.chat_text.configure(yscrollcommand=scroll.set)
        self.chat_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.chat_text.tag_configure("sys", foreground=DIM, font=font(8, "italic"))
        self.chat_text.tag_configure("time", foreground=DIM, font=font(7))
        self.chat_text.tag_configure("body", foreground=FG, font=font(9))
        self.chat_text.tag_configure("name_self", foreground=GREEN, font=font(9, "bold"))
        self.chat_text.tag_configure("name_other", foreground=ACCENT_TEXT,
                                     font=font(9, "bold"))
        self.chat_text.configure(state="disabled")

    def _build_sharing_bar(self) -> None:
        bar = tk.Frame(self.view, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        bar.pack(side="bottom", fill="x", padx=18, pady=(10, 8))
        top = tk.Frame(bar, bg=PANEL)
        top.pack(fill="x", padx=14, pady=(10, 6))
        tk.Label(top, text="РАЗДАЧА", bg=PANEL, fg=DIM,
                 font=font(8, "bold")).pack(side="left")
        self.share_summary = tk.Label(top, text="", bg=PANEL, fg=MUTED, font=font(8))
        self.share_summary.pack(side="left", padx=(10, 0))
        actions = tk.Frame(top, bg=PANEL)
        actions.pack(side="right")
        self.configure_btn = Button(actions, "Настроить", self._open_picker,
                                    kind="primary", size=8, weight="bold", padx=12, pady=5)
        self.configure_btn.pack(side="left")
        self.share_scroll = ScrollFrame(bar, bg=PANEL, height=84)
        self.share_scroll.pack(fill="x", padx=(10, 6), pady=(0, 8))

    # ------------------------------------------------------------------ действия лобби
    def _format_code(self, code: str) -> str:
        code = str(code or "")
        return "-".join(code[i:i + 4] for i in range(0, len(code), 4))

    def _toggle_code(self) -> None:
        self._code_visible = not self._code_visible
        if self.code_eye is not None:
            self.code_eye.set_text("Скрыть" if self._code_visible else "Показать")
        self._update_code_label()

    def _update_code_label(self) -> None:
        if self.code_label is None or self.lobby is None:
            return
        code = str(self.lobby.get("code") or "")
        if self._code_visible:
            self.code_label.configure(text=self._format_code(code), fg=ACCENT_TEXT)
        else:
            self.code_label.configure(text=self._format_code("•" * len(code)), fg=MUTED)

    def _copy_code(self) -> None:
        if self.lobby is None:
            return
        code = str(self.lobby.get("code") or "")
        self.root.clipboard_clear()
        self.root.clipboard_append(code)
        self._log("info", "Код лобби скопирован")
        if self.code_copy is not None:
            self.code_copy.set_text("Скопировано")
            self.root.after(1400, lambda: self._reset_copy_btn())

    def _reset_copy_btn(self) -> None:
        if self.code_copy is not None:
            try:
                self.code_copy.set_text("Копировать")
            except tk.TclError:
                pass

    def _copy_text(self, text: str, label: str, button: Button | None = None) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self._log("info", f"{label} скопирован")
        if button is not None:
            try:
                button.set_text("Скопировано")
                self.root.after(1400, lambda b=button: self._reset_chip_copy(b))
            except tk.TclError:
                pass

    def _reset_chip_copy(self, button: Button) -> None:
        try:
            if button.winfo_exists():
                button.set_text("Копировать")
        except tk.TclError:
            pass

    def _copy_button(self, parent, text: str, label: str) -> Button:
        button = Button(parent, "Копировать", None, kind="quiet", size=7, padx=8, pady=3)
        button._command = lambda b=button, t=text, l=label: self._copy_text(t, l, b)
        return button

    def _leave_lobby_click(self) -> None:
        if self.lobby is None:
            return
        question = "Закрыть лобби?" if self.lobby.get("is_host") else "Выйти из лобби?"
        if messagebox.askyesno("Sidelane", question, parent=self.root):
            self.engine.leave_lobby()

    def _support(self) -> None:
        info_dialog(
            self.root,
            "Поддержать Sidelane",
            "Sidelane бесплатный. Лучшая поддержка — играть с друзьями :)",
        )

    # ------------------------------------------------------------------ приглашения
    def _open_invite(self) -> None:
        if self.lobby is None or not self.lobby.get("is_host"):
            return
        if self._busy():
            return
        old = self.invite_dialog
        if old is not None:
            try:
                if old.winfo_exists():
                    old.lift()
                    return
            except tk.TclError:
                pass
            self.invite_dialog = None
        InviteDialog(self)
        self.engine.refresh_friends()
        self.engine.refresh_presence()

    def _refresh_invite_dialog(self) -> None:
        dlg = self.invite_dialog
        if dlg is None:
            return
        try:
            if dlg.winfo_exists():
                dlg.rebuild()
            else:
                self.invite_dialog = None
        except tk.TclError:
            self.invite_dialog = None

    def _invite_friend(self, sid: int) -> None:
        if self.lobby is None or not self.lobby.get("is_host"):
            return
        if self._busy():
            return
        sid = int(sid or 0)
        if not sid:
            return
        self._invite_status[sid] = {"state": "sending"}
        self._refresh_invite_dialog()
        self.engine.invite_friend(sid)

    def _friend_name(self, sid: int) -> str:
        for friend in self.friends:
            if int(friend.get("id") or 0) == int(sid):
                return str(friend.get("name") or sid)
        info = self.presence.get(int(sid)) or {}
        return str(info.get("name") or sid)

    def _on_invite(self, info: dict) -> None:
        if self._closing:
            return
        host_name = str(info.get("host_name") or self._friend_name(int(info.get("from") or 0)))
        code = str(info.get("code") or "")
        self._log("info", f"Приглашение в лобби {code} от {host_name}")
        if self.lobby is not None:
            return
        try:
            viewable = bool(self.root.winfo_viewable())
        except tk.TclError:
            viewable = False
        if not viewable:
            self._pending_invite = info
            if self._tray_icon is not None:
                self._tray_icon.notify(f"Приглашение в лобби {code} от {host_name}")
            return
        self._show_invite_prompt(info)

    def _show_pending_invite(self) -> None:
        if self._closing or self._pending_invite is None or self.lobby is not None:
            return
        try:
            if not self.root.winfo_viewable():
                return
        except tk.TclError:
            return
        info = self._pending_invite
        self._pending_invite = None
        self._show_invite_prompt(info)

    def _show_invite_prompt(self, info: dict) -> None:
        old = self.invite_prompt
        if old is not None:
            try:
                if old.winfo_exists():
                    old._decline()
            except tk.TclError:
                pass
            self.invite_prompt = None
        InvitePrompt(self, info)

    def _open_picker(self) -> None:
        if self.lobby is None or not self.lobby.get("is_host"):
            return
        if self._busy():
            return
        picker = PortPicker(self)
        self.root.wait_window(picker)
        for proto, port in picker.result:
            self.engine.add_share(proto, port, friends_only=True)

    def _join_share(self, share: dict) -> None:
        if self.lobby is None or self.lobby.get("is_host"):
            return
        host_id = int(self.lobby.get("host_id") or 0)
        try:
            self.engine.start_join(host_id, share["proto"], int(share["port"]),
                                   int(share.get("virtual_port") or 0),
                                   direct=self.lobby.get("direct"))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Не подключиться", str(exc), parent=self.root)

    # ------------------------------------------------------------------ обновление лобби
    def _on_lobby(self, lobby: dict | None) -> None:
        if lobby is None:
            if self.lobby is not None:
                self.lobby = None
                self._close_invite_windows()
                self._show_welcome()
            return
        first = self.lobby is None
        self.lobby = lobby
        if first:
            self._show_lobby()
        else:
            self._update_lobby()
        self._refresh_invite_dialog()

    def _close_invite_windows(self) -> None:
        dlg = self.invite_dialog
        self.invite_dialog = None
        if dlg is not None:
            try:
                dlg._close()
            except tk.TclError:
                pass
        prompt = self.invite_prompt
        self.invite_prompt = None
        if prompt is not None:
            try:
                prompt._decline()
            except tk.TclError:
                pass

    def _update_lobby(self, rebuild_members: bool = False,
                      rebuild_sharing: bool = False) -> None:
        if self.lobby is None:
            return
        lobby = self.lobby
        self._update_header()
        members = lobby.get("members", [])
        sig = (
            bool(lobby.get("is_host")),
            tuple((int(m.get("id") or 0), str(m.get("name") or ""), bool(m.get("host")))
                  for m in members),
        )
        if rebuild_members or sig != self._members_sig:
            self._members_sig = sig
            self._rebuild_members()
        else:
            self._update_member_stats()
        messages = lobby.get("messages", [])
        csig = self._chat_signature(messages)
        if csig != self._chat_sig_value:
            self._chat_sig_value = csig
            self._render_chat(messages)
        self._update_sharing(force=rebuild_sharing)

    def _update_header(self) -> None:
        if self.lobby is None:
            return
        lobby = self.lobby
        is_host = bool(lobby.get("is_host"))
        host_name = str(lobby.get("host_name") or "")
        locked = bool(lobby.get("locked"))
        if self.header_role is not None:
            try:
                self.header_role.configure(text="Хостинг" if is_host else "В лобби")
                sub = f"· {host_name}" if is_host else f"· хост {host_name}"
                if locked:
                    sub += " · под паролем"
                self.header_sub.configure(text=sub)
            except tk.TclError:
                pass
        if self.header_dot is not None:
            try:
                self.header_dot.itemconfigure(
                    self._header_dot, fill=GREEN if self.relay == 100 else YELLOW)
            except tk.TclError:
                pass
        self._update_code_label()
        members = lobby.get("members", [])
        if self.members_count is not None:
            try:
                self.members_count.configure(
                    text=f"({len(members)} / {int(lobby.get('max') or 8)})")
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ участники
    def _rebuild_members(self) -> None:
        if self.members_scroll is None or self.lobby is None:
            return
        self.members_scroll.clear()
        self.member_rows = {}
        lobby = self.lobby
        is_host = bool(lobby.get("is_host"))
        for m in lobby.get("members", []):
            sid = int(m.get("id") or 0)
            is_self = sid == self.steamid
            bg = PANEL_2 if is_self else PANEL
            row = tk.Frame(self.members_scroll.inner, bg=bg,
                           highlightbackground=(BORDER if not is_self else "#22324a"),
                           highlightthickness=1)
            row.pack(fill="x", padx=6, pady=(0, 6))
            make_avatar(row, sid, str(m.get("name") or "?"), size=36, bg=bg,
                        photo=self._avatar_photo(sid, 36)).pack(
                side="left", padx=(10, 10), pady=10)
            texts = tk.Frame(row, bg=bg)
            texts.pack(side="left", fill="x", expand=True, pady=8)
            top = tk.Frame(texts, bg=bg)
            top.pack(anchor="w")
            tk.Label(top, text=clip(str(m.get("name") or "?"), 26), bg=bg, fg=FG,
                     font=font(10, "bold")).pack(side="left")
            if m.get("host"):
                tk.Label(top, text="ХОСТ", bg=ACCENT_SOFT, fg=ACCENT_TEXT,
                         font=font(7, "bold"), padx=6, pady=1).pack(side="left", padx=(6, 0))
            if is_self:
                tk.Label(top, text="ВЫ", bg=PANEL, fg=MUTED, font=font(7, "bold"),
                         padx=6, pady=1).pack(side="left", padx=(4, 0))
            stats = tk.Label(texts, text="", bg=bg, fg=MUTED, font=(MONO, 8))
            stats.pack(anchor="w", pady=(3, 0))
            relay = tk.Label(texts, text="", bg=bg, fg=DIM, font=font(7))
            relay.pack(anchor="w", pady=(1, 0))
            actions = tk.Frame(row, bg=bg)
            actions.pack(side="right", padx=(4, 8))
            if is_host and not is_self:
                Button(actions, "Бан",
                       lambda s=sid, n=str(m.get("name") or "?"): self._kick(s, True, n),
                       kind="danger", size=7, padx=7, pady=2).pack(side="right", padx=(4, 0))
                Button(actions, "Кикнуть", lambda s=sid: self._kick(s, False, ""),
                       kind="quiet", size=7, padx=7, pady=2).pack(side="right")
            self.member_rows[sid] = {"row": row, "bg": bg, "stats": stats, "relay": relay}
        self._update_member_stats()

    def _kick(self, sid: int, ban: bool, name: str) -> None:
        if ban and not messagebox.askyesno("Бан", f"Забанить {name} в этом лобби?",
                                           parent=self.root):
            return
        self.engine.lobby_kick(sid, ban)

    def _rate_for(self, key: int, up: int, down: int, now: float) -> tuple[float, float]:
        prev = self._rate_prev.get(key)
        if prev is None:
            self._rate_prev[key] = (up, down, now)
            return self._rates.get(key, (0.0, 0.0))
        dt = now - prev[2]
        if dt >= 0.25:
            if up >= prev[0] and down >= prev[1]:
                self._rates[key] = ((up - prev[0]) / dt, (down - prev[1]) / dt)
            else:
                self._rates[key] = (0.0, 0.0)
            self._rate_prev[key] = (up, down, now)
        return self._rates.get(key, (0.0, 0.0))

    def _fmt_rate(self, value: float) -> str:
        if value < 1024:
            return f"{value:.0f} Б/с"
        if value < 1024 * 1024:
            return f"{value / 1024:.1f} КБ/с"
        return f"{value / 1024 / 1024:.1f} МБ/с"

    def _update_member_stats(self) -> None:
        if self.lobby is None or not self.member_rows:
            return
        now = time.monotonic()
        lobby = self.lobby
        is_host = bool(lobby.get("is_host"))
        host_id = int(lobby.get("host_id") or 0)
        for m in lobby.get("members", []):
            sid = int(m.get("id") or 0)
            row = self.member_rows.get(sid)
            if not row:
                continue
            up = int(m.get("up") or 0)
            down = int(m.get("down") or 0)
            up_rate, down_rate = self._rate_for(sid, up, down, now)
            ping = int(m.get("ping") or 0)
            if not is_host and sid == host_id:
                ping = int(lobby.get("host_ping") or 0)
            ping_text = f"{ping} мс" if ping > 0 else "— мс"
            conns = int(m.get("conns") or 0)
            try:
                row["stats"].configure(
                    text=f"↑ {self._fmt_rate(up_rate)}  ↓ {self._fmt_rate(down_rate)}"
                         f"  ·  {ping_text}  ·  {conns} подкл.")
                relay_text = ("Steam SDR" if self.relay == 100
                              else (f"Steam relay {self.relay}/100"
                                    if self.relay in (0, 1, 2, 3, -10)
                                    else "Steam P2P напрямую"))
                relay_text += (" · туннель активен" if conns == 1 else
                               f" · туннелей: {conns}" if conns > 1 else
                               " · нет активных туннелей")
                row["relay"].configure(text=relay_text)
            except tk.TclError:
                pass

    # ------------------------------------------------------------------ чат
    def _chat_signature(self, messages: list[dict]) -> tuple:
        return tuple((m.get("id"), m.get("from"), m.get("text"), m.get("system"))
                     for m in messages)

    def _render_chat(self, messages: list[dict]) -> None:
        if self.chat_text is None:
            return
        try:
            self.chat_text.configure(state="normal")
            self.chat_text.delete("1.0", "end")
            if not messages:
                self.chat_text.insert("end", "Сообщений пока нет. Напишите первым!\n", "sys")
            for m in messages:
                if m.get("system"):
                    self.chat_text.insert("end", f"· {m.get('text', '')}  "
                                                 f"{m.get('time', '')}\n", "sys")
                else:
                    sid = int(m.get("from") or 0)
                    name = "Вы" if sid == self.steamid else str(m.get("name") or "?")
                    tag = "name_self" if sid == self.steamid else "name_other"
                    self.chat_text.insert("end", name, tag)
                    self.chat_text.insert("end", f"  {m.get('time', '')}\n", "time")
                    self.chat_text.insert("end", f"{m.get('text', '')}\n\n", "body")
            self.chat_text.see("end")
            self.chat_text.configure(state="disabled")
        except tk.TclError:
            pass

    def _send_chat(self) -> None:
        if self.chat_entry is None or self.lobby is None:
            return
        text = self.chat_entry.get().strip()
        if not text:
            return
        self.chat_entry.delete(0, "end")
        self.engine.lobby_chat(text)

    # ------------------------------------------------------------------ панель раздачи
    def _sharing_signature(self) -> tuple:
        lobby = self.lobby or {}
        shares = lobby.get("shares", [])
        join = self.active_join
        join_sig = (
            (join.get("friend"), join.get("proto"), join.get("port"),
             join.get("local_port"), join.get("name"),
             ((join.get("route") or {}).get("label")))
            if join else None
        )
        return (
            bool(lobby.get("is_host")),
            str(lobby.get("host_name") or ""),
            tuple((s.get("key"), s.get("proto"), s.get("port"), s.get("name"),
                   s.get("virtual_port")) for s in shares),
            join_sig,
        )

    def _update_sharing(self, force: bool = False) -> None:
        if self.share_scroll is None or self.lobby is None:
            return
        sig = self._sharing_signature()
        if force or sig != self._sharing_sig_value:
            self._sharing_sig_value = sig
            self._rebuild_sharing()

    def _share_chip(self, parent: tk.Frame, proto: str, port: int, name: str) -> tk.Frame:
        row = tk.Frame(parent, bg=CARD, highlightbackground=BORDER, highlightthickness=1)
        row.pack(fill="x", pady=(0, 5))
        tk.Label(row, text=str(proto).upper(), bg=ACCENT_SOFT, fg=ACCENT_TEXT,
                 font=font(7, "bold"), padx=6, pady=2).pack(side="left", padx=(10, 8), pady=8)
        tk.Label(row, text=str(port), bg=CARD, fg=FG,
                 font=(MONO, 11, "bold")).pack(side="left")
        if name:
            tk.Label(row, text=clip(name, 28), bg=CARD, fg=MUTED,
                     font=font(8)).pack(side="left", padx=(10, 0))
        return row

    def _rebuild_sharing(self) -> None:
        if self.share_scroll is None or self.lobby is None:
            return
        self.share_scroll.clear()
        lobby = self.lobby
        is_host = bool(lobby.get("is_host"))
        shares = lobby.get("shares", [])
        host_id = int(lobby.get("host_id") or 0)
        if self.configure_btn is not None:
            self.configure_btn.set_enabled(is_host)
        if is_host:
            summary = (f"вы раздаёте портов: {len(shares)}" if shares
                       else "порты пока не раздаются")
        else:
            host_name = str(lobby.get("host_name") or "хоста")
            summary = (f"порты хоста {host_name} · {len(shares)}" if shares
                       else f"порты хоста {host_name} · пока пусто")
        if self.share_summary is not None:
            self.share_summary.configure(text=summary)

        inner = self.share_scroll.inner
        if is_host:
            if not shares:
                empty = tk.Frame(inner, bg=PANEL)
                empty.pack(fill="x", padx=6, pady=10)
                tk.Label(empty, text="Портов пока нет", bg=PANEL, fg=MUTED,
                         font=font(9)).pack(side="left")
                Button(empty, "Добавить порт", self._open_picker, kind="soft", size=8,
                       padx=10, pady=4).pack(side="left", padx=(10, 0))
                return
            for share in shares:
                row = self._share_chip(inner, share["proto"], int(share["port"]),
                                       str(share.get("name") or ""))
                tk.Label(row, text="127.0.0.1", bg=CARD, fg=DIM,
                         font=(MONO, 8)).pack(side="left", padx=(14, 0))
                Button(row, "✕", lambda k=share["key"]: self.engine.remove_share(k),
                       kind="danger", size=8, padx=8, pady=2).pack(side="right",
                                                                    padx=(4, 8), pady=6)
                self._copy_button(
                    row, f"127.0.0.1:{share['port']}",
                    f"Адрес 127.0.0.1:{share['port']}",
                ).pack(side="right", padx=(0, 4), pady=6)
            return

        active = self.active_join
        shown_active = False
        for share in shares:
            row = self._share_chip(inner, share["proto"], int(share["port"]),
                                   str(share.get("name") or ""))
            is_active = bool(
                active
                and active.get("proto") == share.get("proto")
                and int(active.get("port") or 0) == int(share.get("port") or 0)
                and int(active.get("friend") or 0) in (0, host_id)
            )
            if is_active:
                shown_active = True
                addr = f"127.0.0.1:{active['local_port']}"
                route_label = str((active.get("route") or {}).get("label")
                                  or "выбираю маршрут…")
                tk.Label(row, text=f"→ {addr}", bg=CARD, fg=ACCENT_TEXT,
                         font=(MONO, 9, "bold")).pack(side="left", padx=(12, 0))
                tk.Label(row, text=route_label, bg=CARD, fg=MUTED,
                         font=font(7)).pack(side="left", padx=(8, 0))
                Button(row, "Отключиться", self.engine.stop_join, kind="soft", size=8,
                       padx=10, pady=3).pack(side="right", padx=(0, 8), pady=6)
                self._copy_button(row, addr, f"Адрес {addr}").pack(
                    side="right", padx=(0, 4), pady=6)
            else:
                Button(row, "Подключиться", lambda s=share: self._join_share(s),
                       kind="primary", size=8, padx=12, pady=3).pack(side="right",
                                                                      padx=(0, 8), pady=6)

        if active and not shown_active:
            row = self._share_chip(inner, active.get("proto", "tcp"),
                                   int(active.get("port") or 0),
                                   str(active.get("name") or ""))
            addr = f"127.0.0.1:{active['local_port']}"
            route_label = str((active.get("route") or {}).get("label")
                              or "выбираю маршрут…")
            tk.Label(row, text=f"→ {addr}", bg=CARD, fg=ACCENT_TEXT,
                     font=(MONO, 9, "bold")).pack(side="left", padx=(12, 0))
            tk.Label(row, text=route_label, bg=CARD, fg=MUTED,
                     font=font(7)).pack(side="left", padx=(8, 0))
            Button(row, "Отключиться", self.engine.stop_join, kind="soft", size=8,
                   padx=10, pady=3).pack(side="right", padx=(0, 8), pady=6)
            self._copy_button(row, addr, f"Адрес {addr}").pack(
                side="right", padx=(0, 4), pady=6)

        if not shares and not active:
            empty = tk.Frame(inner, bg=PANEL)
            empty.pack(fill="x", padx=6, pady=10)
            tk.Label(empty, text="Хост пока не раздаёт порты", bg=PANEL, fg=MUTED,
                     font=font(9)).pack(side="left")

    # ------------------------------------------------------------------ статус и вход
    def _relay_label(self) -> str:
        if self.relay == 100:
            return "сеть Steam готова"
        if self.relay in (0, 1, 2, 3, -10):
            return f"relay {self.relay}/100"
        return "relay недоступен — прямое P2P"

    def _update_footer(self) -> None:
        if not self.ready:
            dot, text = YELLOW, f"Steam: {self._steam_note}"
        else:
            dot = GREEN if self.relay == 100 else YELLOW
            text = f"Steam: {self.steam_name}"
            text += " · " + self._relay_label()
        try:
            self.footer_dot.itemconfigure(self._footer_dot, fill=dot)
            self.footer_status.configure(text=text)
            st = self.status or {}
            self.footer_traffic.configure(
                text=f"↑ {human_bytes(int(st.get('up') or 0))}   "
                     f"↓ {human_bytes(int(st.get('down') or 0))}")
        except tk.TclError:
            pass

    def _update_welcome_status(self) -> None:
        try:
            if self.welcome_status is not None and self.welcome_status.winfo_exists():
                if not self.ready:
                    self.welcome_dot.itemconfigure(self._welcome_dot, fill=YELLOW)
                    self.welcome_status.configure(text=f"Steam: {self._steam_note}")
                else:
                    dot = GREEN if self.relay == 100 else YELLOW
                    self.welcome_dot.itemconfigure(self._welcome_dot, fill=dot)
                    state = self._relay_label()
                    self.welcome_status.configure(
                        text=f"Steam: {self.steam_name} · {state}")
            if self._welcome_join is not None and self._welcome_join.winfo_exists():
                join = self.active_join
                if join:
                    route_label = str((join.get("route") or {}).get("label")
                                      or "выбираю маршрут…")
                    self._welcome_join.configure(
                        text=f"Подключение к порту: {join['name']} · "
                             f"{join['proto'].upper()} {join['port']} → "
                             f"127.0.0.1:{join['local_port']} · {route_label}")
                else:
                    self._welcome_join.configure(text="")
        except tk.TclError:
            pass

    def _update_status(self, status: dict) -> None:
        self.status = status
        self.relay = int(status.get("relay") or 0)
        self.waiting_relay = bool(status.get("waiting_relay"))
        self.active_join = status.get("join")
        self._update_footer()
        if self.lobby is not None:
            self._update_header()
            self._update_sharing()
        else:
            self._update_welcome_status()

    # ------------------------------------------------------------------ события
    def _poll(self) -> None:
        if self._closing or self._polling:
            return
        self._polling = True
        try:
            self._process_tray_actions()
            if self._closing:
                return
            try:
                while True:
                    event = self.engine.events.get_nowait()
                    self._handle_event(event)
                    if self._closing:
                        return
            except queue.Empty:
                pass
        finally:
            self._polling = False
        if not self._closing:
            self.root.after(60, self._poll)

    def _handle_event(self, event) -> None:
        kind = event[0]
        if kind == "log":
            self._log(event[1], event[2])
        elif kind == "ready":
            info = event[1]
            reconnected = bool(info.get("reconnected"))
            self.steamid = int(info["steamid"])
            self.steam_name = str(info["name"])
            self.ready = True
            self._steam_note = "подключение…"
            self.relay = int(info.get("relay") or 0)
            if reconnected:
                self._log("ok", f"Steam переподключён: {info['name']}")
            else:
                self._log("ok", f"Steam подключён: {info['name']} ({info['steamid']}), "
                                f"appid {info['appid']}")
            self._set_welcome_enabled(True)
            self._update_footer()
            self._update_welcome_status()
            if self.lobby is not None:
                self._update_header()
            self.engine.refresh_friends()
            self.engine.refresh_presence()
        elif kind == "steam_waiting":
            self.ready = False
            self._steam_note = "ожидание Steam…"
            self._log("warn", str(event[1]))
            self._set_welcome_enabled(False)
            self._update_footer()
            self._update_welcome_status()
            if self.lobby is not None:
                self._update_header()
        elif kind == "steam_lost":
            self.ready = False
            self._steam_note = "переподключение…"
            self._log("warn", str(event[1]))
            self._set_welcome_enabled(False)
            self._update_footer()
            self._update_welcome_status()
            if self.lobby is not None:
                self._update_header()
        elif kind == "friends":
            self.friends = event[1]
            self._refresh_friends_dialog()
            self._refresh_invite_dialog()
        elif kind == "presence":
            self.presence = event[1]
            self._refresh_friends_dialog()
            self._refresh_invite_dialog()
        elif kind == "avatars":
            self.avatars = event[1]
            self._avatar_photos = {k: v for k, v in self._avatar_photos.items()
                                   if k[0] in self.avatars}
            self._refresh_friends_dialog()
            self._refresh_invite_dialog()
            if self.lobby is not None and self.members_scroll is not None:
                self._rebuild_members()
        elif kind == "invite":
            self._on_invite(event[1])
        elif kind == "invite_sent":
            info = event[1]
            sid = int(info.get("steamid") or 0)
            ok = bool(info.get("ok"))
            self._invite_status[sid] = {
                "state": "sent" if ok else "error",
                "error": str(info.get("error") or ""),
            }
            self._refresh_invite_dialog()
            name = self._friend_name(sid)
            if ok:
                self._log("ok", f"Приглашение отправлено: {name}")
            else:
                self._log("warn", f"Приглашение не доставлено: {name} — "
                                  f"{info.get('error') or 'нет ответа'}")
        elif kind == "status":
            self._update_status(event[1])
        elif kind == "lobby":
            if event[1] is not None:
                self._join_attempt = None
            self._on_lobby(event[1])
        elif kind == "lobby_error":
            message = str(event[1])
            code = str(event[2]) if len(event) > 2 else ""
            if code in ("password_required", "password_wrong") and self._join_attempt:
                self._prompt_lobby_password(code, message)
                return
            self._join_attempt = None
            if self._welcome_error is not None:
                self._set_welcome_error(message, RED)
            else:
                messagebox.showwarning("Лобби", message, parent=self.root)
        elif kind == "join_started":
            info = event[1]
            self._log("ok", f"В игре подключайтесь к 127.0.0.1:{info['local_port']}")
        elif kind == "join_stopped":
            self._log("info", "Подключение к порту остановлено")
        elif kind == "stopped":
            self._log("info", f"Остановлено: {event[1]}")
        elif kind == "fatal":
            self._log("error", str(event[1]))
            self._update_footer()
            messagebox.showwarning("Steam недоступен", str(event[1]), parent=self.root)

    def _prompt_lobby_password(self, code: str, message: str) -> None:
        attempt = self._join_attempt
        if attempt is None:
            return
        subtitle = ("Введите пароль лобби" if code == "password_required"
                    else "Неверный пароль — попробуйте снова")
        value = ask_password(
            self.root,
            "Пароль лобби",
            subtitle,
            ok_text="Войти",
            allow_empty=False,
            initial=str(attempt.get("password") or ""),
            error=message,
        )
        if value is None:
            self._join_attempt = None
            if self._welcome_error is not None:
                self._set_welcome_error("Вход отменён", YELLOW)
            return
        attempt["password"] = value
        label = attempt.get("code") or str(attempt.get("host_id") or "")
        self._set_welcome_error(f"Подключаюсь к лобби {label}…", ACCENT_TEXT)
        if attempt.get("kind") == "friend":
            self.engine.join_lobby(
                int(attempt.get("host_id") or 0),
                code=str(attempt.get("code") or ""),
                host_name=str(attempt.get("host_name") or ""),
                password=value,
            )
        else:
            self.engine.join_lobby_by_code(str(attempt.get("code") or ""), password=value)

    # ------------------------------------------------------------------ трей
    def _tray_icon_path(self) -> str:
        candidates = (
            Path(__file__).resolve().parent.parent / "build" / "sidelane.ico",
            Path(getattr(sys, "_MEIPASS", ".")) / "sidelane.ico",
        )
        for cand in candidates:
            try:
                if cand.is_file():
                    return str(cand)
            except OSError:
                pass
        return ""

    def _start_tray(self) -> bool:
        if self._tray_icon is not None:
            return True
        try:
            from .tray import TrayIcon

            tray = TrayIcon(
                self._tray_icon_path(),
                lambda: self._tray_actions.put("show"),
                lambda: self._tray_actions.put("quit"),
            )
            tray.start()
            self._tray_icon = tray
        except Exception:
            self._tray_icon = None
            return False
        return True

    def _notify_tray(self) -> None:
        if self._closing or self._tray_icon is None:
            return
        try:
            viewable = bool(self.root.winfo_viewable())
        except tk.TclError:
            viewable = True
        if not viewable:
            self._tray_icon.notify(
                "Sidelane свёрнут в трей. Нажмите на значок, чтобы открыть окно.")

    def _process_tray_actions(self) -> None:
        while True:
            try:
                action = self._tray_actions.get_nowait()
            except queue.Empty:
                return
            if action == "show":
                self._restore_window()
            elif action == "quit":
                self._exit_app()
                return

    def _maximize(self) -> None:
        """Открывать окно сразу развёрнутым на весь экран."""
        try:
            if sys.platform == "win32":
                self.root.state("zoomed")
            else:
                self.root.attributes("-zoomed", True)
            return
        except tk.TclError:
            pass
        try:
            width = self.root.winfo_screenwidth()
            height = self.root.winfo_screenheight()
            self.root.geometry(f"{width}x{height}+0+0")
        except tk.TclError:
            pass

    def _restore_window(self) -> None:
        if self._closing:
            return
        try:
            self.root.deiconify()
            if self._restore_maximized:
                if sys.platform == "win32":
                    self.root.state("zoomed")
                else:
                    self.root.attributes("-zoomed", True)
            else:
                self.root.state("normal")
            self.root.lift()
            self.root.focus_force()
            self.root.after(120, self._show_pending_invite)
        except tk.TclError:
            pass

    def _on_close(self) -> None:
        if self._closing:
            return
        if self._tray_icon is not None or self._start_tray():
            self._hide_to_tray()
        else:
            self._exit_app()

    def _hide_to_tray(self) -> None:
        dlg = self.friends_dialog
        if dlg is not None:
            try:
                dlg._close()
            except tk.TclError:
                self.friends_dialog = None
        self._close_invite_windows()
        try:
            self._restore_maximized = (self.root.state() == "zoomed")
        except tk.TclError:
            self._restore_maximized = False
        try:
            self.root.withdraw()
        except tk.TclError:
            pass
        if not self._tray_notified:
            self._tray_notified = True
            try:
                self.root.after(250, self._notify_tray)
            except tk.TclError:
                pass

    def _exit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        tray = self._tray_icon
        self._tray_icon = None
        if tray is not None:
            try:
                tray.stop()
            except Exception:
                pass
        try:
            self.engine.shutdown()
        finally:
            try:
                self.root.after(150, self.root.destroy)
            except tk.TclError:
                pass


def main(appid: int = 480) -> int:
    instance = SingleInstance()
    if not instance.acquire():
        if not instance.signal_existing():
            show_already_running_message()
        return 0
    instance.start_server()
    engine: SidelaneEngine | None = None
    try:
        engine = SidelaneEngine(appid=appid)
        engine.start()
        root = tk.Tk()
        try:
            root.iconname("Sidelane")
        except tk.TclError:
            pass
        for cand in (Path(__file__).resolve().parent.parent / "build" / "sidelane.ico",
                     Path(getattr(sys, "_MEIPASS", ".")) / "sidelane.ico"):
            if cand.is_file():
                try:
                    root.iconbitmap(str(cand))
                    break
                except tk.TclError:
                    pass
        app = App(root, engine)
        instance.on_show = lambda: app._tray_actions.put("show")
        try:
            root.mainloop()
        finally:
            try:
                engine.shutdown()
            except Exception:
                pass
    finally:
        instance.release()
    return 0
