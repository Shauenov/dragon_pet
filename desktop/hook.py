"""Хук для Claude Code и Codex: передаёт событие агента питомцу на рабочем столе.

Агент запускает его на каждое событие и подаёт JSON события в stdin.
Скрипт переводит событие в состояние питомца и отправляет его на
http://127.0.0.1:47823/state. Если питомец не запущен — молча выходит:
хук никогда не мешает работе агента (всегда код 0, ничего в stdout).

    python hook.py claude     # из хуков Claude Code
    python hook.py codex      # из хуков Codex
"""
import json
import sys
import urllib.request

PORT = 47823

# событие агента -> состояние питомца (pet.json -> states)
EVENTS = {
    'SessionStart': 'greeting',
    'UserPromptSubmit': 'thinking',
    'PreToolUse': 'working',
    'PostToolUse': 'working',
    'SubagentStart': 'working',
    'PreModelRequest': 'thinking',
    'PermissionRequest': 'waiting',   # оба агента: ждёт разрешения
    'Notification': 'waiting',        # Claude Code: ждёт разрешения или ответа
    'Stop': 'success',
    'StopFailure': 'error',           # Claude Code: ход оборвался ошибкой API
    'Interrupt': 'idle',
    'SessionEnd': 'idle',
}


def state_for(ev):
    name = ev.get('hook_event_name', '')
    if name == 'PostToolUse':
        resp = ev.get('tool_response')
        if isinstance(resp, dict) and (resp.get('is_error') or resp.get('error')):
            return 'error'
    if name == 'Notification':
        # «ждёт тебя» — только когда агент правда ждёт решения; «вход выполнен», «простаивает» и т.п. — не повод
        kind = ev.get('notification_type')
        if kind is not None and kind not in ('permission_prompt', 'elicitation_dialog'):
            return None
    return EVENTS.get(name)


def read_stdin():
    """stdin целиком. В exe без консоли sys.stdin бывает None — тогда читаем дескриптор напрямую."""
    if sys.stdin is not None and getattr(sys.stdin, 'buffer', None):
        return sys.stdin.buffer.read()
    import ctypes
    from ctypes import wintypes
    k = ctypes.windll.kernel32
    k.GetStdHandle.restype = wintypes.HANDLE
    h = k.GetStdHandle(-10)                      # STD_INPUT_HANDLE
    if not h or h == wintypes.HANDLE(-1).value:
        return b''
    out, buf, n = bytearray(), ctypes.create_string_buffer(65536), wintypes.DWORD()
    while k.ReadFile(h, buf, len(buf), ctypes.byref(n), None) and n.value:
        out += buf.raw[:n.value]
    return bytes(out)


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    source = argv[0] if argv else 'agent'
    try:
        ev = json.loads(read_stdin().decode('utf-8') or '{}')
    except (ValueError, OSError):
        return
    state = state_for(ev)
    if not state:
        return
    body = json.dumps({'state': state, 'source': source, 'event': ev.get('hook_event_name'),
                       'session': ev.get('session_id'), 'tool': ev.get('tool_name')}).encode()
    req = urllib.request.Request(f'http://127.0.0.1:{PORT}/state', body,
                                 {'Content-Type': 'application/json'})
    try:
        urllib.request.urlopen(req, timeout=0.5).close()
    except OSError:
        pass   # питомец не запущен — это нормально


def run(argv=None):
    """Точка входа хука: никогда не падает и не мешает агенту."""
    try:
        main(argv)
    except Exception:   # noqa: BLE001
        pass
    sys.exit(0)


if __name__ == '__main__':
    run()
