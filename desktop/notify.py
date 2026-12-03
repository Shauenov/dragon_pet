"""Уведомления «ответ готов» для значка у питомца.

Откуда берутся:
  * ChatGPT и Claude (приложения) сами показывают уведомление Windows, когда
    дописали ответ, а их окно не в фокусе. Windows хранит все уведомления в
    %LOCALAPPDATA%\\Microsoft\\Windows\\Notifications\\wpndatabase.db — питомец
    раз в пару секунд читает оттуда новые (только чтение, ничего не меняет);
  * Claude Code и Codex — через хук Stop (конец хода агента): текст ответа
    берётся из события или из файла переписки.

Одно и то же событие может прийти обоими путями (Claude Code в приложении
Claude: и хук, и уведомление) — тогда остаётся одна запись.
"""
import json
import os
import sqlite3
import threading
import time
import xml.etree.ElementTree as ET

import senders

WPN_DB = os.path.join(os.environ.get('LOCALAPPDATA', ''), r'Microsoft\Windows\Notifications\wpndatabase.db')
STORE = os.path.join(senders.DATA_DIR, 'notifications.json')
KEEP = 40                 # сколько записей хранить
MERGE_WINDOW = 90         # с — хук и уведомление об одном ответе склеиваются
POLL = 2.0

# приложение-источник уведомления Windows -> куда вести по клику
HANDLERS = (('anthropicclaude', 'claude'), ('openai.codex', 'chatgpt'), ('openai.chatgpt', 'chatgpt'))
HOOK_APP = {'claude': 'claude', 'codex': 'chatgpt'}     # хук агента -> приложение, где он живёт
NAMES = {'chatgpt': 'ChatGPT', 'claude': 'Claude', 'codex': 'Codex', 'claude-code': 'Claude Code'}
GENERIC = ('claude finished the response', 'turn complete', 'response complete')
SKIP = ('allow claude to use', 'разрешить claude')    # запросы доступа computer use — не ответы


def short(text, n=280):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= n else text[:n - 1].rstrip() + '…'


class Notifications:
    def __init__(self, on_new):
        self.on_new = on_new           # вызывается из фонового потока с новой записью
        self.lock = threading.Lock()
        self.items = []
        self.last_toast_id = None
        self.toasts_ok = None          # None — ещё не пробовали, False — база не читается
        self.load()

    # ---- хранение
    def load(self):
        try:
            with open(STORE, encoding='utf-8') as fh:
                data = json.load(fh)
            self.items = [i for i in data.get('items', []) if isinstance(i, dict) and 'id' in i][-KEEP:]
            self.last_toast_id = data.get('last_toast_id')
        except (OSError, ValueError, AttributeError):
            self.items = []

    def save(self):
        os.makedirs(os.path.dirname(STORE), exist_ok=True)
        tmp = STORE + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as fh:
            json.dump({'items': self.items[-KEEP:], 'last_toast_id': self.last_toast_id}, fh,
                      ensure_ascii=False, indent=1)
        os.replace(tmp, STORE)

    def unread(self):
        with self.lock:
            return [dict(i) for i in self.items if not i.get('read')]

    def mark_read(self, item_id=None):
        with self.lock:
            for i in self.items:
                if item_id is None or i['id'] == item_id:
                    i['read'] = True
            self.save()

    def add(self, item):
        """Добавить или склеить с записью о том же ответе, пришедшей другим путём."""
        with self.lock:
            for old in reversed(self.items):
                if item['time'] - old['time'] > MERGE_WINDOW:
                    break
                if old['app'] == item['app'] and old['origin'] != item['origin'] and not old.get('read') \
                        and old.get('agent') == item.get('agent'):
                    # у хука — текст ответа, у уведомления — название чата: взять лучшее из обоих
                    if item['origin'] == 'toast':
                        old['title'] = item['title'] or old['title']
                        old['body'] = old['body'] or item['body']
                    else:
                        old['body'] = item['body'] or old['body']
                    self.save()
                    return None
            self.items.append(item)
            self.items = self.items[-KEEP:]
            self.save()
        self.on_new(dict(item))
        return item

    # ---- хуки агентов
    def from_hook(self, source, ev):
        if ev.get('hook_event_name') != 'Stop' or ev.get('stop_hook_active'):
            return None
        app = HOOK_APP.get(source, source)
        if senders.foreground_exe() in senders.APPS.get(app, {}).get('exes', ()):
            return None      # человек и так смотрит в это окно
        text = ev.get('last_assistant_message') or last_reply(ev.get('transcript_path'))
        folder = os.path.basename(str(ev.get('cwd') or '').rstrip('\\/'))
        who = 'claude-code' if source == 'claude' else source
        return self.add(dict(id=f'h{time.time_ns()}', source=who, app=app, origin='hook', agent=True,
                             title=f'Папка {folder}' if folder else NAMES.get(who, who),
                             body=short(text), time=time.time(), cwd=ev.get('cwd')))

    # ---- ChatGPT дописал ответ (см. chatgpt_watch)
    def from_watch(self, prompt):
        body = f'Ответ на «{short(prompt, 120)}» готов' if prompt else 'Ответ готов'
        return self.add(dict(id=f'w{time.time_ns()}', source='chatgpt', app='chatgpt', origin='watch', agent=False,
                             title='ChatGPT', body=body, time=time.time()))

    # ---- уведомления Windows
    def poll_toasts(self):
        try:
            con = sqlite3.connect(f'file:{WPN_DB}?mode=ro', uri=True, timeout=1)
        except sqlite3.Error:
            self.toasts_ok = False
            return
        try:
            if self.last_toast_id is None:          # первый запуск: старые уведомления не показывать
                row = con.execute('select max(Id) from Notification').fetchone()
                self.last_toast_id = row[0] or 0
                with self.lock:
                    self.save()
            rows = con.execute(
                "select n.Id, h.PrimaryId, n.Payload from Notification n join NotificationHandler h "
                "on h.RecordId = n.HandlerId where n.Id > ? and n.Type = 'toast' order by n.Id",
                (self.last_toast_id,)).fetchall()
            self.toasts_ok = True
        except sqlite3.Error:
            self.toasts_ok = False
            return
        finally:
            con.close()
        for nid, handler, payload in rows:
            self.last_toast_id = max(self.last_toast_id, nid)
            app = next((a for key, a in HANDLERS if key in str(handler).lower()), None)
            if app:
                item = parse_toast(app, payload)
                if item:
                    self.add(item)
        if rows:
            with self.lock:
                self.save()

    def run(self, stop):
        while not stop():
            try:
                self.poll_toasts()
            except Exception:   # noqa: BLE001 — база может быть занята или в новом формате
                self.toasts_ok = False
            time.sleep(POLL)

    def toast_settings(self):
        """{'chatgpt': bool, 'claude': bool} — разрешены ли приложению уведомления в Windows."""
        out = {}
        try:
            con = sqlite3.connect(f'file:{WPN_DB}?mode=ro', uri=True, timeout=1)
            con.text_factory = bytes
            for rid, primary in con.execute('select RecordId, PrimaryId from NotificationHandler'):
                app = next((a for key, a in HANDLERS if key in primary.decode('utf-8', 'replace').lower()), None)
                if not app or '!' in primary.decode('utf-8', 'replace') and not primary.endswith((b'!App', b'!ChatGPT')):
                    continue
                row = con.execute("select Value from HandlerSettings where HandlerId = ? and SettingKey = 's:toast'",
                                  (rid,)).fetchone()
                on = row is None or row[0] != 0
                out[app] = out.get(app, False) or on
            con.close()
        except sqlite3.Error:
            pass
        return out


