"""Общие элементы интерфейса Sidelane: палитра, кнопки, скролл, логотип, диалоги."""

from __future__ import annotations

import base64
import struct
import tkinter as tk
import tkinter.font as tkfont
import zlib

# ------------------------------------------------------------------ палитра
BG = "#0a0f17"
PANEL = "#0f1724"
PANEL_2 = "#121c2b"
CARD = "#141f2f"
CARD_HOVER = "#18263a"
BORDER = "#1d2a3d"
FG = "#e9eef7"
MUTED = "#8a9bb4"
DIM = "#6b7d97"
ACCENT = "#4c82f7"
ACCENT_HOVER = "#6395ff"
ACCENT_SOFT = "#1b2c49"
ACCENT_TEXT = "#9dbcff"
GREEN = "#4ed07d"
YELLOW = "#e0b04a"
RED = "#e26666"

UI = "Segoe UI"
MONO = "Consolas"

PRESETS: list[tuple[str, str, int]] = [
    ("Minecraft", "tcp", 25565),
    ("Terraria", "tcp", 7777),
    ("Factorio", "udp", 34197),
    ("Valheim", "udp", 2456),
]

PALETTE = ("#4c82f7", "#8a6cf6", "#e0814c", "#3fb98a", "#d0a03c", "#d76a9b", "#4aa8c0")


def font(size: int = 10, weight: str = "normal", family: str = UI):
    return (family, size, weight)


def clip(text: str, limit: int) -> str:
    text = text or ""
    if len(text) <= limit:
        return text
    return text[: max(1, limit - 1)] + "…"


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def format_code(code: str) -> str:
    """Показать код лобби группами по 4 символа: K7Q2-M9."""
    text = str(code or "")
    return "-".join(text[i:i + 4] for i in range(0, len(text), 4))


def round_rect(canvas: tk.Canvas, x1: float, y1: float, x2: float, y2: float,
               radius: float, **kwargs):
    points = [
        x1 + radius, y1, x2 - radius, y1, x2, y1, x2, y1 + radius,
        x2, y2 - radius, x2, y2, x2 - radius, y2, x1 + radius, y2,
        x1, y2, x1, y2 - radius, x1, y1 + radius, x1, y1,
    ]
    return canvas.create_polygon(points, smooth=True, **kwargs)


