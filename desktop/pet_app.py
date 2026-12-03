"""Беззубик на рабочем столе.

Живёт поверх окон там, куда его поставили, и гуляет рядом. ChatGPT и Claude
ему не нужны, чтобы жить, — только чтобы носить туда вопросы.

  * клик по питомцу или Ctrl+Alt+D — окошко вопроса: Enter относит его
    в ChatGPT, Claude или Codex (Tab переключает, куда);
  * перетащи мышью куда угодно — там и будет его «дом»;
  * правая кнопка — меню (в т.ч. «Проверить себя» и обновления);
  * хуки Claude Code и Codex показывают, чем занят агент.

Запуск без консоли:  pythonw desktop/pet_app.py
"""
import ctypes
import json
import logging
import logging.handlers
import math
import os
import queue
import random
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import urllib.request
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from tkinter import messagebox

from PIL import Image, ImageTk

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import behaviors  # noqa: E402
import chatgpt_watch  # noqa: E402
import doctor  # noqa: E402
import hook  # noqa: E402
import install  # noqa: E402
import notify  # noqa: E402
import senders  # noqa: E402
import tray  # noqa: E402
import ui  # noqa: E402
import updater  # noqa: E402
from version import VERSION  # noqa: E402

FROZEN = getattr(sys, 'frozen', False)        # собран в Bezzubik.exe: спрайты лежат внутри
ROOT = os.path.dirname(HERE)
OUT = os.path.join(sys._MEIPASS, 'assets') if FROZEN else os.path.join(ROOT, 'sprite_env', 'out')
DATA = senders.DATA_DIR
CONFIG = os.path.join(DATA, 'config.json')
LOG = os.path.join(DATA, 'log.txt')
INSTALL_DIR = os.path.join(os.environ.get('LOCALAPPDATA', os.path.expanduser('~')), 'Programs', 'Bezzubik')

PORT = 47823            # сюда шлют события хуки
SCALE = 0.96            # размер по умолчанию относительно кадра 256 px
SIZES = [('Маленький', 0.6), ('Средний', 0.8), ('Обычный', 0.96), ('Большой', 1.2), ('Огромный', 1.5)]
MIN_SCALE, MAX_SCALE = 0.4, 2.0
KEY = '#ff00fe'         # цвет-«дырка» прозрачного окна (в спрайте его нет)
HOTKEYS = [('ctrl+alt', 'D', 'hotkey'), ('ctrl+alt', 'B', 'toggle')]   # спросить; спрятать/показать
WALK_SPEED, FLY_SPEED = 150, 340     # px/с
WANDER = 280                         # как далеко от дома гуляет, px
LONG_STATES = {'thinking': 120, 'working': 120, 'waiting': 30 * 60}   # сколько держать без новых событий, с
SOURCE_NAMES = {'claude': 'Claude', 'codex': 'Codex', 'chatgpt': 'ChatGPT'}
UPDATE_EVERY = 6 * 3600

user32 = ctypes.windll.user32
log = logging.getLogger('bezzubik')


def setup_log():
    os.makedirs(DATA, exist_ok=True)
    h = logging.handlers.RotatingFileHandler(LOG, maxBytes=512 * 1024, backupCount=1, encoding='utf-8')
    h.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
    log.addHandler(h)
    log.setLevel(logging.INFO)
    sys.excepthook = lambda t, v, tb: log.error('необработанная ошибка', exc_info=(t, v, tb))
    threading.excepthook = lambda a: log.error('ошибка в потоке', exc_info=(a.exc_type, a.exc_value,
                                                                           a.exc_traceback))


def load_config():
    try:
        with open(CONFIG, encoding='utf-8') as fh:
            cfg = json.load(fh)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg):
    os.makedirs(DATA, exist_ok=True)
    tmp = CONFIG + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as fh:
        json.dump(cfg, fh, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG)


def ensure_built():
    if not FROZEN and not os.path.exists(os.path.join(OUT, 'manifest.json')):
        subprocess.run([sys.executable, os.path.join(ROOT, 'sprite_env', 'build.py')], check=True)


# ---------------------------------------------------------------- мониторы
class MONITORINFO(ctypes.Structure):
    _fields_ = [('cbSize', wintypes.DWORD), ('rcMonitor', wintypes.RECT), ('rcWork', wintypes.RECT),
                ('dwFlags', wintypes.DWORD)]


user32.MonitorFromPoint.restype = wintypes.HMONITOR
user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
user32.MonitorFromWindow.restype = wintypes.HMONITOR


def monitor_info(hmon):
    mi = MONITORINFO()
    mi.cbSize = ctypes.sizeof(mi)
    user32.GetMonitorInfoW(hmon, ctypes.byref(mi))
    w, m = mi.rcWork, mi.rcMonitor
    return (w.left, w.top, w.right, w.bottom), (m.left, m.top, m.right, m.bottom)


def work_area_at(x, y):
    """Рабочая область (без панели задач) монитора, ближайшего к точке."""
    return monitor_info(user32.MonitorFromPoint(wintypes.POINT(int(x), int(y)), 2))[0]   # DEFAULTTONEAREST


def foreground_fullscreen(own_hwnds):
    """Впереди окно во весь экран (игра, видео, презентация)? Рабочий стол не считается."""
    h = user32.GetForegroundWindow()
    if not h or h in own_hwnds:
        return False
    cls = ctypes.create_unicode_buffer(64)
    user32.GetClassNameW(h, cls, 64)
    if cls.value in ('Progman', 'WorkerW', 'Shell_TrayWnd', 'Shell_SecondaryTrayWnd'):
        return False
    r = wintypes.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    _, mon = monitor_info(user32.MonitorFromWindow(h, 2))
    return (r.left, r.top, r.right, r.bottom) == mon


# ---------------------------------------------------------------- события от хуков
class Handler(BaseHTTPRequestHandler):
    inbox = None
    notes = None
    snapshot = {}

    def do_POST(self):
        try:
            n = min(int(self.headers.get('Content-Length', 0)), 1 << 20)
            raw = self.rfile.read(n)
            msg = json.loads(raw.decode('utf-8') or '{}') if raw else {}
            if not isinstance(msg, dict):
                raise ValueError
        except (ValueError, UnicodeDecodeError):
            return self.send_error(400)
        if self.path == '/state':                       # готовое состояние (hook.py, свои скрипты)
            self.inbox.put(('state', msg))
        elif self.path.startswith('/hook/'):            # сырое событие агента от curl-хука
            source = self.path[6:]
            state = hook.state_for(msg)
            if state:
                self.inbox.put(('state', {'state': state, 'source': source}))
            if self.notes:
                try:
                    self.notes.from_hook(source, msg)     # конец хода агента — «ответ готов»
                except Exception:   # noqa: BLE001
                    log.exception('уведомление из хука')
        elif self.path == '/quit':                      # новая версия просит уступить место
            self.inbox.put(('quit', None))
        elif self.path == '/perform':                   # разыграть сценку (для проверки и своих скриптов)
            self.inbox.put(('perform', msg.get('name')))
        elif self.path == '/show':                      # запустили ещё раз — помахать и показаться
            self.inbox.put(('show', None))
        else:
            return self.send_error(404)
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if self.path == '/ping':
            body = b'bezzubik'
        elif self.path == '/debug':
            body = json.dumps(self.snapshot, ensure_ascii=False).encode()   # снимок, без обращения к окнам
        else:
            return self.send_error(404)
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    allow_reuse_address = False      # на Windows это SO_REUSEADDR: второй питомец занял бы тот же порт
    daemon_threads = True

    def server_bind(self):
        if hasattr(socket, 'SO_EXCLUSIVEADDRUSE'):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def local(path, body=b'{}', timeout=1.0):
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}{path}', body if body is not None else None)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ---------------------------------------------------------------- глобальная горячая клавиша
def start_hotkey(inbox):
    mods = {'alt': 1, 'ctrl': 2, 'shift': 4, 'win': 8}

    def run():
        kinds = {}
        for n, (m, key, kind) in enumerate(HOTKEYS, 1):
            mask = sum(mods[x] for x in m.split('+')) | 0x4000    # MOD_NOREPEAT
            if user32.RegisterHotKey(None, n, mask, ord(key)):
                kinds[n] = kind
        inbox.put(('hotkey_ok', 1 in kinds))
        if not kinds:
            return
        msg = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            if msg.message == 0x0312 and msg.wParam in kinds:    # WM_HOTKEY
                inbox.put((kinds[msg.wParam], None))
    threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- питомец