def parse_toast(app, payload):
    raw = payload.decode('utf-8', 'replace') if isinstance(payload, bytes) else str(payload or '')
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return None
    texts = [t.text or '' for t in root.iter('text')]
    header = root.find('header')
    title = (header.get('title') if header is not None else None) or (texts[0] if texts else '')
    body = texts[1] if len(texts) > 1 else ''
    if any(s in ' '.join(texts).lower() for s in SKIP):
        return None
    agent = header is not None and str(header.get('id', '')).startswith('session-')   # сессия Claude Code
    if body.strip().lower() in GENERIC:
        body = ''
    return dict(id=f't{time.time_ns()}', source='claude-code' if agent else app, app=app, origin='toast',
                agent=agent, title=short(title, 80) or NAMES[app], body=short(body), time=time.time(),
                launch=root.get('launch'))


def last_reply(path, max_bytes=400_000):
    """Последний текст ассистента из файла переписки Claude Code (JSONL)."""
    if not path or not os.path.isfile(path):
        return ''
    try:
        with open(path, 'rb') as fh:
            fh.seek(max(0, os.path.getsize(path) - max_bytes))
            lines = fh.read().decode('utf-8', 'replace').splitlines()
    except OSError:
        return ''
    for line in reversed(lines):
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        msg = rec.get('message') if isinstance(rec, dict) else None
        if rec.get('type') != 'assistant' or not isinstance(msg, dict):
            continue
        content = msg.get('content')
        if isinstance(content, str) and content.strip():
            return content
        if isinstance(content, list):
            text = ' '.join(c.get('text', '') for c in content if isinstance(c, dict) and c.get('type') == 'text')
            if text.strip():
                return text
    return ''


def open_item(item):
    """Перейти туда, откуда пришёл ответ: окно приложения, иначе запустить его, иначе сайт."""
    app = senders.apps().get(item.get('app')) or {}
    launch = str(item.get('launch') or '')
    proto = app.get('protocol')
    if proto and launch.startswith(proto + '://') and senders.protocol_installed(proto):
        os.startfile(launch)                 # ссылка из уведомления — сразу в нужный чат
        return
    if senders.windows_of(app.get('exes', ())):
        senders.bring_forward(app['exes'])
        return
    if proto and senders.protocol_installed(proto):
        os.startfile(f'{proto}://')
        return
    site = {'chatgpt': 'https://chatgpt.com', 'claude': 'https://claude.ai'}.get(item.get('app'))
    if site:
        import webbrowser
        webbrowser.open(site)
