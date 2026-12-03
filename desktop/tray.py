"""Значок Беззубика у часов (в области уведомлений Windows).

Левый клик — спрятать или показать дракона, правый — его меню. Работает в своём
потоке со своим невидимым окном; события отдаёт питомцу через очередь.
Если Проводник перезапустится, значок вернётся сам (сообщение TaskbarCreated).
"""
import ctypes
import os
import sys
import threading
import time
import winreg
from ctypes import wintypes

user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32

WM_TRAY = 0x8000 + 1          # WM_APP + 1
WM_LBUTTONUP, WM_RBUTTONUP, WM_CLOSE, WM_DESTROY = 0x202, 0x205, 0x10, 0x2
NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.HWND,
                                   wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
user32.LoadImageW.restype = wintypes.HANDLE
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class WNDCLASSW(ctypes.Structure):
    _fields_ = [('style', wintypes.UINT), ('lpfnWndProc', WNDPROC), ('cbClsExtra', ctypes.c_int),
                ('cbWndExtra', ctypes.c_int), ('hInstance', wintypes.HINSTANCE), ('hIcon', wintypes.HICON),
                ('hCursor', wintypes.HANDLE), ('hbrBackground', wintypes.HBRUSH),
                ('lpszMenuName', wintypes.LPCWSTR), ('lpszClassName', wintypes.LPCWSTR)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('hWnd', wintypes.HWND), ('uID', wintypes.UINT),
                ('uFlags', wintypes.UINT), ('uCallbackMessage', wintypes.UINT), ('hIcon', wintypes.HICON),
                ('szTip', wintypes.WCHAR * 128), ('dwState', wintypes.DWORD), ('dwStateMask', wintypes.DWORD),
                ('szInfo', wintypes.WCHAR * 256), ('uVersion', wintypes.UINT),
                ('szInfoTitle', wintypes.WCHAR * 64), ('dwInfoFlags', wintypes.DWORD),
                ('guidItem', ctypes.c_byte * 16), ('hBalloonIcon', wintypes.HICON)]


def make_icon(frame_image, path):
    """Сохранить значок из кадра питомца (PIL.Image RGBA)."""
    img = frame_image.copy()
    box = img.getbbox()
    if box:                                         # обрезать пустые поля и сделать квадрат
        img = img.crop(box)
        side = max(img.size)
        from PIL import Image
        sq = Image.new('RGBA', (side, side), (0, 0, 0, 0))
        sq.paste(img, ((side - img.width) // 2, (side - img.height) // 2))
        img = sq
    # светлый контур: тёмный дракон иначе теряется на тёмной панели задач
    from PIL import Image, ImageFilter
    big = img.resize((256, 256), Image.LANCZOS)
    alpha = big.getchannel('A').point(lambda v: 255 if v > 90 else 0)
    halo = alpha.filter(ImageFilter.MaxFilter(17)).filter(ImageFilter.GaussianBlur(2))
    base = Image.new('RGBA', big.size, (237, 227, 211, 0))
    base.putalpha(halo)
    base.alpha_composite(big)
    img = base
    os.makedirs(os.path.dirname(path), exist_ok=True)
    img.save(path, format='ICO', sizes=[(16, 16), (20, 20), (24, 24), (32, 32), (48, 48), (64, 64)])


class Tray:
    def __init__(self, icon_path, tip, on_event):
        self.icon_path, self.tip, self.on_event = icon_path, tip, on_event
        self.hwnd = None
        self.ok = None
        self.ready = threading.Event()
        threading.Thread(target=self._run, daemon=True).start()
        self.ready.wait(3)

    def _data(self, flags):
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(nid)
        nid.hWnd, nid.uID, nid.uFlags = self.hwnd, 1, flags
        nid.uCallbackMessage = WM_TRAY
        nid.hIcon = self.hicon
        nid.szTip = self.tip[:127]
        return nid

    def _add(self):
        self.ok = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(self._data(NIF_MESSAGE | NIF_ICON | NIF_TIP))))
        return self.ok

    def _run(self):
        hinst = kernel32.GetModuleHandleW(None)
        taskbar_created = user32.RegisterWindowMessageW('TaskbarCreated')

        def proc(hwnd, msg, wp, lp):
            if msg == WM_TRAY:
                if lp == WM_LBUTTONUP:
                    self.on_event('left', None)
                elif lp == WM_RBUTTONUP:
                    pt = wintypes.POINT()
                    user32.GetCursorPos(ctypes.byref(pt))
                    self.on_event('right', (pt.x, pt.y))
                return 0
            if msg == taskbar_created:                # Проводник перезапустили — вернуть значок
                self._add()
                return 0
            if msg == WM_CLOSE:
                shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._data(0)))
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wp, lp)
        self._proc = WNDPROC(proc)                   # держать ссылку, иначе сборщик мусора уронит окно
        wc = WNDCLASSW()
        wc.lpfnWndProc = self._proc
        wc.hInstance = hinst
        wc.lpszClassName = 'BezzubikTray'
        user32.RegisterClassW(ctypes.byref(wc))
        self.hwnd = user32.CreateWindowExW(0, 'BezzubikTray', 'Беззубик', 0, 0, 0, 0, 0, None, None, hinst, None)
        self.hicon = user32.LoadImageW(None, self.icon_path, 1, 0, 0, 0x10 | 0x40)   # IMAGE_ICON, файл, станд. размер
        self._add()
        self.ready.set()
        if self.ok:
            threading.Thread(target=promote, args=(sys.executable,), daemon=True).start()
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(msg))
            user32.DispatchMessageW(ctypes.byref(msg))

    def set_tip(self, tip):
        self.tip = tip
        if self.hwnd and self.ok:
            shell32.Shell_NotifyIconW(NIM_MODIFY, ctypes.byref(self._data(NIF_TIP)))

    def remove(self):
        if self.hwnd:
            user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)


def promote(exe, wait=4):
    """Windows 11 прячет новые значки под стрелку «^». Один раз вынести наш на панель задач.
    Если человек потом сам спрячет значок — его выбор не трогаем (IsPromoted уже будет записан)."""
    time.sleep(wait)
    root = r'Control Panel\NotifyIconSettings'
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, root) as base:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(base, i)
                except OSError:
                    break
                i += 1
                try:
                    with winreg.OpenKey(base, sub, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE) as k:
                        path = winreg.QueryValueEx(k, 'ExecutablePath')[0]
                        if os.path.normcase(os.path.abspath(path)) != os.path.normcase(os.path.abspath(exe)):
                            continue
                        try:
                            winreg.QueryValueEx(k, 'IsPromoted')
                        except FileNotFoundError:
                            winreg.SetValueEx(k, 'IsPromoted', 0, winreg.REG_DWORD, 1)
                except OSError:
                    continue
    except OSError:
        pass
