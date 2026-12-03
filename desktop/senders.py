"""Отправка промпта в ChatGPT и Claude — сама подстраивается под то, что есть на компьютере.

Официального способа передать промпт в десктопные приложения нет, поэтому
питомец пробует способы по очереди и ПРОВЕРЯЕТ результат: выделяет поле ввода,
копирует и сравнивает с промптом. Enter нажимается, только если текст на месте
и впереди окно нужной программы. Сработавший способ запоминается; когда
программа обновится (сменится путь к exe), порядок подбирается заново.

Способы:
  link    — ссылка приложения с готовым текстом (найдена внутри приложений):
            ChatGPT  codex://threads/new?mode=chat&prompt=…
            Claude   claude://claude.ai/new?q=…
  paste   — открыть новый чат приложения и вставить текст через буфер обмена;
  web     — сайт в браузере: chatgpt.com/?q=… или claude.ai/new?q=…;
  (иначе) — текст остаётся в буфере обмена, человек вставляет сам (Ctrl+V).
"""
import ctypes
import json
import os
import re
import threading
import time
import urllib.parse
import winreg
from ctypes import wintypes

AUTO_SEND = os.environ.get('PET_AUTO_SEND', '1') != '0'   # PET_AUTO_SEND=0 — только вставить, не отправлять
MAX_LEN = 8000

TARGETS = [('chatgpt', 'ChatGPT'), ('claude', 'Claude'), ('codex', 'Codex')]

APPS = {
    'chatgpt': dict(
        exes=('chatgpt.exe', 'chatgpt classic.exe'), protocol='codex',
        link='codex://threads/new?mode=chat&prompt={}', new_chat='codex://threads/new?mode=chat',
        web='https://chatgpt.com/?q={}'),
    'codex': dict(
        exes=('chatgpt.exe',), protocol='codex',
        link='codex://threads/new?mode=codex&prompt={}', new_chat='codex://threads/new?mode=codex',
        web=None),
    'claude': dict(
        exes=('claude.exe',), protocol='claude',
        link='claude://claude.ai/new?q={}', new_chat='claude://claude.ai/new',
        web='https://claude.ai/new?q={}'),
}
BROWSERS = ('chrome.exe', 'msedge.exe', 'firefox.exe', 'opera.exe', 'browser.exe', 'brave.exe', 'vivaldi.exe',
            'yandex.exe', 'arc.exe')
DEFAULT_ORDER = ['link', 'paste', 'web']

DATA_DIR = os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'Bezzubik')
STATE = os.path.join(DATA_DIR, 'senders.json')
REMOTE = os.path.join(DATA_DIR, 'remote.json')     # поправки ссылок из update.json (их кладёт updater)
_busy = threading.Lock()

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32
WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
kernel32.GlobalAlloc.restype = wintypes.HGLOBAL
kernel32.GlobalLock.restype = ctypes.c_void_p
kernel32.GlobalLock.argtypes = [wintypes.HGLOBAL]
kernel32.GlobalUnlock.argtypes = [wintypes.HGLOBAL]
user32.GetClipboardData.restype = wintypes.HANDLE
user32.SetClipboardData.argtypes = [wintypes.UINT, wintypes.HANDLE]


class NotSent(Exception):
    """Текст не удалось отправить; в сообщении — что сделать человеку."""


# ---------------------------------------------------------------- окна и процессы
def exe_path(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    h = kernel32.OpenProcess(0x1000, False, pid.value)   # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ''
    try:
        buf = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buf))
        kernel32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size))
        return buf.value
    finally:
        kernel32.CloseHandle(h)


def exe_of(hwnd):
    return os.path.basename(exe_path(hwnd)).lower()


def foreground_exe():
    return exe_of(user32.GetForegroundWindow())


def windows_of(exes):
    found = []

    @WNDENUMPROC
    def cb(h, _):
        if user32.IsWindowVisible(h) and user32.GetWindowTextLengthW(h) and exe_of(h) in exes:
            r = wintypes.RECT()
            user32.GetWindowRect(h, ctypes.byref(r))
            found.append(((r.right - r.left) * (r.bottom - r.top), h))
        return True
    user32.EnumWindows(cb, 0)
    return [h for _, h in sorted(found, reverse=True)]


def bring_forward(exes):
    for h in windows_of(exes)[:1]:
        if user32.IsIconic(h):
            user32.ShowWindow(h, 9)          # SW_RESTORE
        user32.SetForegroundWindow(h)


