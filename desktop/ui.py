"""Уютный стиль окошек Беззубика: овёс, лён, седельная кожа и уголёк.

Tk не умеет скруглять и сглаживать, поэтому:
  * углы окон скругляет сама Windows 11 (DWM), она же рисует тонкую рамку;
  * скруглённые карточки, кнопки и метки — картинки, нарисованные Pillow со
    сглаживанием поверх известного цвета фона, так что края мягкие.
"""
import ctypes
import tkinter as tk
import tkinter.font as tkfont

from PIL import Image, ImageDraw, ImageTk

# ---- палитра: логово дракона вечером
OAT = '#ede3d3'          # фон окошек
LINEN = '#f7f0e5'        # карточки и поле ввода
LINEN_HOVER = '#fbf7f0'
TRACK = '#e0d3bf'        # дорожка переключателя
SEAM = '#d6c6af'         # тонкие рамки
BARK = '#3b2a20'         # основной текст
WALNUT = '#7a6553'       # второстепенный текст
COCOA = '#5a4636'        # текст подлиннее: описания, ответы
SADDLE = '#6b4a33'       # акцент: выбранное и главная кнопка
SADDLE_HOVER = '#7d583e'
EMBER = '#d9a24e'        # только то, что ждёт внимания: значок ответов, фокус
ON_SADDLE = '#f7f0e5'
STATUS = {'ok': '#6f8a4e', 'warn': '#b7832f', 'bad': '#a0523f'}
SOURCE = {'chatgpt': '#8a9a78', 'claude': '#a0705e', 'codex': '#7a8296', 'claude-code': '#8c6a4c'}
FAMILY = 'Candara'

_cache = {}
_families = None


def font(size=11, weight='normal'):
    global _families
    if _families is None:
        _families = set(tkfont.families())
    fam = FAMILY if FAMILY in _families else 'Segoe UI'
    return (fam, size, weight)


def measure(text, fnt):
    key = ('font', fnt)
    if key not in _cache:
        _cache[key] = tkfont.Font(family=fnt[0], size=fnt[1], weight=fnt[2] if len(fnt) > 2 else 'normal')
    return _cache[key].measure(text)


def rounded(w, h, r, fill, bg, outline=None, width=1, ss=4):
    """Скруглённый прямоугольник со сглаженными краями поверх цвета bg."""
    key = ('rr', w, h, r, fill, bg, outline, width)
    img = _cache.get(key)
    if img is None:
        im = Image.new('RGB', (w * ss, h * ss), bg)
        ImageDraw.Draw(im).rounded_rectangle([0, 0, w * ss - 1, h * ss - 1], r * ss, fill=fill,
                                             outline=outline, width=width * ss if outline else 0)
        img = _cache[key] = ImageTk.PhotoImage(im.resize((w, h), Image.LANCZOS))
    return img


def circle(d, fill, ring, key, ss=6, ring_w=1.6):
    """Кружок для окна с прозрачным цветом key: край сглажен к key."""
    k = ('c', d, fill, ring, key)
    img = _cache.get(k)
    if img is None:
        im = Image.new('RGB', (d * ss, d * ss), key)
        dr = ImageDraw.Draw(im)
        dr.ellipse([0, 0, d * ss - 1, d * ss - 1], fill=ring)
        b = round(ring_w * ss)
        dr.ellipse([b, b, d * ss - 1 - b, d * ss - 1 - b], fill=fill)
        img = _cache[k] = ImageTk.PhotoImage(im.resize((d, d), Image.LANCZOS))
    return img


def style_window(win, border=SEAM, caption=None):
    """Скруглённые углы и цветная тонкая рамка (Windows 11; на Windows 10 просто без них)."""
    try:
        win.update_idletasks()
        hwnd = int(win.frame(), 16)
        dwm = ctypes.windll.dwmapi
        pref = ctypes.c_int(2)                                  # DWMWCP_ROUND
        dwm.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(pref), 4)
        r, g, b = (int(border[i:i + 2], 16) for i in (1, 3, 5))
        color = ctypes.c_uint(r | g << 8 | b << 16)
        dwm.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(color), 4)   # DWMWA_BORDER_COLOR
        if caption:                                              # заголовок обычного окна в тон
            for attr, col in ((35, caption), (36, BARK)):        # DWMWA_CAPTION_COLOR, DWMWA_TEXT_COLOR
                r, g, b = (int(col[i:i + 2], 16) for i in (1, 3, 5))
                c = ctypes.c_uint(r | g << 8 | b << 16)
                dwm.DwmSetWindowAttribute(hwnd, attr, ctypes.byref(c), 4)
    except (OSError, ValueError, AttributeError, tk.TclError):
        pass


def recolor(widget, old, new):
    """Перекрасить фон виджета и потомков, у которых он был old (для наведения)."""
    try:
        if widget.cget('bg') == old:
            widget.config(bg=new)
    except tk.TclError:
        pass
    for c in widget.winfo_children():
        recolor(c, old, new)


def descendants(widget):
    out = [widget]
    for c in widget.winfo_children():
        out += descendants(c)
    return out