class Pet:
    def __init__(self, server):
        ensure_built()
        with open(os.path.join(OUT, 'manifest.json'), encoding='utf-8') as fh:
            self.m = json.load(fh)
        self.inbox = queue.Queue()
        self.cfg = load_config()
        self.quitting = False
        self.hotkey_ok = None
        self.update_info = {}

        self.root = tk.Tk()
        self.root.withdraw()
        self.root.report_callback_exception = lambda t, v, tb: log.error('ошибка в окне', exc_info=(t, v, tb))
        sc = self.cfg.get('scale')
        self.scale = sc if isinstance(sc, (int, float)) and MIN_SCALE <= sc <= MAX_SCALE else SCALE
        self.size = round(self.m['frameWidth'] * self.scale)
        self.foot = round(self.m['anchor'][1] * self.scale)      # линия лап внутри окна
        self.frames = self.load_frames()
        self.resize_job = None

        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.attributes('-topmost', True)
        self.win.attributes('-transparentcolor', KEY)
        self.win.config(bg=KEY)
        self.cv = tk.Canvas(self.win, width=self.size, height=self.size, bg=KEY,
                            highlightthickness=0, cursor='hand2')
        self.cv.pack()
        self.img = self.cv.create_image(0, 0, anchor='nw')

        self.home = self.load_home()
        self.x, self.y = self.home
        self.wa = work_area_at(self.x + self.size / 2, self.y + self.foot)
        self.anim, self.t0, self.queue, self.target = 'idle', time.monotonic(), [], None
        self.script = []                 # оставшиеся шаги текущей сценки
        self.loop_until = None           # до какого времени крутить зацикленную анимацию сценки
        self.gaze = None                 # (направления, секунд на каждое, начало) — «оглядывается»
        self.repertoire = behaviors.Repertoire(set(self.m['animations']), senders.REMOTE)
        self.ai_state = self.ai_source = None
        self.ai_until = 0
        self.auto = self.cfg.get('auto', True)
        self.next_auto = time.monotonic() + 5
        self.pointer = (0, 0, 0.0)
        self.drag = None
        self.hidden = False
        self.user_hidden = False         # спрятал сам (меню, значок у часов, Ctrl+Alt+B)
        self.last_wa_check = self.last_fs_check = 0.0

        self.bubble = Bubble(self.root)
        self.prompt = PromptBox(self)
        self.notes = notify.Notifications(lambda item: self.inbox.put(('note', item)))
        self.badge = Badge(self)
        self.panel = NotesPanel(self)
        self.note = CornerNote(self)
        self.doctor = doctor.DoctorWindow(self)
        self.menu = self.build_menu()

        self.cv.bind('<ButtonPress-1>', self.on_press)
        self.cv.bind('<B1-Motion>', self.on_motion)
        self.cv.bind('<ButtonRelease-1>', self.on_release)
        self.cv.bind('<Button-3>', self.on_menu)
        self.cv.bind('<MouseWheel>', self.on_wheel)     # колёсико над питомцем — размер

        Handler.inbox = self.inbox
        threading.Thread(target=server.serve_forever, daemon=True).start()
        start_hotkey(self.inbox)
        threading.Thread(target=self.update_loop, daemon=True).start()
        Handler.notes = self.notes
        threading.Thread(target=self.notes.run, args=(lambda: self.quitting,), daemon=True).start()
        self.watch = chatgpt_watch.Watch(self.notes.from_watch)      # ChatGPT сам не сообщает о готовом ответе
        threading.Thread(target=self.watch.run, args=(lambda: self.quitting,), daemon=True).start()
        self.tray = self.start_tray()
        self.badge.refresh()
        self.heal()
        self.play('wave', then=['idle'])
        self.tick()
        self.root.after(1500, self.first_run)
        log.info('запущен %s, дом %s, окно %s', VERSION, self.home, self.size)

    def start_tray(self):
        try:
            icon = os.path.join(DATA, 'tray2.ico')
            if not os.path.exists(icon):
                a = self.m['animations']['idle']
                fw, fh = self.m['frameWidth'], self.m['frameHeight']
                atlas = Image.open(os.path.join(OUT, self.m['atlas'])).convert('RGBA')
                tray.make_icon(atlas.crop((0, a['row'] * fh, fw, (a['row'] + 1) * fh)), icon)
            t = tray.Tray(icon, 'Беззубик', lambda what, pos: self.inbox.put(('tray', (what, pos))))
            if not t.ok:
                log.warning('значок у часов не появился')
            return t
        except Exception:   # noqa: BLE001 — без значка питомец всё равно работает
            log.exception('значок у часов')
            return None

    # ---- дом: где стоит и вокруг чего гуляет
    def default_home(self):
        wa = work_area_at(0, 0)
        return ((wa[0] + wa[2] - self.size) / 2, wa[3] - self.foot)

    def clamp(self, x, y):
        """Держать питомца в рабочей области монитора, на котором он стоит."""
        wa = work_area_at(x + self.size / 2, y + self.foot)
        x = max(wa[0] - self.size * 0.2, min(wa[2] - self.size * 0.8, x))
        y = max(wa[1] - self.size * 0.3, min(wa[3] - self.foot, y))
        return x, y, wa

    def load_home(self):
        h = self.cfg.get('home')
        if isinstance(h, list) and len(h) == 2 and all(isinstance(v, (int, float)) for v in h):
            x, y, _ = self.clamp(*h)
            return x, y
        return self.default_home()

    def set_home(self, x, y):
        x, y, self.wa = self.clamp(x, y)
        self.home = (x, y)
        self.cfg['home'] = [round(x), round(y)]
        save_config(self.cfg)

    def heal(self):
        """Тихо починить то, что можно без человека."""
        try:
            if FROZEN and install.autostart_on():
                install.make_shortcut(install.STARTUP_LNK)   # ярлык мог указывать на старое место
            if FROZEN:
                install.register_app(sys.executable, VERSION)
        except Exception:   # noqa: BLE001
            log.exception('не смог обновить автозапуск')

    # ---- первый запуск
    def first_run(self):
        if self.cfg.get('setup_done'):
            return
        yes = ui.ask(
            self.root, 'Привет! Я Беззубик',
            'Буду жить у тебя на рабочем столе и носить твои вопросы в ChatGPT и Claude.\n\n'
            '• Нажми на меня или Ctrl+Alt+D, напиши вопрос и нажми Enter.\n'
            '• Перетащи меня мышкой туда, где мне жить.\n'
            '• Правая кнопка мыши открывает меню, Ctrl+Alt+B прячет и возвращает.\n'
            '• Мой значок живёт у часов на панели задач.\n\n'
            'Запускаться вместе с Windows?', yes='Да, запускаться', no='Не сейчас')
        if yes:
            try:
                install.install_all()
            except Exception as ex:   # noqa: BLE001
                log.exception('первый запуск: настройка')
                self.bubble.show(f'Не смог настроить автозапуск: {ex}', self)
        self.autostart_var.set(install.autostart_on())
        self.cfg['setup_done'] = True
        save_config(self.cfg)
        self.bubble.show('Нажми на меня, чтобы спросить ИИ', self)

    # ---- кадры
    def load_frames(self):
        atlas = Image.open(os.path.join(OUT, self.m['atlas'])).convert('RGBA')
        fw, fh = self.m['frameWidth'], self.m['frameHeight']
        key = tuple(int(KEY[i:i + 2], 16) for i in (1, 3, 5))
        out = {}
        for name, a in self.m['animations'].items():
            out[name] = []
            for i in range(a['frames']):
                fr = atlas.crop((i * fw, a['row'] * fh, (i + 1) * fw, (a['row'] + 1) * fh))
                fr = fr.resize((self.size, self.size), Image.LANCZOS)
                solid = fr.getchannel('A').point(lambda v: 255 if v > 110 else 0)   # окно знает только «есть/нет»
                rgb = Image.new('RGB', fr.size, key)
                rgb.paste(fr.convert('RGB'), mask=solid)
                out[name].append(ImageTk.PhotoImage(rgb))
        return out

    # ---- анимации
    def play(self, name, then=None):
        if name not in self.m['animations']:
            name = 'idle'
        self.anim, self.t0, self.queue = name, time.monotonic(), list(then or [])
        self.loop_until = None
        self.gaze = None

    def next_in_queue(self):
        if not self.queue and self.script:          # анимация кончилась — следующий шаг сценки
            return self.script_step()
        n = self.queue.pop(0) if self.queue else 'idle'
        if callable(n):
            n()
        else:
            self.play(n, self.queue)
        if self.anim == 'idle' and not self.queue and self.ai_state not in LONG_STATES:
            self.ai_state = None

    def wander_x(self, spread=1.0):
        return self.home[0] + random.uniform(-WANDER, WANDER) * spread

    def clamp_x(self, tx):
        return max(self.wa[0] - self.size * 0.2, min(self.wa[2] - self.size * 0.8, tx))

    def walk_to(self, tx, keep_script=False):
        if not keep_script:
            self.stop_script()
        tx = self.clamp_x(tx)
        if abs(tx - self.x) < 20:
            return self.next_in_queue() if self.script else self.play('idle')
        self.target = dict(x=tx, speed=WALK_SPEED, kind='walk')
        self.play('run_right' if tx > self.x else 'run_left')

    def fly_to(self, tx, keep_script=False):
        if not keep_script:
            self.stop_script()
        tx = self.clamp_x(tx)

        def go():
            self.target = dict(x=tx, speed=FLY_SPEED, kind='fly')
            self.play('fly_right' if tx > self.x else 'fly_left')
        self.target = None
        self.play('takeoff', [go])

    # ---- сценки
    def perform(self, name=None):
        """Разыграть сценку: названную или выбранную так, чтобы не повторяться."""
        if name and name in self.repertoire.all:
            steps = [list(x) for x in self.repertoire.all[name]['steps']]
        else:
            name, steps = self.repertoire.pick()
        self.script = steps
        self.target = None
        self.script_step()
        return name

    def stop_script(self):
        self.script = []
        self.loop_until = None
        self.gaze = None

    def script_step(self):
        if not self.script:
            return self.play('idle')
        kind, *args = self.script.pop(0)
        now = time.monotonic()
        if kind == 'anim':
            self.play(args[0])
        elif kind == 'loop':
            self.play(args[0])
            self.loop_until = now + args[1]
        elif kind == 'gaze':
            self.play('look')
            self.gaze = (args[0], args[1], now)
            self.loop_until = now + len(args[0]) * args[1]
        elif kind == 'walk':
            self.walk_to(self.wander_x(args[0]), keep_script=True)
        elif kind == 'fly':
            self.fly_to(self.wander_x(args[0]), keep_script=True)
        elif kind == 'home':
            self.walk_to(self.home[0], keep_script=True)
        elif kind == 'to_cursor':
            px = self.root.winfo_pointerx()
            beside = px - self.size * (1.1 if px > self.x + self.size / 2 else -0.1)   # встать рядом, а не под ним
            self.walk_to(max(self.home[0] - WANDER, min(self.home[0] + WANDER, beside)), keep_script=True)
        else:
            self.script_step()

    def act(self, what):
        self.stop_script()
        if what == 'walk':
            self.walk_to(self.wander_x())
        elif what == 'home':
            self.walk_to(self.home[0])
        elif what == 'fly':
            self.fly_to(self.wander_x(1.4))
        elif what == 'toss_fish':
            self.play('toss_fish', ['fish_hug', 'idle'])
        else:
            self.play(what, ['idle'])

    # ---- состояние ИИ
    def set_state(self, state, source=None):
        st = self.m.get('states', {}).get(state)
        if not st or self.drag:
            return
        self.stop_script()
        self.target = None
        self.ai_state, self.ai_source = state, source
        self.ai_until = time.monotonic() + LONG_STATES.get(state, 0)
        first, *rest = st['play']
        if not (self.anim == first and state in LONG_STATES):     # не перезапускать ту же петлю
            self.play(first, rest)
        who = SOURCE_NAMES.get(source, source or '')
        text = f'{who}: {st.get("label", state).lower()}' if who else st.get('label', state)
        self.bubble.show(text, self, sticky=state in LONG_STATES)

    # ---- мышь
    def on_press(self, e):
        self.drag = dict(dx=e.x_root - self.x, dy=e.y_root - self.y, moved=False, x0=e.x_root, y0=e.y_root)

    def on_motion(self, e):
        d = self.drag
        if not d:
            return
        if not d['moved'] and abs(e.x_root - d['x0']) + abs(e.y_root - d['y0']) > 6:
            d['moved'] = True
            self.stop_script()
            self.target = None
            self.play('hover')
        if d['moved']:
            self.x, self.y, self.wa = self.clamp(e.x_root - d['dx'], e.y_root - d['dy'])

    def on_release(self, e):
        d, self.drag = self.drag, None
        if not d:
            return
        if d['moved']:
            self.set_home(self.x, self.y)     # отпустил — значит, теперь живёт здесь
            self.x, self.y = self.home
            self.play('land', ['idle'])
            log.info('новый дом %s', self.home)
        else:
            self.prompt.toggle()

    def on_menu(self, e):
        self.prompt.close()
        self.panel.close()
        self.menu.open(e.x_root, e.y_root)

    def build_menu(self):
        self.auto_var = tk.BooleanVar(value=self.auto)
        self.size_var = tk.DoubleVar(value=self.scale)
        self.autostart_var = tk.BooleanVar(value=install.autostart_on())
        return PetMenu(self)

    # ---- размер
    def on_wheel(self, e):
        self.set_scale(self.scale * (1.08 if e.delta > 0 else 1 / 1.08), later=True)

    def set_scale(self, sc, later=False):
        """Поменять размер. Колёсико крутят часто — кадры пересобираются, когда оно замрёт."""
        self.scale = round(max(MIN_SCALE, min(MAX_SCALE, sc)), 3)
        self.size_var.set(self.scale)
        if self.resize_job:
            self.root.after_cancel(self.resize_job)
        self.resize_job = self.root.after(250 if later else 0, self.apply_scale)

    def apply_scale(self):
        self.resize_job = None
        size = round(self.m['frameWidth'] * self.scale)
        if size == self.size:
            return
        cx, feet = self.x + self.size / 2, self.y + self.foot          # стоять на том же месте
        hx, hfeet = self.home[0] + self.size / 2, self.home[1] + self.foot
        self.size = size
        self.foot = round(self.m['anchor'][1] * self.scale)
        self.frames = self.load_frames()
        self.cv.config(width=size, height=size)
        self.x, self.y = cx - size / 2, feet - self.foot
        self.target = None
        self.cfg['scale'] = self.scale
        self.set_home(hx - size / 2, hfeet - self.foot)
        self.x, self.y, self.wa = self.clamp(self.x, self.y)
        log.info('размер %s (%s px)', self.scale, size)

    def toggle_auto(self):
        self.auto = self.auto_var.get()
        self.cfg['auto'] = self.auto
        save_config(self.cfg)

    def reset_home(self):
        self.set_home(*self.default_home())
        self.x, self.y = self.home
        self.play('land', ['idle'])

    def toggle_autostart(self):
        try:
            install.set_autostart(self.autostart_var.get())
        except Exception as ex:   # noqa: BLE001
            log.exception('автозапуск')
            self.bubble.show(f'Не вышло: {ex}', self)
        self.autostart_var.set(install.autostart_on())

    def enable_autostart(self):
        self.autostart_var.set(True)
        self.toggle_autostart()
        self.doctor_refresh()

    # ---- самопроверка и обновления
    def open_doctor(self, focus_update=True):
        self.bubble.show('Проверяю себя…', self)

        def run():
            info = updater.check() if focus_update else self.update_info
            self.inbox.put(('doctor', info))
        threading.Thread(target=run, daemon=True).start()

    def doctor_refresh(self):
        self.open_doctor(focus_update=True)

    def open_log(self):
        try:
            os.startfile(LOG)
        except OSError:
            os.startfile(DATA)

    def update_loop(self):
        time.sleep(30)
        while not self.quitting:
            info = updater.check()
            log.info('проверка обновлений: %s', info.get('status'))
            self.inbox.put(('update', info))
            time.sleep(UPDATE_EVERY)

    def offer_update(self, info):
        self.update_info = info
        if info.get('status') != 'new' or not FROZEN:
            return
        if self.cfg.get('declined') == info.get('version'):
            return
        if ui.ask(self.root, f'Вышла версия {info.get("version")}',
                  f'{info.get("notes", "")}\n\nОбновиться сейчас? Это около минуты, я перезапущусь сам.',
                  yes='Обновить', no='Позже'):
            self.update_now()
        else:
            self.cfg['declined'] = info.get('version')
            save_config(self.cfg)

    def update_now(self):
        info = self.update_info
        if info.get('status') != 'new':
            return self.bubble.show('Обновлений нет — я самый свежий', self)
        self.bubble.show('Скачиваю новую версию…', self, sticky=True)

        def run():
            try:
                updater.download_and_run(info)
                self.inbox.put(('say', 'Перезапускаюсь в новой версии…'))
            except Exception as ex:   # noqa: BLE001
                log.exception('обновление')
                self.inbox.put(('say', f'Обновиться не вышло: {ex}'))
        threading.Thread(target=run, daemon=True).start()

    def uninstall(self):
        if not ui.ask(self.root, 'Удалить Беззубика?', 'Уберу ярлыки, автозапуск и свои настройки. '
                                                        'ChatGPT, Claude и ваши чаты останутся как были.',
                      yes='Удалить', no='Оставить'):
            return
        remove_everything()
        self.quit()

    # ---- спрятать / показать
    def set_hidden(self, hide):
        if hide == self.hidden:
            return
        self.hidden = hide
        if hide:
            self.win.withdraw()
            self.bubble.hide()
            self.prompt.close()
            self.panel.close()
            self.badge.w.withdraw()
        else:
            self.win.deiconify()
            self.badge.refresh()

    def hide_pet(self):
        self.user_hidden = True
        self.set_hidden(True)
        if not self.cfg.get('hide_tip_shown'):
            self.cfg['hide_tip_shown'] = True
            save_config(self.cfg)
            self.note.show('Я спрятался, но я рядом',
                           'Вернуть меня: Ctrl+Alt+B или нажми на мой значок у часов на панели задач.')

    def show_pet(self, greet=True):
        self.user_hidden = False
        self.set_hidden(False)
        if greet:
            self.play('wave', ['idle'])
            self.bubble.show('Я тут!', self)

    def toggle_visible(self):
        self.show_pet() if self.user_hidden else self.hide_pet()

    def quit(self):
        self.quitting = True
        if getattr(self, 'tray', None):
            self.tray.remove()
        log.info('выход')
        self.root.destroy()

    # ---- главный цикл
    def tick(self):
        if self.quitting:
            return
        try:
            self.step()
        except Exception:   # noqa: BLE001 — одна ошибка не должна останавливать питомца
            log.exception('ошибка в цикле')
            self.play('idle')
            self.target = None
        if not self.quitting:
            self.root.after(33, self.tick)

    def step(self):
        now = time.monotonic()
        dt = 1 / 30
        self.handle_inbox()
        if self.quitting:
            return
        self.menu.watch()

        # мониторы могли смениться (отключили экран, сдвинули панель задач)
        if now - self.last_wa_check > 3 and not self.drag:
            self.last_wa_check = now
            x, y, self.wa = self.clamp(*self.home)
            if (x, y) != self.home:          # дом оказался за краем — переехать на ближайшее место
                self.home = (x, y)
                self.target = None
                self.x, self.y = x, y

        # не мешать играм и видео во весь экран
        if now - self.last_fs_check > 0.7:
            self.last_fs_check = now
            own = {self.win.winfo_id(), int(self.win.frame(), 16)} if self.win.winfo_exists() else set()
            self.set_hidden(foreground_fullscreen(own) or self.user_hidden)
        if self.hidden:
            Handler.snapshot = {**Handler.snapshot, 'hidden': True}
            return
        # «Свернуть все» (Win+D, Win+M) сворачивает и питомца — вернуться, не отнимая фокус
        if now - self.last_fs_check < 0.04:
            hwnd = int(self.win.frame(), 16)
            if user32.IsIconic(hwnd):
                user32.ShowWindow(hwnd, 4)     # SW_SHOWNOACTIVATE
                user32.SetWindowPos(hwnd, -1, 0, 0, 0, 0, 0x13)   # HWND_TOPMOST, без сдвига и фокуса

        # движение (по горизонтали; высота — высота дома)
        if self.target and not self.drag:
            step = self.target['speed'] * dt * (1 if self.target['x'] > self.x else -1)
            if abs(self.target['x'] - self.x) <= abs(step):
                self.x, kind, self.target = self.target['x'], self.target['kind'], None
                if kind == 'fly':
                    self.play('land')                  # после приземления — дальше по сценке или отдых
                else:
                    self.next_in_queue()
            else:
                self.x += step

        # кадр
        a = self.m['animations'][self.anim]
        i = int((now - self.t0) * a['fps'])
        if not a['loop'] and i >= a['frames']:
            self.next_in_queue()
            a = self.m['animations'][self.anim]
            i = 0
        if self.loop_until and now >= self.loop_until:   # зацикленный шаг сценки отыграл своё
            self.loop_until = None
            self.gaze = None
            self.next_in_queue()
            a = self.m['animations'][self.anim]
            i = int((now - self.t0) * a['fps'])
        f = i % a['frames']
        frame = self.frames[self.anim][f]
        if self.gaze and self.anim == 'look':          # оглядывается по сценке
            dirs, per, start = self.gaze
            frame = self.frames['look'][dirs[min(len(dirs) - 1, int((now - start) / per))] % 16]

        # в покое следит глазами за курсором (16 направлений, по часовой от «вверх»)
        px, py = self.root.winfo_pointerxy()
        if (px, py) != self.pointer[:2]:
            self.pointer = (px, py, now)
        if self.anim == 'idle' and not self.drag and now - self.pointer[2] < 3:
            cx, cy = self.x + self.size / 2, self.y + self.size * 0.6
            if math.hypot(px - cx, py - cy) < 900:
                ang = (math.atan2(px - cx, -(py - cy)) + math.tau) % math.tau
                frame = self.frames['look'][round(ang / (math.pi / 8)) % 16]

        # долгие состояния ИИ гаснут, если агент замолчал
        if self.ai_state in LONG_STATES and now > self.ai_until:
            self.ai_state = None
            self.bubble.hide()
            self.play('idle')

        # сам по себе — рядом с домом
        busy = self.ai_state or self.prompt.visible or self.panel.visible or self.drag
        if self.auto and not busy and self.anim == 'idle' and not self.target and now > self.next_auto:
            name = self.perform()
            log.debug('сценка %s', name)
            self.next_auto = now + self.repertoire.pause()
        if self.anim != 'idle':
            self.next_auto = max(self.next_auto, now + 3)

        self.cv.itemconfig(self.img, image=frame)
        self.win.geometry(f'{self.size}x{self.size}+{round(self.x)}+{round(self.y)}')
        self.bubble.follow(self)
        self.prompt.follow()
        self.badge.follow()
        self.panel.follow()
        Handler.snapshot = dict(x=round(self.x), y=round(self.y), home=[round(v) for v in self.home],
                                wa=self.wa, anim=self.anim, ai=self.ai_state, size=self.size,
                                hidden=self.hidden, bubble=self.bubble.text if self.bubble.shown else None,
                                prompt=self.prompt.visible, version=VERSION, hotkey=self.hotkey_ok)

    def handle_inbox(self):
        while True:
            try:
                kind, data = self.inbox.get_nowait()
            except queue.Empty:
                return
            if kind == 'state':
                self.set_state(data.get('state'), data.get('source'))
            elif kind == 'quit':
                self.quit()
                return
            elif kind == 'show':
                self.show_pet()
            elif kind == 'hotkey':
                if self.user_hidden:
                    self.show_pet(greet=False)
                self.prompt.open()
            elif kind == 'perform':
                if not self.hidden and not self.drag:
                    self.perform(data if isinstance(data, str) else None)
            elif kind == 'toggle':
                self.toggle_visible()
            elif kind == 'tray':
                what, pos = data
                if what == 'left':
                    self.toggle_visible()
                else:
                    self.menu.open(*pos)
            elif kind == 'hotkey_ok':
                self.hotkey_ok = data
                if not data:
                    log.warning('Ctrl+Alt+D занято')
            elif kind == 'say':
                self.bubble.show(data, self)
            elif kind == 'update':
                n = self.repertoire.reload()          # могли прийти новые сценки
                log.info('сценок: %s', n)
                self.offer_update(data)
            elif kind == 'doctor':
                self.update_info = data
                self.bubble.hide()
                self.doctor.open(doctor.diagnose(self, data))
            elif kind == 'note':
                self.badge.refresh()
                self.panel.refresh()
                who = notify.NAMES.get(data['source'], data['source'])
                self.bubble.show(f'{who}: ответ готов', self)
                if not self.ai_state and not self.drag and self.anim in ('idle', 'look'):
                    self.play('wave', ['idle'])
            elif kind == 'sent':
                ok, text, show_doctor = data
                self.bubble.show(text, self)
                self.play('toss_fish', ['fish_hug', 'idle']) if ok else self.play('fail', ['idle'])
                if show_doctor:
                    self.root.after(2500, lambda: self.open_doctor(focus_update=False))