class Button(tk.Canvas):
    """Скруглённая кнопка с hover/pressed/disabled-состояниями на Canvas."""

    KINDS = {
        # kind: (fill, text, hover_fill, border, hover_border, pressed_fill)
        "primary": (ACCENT, "#ffffff", ACCENT_HOVER, "#6b9cff", "#9bbcff", "#3a6ee0"),
        "soft": (ACCENT_SOFT, ACCENT_TEXT, "#24395c", "#2b466f", "#3c5f94", "#16243d"),
        "ghost": (PANEL_2, FG, "#1a2739", BORDER, "#2c405c", "#0e1622"),
        "quiet": (PANEL, MUTED, PANEL_2, PANEL, BORDER, "#0c121c"),
        "danger": (PANEL_2, "#ff9d9d", "#2b1d25", BORDER, "#5a303a", "#24171f"),
        "stop": ("#2b1d25", "#ff9d9d", "#3a232d", "#4a2a34", "#6a3b48", "#21151c"),
        "chip": (ACCENT_SOFT, ACCENT_TEXT, "#24395c", "#2b466f", "#3c5f94", "#16243d"),
        "success": ("#173326", "#8ff0b4", "#1d4231", "#27563f", "#347252", "#10251b"),
    }

    def __init__(self, parent, text: str, command=None, kind: str = "ghost",
                 size: int = 9, weight: str = "normal", padx: int = 12, pady: int = 5,
                 **kwargs):
        self._parent_bg = BG
        try:
            self._parent_bg = str(parent.cget("bg"))
        except (tk.TclError, AttributeError):
            pass
        super().__init__(parent, bg=self._parent_bg, highlightthickness=0, bd=0,
                         takefocus=1, cursor="hand2", **kwargs)
        self._command = command
        self._kind = kind if kind in self.KINDS else "ghost"
        self._text = str(text)
        self._size = size
        self._weight = weight
        self._padx = padx
        self._pady = pady
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._focus = False
        self._font = tkfont.Font(family=UI, size=size, weight=weight)
        self._req_w = 8
        self._req_h = 8
        self._actual_w = 0
        self._actual_h = 0
        self._resize()
        self.bind("<Button-1>", self._click)
        self.bind("<ButtonRelease-1>", self._on_release)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)
        self.bind("<FocusIn>", self._on_focus_in)
        self.bind("<FocusOut>", self._on_focus_out)
        self.bind("<Return>", self._click)
        self.bind("<space>", self._click)
        self.bind("<Configure>", self._on_configure)

    def _resize(self) -> None:
        self._req_w = max(self._font.measure(self._text) + self._padx * 2 + 6, 8)
        self._req_h = max(self._font.metrics("linespace") + self._pady * 2 + 4, 8)
        self.configure(width=self._req_w, height=self._req_h)
        self._redraw()

    def _on_configure(self, event) -> None:
        if event.width == self._actual_w and event.height == self._actual_h:
            return
        self._actual_w = int(event.width)
        self._actual_h = int(event.height)
        self._redraw()

    def _redraw(self) -> None:
        try:
            self.delete("all")
        except tk.TclError:
            return
        fill, fg, hover, border, hover_border, pressed = self.KINDS[self._kind]
        if not self._enabled:
            fill, fg, border = "#111a28", DIM, BORDER
        elif self._pressed:
            fill, border = pressed, border
        elif self._hover:
            fill, border = hover, hover_border
        if self._focus and self._enabled:
            border = ACCENT_HOVER
        width = self._actual_w if self._actual_w > 1 else self._req_w
        height = self._actual_h if self._actual_h > 1 else self._req_h
        radius = min(9.0, height / 2.0)
        round_rect(self, 1, 1, width - 1, height - 1, radius,
                   fill=fill, outline=border, width=1)
        self.create_text(width / 2, height / 2, text=self._text, fill=fg,
                         font=self._font)

    def cget(self, key):
        if key == "text":
            return self._text
        return super().cget(key)

    def _click(self, _event=None) -> None:
        if not self._enabled or not self._command:
            return
        self._pressed = True
        self._redraw()
        try:
            self.after(90, self._release_press)
        except tk.TclError:
            pass
        self._command()

    def _release_press(self) -> None:
        self._pressed = False
        try:
            if self.winfo_exists():
                self._redraw()
        except tk.TclError:
            pass

    def _on_release(self, _event) -> None:
        if self._pressed:
            self._pressed = False
            self._redraw()

    def _enter(self, _event) -> None:
        self._hover = True
        if self._enabled:
            self._redraw()

    def _leave(self, _event) -> None:
        self._hover = False
        self._pressed = False
        if self._enabled:
            self._redraw()

    def _on_focus_in(self, _event) -> None:
        self._focus = True
        if self._enabled:
            self._redraw()

    def _on_focus_out(self, _event) -> None:
        self._focus = False
        if self._enabled:
            self._redraw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        if not self._enabled:
            self._hover = False
            self._pressed = False
        self.configure(cursor="hand2" if self._enabled else "arrow")
        self._redraw()

    def set_text(self, text: str) -> None:
        self._text = str(text)
        self._resize()

    def set_kind(self, kind: str) -> None:
        if kind in self.KINDS:
            self._kind = kind
        self._redraw()