class Card(tk.Canvas):
    """Скруглённая карточка: содержимое кладётся в .inner, потом вызывается layout()."""

    def __init__(self, parent, outer, fill, radius=12, pad=(12, 10), outline=None, hover=None, cursor=''):
        super().__init__(parent, bg=outer, highlightthickness=0, bd=0, cursor=cursor)
        self.outer, self.fill, self.radius, self.pad, self.outline = outer, fill, radius, pad, outline
        self.base, self.hover_fill = fill, hover
        self.inner = tk.Frame(self, bg=fill, cursor=cursor)
        self.create_window(pad[0], pad[1], window=self.inner, anchor='nw', tags='inner')
        self.bg_item = self.create_image(0, 0, anchor='nw')
        self.tag_lower(self.bg_item)
        self.min_width = 0

    def layout(self, width=None):
        if width:
            self.min_width = width
        self.inner.update_idletasks()
        w = max(self.inner.winfo_reqwidth() + 2 * self.pad[0], self.min_width)
        self.itemconfig('inner', width=w - 2 * self.pad[0])
        self.inner.update_idletasks()
        h = self.inner.winfo_reqheight() + 2 * self.pad[1]
        self.config(width=w, height=h)
        self.w, self.h = w, h
        self.paint()

    def paint(self):
        self.itemconfig(self.bg_item, image=rounded(self.w, self.h, self.radius, self.fill, self.outer,
                                                    self.outline))

    def set_outline(self, outline):
        self.outline = outline
        self.paint()

    def set_fill(self, fill):
        if fill == self.fill:
            return
        recolor(self.inner, self.fill, fill)
        self.fill = fill
        self.paint()

    def enable_hover(self):
        if not self.hover_fill:
            return

        def leave(_e):
            x, y = self.winfo_pointerxy()
            inside = self.winfo_containing(x, y)
            if inside is None or inside not in descendants(self):
                self.set_fill(self.base)
        for wdg in descendants(self):
            wdg.bind('<Enter>', lambda e: self.set_fill(self.hover_fill), add='+')
            wdg.bind('<Leave>', leave, add='+')


def pill(parent, text, fill, fg, outer, fnt=None, padx=12, h=28, cursor='hand2'):
    """Кнопка-«таблетка»: текст поверх сглаженной скруглённой подложки."""
    fnt = fnt or font(11, 'bold')
    w = measure(text, fnt) + 2 * padx
    lbl = tk.Label(parent, text=text, image=rounded(w, h, h // 2, fill, outer), compound='center', fg=fg,
                   bg=outer, font=fnt, bd=0, cursor=cursor, activebackground=outer)
    lbl.pill = (w, h, outer)
    return lbl


def repaint_pill(lbl, fill, fg):
    w, h, outer = lbl.pill
    lbl.config(image=rounded(w, h, h // 2, fill, outer), fg=fg)


def link(parent, text, bg, fg=WALNUT, hover=BARK, fnt=None):
    lbl = tk.Label(parent, text=text, bg=bg, fg=fg, font=fnt or font(11), cursor='hand2', bd=0)
    lbl.bind('<Enter>', lambda e: lbl.config(fg=hover))
    lbl.bind('<Leave>', lambda e: lbl.config(fg=fg))
    return lbl


def ask(root, title, text, yes='Да', no='Нет', width=380):
    """Вопрос в уютном окошке посреди экрана. Возвращает True/False (None-кнопка no=None — просто «понятно»).
    Ждёт ответа, но питомец при этом продолжает жить: это вложенный цикл событий Tk."""
    w = tk.Toplevel(root)
    w.overrideredirect(True)
    w.attributes('-topmost', True)
    w.config(bg=OAT)
    result = {'v': False}
    box = tk.Frame(w, bg=OAT, padx=22, pady=18)
    box.pack()
    tk.Label(box, text=title, bg=OAT, fg=BARK, font=font(15, 'bold'), anchor='w').pack(fill='x')
    tk.Label(box, text=text, bg=OAT, fg=COCOA, font=font(11), wraplength=width, justify='left',
             anchor='w').pack(fill='x', pady=(8, 16))
    bar = tk.Frame(box, bg=OAT)
    bar.pack(fill='x')

    def done(v):
        result['v'] = v
        w.destroy()
    btn = pill(bar, yes, SADDLE, ON_SADDLE, OAT, h=32, padx=18)
    btn.pack(side='right')
    btn.bind('<Button-1>', lambda e: done(True))
    btn.bind('<Enter>', lambda e: repaint_pill(btn, SADDLE_HOVER, ON_SADDLE))
    btn.bind('<Leave>', lambda e: repaint_pill(btn, SADDLE, ON_SADDLE))
    if no:
        n = link(bar, no, OAT, fnt=font(11))
        n.pack(side='right', padx=(0, 16))
        n.bind('<Button-1>', lambda e: done(False), add='+')
    w.bind('<Return>', lambda e: done(True))
    w.bind('<Escape>', lambda e: done(False))
    w.update_idletasks()
    sw, sh = w.winfo_screenwidth(), w.winfo_screenheight()
    w.geometry(f'+{(sw - w.winfo_reqwidth()) // 2}+{(sh - w.winfo_reqheight()) // 2 - 60}')
    style_window(w)
    w.deiconify()
    w.lift()
    w.focus_force()
    root.wait_window(w)
    return result['v']
