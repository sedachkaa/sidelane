"""Модальное окно выбора портов для раздачи (авто-поиск, ручной ввод, пресеты)."""

from __future__ import annotations

import tkinter as tk
from tkinter import messagebox

from . import config as cfg
from .ports import detect
from .ui import (
    ACCENT, ACCENT_TEXT, BG, BORDER, Button, CARD, DIM, FG, MONO, MUTED, PANEL,
    PANEL_2, PRESETS, ScrollFrame, clip, font, round_rect,
)


class PortPicker(tk.Toplevel):
    def __init__(self, app) -> None:
        super().__init__(app.root)
        self.app = app
        self.result: list[tuple[str, int]] = []
        self.selected: set[str] = set()
        self.rows: list[dict] = []
        self._after: str | None = None
        self._proto = "tcp"

        self.title("Sidelane — выбрать порты")
        self.configure(background=BG)
        self.resizable(True, True)
        self.transient(app.root)
        self.grab_set()
        self.geometry("780x740")
        self.minsize(700, 620)
        self._build()
        self._scan()

        self.update_idletasks()
        x = app.root.winfo_rootx() + (app.root.winfo_width() - self.winfo_width()) // 2
        y = app.root.winfo_rooty() + (app.root.winfo_height() - self.winfo_height()) // 3
        self.geometry(f"+{max(0, x)}+{max(0, y)}")
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    # ------------------------------------------------------------------ разметка
    def _build(self) -> None:
        tk.Label(self, text="ВЫБРАТЬ ПОРТЫ", bg=BG, fg=ACCENT_TEXT,
                 font=font(8, "bold")).pack(anchor="w", padx=20, pady=(16, 2))
        tk.Label(self, text="Что раздать?", bg=BG, fg=FG,
                 font=font(17, "bold")).pack(anchor="w", padx=20)
        tk.Label(self, text="Sidelane сам нашёл серверы на этом компьютере — "
                            "отметьте нужные или добавьте порт вручную.",
                 bg=BG, fg=MUTED, font=font(8), wraplength=720,
                 justify="left").pack(anchor="w", padx=20, pady=(1, 10))

        manual = tk.Frame(self, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        manual.pack(fill="x", padx=20, pady=(0, 8))
        self._build_manual(manual)

        search_row = tk.Frame(self, bg=BG)
        search_row.pack(fill="x", padx=20, pady=(0, 6))
        self.search_var = tk.StringVar()
        self.search_var.trace_add("write", lambda *_a: self._render())
        entry = tk.Entry(search_row, textvariable=self.search_var, bg=PANEL,
                         fg=FG, insertbackground=FG, relief="flat",
                         highlightthickness=1, highlightbackground=BORDER,
                         highlightcolor=ACCENT, font=font(9))
        entry.pack(side="left", fill="x", expand=True, ipady=5, padx=(0, 8))
        self.show_all = tk.BooleanVar(value=False)
        tk.Checkbutton(search_row, text="Показывать все порты", variable=self.show_all,
                       command=self._render, bg=BG, fg=MUTED, activebackground=BG,
                       activeforeground=FG, selectcolor=PANEL, bd=0, highlightthickness=0,
                       font=font(8)).pack(side="left")

        self.list_wrap = tk.Frame(self, bg=BG)
        self.list_wrap.pack(fill="both", expand=True, padx=20)
        self.scroll = ScrollFrame(self.list_wrap, bg=BG)
        self.scroll.pack(fill="both", expand=True)

        footer = tk.Frame(self, bg=BG)
        footer.pack(fill="x", padx=20, pady=(10, 16))
        self.sel_label = tk.Label(footer, text="Ничего не выбрано", bg=BG, fg=MUTED,
                                  font=font(8))
        self.sel_label.pack(side="left")
        Button(footer, "Отмена", self._cancel, kind="quiet", size=9,
               padx=14, pady=5).pack(side="right", padx=(6, 0))
        self.add_btn = Button(footer, "Раздать выбранные", self._submit, kind="primary",
                              size=9, padx=14, pady=5)
        self.add_btn.pack(side="right")
        self.add_btn.set_enabled(False)

    def _build_manual(self, parent: tk.Frame) -> None:
        row = tk.Frame(parent, bg=PANEL)
        row.pack(fill="x", padx=10, pady=(9, 4))

        proto_box = tk.Frame(row, bg=PANEL_2, highlightbackground=BORDER,
                             highlightthickness=1)
        proto_box.pack(side="left")
        self.tcp_btn = Button(proto_box, "TCP", lambda: self._set_proto("tcp"),
                              kind="soft", size=8, padx=9, pady=3)
        self.tcp_btn.pack(side="left")
        self.udp_btn = Button(proto_box, "UDP", lambda: self._set_proto("udp"),
                              kind="quiet", size=8, padx=9, pady=3)
        self.udp_btn.pack(side="left")

        tk.Label(row, text="127.0.0.1", bg=PANEL, fg=MUTED, font=(MONO, 9)).pack(
            side="left", padx=(10, 4))
        self.port_var = tk.StringVar(value=str(self.app.cfg.get("port", 25565)))
        entry = tk.Entry(row, textvariable=self.port_var, width=8, bg="#0b1421", fg=FG,
                         insertbackground=FG, relief="flat", highlightthickness=1,
                         highlightbackground=BORDER, highlightcolor=ACCENT,
                         font=(MONO, 10))
        entry.pack(side="left", ipady=4)
        entry.bind("<Return>", lambda _e: self._add_manual())
        Button(row, "Добавить", self._add_manual, kind="soft", size=8,
               padx=11, pady=4).pack(side="left", padx=(8, 0))

        presets = tk.Frame(parent, bg=PANEL)
        presets.pack(fill="x", padx=10, pady=(0, 9))
        tk.Label(presets, text="Популярное:", bg=PANEL, fg=DIM, font=font(8)).pack(
            side="left", padx=(0, 4))
        for title, proto, port in PRESETS:
            Button(presets, f"{title} {port}",
                   lambda p=proto, n=port: self._fill(p, n),
                   kind="quiet", size=7, padx=6, pady=2).pack(side="left", padx=2)

    def _set_proto(self, proto: str) -> None:
        self._proto = proto
        self.tcp_btn.set_kind("soft" if proto == "tcp" else "quiet")
        self.udp_btn.set_kind("soft" if proto == "udp" else "quiet")

    def _fill(self, proto: str, port: int) -> None:
        self._set_proto(proto)
        self.port_var.set(str(port))

    # ------------------------------------------------------------------ список
    def _scan(self) -> None:
        if not self.winfo_exists():
            return
        try:
            rows = detect()
        except Exception as exc:  # noqa: BLE001
            self.app._log("warn", f"Не смог прочитать список портов: {exc}")
            rows = []
        self.rows = rows
        self._render()
        self._after = self.after(3000, self._scan)

    def _visible_rows(self) -> list[dict]:
        query = self.search_var.get().strip().lower()
        rows = []
        for row in self.rows:
            if not self.show_all.get() and not row["known"]:
                continue
            haystack = f"{row['port']} {row['proto']} {row['game']} {row['process']}".lower()
            if query and query not in haystack:
                continue
            rows.append(row)
        return rows

    def _render(self) -> None:
        self.scroll.clear()
        rows = self._visible_rows()

        if not rows:
            box = tk.Frame(self.scroll.inner, bg=BG)
            box.pack(fill="x", pady=40)
            tk.Label(box, text="Ничего не нашлось", bg=BG, fg=MUTED,
                     font=font(10)).pack()
            hint = ("Включите «Показывать все порты» или добавьте порт вручную."
                    if not self.show_all.get() and self.rows else
                    "Запустите сервер игры и нажмите «Обновить».")
            tk.Label(box, text=hint, bg=BG, fg=DIM, font=font(8)).pack(pady=(4, 0))
            self._update_footer()
            return

        for row in rows:
            key = f"{row['proto']}:{row['port']}"
            selected = key in self.selected
            bg = CARD if selected else PANEL
            item = tk.Frame(self.scroll.inner, bg=bg, highlightbackground=(
                ACCENT if selected else BORDER), highlightthickness=1)
            item.pack(fill="x", pady=(0, 5))

            mark = tk.Canvas(item, width=16, height=16, bg=bg, highlightthickness=0)
            mark.pack(side="left", padx=(10, 8), pady=8)
            if selected:
                round_rect(mark, 1, 1, 15, 15, 4, fill=ACCENT, outline="")
                mark.create_text(8, 8, text="✓", fill="#ffffff", font=font(8, "bold"))
            else:
                round_rect(mark, 1, 1, 15, 15, 4, fill=bg, outline=DIM)

            tk.Label(item, text=f"{row['port']}", bg=bg, fg=FG,
                     font=(MONO, 10, "bold")).pack(side="left", padx=(0, 8))
            tk.Label(item, text=row["proto"].upper(), bg=bg, fg=ACCENT_TEXT,
                     font=font(7, "bold")).pack(side="left", padx=(0, 10))
            title = row["game"] or row["process"] or f"порт {row['port']}"
            tk.Label(item, text=clip(title, 46), bg=bg, fg=FG if row["game"] else MUTED,
                     font=font(9)).pack(side="left")
            tk.Label(item, text=row["process"], bg=bg, fg=DIM,
                     font=font(8)).pack(side="right", padx=10)

            for widget in (item, mark) + tuple(item.winfo_children()):
                widget.bind("<Button-1>", lambda _e, r=row: self._toggle(r))
            item.bind("<Double-1>", lambda _e, r=row: self._submit_row(r))
            item.configure(cursor="hand2")

        self._update_footer()

    def _toggle(self, row: dict) -> None:
        key = f"{row['proto']}:{row['port']}"
        if key in self.selected:
            self.selected.discard(key)
        else:
            self.selected.add(key)
        self._render()

    def _update_footer(self) -> None:
        count = len(self.selected)
        self.sel_label.configure(
            text="Ничего не выбрано" if not count else f"Выбрано: {count}")
        self.add_btn.set_text("Раздать выбранные" + (f" ({count})" if count else ""))
        self.add_btn.set_enabled(count > 0)

    # ------------------------------------------------------------------ итог
    def _add_manual(self) -> None:
        try:
            port = int(self.port_var.get().strip())
        except ValueError:
            messagebox.showerror("Ошибка", "Порт должен быть числом", parent=self)
            return
        if not 0 < port < 65536:
            messagebox.showerror("Ошибка", "Порт должен быть 1..65535", parent=self)
            return
        self.app.cfg["port"] = port
        self.app.cfg["proto"] = self._proto
        cfg.save(self.app.cfg)
        self.result = [(self._proto, port)]
        self._close()

    def _submit_row(self, row: dict) -> None:
        self.result = [(row["proto"], row["port"])]
        self._close()

    def _submit(self) -> None:
        result = []
        for key in sorted(self.selected):
            proto, _, port = key.partition(":")
            if port.isdigit():
                result.append((proto, int(port)))
        self.result = result
        self._close()

    def _cancel(self) -> None:
        self.result = []
        self._close()

    def _close(self) -> None:
        if self._after is not None:
            try:
                self.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None
        self.destroy()