class SlimScrollbar(tk.Canvas):
    """Тонкий скроллбар в цвет темы; рисует только ползунок."""

    def __init__(self, parent, command, bg: str = PANEL, width: int = 9):
        # height=1: высота скроллбара не должна влиять на запрошенный размер родителя
        super().__init__(parent, width=width, height=1, bg=bg, highlightthickness=0, bd=0)
        self._command = command
        self._first = 0.0
        self._last = 1.0
        self._hover = False
        self._pressed = False
        self._drag_off = 0.0
        self._ty1 = 0.0
        self._ty2 = 0.0
        self._bg = bg
        self.bind("<Configure>", lambda _e: self._draw())
        self.bind("<Button-1>", self._press)
        self.bind("<B1-Motion>", self._drag)
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)

    def set(self, first, last) -> None:  # noqa: A003 - имя из ttk-интерфейса
        try:
            self._first = max(0.0, min(1.0, float(first)))
            self._last = max(0.0, min(1.0, float(last)))
        except (TypeError, ValueError):
            self._first, self._last = 0.0, 1.0
        self._draw()

    def _geometry(self):
        h = self.winfo_height()
        pad = 2
        track = max(1, h - pad * 2)
        span = max(0.0, min(1.0, self._last - self._first))
        thumb = max(26, int(track * span))
        usable = max(1, track - thumb)
        top = pad + int(usable * (self._first / (1.0 - span))) if span < 0.999 else pad
        return h, pad, track, span, thumb, usable, top

    def _draw(self) -> None:
        try:
            self.delete("all")
            if self._last - self._first >= 0.999:
                return
            w = self.winfo_width()
            h, _pad, _track, _span, thumb, _usable, top = self._geometry()
            if h <= 2 or w <= 2:
                return
            self._ty1, self._ty2 = top, top + thumb
            color = "#40567a" if (self._hover or self._pressed) else "#2c3e58"
            round_rect(self, 2, top, w - 2, top + thumb, max(2.0, (w - 4) / 2),
                       fill=color, outline="")
        except tk.TclError:
            pass

    def _scroll_to(self, y, offset) -> None:
        _h, _pad, _track, span, _thumb, usable, _top = self._geometry()
        if span >= 0.999:
            return
        frac = max(0.0, min(1.0, (y - offset - 2) / usable))
        self._command("moveto", frac)

    def _press(self, event) -> None:
        if self._last - self._first >= 0.999:
            return
        self._pressed = True
        _h, _pad, _track, _span, thumb, _usable, _top = self._geometry()
        if self._ty1 <= event.y <= self._ty2:
            self._drag_off = event.y - self._ty1
        else:
            self._drag_off = thumb / 2.0
            self._scroll_to(event.y, self._drag_off)
        self._draw()

    def _drag(self, event) -> None:
        if self._pressed:
            self._scroll_to(event.y, self._drag_off)

    def _release(self, _event) -> None:
        self._pressed = False
        self._draw()

    def _enter(self, _event) -> None:
        self._hover = True
        self._draw()

    def _leave(self, _event) -> None:
        self._hover = False
        self._draw()


class ScrollFrame(tk.Frame):
    """Вертикально прокручиваемая область; содержимое класть в .inner.

    Скроллбар появляется только когда содержимое не помещается.
    """

    def __init__(self, parent, bg: str = PANEL, height: int = 0):
        super().__init__(parent, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        if height:
            self.canvas.configure(height=height)
        self.inner = tk.Frame(self.canvas, bg=bg)
        self._win = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.vbar = SlimScrollbar(self, command=self.canvas.yview, bg=bg)
        self.canvas.configure(yscrollcommand=self._on_scroll)
        self._vbar_visible = False
        self.canvas.pack(side="left", fill="both", expand=True)

        self.inner.bind("<Configure>", self._on_inner)
        self.canvas.bind("<Configure>", self._on_canvas)
        self.canvas.bind("<Enter>", self._wheel_on)
        self.canvas.bind("<Leave>", self._wheel_off)
        self.inner.bind("<Enter>", self._wheel_on)
        self.inner.bind("<Leave>", self._wheel_off)

    def set_height(self, height: int) -> None:
        try:
            self.canvas.configure(height=max(20, int(height)))
        except tk.TclError:
            pass

    def _on_scroll(self, first, last) -> None:
        self.vbar.set(first, last)
        try:
            needed = float(last) - float(first) < 0.999
        except (TypeError, ValueError):
            needed = False
        if needed == self._vbar_visible:
            return
        self._vbar_visible = needed
        try:
            if needed:
                self.vbar.pack(side="right", fill="y", before=self.canvas)
            else:
                self.vbar.pack_forget()
        except tk.TclError:
            pass

    def _on_inner(self, _event) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))

    def _on_canvas(self, event) -> None:
        self.canvas.itemconfigure(self._win, width=event.width)

    def _wheel_on(self, _event) -> None:
        self.canvas.bind_all("<MouseWheel>", self._wheel)

    def _wheel_off(self, _event) -> None:
        # колесо могло перейти на соседний виджет — снимаем только если курсор
        # действительно ушёл из этой области
        try:
            x, y = self.winfo_pointerxy()
            widget = self.winfo_containing(x, y)
            target = widget
            while target is not None:
                if target is self:
                    return
                target = target.master if isinstance(target, tk.Misc) else None
        except (tk.TclError, AttributeError):
            pass
        self.canvas.unbind_all("<MouseWheel>")

    def _wheel(self, event) -> None:
        self.canvas.yview_scroll(int(-event.delta / 120), "units")

    def clear(self) -> None:
        for child in self.inner.winfo_children():
            child.destroy()