def wait_foreground(exes, timeout, nudge=True):
    deadline = time.monotonic() + timeout
    nudged = False
    while time.monotonic() < deadline:
        if foreground_exe() in exes:
            return True
        if nudge and not nudged and time.monotonic() > deadline - timeout * 0.6:
            bring_forward(exes)
            nudged = True
        time.sleep(0.1)
    return False


def protocol_installed(name):
    try:
        winreg.CloseKey(winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, name))
        return True
    except OSError:
        return False


def app_version(app):
    """Путь к exe работающего приложения: в нём номер версии, по нему видно обновление."""
    for h in windows_of(app['exes'])[:1]:
        return exe_path(h)
    return ''


def open_url(url):
    user32.AllowSetForegroundWindow(-1)      # ASFW_ANY: пусть открывшееся окно выйдет вперёд
    os.startfile(url)


# ---------------------------------------------------------------- буфер обмена и клавиши
CF_UNICODETEXT = 13


def _open_clipboard():
    for _ in range(20):
        if user32.OpenClipboard(None):
            return True
        time.sleep(0.03)
    return False


def get_clipboard():
    if not _open_clipboard():
        return None
    try:
        h = user32.GetClipboardData(CF_UNICODETEXT)
        if not h:
            return None
        p = kernel32.GlobalLock(h)
        try:
            return ctypes.wstring_at(p) if p else None
        finally:
            kernel32.GlobalUnlock(h)
    finally:
        user32.CloseClipboard()


def set_clipboard(text):
    data = ctypes.create_unicode_buffer(text)
    size = ctypes.sizeof(data)
    if not _open_clipboard():
        raise NotSent('буфер обмена занят другой программой')
    try:
        user32.EmptyClipboard()
        h = kernel32.GlobalAlloc(0x0002, size)    # GMEM_MOVEABLE
        p = kernel32.GlobalLock(h)
        ctypes.memmove(p, data, size)
        kernel32.GlobalUnlock(h)
        user32.SetClipboardData(CF_UNICODETEXT, h)
    finally:
        user32.CloseClipboard()


KEYUP, EXTENDED = 0x0002, 0x0001
VK = {'ctrl': 0x11, 'shift': 0x10, 'alt': 0x12, 'enter': 0x0D, 'end': 0x23, 'a': 0x41, 'c': 0x43, 'v': 0x56}
EXT = {'end'}                                     # клавиши серого блока, не цифровой клавиатуры


def release_modifiers():
    """Отпустить Shift/Ctrl/Alt, если человек их ещё держит, — иначе Enter станет Shift+Enter."""
    for k in ('shift', 'ctrl', 'alt'):
        if user32.GetAsyncKeyState(VK[k]) & 0x8000:
            user32.keybd_event(VK[k], 0, KEYUP, 0)


def keys(*combo):
    """keys('ctrl', 'a') — нажать сочетание и отпустить в обратном порядке."""
    for k in combo:
        user32.keybd_event(VK[k], 0, EXTENDED if k in EXT else 0, 0)
    for k in reversed(combo):
        user32.keybd_event(VK[k], 0, KEYUP | (EXTENDED if k in EXT else 0), 0)
    time.sleep(0.05)


def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def composer_has(prompt, exes, tries=4):
    """Проверить, что в поле ввода впереди стоящего окна ровно наш текст."""
    release_modifiers()
    for _ in range(tries):
        if foreground_exe() not in exes:
            return False
        set_clipboard('⁣')                 # метка: если копирование не сработает, увидим её
        keys('ctrl', 'a')
        keys('ctrl', 'c')
        time.sleep(0.15)
        if norm(get_clipboard()) == norm(prompt):
            keys('ctrl', 'end')                 # снять выделение, курсор в конец
            return True
        time.sleep(0.7)                        # чат мог ещё открываться
    return False


def submit(exes):
    if foreground_exe() not in exes:
        return False
    release_modifiers()
    keys('enter')
    return True


# ---------------------------------------------------------------- способы
def try_link(app, prompt, browsers):
    if not protocol_installed(app['protocol']):
        return False
    open_url(app['link'].format(urllib.parse.quote(prompt, safe='')))
    if not wait_foreground(app['exes'], 8):
        return False
    time.sleep(1.0)
    return composer_has(prompt, app['exes'])


