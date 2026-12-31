"""Окно «Друзья»: лобби и порты, которые раздают друзья в Steam."""

from __future__ import annotations

import tkinter as tk

from .ui import (
    ACCENT_SOFT, ACCENT_TEXT, BG, BORDER, Button, DIM, FG, GREEN, MUTED, PANEL,
    PANEL_2, ScrollFrame, clip, font, format_code, make_avatar, plural,
)


class FriendsDialog(tk.Toplevel):
    def __init__(self, app) -> None:
        super().__init__(app.root)
        self.app = app
        self.title("Sidelane — друзья")
        self.configure(background=BG)
        self.geometry("580x560")
        self.minsize(520, 420)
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
        app.friends_dialog = self

    def _build(self) -> None:
        head = tk.Frame(self, bg=BG)
        head.pack(fill="x", padx=20, pady=(16, 4))
        tk.Label(head, text="Друзья в Steam", bg=BG, fg=FG,
                 font=font(16, "bold")).pack(side="left")
        Button(head, "Обновить", self._refresh, kind="quiet", size=8,
               padx=10, pady=4).pack(side="right")

        self.scroll = ScrollFrame(self, bg=BG)
        self.scroll.pack(fill="both", expand=True, padx=14, pady=(10, 6))
        self.foot = tk.Label(self, text="", bg=BG, fg=DIM, font=font(8))
        self.foot.pack(anchor="w", padx=20, pady=(0, 12))

    def _refresh(self) -> None:
        self.app.engine.refresh_friends()
        self.app.engine.refresh_presence()
        self.rebuild()

    def _close(self) -> None:
        if getattr(self.app, "friends_dialog", None) is self:
            self.app.friends_dialog = None
        try:
            self.grab_release()
        except tk.TclError:
            pass
        self.destroy()

    def rebuild(self) -> None:
        try:
            if not self.winfo_exists():
                return
        except tk.TclError:
            return
        self.scroll.clear()
        friends = self.app.friends
        online = [f for f in friends if f.get("state")]
        in_lobby = self.app.lobby is not None
        # показываем только тех, у кого реально запущен Sidelane
        running = [f for f in online
                   if (self.app.presence.get(int(f["id"])) or {}).get("sidelane")]

        if not friends:
            box = tk.Frame(self.scroll.inner, bg=BG)
            box.pack(fill="x", pady=50)
            tk.Label(box, text="Загружаю друзей Steam…", bg=BG, fg=MUTED,
                     font=font(10)).pack()
            self.foot.configure(text="")
            return
        if not running:
            box = tk.Frame(self.scroll.inner, bg=BG)
            box.pack(fill="x", pady=50)
            tk.Label(box, text="Никто из друзей не запустил Sidelane", bg=BG, fg=MUTED,
                     font=font(10)).pack()
            parts = []
            if online:
                parts.append(f"В сети: {len(online)}")
            if len(friends) > len(online):
                parts.append(f"Не в сети: {len(friends) - len(online)}")
            self.foot.configure(text=" · ".join(parts))
            return

        def sort_key(friend: dict):
            info = self.app.presence.get(int(friend["id"])) or {}
            lobby = info.get("lobby") or {}
            joinable = bool(lobby.get("role") == "h" or (not lobby and info.get("shares")))
            return (not joinable, friend["name"].lower())

        for friend in sorted(running, key=sort_key):
            sid = int(friend["id"])
            name = friend["name"]
            info = self.app.presence.get(sid)
            lobby = (info or {}).get("lobby")
            shares = (info or {}).get("shares", [])

            block = tk.Frame(self.scroll.inner, bg=PANEL, highlightbackground=BORDER,
                             highlightthickness=1)
            block.pack(fill="x", padx=6, pady=(0, 6))
            top = tk.Frame(block, bg=PANEL)
            top.pack(fill="x", padx=10, pady=8)
            make_avatar(top, sid, name, size=34, bg=PANEL,
                        photo=self.app._avatar_photo(sid, 34)).pack(side="left", padx=(0, 10))
            texts = tk.Frame(top, bg=PANEL)
            texts.pack(side="left", fill="x", expand=True)
            tk.Label(texts, text=clip(name, 30), bg=PANEL, fg=FG,
                     font=font(10, "bold")).pack(anchor="w")

            if lobby and lobby.get("role") == "h":
                code = format_code(str(lobby.get("code", "")))
                nshares = len(shares)
                line = f"Лобби {code} · {nshares} {plural(nshares, 'порт', 'порта', 'портов')}"
                if lobby.get("locked"):
                    line += " · под паролем"
                tk.Label(texts, text=line, bg=PANEL, fg=ACCENT_TEXT,
                         font=font(8)).pack(anchor="w", pady=(2, 0))
                if in_lobby:
                    tk.Label(top, text="Вы в лобби", bg=PANEL, fg=DIM,
                             font=font(8)).pack(side="right")
                else:
                    Button(top, "Войти в лобби",
                           lambda s=sid, l=lobby: self._join_lobby(s, l),
                           kind="primary", size=8, padx=11, pady=4).pack(side="right")
            elif lobby and lobby.get("role") == "m":
                code = format_code(str(lobby.get("code", "")))
                tk.Label(texts, text=f"В лобби {code} · участник",
                         bg=PANEL, fg=MUTED, font=font(8)).pack(anchor="w", pady=(2, 0))
            elif shares:
                nshares = len(shares)
                tk.Label(texts, text=f"Раздаёт напрямую · "
                                     f"{nshares} {plural(nshares, 'порт', 'порта', 'портов')}",
                         bg=PANEL, fg=ACCENT_TEXT, font=font(8)).pack(anchor="w", pady=(2, 0))
            elif info is not None and info.get("sidelane"):
                tk.Label(texts, text="Sidelane запущен", bg=PANEL, fg=MUTED,
                         font=font(8)).pack(anchor="w", pady=(2, 0))
            else:
                tk.Label(texts, text="Sidelane не запущен", bg=PANEL, fg=DIM,
                         font=font(8)).pack(anchor="w", pady=(2, 0))

            # Прямая раздача (старый режим / консольный host) — подключаемся к порту.
            if shares and not (lobby and lobby.get("role") == "h"):
                for share in shares:
                    row = tk.Frame(block, bg=PANEL_2, highlightbackground=BORDER,
                                   highlightthickness=1)
                    row.pack(fill="x", padx=10, pady=(0, 8))
                    tk.Label(row, text=f"{share['proto'].upper()} {share['port']}",
                             bg=ACCENT_SOFT, fg=ACCENT_TEXT, font=font(8, "bold"),
                             padx=7, pady=2).pack(side="left", padx=(8, 8), pady=6)
                    tk.Label(row, text=clip(share.get("name", ""), 22), bg=PANEL_2,
                             fg=MUTED, font=font(8)).pack(side="left")
                    if in_lobby:
                        tk.Label(row, text="Вы в лобби", bg=PANEL_2, fg=DIM,
                                 font=font(8)).pack(side="right", padx=8, pady=6)
                    else:
                        Button(row, "Подключиться",
                               lambda s=sid, sh=share: self._join_direct(s, sh),
                               kind="primary", size=8, padx=10, pady=3).pack(
                            side="right", padx=8, pady=6)

        parts = [f"В сети: {len(online)}"]
        skipped = len(online) - len(running)
        if skipped:
            parts.append(f"без Sidelane: {skipped}")
        if len(friends) > len(online):
            parts.append(f"не в сети: {len(friends) - len(online)}")
        text = " · ".join(parts)
        self.foot.configure(text=text)

    def _join_lobby(self, sid: int, lobby: dict) -> None:
        self.app._join_lobby_by_friend(sid, lobby)
        self._close()

    def _join_direct(self, sid: int, share: dict) -> None:
        self.app._join_direct(sid, share)
        self._close()
