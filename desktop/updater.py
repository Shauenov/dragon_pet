"""Самообновление Беззубика.

Питомец раз в несколько часов читает desktop/update.json из репозитория на GitHub:

    {
      "version": "1.1.0",
      "exe_url": "https://github.com/Shauenov/dragon_pet/releases/latest/download/Bezzubik.exe",
      "notes": "что нового — одной фразой",
      "apps": {"claude": {"link": "claude://claude.ai/new?q={}"}}
    }

  * version новее своей — питомец предлагает обновиться; новый exe скачивается,
    проверяется и запускается, а он сам заменяет старый (pet_app.self_install);
  * apps — поправки ссылок ChatGPT и Claude: если приложения поменяют формат,
    достаточно исправить update.json, и у человека всё починится без нового exe;
  * behaviors — новые сценки для дракона (формат — в behaviors.py), тоже без нового exe.

Нет интернета или файла — молча работаем как есть.
"""
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

from senders import REMOTE
from version import VERSION

UPDATE_URL = 'https://raw.githubusercontent.com/Shauenov/dragon_pet/main/desktop/update.json'
FROZEN = getattr(sys, 'frozen', False)


def vtuple(v):
    try:
        return tuple(int(x) for x in str(v).split('.'))
    except ValueError:
        return (0,)


def fetch(url=UPDATE_URL, timeout=8):
    req = urllib.request.Request(url, headers={'User-Agent': f'Bezzubik/{VERSION}', 'Cache-Control': 'no-cache'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read(256 * 1024).decode('utf-8'))


def check():
    """Вернуть {'status': 'new'|'current'|'offline', ...}. Поправки ссылок сохраняются сразу."""
    try:
        info = fetch()
    except Exception as ex:   # noqa: BLE001 — нет сети, нет файла, кривой JSON
        return {'status': 'offline', 'error': str(ex)}
    if not isinstance(info, dict):
        return {'status': 'offline', 'error': 'update.json не объект'}
    remote = {k: info[k] for k in ('apps', 'behaviors') if isinstance(info.get(k), dict)}
    if remote:
        os.makedirs(os.path.dirname(REMOTE), exist_ok=True)
        with open(REMOTE, 'w', encoding='utf-8') as fh:
            json.dump(remote, fh, ensure_ascii=False, indent=2)
    newer = vtuple(info.get('version')) > vtuple(VERSION)
    return {'status': 'new' if newer else 'current', 'version': info.get('version'),
            'notes': info.get('notes', ''), 'exe_url': info.get('exe_url')}


def download_and_run(info, progress=None):
    """Скачать новый exe, проверить, что это программа, и запустить: он сам заменит этот."""
    if not FROZEN:
        raise RuntimeError('это запуск из исходников — обновите их: git pull')
    url = info.get('exe_url') or ''
    if not url.startswith('https://'):
        raise RuntimeError('в update.json нет ссылки на exe')
    path = os.path.join(tempfile.gettempdir(), 'Bezzubik-update.exe')
    req = urllib.request.Request(url, headers={'User-Agent': f'Bezzubik/{VERSION}'})
    with urllib.request.urlopen(req, timeout=60) as r, open(path, 'wb') as out:
        total = int(r.headers.get('Content-Length') or 0)
        got = 0
        while True:
            chunk = r.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            got += len(chunk)
            if progress and total:
                progress(got / total)
    with open(path, 'rb') as fh:
        head = fh.read(2)
    if head != b'MZ' or os.path.getsize(path) < 5_000_000:
        os.remove(path)
        raise RuntimeError('скачался не тот файл — попробуйте позже')
    subprocess.Popen([path], close_fds=True)
