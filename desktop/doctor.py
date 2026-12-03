"""Самопроверка Беззубика: что работает, что нет и что с этим сделать.

Проверки ничего не меняют и ничего не отправляют. У каждой проблемы — понятный
план («дорожная карта») и, где можно, кнопка, которая чинит сама.
"""
import os
import time
import tkinter as tk
import webbrowser

import install
import senders
import ui
from version import VERSION

OK, WARN, BAD = 'ok', 'warn', 'bad'
ICON = {OK: '✓', WARN: '!', BAD: '✗'}
SITES = {'chatgpt': 'https://chatgpt.com', 'claude': 'https://claude.ai', 'codex': 'https://chatgpt.com/codex'}
NAMES = dict(senders.TARGETS)


def ago(ts):
    m = int((time.time() - ts) / 60)
    if m < 1:
        return 'только что'
    if m < 60:
        return f'{m} мин назад'
    if m < 60 * 24:
        return f'{m // 60} ч назад'
    return f'{m // 1440} дн назад'


def check_target(key, results, pet):
    app = senders.apps()[key]
    name = NAMES[key]
    installed = senders.protocol_installed(app['protocol'])
    last = results.get(key)
    actions = []
    if installed:
        base = f'{name}: приложение установлено.'
        level = OK
    elif app.get('web'):
        base = f'{name}: приложения нет — буду открывать сайт в браузере.'
        level = WARN
        actions.append((f'Открыть {SITES[key].split("//")[1]}', lambda: webbrowser.open(SITES[key])))
    else:
        base = f'{name}: нужно приложение ChatGPT (там есть Codex).'
        return dict(level=WARN, text=base, steps=['Установите ChatGPT для Windows из Microsoft Store.'],
                    actions=[('Открыть Microsoft Store', lambda: os.startfile('ms-windows-store://search/?query=ChatGPT'))])
    steps = []
    if last and last.get('ok'):
        how = {'link': 'напрямую', 'paste': 'через вставку', 'web': 'через сайт'}.get(last.get('method'), '')
        base += f' Последний вопрос отнёс {how}, {ago(last["time"])}.'
    elif last:
        level = BAD
        base += f' Последний раз не вышло ({ago(last["time"])}): {last.get("error")}.'
        steps = [
            f'Откройте {name} и проверьте, что вы вошли в свой аккаунт.',
            'Нажмите «Попробовать заново» — я забуду старые способы и подберу новый.',
            'Если не помогло — нажмите «Проверить обновления» вверху: возможно, меня уже починили.',
            'Если и это не помогло — нажмите «Открыть журнал» и отправьте файл тому, кто дал вам Беззубика.',
        ]
        actions.append(('Попробовать заново', lambda: (senders.forget_methods(), pet.doctor_refresh())))
    if not installed and app.get('web'):
        steps = steps or [f'Один раз войдите в аккаунт на сайте {SITES[key].split("//")[1]} — дальше я всё сделаю сам.']
    return dict(level=level, text=base, steps=steps, actions=actions)


def diagnose(pet, update_info):
    items = []
    # обновления
    st = update_info.get('status')
    if st == 'new':
        items.append(dict(level=WARN, text=f'Есть новая версия {update_info.get("version")} (у вас {VERSION}). '
                                           f'{update_info.get("notes", "")}',
                          steps=['Нажмите «Обновить» — скачаю и перезапущусь сам, это около минуты.'],
                          actions=[('Обновить', pet.update_now)]))
    elif st == 'current':
        items.append(dict(level=OK, text=f'Версия {VERSION} — самая свежая.', steps=[], actions=[]))
    elif '404' in str(update_info.get('error', '')):
        items.append(dict(level=OK, text=f'Версия {VERSION}. Новых версий пока не выкладывали.', steps=[],
                          actions=[]))
    else:
        items.append(dict(level=WARN, text=f'Версия {VERSION}. Проверить обновления не удалось (нет интернета?).',
                          steps=[], actions=[('Проверить ещё раз', pet.doctor_refresh)]))
    # куда носить вопросы
    results = senders.load_state().get('results', {})
    for key, _ in senders.TARGETS:
        items.append(check_target(key, results, pet))
    # автозапуск
    if install.autostart_on():
        items.append(dict(level=OK, text='Запускаюсь вместе с Windows.', steps=[], actions=[]))
    else:
        items.append(dict(level=WARN, text='Не запускаюсь вместе с Windows — после перезагрузки меня не будет.',
                          steps=[], actions=[('Включить', pet.enable_autostart)]))
    # горячая клавиша
    if pet.hotkey_ok is False:
        items.append(dict(level=WARN, text='Ctrl+Alt+D занято другой программой.',
                          steps=['Ничего страшного: просто нажимайте на меня мышкой.'], actions=[]))
    # уведомления «ответ готов»
    notes = getattr(pet, 'notes', None)
    if notes is not None:
        if notes.toasts_ok is False:
            items.append(dict(level=WARN, text='Не могу читать уведомления Windows — про готовые ответы Claude '
                                               'узнаю только от агентов.', steps=[], actions=[]))
        else:
            off = [NAMES[a] for a, on in notes.toast_settings().items() if not on and a != 'chatgpt']
            if off:
                items.append(dict(level=WARN, text=f'{", ".join(off)}: уведомления выключены в Windows — '
                                                   'не узнаю, когда там готов ответ.',
                                  steps=['Нажмите «Открыть настройки» и включите уведомления для этих программ.'],
                                  actions=[('Открыть настройки', lambda: os.startfile('ms-settings:notifications'))]))
            else:
                items.append(dict(level=OK, text='Показываю значок, когда ChatGPT или Claude дописали ответ.',
                                  steps=['Про ChatGPT узнаю сам: замечаю, когда он дописал ответ, '
                                         'а вы в это время в другом окне.'], actions=[]))
    # агенты (Claude Code, Codex) — только если они есть
    for src, path, label in (('claude', install.CLAUDE_SETTINGS, 'Claude Code'),
                             ('codex', install.CODEX_HOOKS, 'Codex')):
        if not os.path.isdir(os.path.dirname(path)):
            continue
        if install.hooks_installed(path):
            text = f'{label}: показываю, чем он занят.'
            steps = ['В Codex новые хуки нужно один раз одобрить: Settings > Hooks.'] if src == 'codex' else []
            items.append(dict(level=OK, text=text, steps=steps, actions=[]))
        else:
            items.append(dict(level=WARN, text=f'{label} есть, но я не вижу, чем он занят.', steps=[],
                              actions=[('Подключить', lambda p=path, s=src: (install.set_hooks(p, s, True),
                                                                             pet.doctor_refresh()))]))
    return items


