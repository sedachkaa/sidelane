"""Окно приглашения друзей в лобби и входящее приглашение."""

from __future__ import annotations

import tkinter as tk

from .ui import (
    ACCENT, ACCENT_SOFT, ACCENT_TEXT, BG, BORDER, Button, DIM, FG, GREEN, MUTED,
    PANEL, PANEL_2, ScrollFrame, center_window, clip, font, make_avatar,
)


class InviteDialog(tk.Toplevel):
    def __init__(self, app) -> None:
        super().__init__(app.root)
        self.app = app
        self.title("Sidelane — пригласить в лобби")
        self.configure(background=BG)
        self.geometry("520x560")
        self.minsize(460, 400)
        self.transient(app.root)
        try:
            self.grab_set()
        except tk.TclError:
            pass
        self.protocol("WM_DELETE_WINDOW", self._close)
        self._build()
        self.rebuild()
        self.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_width()) // 2
        y = app.root.winfo_rooty() + (app.root.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        app.invite_dialog = self

    def _build(self) -> None:
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 10))
        title_box = tk.Frame(head, bg=BG)
        title_box.pack(side="left")
        tk.Label(title_box, text="Пригласить друзей", bg=BG, fg=FG,
                 font=font(16, "bold")).pack(anchor="w")
        lobby = self.app.lobby or {}
        code = str(lobby.get("code") or "")
        self.code_label = tk.Label(title_box, text=f"Лобби {code}" if code else "",
                                   bg=BG, fg=ACCENT_TEXT, font=font(9))
        self.code_label.pack(anchor="w", pady=(2, 0))
        Button(head, "Обновить", self._refresh, kind="quiet", size=8,
               padx=10, pady=4).pack(side="right")

        self.scroll = ScrollFrame(self, bg=BG)
        self.scroll.pack(fill="both", expand=True, padx=14, pady=(0, 6))
        self.foot = tk.Label(self, text="", bg=BG, fg=DIM, font=font(8))
        self.foot.pack(anchor="w", padx=20, pady=(0, 12))

    def _refresh(self) -> None:
        self.app.engine.refresh_friends()
        self.app.engine.refresh_presence()
        self.rebuild()

    def _close(self) -> None:
        if getattr(self.app, "invite_dialog", None) is self:
            self.app.invite_dialog = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def on_invite_sent(self, info: dict) -> None:
        try:
            if self.winfo_exists():
                self.rebuild()
        except tk.TclError:
            pass

    def rebuild(self) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.scroll.clear()
        lobby = self.app.lobby
        if lobby is None or not lobby.get("is_host"):
            self._close()
            return
        friends = self.app.friends
        online = [f for f in friends if f.get("state")]
        if not friends:
            box = tk.Frame(self.scroll.inner, bg=BG)
            box.pack(fill="x", pady=50)
            tk.Label(box, text="Загружаю друзей Steam…", bg=BG, fg=MUTED,
                     font=font(10)).pack()
            self.foot.configure(text="")
            return
        if not online:
            box = tk.Frame(self.scroll.inner, bg=BG)
            box.pack(fill="x", pady=50)
            tk.Label(box, text="Нет друзей в сети", bg=BG, fg=MUTED,
                     font=font(10)).pack()
            self.foot.configure(text="")
            return

        member_ids = {int(m.get("id") or 0) for m in lobby.get("members", [])}

        def sort_key(friend: dict):
            info = self.app.presence.get(int(friend["id"])) or {}
            running = bool(info.get("sidelane"))
            return (not running, friend["name"].lower())

        for friend in sorted(online, key=sort_key):
            sid = int(friend["id"])
            name = str(friend.get("name") or "?")
            info = self.app.presence.get(sid) or {}
            running = bool(info.get("sidelane"))
            already = sid in member_ids
            status = self.app._invite_status.get(sid) or {}
            state = str(status.get("state") or "")

            block = tk.Frame(self.scroll.inner, bg=PANEL, highlightbackground=BORDER,
                             highlightthickness=1)
            block.pack(fill="x", padx=6, pady=(0, 6))
            row = tk.Frame(block, bg=PANEL)
            row.pack(fill="x", padx=10, pady=8)
            make_avatar(row, sid, name, size=34, bg=PANEL,
                        photo=self.app._avatar_photo(sid, 34)).pack(side="left", padx=(0, 10))
            texts = tk.Frame(row, bg=PANEL)
            texts.pack(side="left", fill="x", expand=True)
            tk.Label(texts, text=clip(name, 30), bg=PANEL, fg=FG,
                     font=font(10, "bold")).pack(anchor="w")
            if already:
                sub, sub_fg = "Уже в лобби", GREEN
            elif running:
                sub, sub_fg = "Sidelane запущен", ACCENT_TEXT
            else:
                sub, sub_fg = "Sidelane не запущен", DIM
            tk.Label(texts, text=sub, bg=PANEL, fg=sub_fg,
                     font=font(8)).pack(anchor="w", pady=(2, 0))

            if already:
                Button(row, "В лобби", None, kind="success", size=8,
                       padx=11, pady=4).pack(side="right")
                continue
            if not running:
                btn = Button(row, "Недоступен", None, kind="quiet", size=8,
                             padx=11, pady=4)
                btn.set_enabled(False)
                btn.pack(side="right")
                continue
            if state == "sending":
                btn = Button(row, "Отправка…", None, kind="soft", size=8,
                             padx=11, pady=4)
                btn.set_enabled(False)
                btn.pack(side="right")
            elif state == "sent":
                Button(row, "Отправлено", None, kind="success", size=8,
                       padx=11, pady=4).pack(side="right")
            elif state == "error":
                Button(row, "Повторить",
                       lambda s=sid: self.app._invite_friend(s),
                       kind="primary", size=8, padx=11, pady=4).pack(side="right")
            else:
                Button(row, "Пригласить",
                       lambda s=sid: self.app._invite_friend(s),
                       kind="primary", size=8, padx=11, pady=4).pack(side="right")

        self.foot.configure(text=f"В сети: {len(online)}")