def setup_style() -> None:
    """Оставлено для совместимости: все элементы рисуются вручную."""
    pass


def draw_logo(parent, size: int = 40, bg: str = BG) -> tk.Canvas:
    """Логотип Sidelane: туннель-рамка с огоньком в центре."""
    canvas = tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)
    pad = max(1, size // 24)
    round_rect(canvas, pad, pad, size - pad, size - pad, size * 0.27,
               fill="#14243f", outline=ACCENT, width=max(1, size // 22))
    inset = size * 0.25
    round_rect(canvas, inset, inset, size - inset, size - inset, size * 0.14,
               fill="", outline="#3f6fc9", width=max(1, size // 28))
    c = size / 2
    r = size * 0.09
    canvas.create_oval(c - r, c - r, c + r, c + r, fill=ACCENT_TEXT, outline="")
    return canvas


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return (struct.pack(">I", len(data)) + tag + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))


def _resize_rgba(rgba: bytes, w: int, h: int, size: int) -> bytes:
    """Билинейное уменьшение/увеличение RGBA-картинки до size×size."""
    if w == size and h == size:
        return rgba
    out = bytearray(size * size * 4)
    for y in range(size):
        fy = (y + 0.5) * h / size - 0.5
        y0 = max(0, min(h - 1, int(fy)))
        y1 = max(0, min(h - 1, y0 + 1))
        ty = max(0.0, min(1.0, fy - y0))
        for x in range(size):
            fx = (x + 0.5) * w / size - 0.5
            x0 = max(0, min(w - 1, int(fx)))
            x1 = max(0, min(w - 1, x0 + 1))
            tx = max(0.0, min(1.0, fx - x0))
            i00 = (y0 * w + x0) * 4
            i10 = (y0 * w + x1) * 4
            i01 = (y1 * w + x0) * 4
            i11 = (y1 * w + x1) * 4
            o = (y * size + x) * 4
            for c in range(4):
                top = rgba[i00 + c] * (1.0 - tx) + rgba[i10 + c] * tx
                bot = rgba[i01 + c] * (1.0 - tx) + rgba[i11 + c] * tx
                out[o + c] = int(top * (1.0 - ty) + bot * ty + 0.5)
    return bytes(out)


def make_avatar_photo(data, size: int) -> tk.PhotoImage | None:
    """Сделать Tk-картинку size×size из (w, h, rgba-байты), пришедших из Steam."""
    try:
        w, h, rgba = data
        if w <= 0 or h <= 0 or len(rgba) < w * h * 4:
            return None
        pixels = _resize_rgba(rgba, w, h, size)
        raw = bytearray()
        stride = size * 4
        for y in range(size):
            raw.append(0)
            raw.extend(pixels[y * stride:(y + 1) * stride])
        png = (b"\x89PNG\r\n\x1a\n"
               + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
               + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 6))
               + _png_chunk(b"IEND", b""))
        return tk.PhotoImage(data=base64.b64encode(png))
    except Exception:
        return None


def make_avatar(parent, steamid: int, name: str, size: int = 32, bg: str = PANEL,
                radius: int = 9, photo: tk.PhotoImage | None = None) -> tk.Canvas:
    canvas = tk.Canvas(parent, width=size, height=size, bg=bg, highlightthickness=0)
    if photo is not None:
        canvas.create_image(size / 2, size / 2, image=photo)
        return canvas
    color = PALETTE[abs(steamid) % len(PALETTE)]
    round_rect(canvas, 0, 0, size, size, radius, fill=color, outline="")
    initial = (name or "?").strip()[:1].upper() or "?"
    canvas.create_text(size / 2, size / 2 + 1, text=initial, fill="#ffffff",
                       font=font(int(size / 2.8), "bold"))
    return canvas


def center_window(win: tk.Misc, root: tk.Misc) -> None:
    try:
        win.update_idletasks()
        x = root.winfo_rootx() + (root.winfo_width() - win.winfo_width()) // 2
        y = root.winfo_rooty() + (root.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(0, x)}+{max(0, y)}")
    except tk.TclError:
        pass


def info_dialog(root: tk.Misc, title: str, text: str) -> None:
    win = tk.Toplevel(root)
    win.title(f"Sidelane — {title}")
    win.configure(background=PANEL)
    win.resizable(False, False)
    win.transient(root)
    try:
        win.grab_set()
    except tk.TclError:
        pass
    wrap = tk.Frame(win, bg=PANEL)
    wrap.pack(padx=24, pady=20)
    tk.Label(wrap, text=title, bg=PANEL, fg=FG,
             font=font(13, "bold")).pack(anchor="w")
    tk.Label(wrap, text=text, bg=PANEL, fg=MUTED, font=font(9), justify="left",
             wraplength=470).pack(anchor="w", pady=(8, 16))
    Button(wrap, "Закрыть", win.destroy, kind="ghost", size=9, padx=14,
           pady=5).pack(anchor="e")
    center_window(win, root)
    win.bind("<Escape>", lambda _e: win.destroy())


def ask_password(parent: tk.Misc, title: str, subtitle: str = "", ok_text: str = "Войти",
                 allow_empty: bool = False, initial: str = "", error: str = "") -> str | None:
    """Модальный запрос пароля. Возвращает строку (возможно пустую) или None при отмене."""
    win = tk.Toplevel(parent)
    win.withdraw()
    win.title(f"Sidelane — {title}")
    win.configure(background=BG)
    win.resizable(False, False)
    win.transient(parent)
    result: dict[str, str | None] = {"value": None}

    card = tk.Frame(win, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
    card.pack(fill="both", expand=True, padx=1, pady=1)
    inner = tk.Frame(card, bg=PANEL)
    inner.pack(padx=30, pady=24)

    tk.Label(inner, text=title, bg=PANEL, fg=FG,
             font=font(15, "bold")).pack(anchor="w")
    if subtitle:
        tk.Label(inner, text=subtitle, bg=PANEL, fg=MUTED, font=font(9),
                 wraplength=430, justify="left").pack(anchor="w", pady=(6, 14))

    var = tk.StringVar(value=initial or "")
    entry_row = tk.Frame(inner, bg=PANEL)
    entry_row.pack(fill="x")
    entry = tk.Entry(entry_row, textvariable=var, show="•", bg="#0b1421", fg=FG,
                     insertbackground=FG, relief="flat", highlightthickness=1,
                     highlightbackground=BORDER, highlightcolor=ACCENT,
                     font=font(10), width=34)
    entry.pack(side="left", fill="x", expand=True, ipady=8)
    eye = Button(entry_row, "Показать", None, kind="quiet", size=8, padx=10, pady=5)
    eye.pack(side="left", padx=(8, 0))

    err_label = tk.Label(inner, text=error or "", bg=PANEL, fg=RED, font=font(9),
                         wraplength=430, justify="left")
    err_label.pack(anchor="w", pady=(8, 0))

    buttons = tk.Frame(inner, bg=PANEL)
    buttons.pack(fill="x", pady=(16, 0))

    def close() -> None:
        try:
            win.grab_release()
        except tk.TclError:
            pass
        win.destroy()

    def cancel(_event=None) -> None:
        result["value"] = None
        close()

    def submit(_event=None) -> None:
        value = var.get().strip()
        if not value and not allow_empty:
            err_label.configure(text="Введите пароль лобби.")
            entry.focus_set()
            return
        result["value"] = value
        close()

    def toggle_eye() -> None:
        hidden = entry.cget("show") != ""
        entry.configure(show="" if hidden else "•")
        eye.set_text("Скрыть" if hidden else "Показать")

    eye._command = toggle_eye
    Button(buttons, ok_text, submit, kind="primary", size=9, weight="bold",
           padx=16, pady=6).pack(side="right")
    Button(buttons, "Отмена", cancel, kind="quiet", size=9, padx=14,
           pady=6).pack(side="right", padx=(0, 8))

    win.protocol("WM_DELETE_WINDOW", cancel)
    win.bind("<Escape>", cancel)
    entry.bind("<Return>", submit)
    entry.focus_set()

    win.update_idletasks()
    try:
        px = parent.winfo_rootx() + (parent.winfo_width() - win.winfo_reqwidth()) // 2
        py = parent.winfo_rooty() + (parent.winfo_height() - win.winfo_reqheight()) // 3
    except tk.TclError:
        px = py = 0
    win.geometry(f"+{max(0, px)}+{max(0, py)}")
    win.deiconify()
    win.lift()
    try:
        win.grab_set()
    except tk.TclError:
        pass
    entry.focus_set()
    entry.icursor("end")
    win.wait_window(win)
    return result["value"]