def try_paste(app, prompt, browsers):
    if not protocol_installed(app['protocol']):
        return False
    open_url(app['new_chat'])
    if not wait_foreground(app['exes'], 8):
        return False
    time.sleep(1.2)
    set_clipboard(prompt)
    keys('ctrl', 'a')
    keys('ctrl', 'v')
    time.sleep(0.3)
    return composer_has(prompt, app['exes'])


def try_web(app, prompt, browsers):
    if not app['web']:
        return False
    open_url(app['web'].format(urllib.parse.quote(prompt, safe='')))
    if not wait_foreground(browsers, 10, nudge=False):
        return False
    time.sleep(3.0)                            # сайт грузится дольше приложения
    return composer_has(prompt, browsers, tries=6)


METHODS = {'link': try_link, 'paste': try_paste, 'web': try_web}


# ---------------------------------------------------------------- память о том, что сработало
def load_state():
    try:
        with open(STATE, encoding='utf-8') as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return {}


def save_state(state):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    with open(STATE, 'w', encoding='utf-8') as fh:
        json.dump(state, fh, ensure_ascii=False, indent=2)


def apps():
    """APPS с поправками из update.json: если приложение сменит ссылки, их чинят без нового exe."""
    try:
        with open(REMOTE, encoding='utf-8') as fh:
            remote = json.load(fh).get('apps', {})
    except (OSError, ValueError, AttributeError):
        remote = {}
    out = {}
    for key, app in APPS.items():
        fix = remote.get(key) if isinstance(remote, dict) else None
        allowed = {k: v for k, v in (fix or {}).items() if k in ('link', 'new_chat', 'web') and
                   (v is None or isinstance(v, str))}
        if isinstance((fix or {}).get('exes'), list):
            allowed['exes'] = tuple(str(e).lower() for e in fix['exes'])
        out[key] = {**app, **allowed}
    return out


def remember(state, target, ok, method=None, error=None):
    state.setdefault('results', {})[target] = {
        'ok': ok, 'method': method, 'error': error, 'time': time.time()}
    save_state(state)


def forget_methods():
    """«Сбросить и попробовать заново»: забыть, какой способ срабатывал."""
    state = load_state()
    for key in list(state):
        if key != 'results':
            state.pop(key)
    save_state(state)


def order_for(target, app, state):
    rec = state.get(target) or {}
    order = list(DEFAULT_ORDER)
    if rec.get('version') == app_version(app) and rec.get('method') in order:
        order.remove(rec['method'])
        order.insert(0, rec['method'])         # то, что сработало в прошлый раз, — первым
    return order


# ---------------------------------------------------------------- главное
def send(target, prompt, auto_send=None):
    """Доставить промпт. Возвращает способ ('link' / 'paste' / 'web').
    Если ничего не вышло — NotSent; текст при этом лежит в буфере обмена."""
    all_apps = apps()
    if target not in all_apps:
        raise ValueError(f'неизвестно куда: {target}')
    if len(prompt) > MAX_LEN:
        raise NotSent(f'вопрос слишком длинный (больше {MAX_LEN} символов)')
    if not _busy.acquire(blocking=False):
        raise NotSent('я ещё несу прошлый вопрос, секунду')
    try:
        return _send(target, all_apps[target], prompt, AUTO_SEND if auto_send is None else auto_send)
    finally:
        _busy.release()


def _send(target, app, prompt, auto_send):
    saved_clip = get_clipboard()
    state = load_state()
    done = None
    try:
        for method in order_for(target, app, state):
            try:
                if METHODS[method](app, prompt, BROWSERS):
                    done = method
                    break
            except NotSent:
                raise
            except Exception:   # noqa: BLE001 — сломался один способ, пробуем следующий
                continue
        if not done:
            set_clipboard(prompt)
            raise NotSent('не получилось сам — текст в буфере, вставь его Ctrl+V')
        exes = BROWSERS if done == 'web' else app['exes']
        if auto_send and not submit(exes):
            raise NotSent('текст вставлен, нажми Enter')
        state[target] = {'method': done, 'version': app_version(app) if done != 'web' else ''}
        remember(state, target, True, done)
        return done
    except NotSent as ex:
        remember(state, target, False, done, str(ex))
        raise
    finally:
        if done and saved_clip is not None:
            try:
                set_clipboard(saved_clip)       # вернуть человеку его буфер обмена
            except NotSent:
                pass