# ---------------------------------------------------------------- значок с числом новых ответов
class Badge:
    """Тёплый уголёк сбоку от головы: сколько ответов ждут."""
    D = 26
    KEY = '#20160f'        # край сглаживается к тёмному — на любом фоне выглядит как мягкий контур

    def __init__(self, pet):
        self.pet = pet
        w = self.w = tk.Toplevel(pet.root)
        w.overrideredirect(True)
        w.attributes('-topmost', True)
        w.attributes('-transparentcolor', self.KEY)
        w.config(bg=self.KEY)
        w.withdraw()
        self.cv = tk.Canvas(w, width=self.D, height=self.D, bg=self.KEY, highlightthickness=0, cursor='hand2')
        self.cv.pack()
        self.cv.create_image(0, 0, anchor='nw', image=ui.circle(self.D, ui.EMBER, ui.OAT, self.KEY))
        self.txt = self.cv.create_text(self.D / 2, self.D / 2, fill=ui.BARK, font=ui.font(13, 'bold'))
        self.cv.bind('<Button-1>', lambda e: pet.panel.toggle())
        self.count = 0
        self.refresh()

    def refresh(self):
        self.count = len(self.pet.notes.unread())
        t = getattr(self.pet, 'tray', None)
        if t:
            t.set_tip(f'Беззубик: новых ответов {self.count}' if self.count else 'Беззубик')
        self.cv.itemconfig(self.txt, text=str(self.count) if self.count < 10 else '9+')
        if self.count and not self.pet.hidden:
            self.w.deiconify()
            self.follow()
        else:
            self.w.withdraw()

    def follow(self):
        if not self.count or self.pet.hidden:
            return
        if self.w.state() == 'iconic':          # Win+D сворачивает и значок
            self.w.deiconify()
        p = self.pet
        x = round(p.x + p.size * 0.70)          # сбоку от головы: облачко над ней его не закроет
        y = round(p.y + p.size * 0.40)
        self.w.geometry(f'{self.D}x{self.D}+{x}+{y}')