class DoctorWindow:
    WIDTH = 500

    def __init__(self, pet):
        self.pet = pet
        self.w = None

    def open(self, items):
        if self.w is None or not self.w.winfo_exists():
            self.w = tk.Toplevel(self.pet.root)
            self.w.title('Беззубик: самопроверка')
            self.w.attributes('-topmost', True)
            self.w.configure(bg=ui.OAT)
            self.w.resizable(False, False)
        for child in self.w.winfo_children():
            child.destroy()
        box = tk.Frame(self.w, bg=ui.OAT, padx=20, pady=16)
        box.pack(fill='both')
        bad = sum(i['level'] == BAD for i in items)
        warn = sum(i['level'] == WARN for i in items)
        title = 'Всё в порядке' if not bad and not warn else ('Нужно кое-что поправить' if bad else
                                                             'Работаю, есть пара советов')
        head = tk.Frame(box, bg=ui.OAT)
        head.pack(fill='x')
        tk.Label(head, text=title, bg=ui.OAT, fg=ui.BARK, font=ui.font(16, 'bold')).pack(side='left')
        for label, cmd in (('Проверить ещё раз', self.pet.doctor_refresh), ('Журнал', self.pet.open_log)):
            lnk = ui.link(head, label, ui.OAT, fnt=ui.font(10))
            lnk.bind('<Button-1>', lambda e, c=cmd: c(), add='+')
            lnk.pack(side='right', padx=(12, 0))
        for it in items:
            self.row(box, it)
        tk.Label(box, text=f'Беззубик {VERSION}', bg=ui.OAT, fg=ui.WALNUT, font=ui.font(9)).pack(anchor='e',
                                                                                              pady=(12, 0))
        ui.style_window(self.w, caption=ui.OAT)
        self.w.deiconify()
        self.w.lift()
        self.w.focus_force()

    def row(self, box, it):
        c = ui.Card(box, ui.OAT, ui.LINEN, radius=12, pad=(14, 10))
        c.pack(fill='x', pady=(10, 0))
        f = c.inner
        line = tk.Frame(f, bg=ui.LINEN)
        line.pack(fill='x')
        tk.Label(line, text=ICON[it['level']], bg=ui.LINEN, fg=ui.STATUS[it['level']], font=ui.font(13, 'bold'),
                 width=2, anchor='nw').pack(side='left', anchor='n')
        body = tk.Frame(line, bg=ui.LINEN)
        body.pack(side='left', fill='x', expand=True)
        tk.Label(body, text=it['text'], bg=ui.LINEN, fg=ui.BARK, font=ui.font(11), wraplength=self.WIDTH - 70,
                 justify='left', anchor='w').pack(anchor='w', fill='x')
        for n, step in enumerate(it['steps'], 1):
            prefix = f'{n}. ' if len(it['steps']) > 1 else ''
            tk.Label(body, text=prefix + step, bg=ui.LINEN, fg=ui.WALNUT, font=ui.font(10),
                     wraplength=self.WIDTH - 80, justify='left', anchor='w').pack(anchor='w', pady=(3, 0))
        if it['actions']:
            bar = tk.Frame(body, bg=ui.LINEN)
            bar.pack(anchor='w', pady=(8, 0))
            for label, cmd in it['actions']:
                b = ui.pill(bar, label, ui.SADDLE, ui.ON_SADDLE, ui.LINEN, fnt=ui.font(10, 'bold'), h=26, padx=12)
                b.bind('<Button-1>', lambda e, c=cmd: c())
                b.bind('<Enter>', lambda e, b=b: ui.repaint_pill(b, ui.SADDLE_HOVER, ui.ON_SADDLE))
                b.bind('<Leave>', lambda e, b=b: ui.repaint_pill(b, ui.SADDLE, ui.ON_SADDLE))
                b.pack(side='left', padx=(0, 6))
        c.layout(self.WIDTH)
