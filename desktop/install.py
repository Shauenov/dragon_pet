"""Подключить питомца к агентам и к автозапуску Windows (и отключить обратно).

    python desktop/install.py hooks        # хуки Claude Code (~/.claude/settings.json) и Codex (~/.codex/hooks.json)
    python desktop/install.py autostart    # ярлык в автозагрузке: питомец стартует вместе с Windows
    python desktop/install.py uninstall    # убрать и то и другое

Хук — встроенный в Windows curl: он за доли секунды передаёт событие агента
питомцу (POST /hook/<агент>), а разбирает событие сам питомец. Агент не ждёт
запуска Python, а если питомец выключен — хук молча завершается с кодом 0.

Перед изменением файла рядом кладётся копия *.bak-pitomec. Чужие хуки не трогаются.
"""
import json
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.expanduser('~')
PORT = 47823
FROZEN = getattr(sys, 'frozen', False)          # собран в Bezzubik.exe
if FROZEN:
    EXE, APP_ARGS = sys.executable, ''
else:
    EXE = os.path.join(os.path.dirname(sys.executable), 'pythonw.exe')   # без мигающей консоли
    APP_ARGS = '"' + os.path.join(HERE, 'pet_app.py') + '"'

CLAUDE_SETTINGS = os.path.join(HOME, '.claude', 'settings.json')
CODEX_HOOKS = os.path.join(HOME, '.codex', 'hooks.json')
APPDATA = os.environ.get('APPDATA', '')
STARTUP_LNK = os.path.join(APPDATA, r'Microsoft\Windows\Start Menu\Programs\Startup', 'Беззубик.lnk')
MENU_LNK = os.path.join(APPDATA, r'Microsoft\Windows\Start Menu\Programs', 'Беззубик.lnk')

EVENTS = {
    'claude': ['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'Notification', 'Stop',
               'SessionEnd'],
    'codex': ['SessionStart', 'UserPromptSubmit', 'PreToolUse', 'PostToolUse', 'PermissionRequest', 'Stop',
              'Interrupt', 'SessionEnd'],
}
TOOL_EVENTS = {'PreToolUse', 'PostToolUse', 'PermissionRequest'}
HOOK_URL = f'127.0.0.1:{PORT}/hook/'


def command(source):
    # Проверено в bash, PowerShell 5 и cmd: «@-» в кавычках (иначе PowerShell его не разберёт).
    # Claude Code на Windows запускает хуки в Git Bash — там можно гасить ошибку, когда питомец выключен.
    # Оболочку Codex на Windows документация не называет, поэтому для него форма без хвоста.
    base = f'curl.exe -s -m 1 --data-binary "@-" http://{HOOK_URL}{source}'
    return base + ' >/dev/null 2>&1 || true' if source == 'claude' else base


def load(path):
    if not os.path.exists(path):
        return {}
    with open(path, encoding='utf-8') as fh:
        return json.load(fh)