class InvitePrompt(tk.Toplevel):
    def __init__(self, app, info: dict) -> None:
        super().__init__(app.root)
        self.app = app
        self.info = info
        self.title("Sidelane — приглашение")
        self.configure(background=BG)
        self.resizable(False, False)
        self.transient(app.root)
        try:
            self.grab_set()
        except tk.TclError:
            pass

        card = tk.Frame(self, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        card.pack(fill="both", expand=True, padx=1, pady=1)
        inner = tk.Frame(card, bg=PANEL)
        inner.pack(padx=24, pady=18)

        host_name = str(info.get("host_name") or "Друг")
        code = str(info.get("code") or "")
        locked = bool(info.get("locked"))

        tk.Label(inner, text="Приглашение в лобби", bg=PANEL, fg=FG,
                 font=font(13, "bold")).pack(anchor="w")
        tk.Label(inner, text=f"{host_name} приглашает вас", bg=PANEL, fg=MUTED,
                 font=font(9)).pack(anchor="w", pady=(4, 0))
        row = tk.Frame(inner, bg=PANEL)
        row.pack(anchor="w", pady=(8, 0))
        tk.Label(row, text="Код:", bg=PANEL, fg=DIM, font=font(8)).pack(
            side="left", padx=(0, 6))
        tk.Label(row, text=code, bg=PANEL, fg=ACCENT_TEXT,
                 font=("Consolas", 12, "bold")).pack(side="left")
        if locked:
            tk.Label(row, text="под паролем", bg=ACCENT_SOFT, fg=ACCENT_TEXT,
                     font=font(7, "bold"), padx=6, pady=1).pack(side="left", padx=(8, 0))

        buttons = tk.Frame(inner, bg=PANEL)
        buttons.pack(fill="x", pady=(16, 0))
        Button(buttons, "Отклонить", self._decline, kind="quiet", size=9,
               padx=12, pady=5).pack(side="right")
        Button(buttons, "Войти", self._join, kind="primary", size=9, weight="bold",
               padx=16, pady=5).pack(side="right", padx=(0, 6))

        self.protocol("WM_DELETE_WINDOW", self._decline)
        self.bind("<Escape>", lambda _e: self._decline())
        self.bind("<Return>", lambda _e: self._join())
        center_window(self, app.root)
        app.invite_prompt = self

    def _decline(self) -> None:
        if getattr(self.app, "invite_prompt", None) is self:
            self.app.invite_prompt = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def _join(self) -> None:
        info = self.info
        self._decline()
        self.app._join_lobby_by_friend(
            int(info.get("host_id") or 0),
            {"code": str(info.get("code") or ""),
             "host_name": str(info.get("host_name") or "")},
        )
