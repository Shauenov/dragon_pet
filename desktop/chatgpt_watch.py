"""Заметить, что ChatGPT дописал ответ.

Программа ChatGPT сама сообщает Windows только о задачах Codex, а об ответах в обычном
чате молчит. Поэтому смотрим, чем она занята: пока ответ пишется, её процессы работают,
а в покое почти не тратят процессор. Работала и затихла — ответ готов.

Следим, только когда есть повод:
  • Беззубик сам отнёс вопрос в ChatGPT (arm);
  • человек ушёл из окна ChatGPT, пока тот ещё писал.
Если в момент готовности человек смотрит в окно ChatGPT — не беспокоим, как и сам ChatGPT.
Ничего не читаем из окна и ничего в нём не нажимаем.
"""
import ctypes
import logging
import time
from ctypes import wintypes

import senders

log = logging.getLogger('pet')
kernel32 = ctypes.windll.kernel32
kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
kernel32.OpenProcess.restype = wintypes.HANDLE

EXES = senders.APPS['chatgpt']['exes']
TICK = 0.5
BUSY = 4.0            # % одного ядра за такт — ChatGPT что-то делает (в покое 0–2)
START_WAIT = 180      # с — сколько ждать, пока человек нажмёт Enter / ответ начнётся
MIN_WORK = 1.5        # с работы, чтобы считать, что ответ начался
QUIET = 6.0           # с тишины подряд — ответ дописан (размышления бывают с паузами)
MAX_WORK = 20 * 60    # с — дольше не следим


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [('dwSize', wintypes.DWORD), ('cntUsage', wintypes.DWORD), ('th32ProcessID', wintypes.DWORD),
                ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', wintypes.DWORD),
                ('cntThreads', wintypes.DWORD), ('th32ParentProcessID', wintypes.DWORD),
                ('pcPriClassBase', ctypes.c_long), ('dwFlags', wintypes.DWORD), ('szExeFile', ctypes.c_wchar * 260)]


def pids(exes=EXES):
    snap = kernel32.CreateToolhelp32Snapshot(2, 0)        # TH32CS_SNAPPROCESS
    if not snap or snap == wintypes.HANDLE(-1).value:
        return []
    out = []
    try:
        e = PROCESSENTRY32W()
        e.dwSize = ctypes.sizeof(e)
        ok = kernel32.Process32FirstW(snap, ctypes.byref(e))
        while ok:
            if e.szExeFile.lower() in exes:
                out.append(e.th32ProcessID)
            ok = kernel32.Process32NextW(snap, ctypes.byref(e))
    finally:
        kernel32.CloseHandle(snap)
    return out


def cpu_seconds(pid):
    h = kernel32.OpenProcess(0x1000, False, pid)           # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        t = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(h, *(ctypes.byref(x) for x in t)):
            return None
        return sum((x.dwHighDateTime << 32 | x.dwLowDateTime) for x in t[2:]) / 1e7
    finally:
        kernel32.CloseHandle(h)


class Load:
    """Сколько процентов одного ядра ChatGPT потратил с прошлого замера."""

    def __init__(self):
        self.prev, self.at = {}, time.monotonic()

    def sample(self):
        now = time.monotonic()
        cur = {}
        for p in pids():
            s = cpu_seconds(p)
            if s is not None:
                cur[p] = s
        spent = sum(s - self.prev.get(p, s) for p, s in cur.items())
        dt = max(now - self.at, 1e-3)
        self.prev, self.at = cur, now
        return (100.0 * spent / dt) if cur else None        # None — ChatGPT не запущен


class Watch:
    """Машина состояний: idle → armed (ждём начала) → working (ждём тишины) → готово."""

    def __init__(self, on_done, load=None, clock=time.monotonic, foreground=None):
        self.on_done = on_done                # on_done(prompt или None) — из фонового потока
        self.load = load or Load()
        self.clock = clock
        self.foreground = foreground or (lambda: senders.foreground_exe() in EXES)
        self.state, self.prompt = 'idle', None
        self.since = self.work = self.last_busy = 0.0
        self.was_front = False
        self.trace = []

    def arm(self, prompt=None):
        """Беззубик отнёс вопрос — ждать ответа (вызывать можно из любого потока)."""
        self.pending = prompt if prompt is not None else ''

    pending = None

    def _start(self, prompt, now):
        self.state, self.prompt, self.since, self.work, self.last_busy = 'armed', prompt, now, 0.0, now
        self.trace = []

    def step(self):
        now = self.clock()
        pct = self.load.sample()
        front = self.foreground()
        busy = pct is not None and pct >= BUSY
        if self.pending is not None:
            self._start(self.pending or None, now)
            self.pending = None
        # ушёл из окна, пока ChatGPT ещё пишет, — проследить сам
        if self.state == 'idle' and self.was_front and not front and busy:
            self._start(None, now)
            self.state, self.work = 'working', MIN_WORK
        self.was_front = front
        if self.state == 'idle':
            return None
        if pct is None:                       # ChatGPT закрыли
            self.state = 'idle'
            return None
        if len(self.trace) < 400:
            self.trace.append(round(pct))
        if busy:
            self.work += TICK
            self.last_busy = now
        if self.state == 'armed':
            if self.work >= MIN_WORK:
                self.state = 'working'
            elif now - self.since > START_WAIT:
                self.state = 'idle'
            return None
        if now - self.since > MAX_WORK:
            self.state = 'idle'
            return None
        if now - self.last_busy < QUIET:
            return None
        # затих — ответ дописан
        log.info('ChatGPT затих после %.0f с работы; загрузка по тактам: %s', now - self.since, self.trace[-80:])
        if front:
            # человек смотрит в окно — не беспокоить; но если это была вставка без Enter,
            # настоящий ответ ещё впереди — подождать его снова
            self._start(self.prompt, now)
            if self.prompt is None:
                self.state = 'idle'
            return None
        self.state = 'idle'
        self.on_done(self.prompt)
        return self.prompt

    def run(self, stop):
        while not stop():
            try:
                self.step()
            except Exception:   # noqa: BLE001 — слежка не должна ронять питомца
                log.exception('слежка за ChatGPT')
                self.state = 'idle'
            time.sleep(TICK)