def save(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if os.path.exists(path):
        shutil.copy2(path, path + '.bak-pitomec')
    with open(path, 'w', encoding='utf-8') as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
        fh.write('\n')


def is_ours(cmd):
    """Наш хук: нынешний (curl на порт питомца) или прежний (hook.py / --hook)."""
    low = cmd.lower()
    return HOOK_URL in low or ('hook.py' in low and 'pitomec' in low) or ('--hook ' in low and 'bezzubik' in low)


def strip_ours(hooks):
    """Убрать наши записи, оставив чужие; пустые группы и события выкинуть."""
    out = {}
    for ev, groups in hooks.items():
        kept = []
        for g in groups:
            hs = [h for h in g.get('hooks', []) if not is_ours(h.get('command', ''))]
            if hs:
                kept.append({**g, 'hooks': hs})
        if kept:
            out[ev] = kept
    return out


def hooks_installed(path):
    try:
        hooks = load(path).get('hooks', {})
    except (OSError, ValueError):
        return False
    return any(is_ours(h.get('command', '')) for groups in hooks.values() for g in groups
               for h in g.get('hooks', []))


def set_hooks(path, source, on):
    data = load(path)
    if not on and 'hooks' not in data:
        return
    hooks = strip_ours(data.get('hooks', {}))
    if on:
        for ev in EVENTS[source]:
            group = {'hooks': [{'type': 'command', 'command': command(source), 'timeout': 5}]}
            if ev in TOOL_EVENTS:
                group = {'matcher': '*', **group}
            hooks.setdefault(ev, []).append(group)
    if hooks:
        data['hooks'] = hooks
    else:
        data.pop('hooks', None)
    save(path, data)
    print(('подключено:' if on else 'отключено:'), path)


def make_shortcut(lnk, exe=None, args=None):
    exe = exe or EXE
    args = APP_ARGS if args is None else args
    ps = ("$s=(New-Object -ComObject WScript.Shell).CreateShortcut($env:LNK);"
          "$s.TargetPath=$env:EXE;if($env:ARGS){$s.Arguments=$env:ARGS};$s.WorkingDirectory=$env:WD;"
          "if($env:ICO){$s.IconLocation=$env:ICO};"
          "$s.Description='Беззубик на рабочем столе';$s.Save()")
    # из исходников ярлык вёл бы на pythonw со значком Python — дать ему значок дракона
    ico = os.path.join(APPDATA, 'Bezzubik', 'tray2.ico')
    ico = ico if not FROZEN and os.path.exists(ico) else ''
    env = {**os.environ, 'LNK': lnk, 'EXE': exe, 'ARGS': args, 'WD': os.path.dirname(exe), 'ICO': ico}
    os.makedirs(os.path.dirname(lnk), exist_ok=True)
    subprocess.run(['powershell', '-NoProfile', '-Command', ps], env=env, check=True,
                   creationflags=0x08000000)    # CREATE_NO_WINDOW


def set_autostart(on):
    if on:
        make_shortcut(STARTUP_LNK)
        print('автозапуск:', STARTUP_LNK)
    elif os.path.exists(STARTUP_LNK):
        os.remove(STARTUP_LNK)
        print('автозапуск выключен')


def autostart_on():
    return os.path.exists(STARTUP_LNK)


def install_all():
    """Всё сразу — для первого запуска exe. Хуки ставим, только если агент есть на компьютере."""
    if os.path.isdir(os.path.join(HOME, '.claude')):
        set_hooks(CLAUDE_SETTINGS, 'claude', True)
    if os.path.isdir(os.path.join(HOME, '.codex')):
        set_hooks(CODEX_HOOKS, 'codex', True)
    set_autostart(True)


def desktop_dir():
    import ctypes
    buf = ctypes.create_unicode_buffer(260)
    ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buf)   # CSIDL_DESKTOPDIRECTORY
    return buf.value or os.path.join(HOME, 'Desktop')


def desktop_lnk():
    return os.path.join(desktop_dir(), 'Беззубик.lnk')


UNINSTALL_KEY = r'Software\Microsoft\Windows\CurrentVersion\Uninstall\Bezzubik'


def register_app(exe, version):
    """Показать Беззубика в «Параметры → Приложения», чтобы его можно было удалить как обычную программу."""
    import winreg
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as k:
        for name, value in (('DisplayName', 'Беззубик'), ('DisplayVersion', version), ('Publisher', 'Беззубик'),
                            ('DisplayIcon', exe), ('InstallLocation', os.path.dirname(exe)),
                            ('UninstallString', f'"{exe}" --uninstall')):
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, value)
        for name, value in (('NoModify', 1), ('NoRepair', 1),
                            ('EstimatedSize', max(1, os.path.getsize(exe) // 1024))):
            winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, value)


def unregister_app():
    import winreg
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY)
    except OSError:
        pass


def uninstall_all():
    """Убрать хуки, автозапуск, ярлыки и запись в «Приложениях». Чужие хуки и настройки не трогаются."""
    for path, src in ((CLAUDE_SETTINGS, 'claude'), (CODEX_HOOKS, 'codex')):
        try:
            set_hooks(path, src, False)
        except (OSError, ValueError):
            pass
    set_autostart(False)
    for lnk in (desktop_lnk(), MENU_LNK):
        if os.path.exists(lnk):
            os.remove(lnk)
    unregister_app()


def main():
    what = sys.argv[1] if len(sys.argv) > 1 else ''
    if what == 'hooks':
        set_hooks(CLAUDE_SETTINGS, 'claude', True)
        set_hooks(CODEX_HOOKS, 'codex', True)
        print('Codex попросит одобрить новые хуки: /hooks в CLI или «Settings > Hooks» в приложении.')
    elif what == 'autostart':
        set_autostart(True)
    elif what == 'uninstall':
        uninstall_all()
    else:
        sys.exit(__doc__)


if __name__ == '__main__':
    main()