def place_near(win, pet, gap=0.3):
    """Поставить окошко рядом с питомцем, не закрывая его: над ним, под ним или сбоку —
    где хватает места на экране."""
    win.update_idletasks()
    bw, bh = win.winfo_reqwidth(), win.winfo_reqheight()
    l, t, r, b = pet.wa
    m = 8
    cx = round(pet.x + pet.size / 2 - bw / 2)
    head, feet = pet.y + pet.size * gap, pet.y + pet.foot
    body_l, body_r = pet.x + pet.size * 0.15, pet.x + pet.size * 0.85
    cy = round(pet.y + pet.size * 0.55 - bh / 2)
    options = [(cx, round(head - bh)), (cx, round(feet + 6)),                    # над, под
               (round(body_r + 6), cy), (round(body_l - bw - 6), cy)]          # справа, слева

    def overflow(x, y):
        return max(0, l + m - x) + max(0, x + bw - (r - m)) + max(0, t + m - y) + max(0, y + bh - (b - m))
    x, y = min(options, key=lambda o: (overflow(*o) > 0, overflow(*o)))
    x = max(l + m, min(r - bw - m, x))
    y = max(t + m, min(b - bh - m, y))
    win.geometry(f'+{x}+{y}')


def popup(root):
    w = tk.Toplevel(root)
    w.overrideredirect(True)
    w.attributes('-topmost', True)
    w.config(bg=ui.OAT)
    w.withdraw()
    ui.style_window(w)
    return w


# ---------------------------------------------------------------- записка у часов
class CornerNote:
    """Короткая записка в правом нижнем углу, над значком у часов. Сама исчезает."""
    WIDTH = 300

    def __init__(self, pet):
        self.pet = pet
        self.w = popup(pet.root)
        self.job = None

    def show(self, title, text, seconds=10):
        for c in self.w.winfo_children():
            c.destroy()
        box = tk.Frame(self.w, bg=ui.OAT, padx=16, pady=14)
        box.pack()
        top = tk.Frame(box, bg=ui.OAT)
        top.pack(fill='x')
        tk.Label(top, text=title, bg=ui.OAT, fg=ui.BARK, font=ui.font(13, 'bold')).pack(side='left')
        close = ui.link(top, '×', ui.OAT, fnt=ui.font(16))
        close.bind('<Button-1>', lambda e: self.hide(), add='+')
        close.pack(side='right', padx=(16, 0))
        tk.Label(box, text=text, bg=ui.OAT, fg=ui.WALNUT, font=ui.font(11), wraplength=self.WIDTH,
                 justify='left').pack(anchor='w', pady=(6, 0))
        self.w.update_idletasks()
        l, t, r, b = work_area_at(*self.pet.root.winfo_pointerxy())
        self.w.geometry(f'+{r - self.w.winfo_reqwidth() - 12}+{b - self.w.winfo_reqheight() - 12}')
        self.w.deiconify()
        self.w.lift()
        if self.job:
            self.w.after_cancel(self.job)
        self.job = self.w.after(seconds * 1000, self.hide)

    def hide(self):
        self.job = None
        self.w.withdraw()


# ---------------------------------------------------------------- меню по правой кнопке
class PetMenu:
    WIDTH = 250

    def __init__(self, pet):
        self.pet = pet
        self.w = popup(pet.root)
        self.box = tk.Frame(self.w, bg=ui.OAT, padx=6, pady=6)
        self.box.pack()
        self.w.bind('<Escape>', lambda e: self.close())
        self.opened = 0.0

    @property
    def visible(self):
        return self.w.state() != 'withdrawn'

    def watch(self):
        """Закрыть по клику мимо меню. Фокус для этого ненадёжен: по клику у часов Windows
        не всегда отдаёт его нам, поэтому смотрим на саму мышь."""
        if not self.visible or time.monotonic() - self.opened < 0.3:
            return
        if user32.GetAsyncKeyState(1) & 0x8000 or user32.GetAsyncKeyState(2) & 0x8000:
            x, y = self.w.winfo_pointerxy()
            l, t = self.w.winfo_rootx(), self.w.winfo_rooty()
            if not (l <= x < l + self.w.winfo_width() and t <= y < t + self.w.winfo_height()):
                self.close()

    def close(self):
        self.w.withdraw()

    def open(self, x, y):
        p = self.pet
        for c in self.box.winfo_children():
            c.destroy()
        tk.Frame(self.box, width=self.WIDTH, height=0, bg=ui.OAT).pack()       # ширина меню
        self.item('Спросить', p.prompt.open, hint='Ctrl+Alt+D')
        self.line()
        self.item('Удиви меня', p.perform)
        self.item('Помахать', lambda: p.act('wave'))
        self.item('Подбросить рыбку', lambda: p.act('toss_fish'))
        self.item('Полетать', lambda: p.act('fly'))
        self.item('Гулять самому', lambda: (p.auto_var.set(not p.auto_var.get()), p.toggle_auto()),
                  checked=p.auto_var.get())
        self.item('Вернуться вниз экрана', p.reset_home)
        self.sizes()
        self.line()
        if p.user_hidden:
            self.item('Показать Беззубика', p.show_pet, hint='Ctrl+Alt+B')
        else:
            self.item('Спрятать', p.hide_pet, hint='Ctrl+Alt+B')
        self.line()
        self.item('Запускаться вместе с Windows',
                  lambda: (p.autostart_var.set(not p.autostart_var.get()), p.toggle_autostart()),
                  checked=p.autostart_var.get())
        self.item('Проверить себя и обновления', p.open_doctor)
        self.item('Удалить Беззубика…', p.uninstall)
        self.line()
        self.item('Закрыть Беззубика', p.quit)
        self.w.update_idletasks()
        bw, bh = self.w.winfo_reqwidth(), self.w.winfo_reqheight()
        l, t, r, b = work_area_at(x, y)
        x = x if x + bw <= r - 4 else x - bw
        y = y if y + bh <= b - 4 else y - bh
        self.w.geometry(f'+{max(l + 4, x)}+{max(t + 4, y)}')
        self.w.deiconify()
        self.w.lift()
        self.w.focus_force()
        self.opened = time.monotonic()

    def item(self, text, cmd, hint=None, checked=None):
        row = tk.Frame(self.box, bg=ui.OAT, padx=10, pady=5, cursor='hand2')
        row.pack(fill='x')
        mark = tk.Label(row, text='✓' if checked else '', width=2, anchor='w', bg=ui.OAT, fg=ui.SADDLE,
                        font=ui.font(11, 'bold'))
        mark.pack(side='left')
        tk.Label(row, text=text, bg=ui.OAT, fg=ui.BARK, font=ui.font(11), anchor='w').pack(side='left')
        if hint:
            tk.Label(row, text=hint, bg=ui.OAT, fg=ui.WALNUT, font=ui.font(10)).pack(side='right')

        def run(_e):
            self.close()
            self.pet.root.after(10, cmd)
        for wdg in ui.descendants(row):
            wdg.bind('<Enter>', lambda e: ui.recolor(row, ui.OAT, ui.LINEN))
            wdg.bind('<Leave>', lambda e: self.unhover(row))
            wdg.bind('<ButtonRelease-1>', run)

    def unhover(self, row):
        x, y = row.winfo_pointerxy()
        if row.winfo_containing(x, y) not in ui.descendants(row):
            ui.recolor(row, ui.LINEN, ui.OAT)

    def sizes(self):
        """Размер — пять точек от маленькой к большой."""
        row = tk.Frame(self.box, bg=ui.OAT, padx=10, pady=6)
        row.pack(fill='x')
        tk.Label(row, text='', width=2, bg=ui.OAT).pack(side='left')
        tk.Label(row, text='Размер', bg=ui.OAT, fg=ui.BARK, font=ui.font(11)).pack(side='left')
        current = min(SIZES, key=lambda s: abs(s[1] - self.pet.scale))[1]
        dots = tk.Frame(row, bg=ui.OAT)
        dots.pack(side='right')
        for i, (label, sc) in enumerate(SIZES):
            d = 8 + 3 * i
            fill = ui.SADDLE if sc == current else ui.SEAM
            dot = tk.Label(dots, image=ui.rounded(d, d, d // 2, fill, ui.OAT), bg=ui.OAT, cursor='hand2',
                           width=20, height=22)
            dot.pack(side='left')
            dot.bind('<Button-1>', lambda e, sc=sc: (self.pet.set_scale(sc), self.open_again()))

    def open_again(self):
        x, y = self.w.winfo_rootx(), self.w.winfo_rooty()
        self.open(x, y)

    def line(self):
        tk.Frame(self.box, bg=ui.SEAM, height=1).pack(fill='x', padx=12, pady=5)


# ---------------------------------------------------------------- готовые ответы
class NotesPanel:
    WIDTH = 360

    def __init__(self, pet):
        self.pet = pet
        self.w = popup(pet.root)
        self.box = tk.Frame(self.w, bg=ui.OAT, padx=16, pady=14)
        self.box.pack()

    @property
    def visible(self):
        return self.w.state() != 'withdrawn'

    def toggle(self):
        self.close() if self.visible else self.open()

    def open(self):
        if self.pet.hidden:
            return
        self.pet.prompt.close()
        self.pet.bubble.hide()
        self.refresh(force=True)
        self.w.deiconify()
        self.follow()
        self.w.lift()

    def close(self):
        self.w.withdraw()

    def refresh(self, force=False):
        if not (force or self.visible):
            return
        for c in self.box.winfo_children():
            c.destroy()
        items = list(reversed(self.pet.notes.unread()))[:5]
        top = tk.Frame(self.box, bg=ui.OAT)
        top.pack(fill='x')
        tk.Label(top, text='Готовые ответы', bg=ui.OAT, fg=ui.BARK, font=ui.font(14, 'bold')).pack(side='left')
        close = ui.link(top, '×', ui.OAT, fnt=ui.font(16))
        close.bind('<Button-1>', lambda e: self.close(), add='+')
        close.pack(side='right')
        if items:
            allr = ui.link(top, 'Прочитать все', ui.OAT, fnt=ui.font(10))
            allr.bind('<Button-1>', lambda e: self.read_all(), add='+')
            allr.pack(side='right', padx=(0, 12))
            for it in items:
                self.card(it)
            tk.Label(self.box, text='Нажми на ответ, чтобы открыть его там, где он написан', bg=ui.OAT,
                     fg=ui.WALNUT, font=ui.font(10)).pack(anchor='w', pady=(10, 0))
        else:
            tk.Label(self.box, text='Пока тихо. Когда ChatGPT или Claude закончат отвечать, ответ появится '
                                    'здесь.', bg=ui.OAT, fg=ui.WALNUT, font=ui.font(11), wraplength=self.WIDTH,
                     justify='left').pack(anchor='w', pady=(8, 0))
        self.follow()

    def card(self, it):
        c = ui.Card(self.box, ui.OAT, ui.LINEN, radius=12, pad=(14, 10), hover=ui.LINEN_HOVER, cursor='hand2')
        c.pack(fill='x', pady=(10, 0))
        f = c.inner
        head = tk.Frame(f, bg=ui.LINEN)
        head.pack(fill='x')
        name = notify.NAMES.get(it['source'], it['source'])
        tk.Label(head, text='●', bg=ui.LINEN, fg=ui.SOURCE.get(it['source'], ui.WALNUT),
                 font=ui.font(9)).pack(side='left')
        tk.Label(head, text=name, bg=ui.LINEN, fg=ui.WALNUT, font=ui.font(10, 'bold')).pack(side='left', padx=(4, 0))
        tk.Label(head, text=doctor.ago(it['time']), bg=ui.LINEN, fg=ui.WALNUT,
                 font=ui.font(10)).pack(side='left', padx=(8, 0))
        done = ui.link(head, '✓', ui.LINEN, fnt=ui.font(12))
        done.pack(side='right')
        done.bind('<Button-1>', lambda e, i=it['id']: (self.dismiss(i), 'break')[1], add='+')
        title = it.get('title') if it.get('title') and it['title'] != name else None
        if title:
            tk.Label(f, text=notify.short(title, 48), bg=ui.LINEN, fg=ui.BARK, font=ui.font(12, 'bold'),
                     anchor='w').pack(fill='x', pady=(4, 0))
        tk.Label(f, text=notify.short(it.get('body') or 'Ответ готов', 150), bg=ui.LINEN, fg='#5a4636',
                 font=ui.font(11), wraplength=self.WIDTH - 28, justify='left', anchor='w').pack(fill='x', pady=(2, 0))
        c.layout(self.WIDTH)
        for wdg in ui.descendants(c):
            if wdg is not done:
                wdg.bind('<Button-1>', lambda e, it=it: self.go(it), add='+')
        c.enable_hover()

    def go(self, it):
        self.dismiss(it['id'])
        self.close()
        try:
            notify.open_item(it)
        except Exception as ex:   # noqa: BLE001
            log.exception('переход к ответу')
            self.pet.bubble.show(f'Не смог открыть: {ex}', self.pet)

    def dismiss(self, item_id):
        self.pet.notes.mark_read(item_id)
        self.pet.badge.refresh()
        if self.pet.notes.unread():
            self.refresh()
        else:
            self.close()

    def read_all(self):
        self.pet.notes.mark_read()
        self.pet.badge.refresh()
        self.close()

    def follow(self):
        if self.visible:
            place_near(self.w, self.pet)


# ---------------------------------------------------------------- облачко над головой
class Bubble:
    def __init__(self, root):
        self.w = popup(root)
        self.lbl = tk.Label(self.w, bg=ui.LINEN, fg=ui.BARK, font=ui.font(11), padx=14, pady=7,
                            wraplength=340, justify='left')
        self.lbl.pack()
        self.hide_at = None
        self.shown = False
        self.text = ''

    def show(self, text, pet, sticky=False):
        self.text = text
        self.lbl.config(text=text)
        covered = any(getattr(getattr(pet, n, None), 'visible', False) for n in ('panel', 'prompt'))
        if not pet.hidden and not covered:
            self.w.deiconify()
            self.shown = True
        self.hide_at = None if sticky else time.monotonic() + max(4, len(text) / 12)
        self.follow(pet)

    def hide(self):
        self.w.withdraw()
        self.shown = False
        self.hide_at = None

    def follow(self, pet):
        if self.hide_at and time.monotonic() > self.hide_at:
            self.hide()
        if not self.shown:
            return
        self.w.update_idletasks()
        bw, bh = self.w.winfo_reqwidth(), self.w.winfo_reqheight()
        wa = pet.wa
        x = max(wa[0], min(wa[2] - bw, round(pet.x + pet.size / 2 - bw / 2)))
        y = round(pet.y + pet.size * 0.36 - bh)                  # чуть над ушами
        if y < wa[1]:
            y = round(pet.y + pet.foot + 4)                     # наверху экрана — под лапами
        self.w.geometry(f'+{x}+{y}')


# ---------------------------------------------------------------- окошко вопроса
class PromptBox:
    TARGETS = senders.TARGETS     # [(ключ, подпись), ...]
    WIDTH = 440

    def __init__(self, pet):
        self.pet = pet
        self.target = 0
        self.w = popup(pet.root)
        box = tk.Frame(self.w, bg=ui.OAT, padx=16, pady=14)
        box.pack()

        top = tk.Frame(box, bg=ui.OAT)
        top.pack(fill='x')
        tk.Label(top, text='Спросить у', bg=ui.OAT, fg=ui.WALNUT, font=ui.font(11)).pack(side='left', padx=(0, 8))
        track = ui.Card(top, ui.OAT, ui.TRACK, radius=15, pad=(3, 3))
        track.pack(side='left')
        self.chips = []
        for i, (_, label) in enumerate(self.TARGETS):
            chip = ui.pill(track.inner, label, ui.TRACK, ui.WALNUT, ui.TRACK, fnt=ui.font(11, 'bold'), h=24)
            chip.bind('<Button-1>', lambda e, i=i: (self.pick(i), self.text.focus_set()))
            chip.pack(side='left')
            self.chips.append(chip)
        track.layout()
        close = ui.link(top, '×', ui.OAT, fnt=ui.font(16))
        close.bind('<Button-1>', lambda e: self.close(), add='+')
        close.pack(side='right')

        self.field = ui.Card(box, ui.OAT, ui.LINEN, radius=12, pad=(12, 10), outline=ui.SEAM)
        self.field.pack(fill='x', pady=(12, 10))
        self.text = tk.Text(self.field.inner, width=40, height=4, wrap='word', font=ui.font(12), bg=ui.LINEN,
                            fg=ui.BARK, insertbackground=ui.SADDLE, selectbackground='#e6d2b0',
                            selectforeground=ui.BARK, relief='flat', bd=0, highlightthickness=0, undo=True,
                            spacing1=2, spacing3=2)
        self.text.pack(fill='both')
        self.field.layout(self.WIDTH)
        self.text.bind('<FocusIn>', lambda e: self.field.set_outline(ui.EMBER))
        self.text.bind('<FocusOut>', lambda e: self.field.set_outline(ui.SEAM))

        bottom = tk.Frame(box, bg=ui.OAT)
        bottom.pack(fill='x')
        tk.Label(bottom, text='Shift+Enter для новой строки, Tab меняет адресата', bg=ui.OAT, fg=ui.WALNUT,
                 font=ui.font(10)).pack(side='left')
        self.send_btn = ui.pill(bottom, 'Отправить', ui.SADDLE, ui.ON_SADDLE, ui.OAT, h=30, padx=16)
        self.send_btn.pack(side='right')
        self.send_btn.bind('<Button-1>', lambda e: self.send())
        self.send_btn.bind('<Enter>', lambda e: ui.repaint_pill(self.send_btn, ui.SADDLE_HOVER, ui.ON_SADDLE))
        self.send_btn.bind('<Leave>', lambda e: ui.repaint_pill(self.send_btn, ui.SADDLE, ui.ON_SADDLE))

        self.text.bind('<Return>', self.on_enter)
        self.text.bind('<KP_Enter>', self.on_enter)
        self.text.bind('<Tab>', lambda e: (self.pick((self.target + 1) % len(self.TARGETS)), 'break')[1])
        self.text.bind('<Escape>', lambda e: self.close())
        t = pet.cfg.get('target')
        self.pick(t if isinstance(t, int) and 0 <= t < len(self.TARGETS) else 0)

    @property
    def visible(self):
        return self.w.state() != 'withdrawn'

    def pick(self, i):
        self.target = i
        for j, chip in enumerate(self.chips):
            if j == i:
                ui.repaint_pill(chip, ui.LINEN, ui.BARK)
            else:
                ui.repaint_pill(chip, ui.TRACK, ui.WALNUT)

    def open(self):
        if self.pet.hidden:
            return
        self.pet.panel.close()
        self.pet.bubble.hide()
        self.w.deiconify()
        self.follow()
        self.w.lift()
        self.w.focus_force()
        self.text.focus_set()
        self.pet.target = None
        self.pet.stop_script()
        if self.pet.anim.startswith(('run', 'fly', 'takeoff', 'look', 'hover')):
            self.pet.play('idle')

    def close(self):
        self.w.withdraw()

    def toggle(self):
        self.close() if self.visible else self.open()

    def follow(self):
        if self.visible:
            place_near(self.w, self.pet)

    def on_enter(self, e):
        if e.state & 0x1:      # Shift+Enter — новая строка
            return None
        self.send()
        return 'break'

    def send(self):
        prompt = self.text.get('1.0', 'end').strip()
        if not prompt:
            return
        key, label = self.TARGETS[self.target]
        self.pet.cfg['target'] = self.target          # в следующий раз — туда же
        save_config(self.pet.cfg)
        self.text.delete('1.0', 'end')
        self.close()
        self.pet.bubble.show(f'Несу в {label}…', self.pet, sticky=True)

        def run():
            try:
                try:
                    how = senders.send(key, prompt)
                except senders.NotSent as ex:
                    if key == 'chatgpt' and 'нажми Enter' in str(ex):
                        self.pet.watch.arm(prompt)        # человек нажмёт Enter сам — ответ всё равно ждём
                    raise
                if key == 'chatgpt' and how != 'web':
                    self.pet.watch.arm(prompt)
                verb = 'Отправил в' if senders.AUTO_SEND else 'Вставил в'
                log.info('отправлено в %s способом %s', key, how)
                self.pet.inbox.put(('sent', (True, f'{verb} {label}', False)))
            except senders.NotSent as ex:
                log.warning('не отправлено в %s: %s', key, ex)
                busy = 'прошлый вопрос' in str(ex)
                self.pet.inbox.put(('sent', (False, f'{label}: {ex}', not busy)))
            except Exception as ex:   # noqa: BLE001 — показать любую причину в облачке
                log.exception('отправка в %s', key)
                self.pet.inbox.put(('sent', (False, f'{label}: ошибка — {ex}', True)))
        threading.Thread(target=run, daemon=True).start()


# ---------------------------------------------------------------- удаление
def remove_everything(files=True):
    """Убрать всё своё: хуки, ярлыки, автозапуск, запись в «Приложениях»; у exe — ещё и файлы."""
    try:
        install.uninstall_all()
    except Exception:   # noqa: BLE001
        log.exception('удаление')
    if files:
        remove_files()


def remove_files():
    """Работающий exe удалить нельзя, поэтому файлы удалит cmd через пару секунд после выхода."""
    if FROZEN:
        logging.shutdown()
        cmd = f'ping -n 4 127.0.0.1 >nul & rmdir /s /q "{INSTALL_DIR}" & rmdir /s /q "{DATA}"'
        # строкой, а не списком: список Python обернул бы всё в кавычки, и cmd не понял бы пути
        subprocess.Popen(f'cmd /c {cmd}', creationflags=0x08000000, close_fds=True,
                         cwd=os.environ.get('TEMP') or os.path.expanduser('~'))


def uninstall_from_settings():
    """Запуск из «Параметры → Приложения → Удалить» (exe --uninstall)."""
    root = tk.Tk()
    root.withdraw()
    if not ui.ask(root, 'Удалить Беззубика?', 'ChatGPT, Claude и ваши чаты останутся как были.',
                  yes='Удалить', no='Оставить'):
        return
    try:
        local('/quit')               # закрыть работающего дракона
        time.sleep(1.5)
    except OSError:
        pass
    remove_everything(files=False)
    ui.ask(root, 'Беззубик удалён', 'Если захочешь вернуть его — просто запусти файл Bezzubik.exe ещё раз.',
           yes='Пока', no=None)
    remove_files()


# ---------------------------------------------------------------- установка exe
def self_install():
    """Exe запущен не из своей папки (например, из «Загрузок»): поставить себя в
    %LOCALAPPDATA%\\Programs\\Bezzubik, сделать ярлыки и запуститься оттуда.
    Если уже работает старая версия — попросить её закрыться и заменить."""
    import shutil
    target = os.path.join(INSTALL_DIR, 'Bezzubik.exe')
    if os.path.normcase(os.path.abspath(sys.executable)) == os.path.normcase(target):
        return
    first_time = not os.path.exists(target)
    try:
        local('/quit')
        time.sleep(1.5)
    except OSError:
        pass
    os.makedirs(INSTALL_DIR, exist_ok=True)
    for _ in range(20):
        try:
            shutil.copy2(sys.executable, target)
            break
        except PermissionError:          # старый ещё закрывается
            time.sleep(0.5)
    else:
        raise RuntimeError('не удалось заменить старую версию — закройте Беззубика (правая кнопка → «Закрыть Беззубика») '
                           'и запустите файл ещё раз')
    install.EXE = target
    links = [install.MENU_LNK] + ([install.desktop_lnk()] if first_time or os.path.exists(install.desktop_lnk())
                                   else [])
    if install.autostart_on():
        links.append(install.STARTUP_LNK)
    for lnk in links:
        try:
            install.make_shortcut(lnk, exe=target, args='')
        except Exception:   # noqa: BLE001
            log.exception('ярлык %s', lnk)
    try:
        install.register_app(target, VERSION)
    except OSError:
        log.exception('запись в «Приложениях»')
    log.info('установлен в %s', target)
    subprocess.Popen([target], close_fds=True)
    sys.exit(0)


def main():
    setup_log()
    if len(sys.argv) > 1 and sys.argv[1] == '--uninstall':
        uninstall_from_settings()
        sys.exit(0)
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)    # координаты в настоящих пикселях
    except (AttributeError, OSError):
        pass
    if FROZEN:
        try:
            self_install()
        except Exception as ex:   # noqa: BLE001
            log.exception('установка')
            tk.Tk().withdraw()
            messagebox.showerror('Беззубик', f'Не получилось установиться: {ex}')
            sys.exit(1)
    try:
        server = Server(('127.0.0.1', PORT), Handler)
    except OSError:
        try:
            if local('/ping', body=None) == b'bezzubik':
                local('/show')            # уже запущен — пусть помашет
                sys.exit(0)
        except OSError:
            pass
        log.error('порт %s занят другой программой', PORT)
        tk.Tk().withdraw()
        messagebox.showerror('Беззубик', f'Порт {PORT} занят другой программой — я не могу запуститься.\n'
                                         'Перезагрузите компьютер; если не поможет — напишите тому, '
                                         'кто дал вам Беззубика.')
        sys.exit(1)
    Pet(server).root.mainloop()


if __name__ == '__main__':
    main()
