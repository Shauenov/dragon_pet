"""Сценки, которые Беззубик разыгрывает сам, пока его не трогают.

Сценка — короткий список шагов:
    ["anim", "wave"]              проиграть анимацию один раз
    ["loop", "eat", 3.5]          крутить зацикленную анимацию N секунд
    ["walk", 1.0]                 пройтись в случайное место рядом с домом (доля радиуса прогулки)
    ["fly", 1.4]                  взлететь, перелететь, приземлиться
    ["home"]                      вернуться домой пешком
    ["to_cursor"]                 подойти поближе к курсору
    ["gaze", [4, 3, 2], 0.2]      смотреть по направлениям (0 — вверх, 4 — вправо, 8 — вниз, 12 — влево)

Чтобы не повторяться, последние сценки не выбираются снова, а ночью он спокойнее.
Новые сценки приходят с обновлением (поле "behaviors" в update.json) — без нового exe.
"""
import datetime
import json
import random
from collections import deque

LOOK_AROUND = [4, 4, 3, 2, 1, 0, 15, 14, 13, 12, 12, 13, 14, 15, 0, 2, 4]

DEFAULT = {
    'wave':         dict(weight=4, calm=True,  steps=[['anim', 'wave']]),
    'hop':          dict(weight=4, calm=False, steps=[['anim', 'jump']]),
    'double_hop':   dict(weight=2, calm=False, steps=[['anim', 'jump'], ['anim', 'jump']]),
    'snack':        dict(weight=3, calm=True,  steps=[['loop', 'eat', 3.5]]),
    'fishing':      dict(weight=4, calm=True,  steps=[['anim', 'toss_fish'], ['anim', 'fish_hug']]),
    'fish_dinner':  dict(weight=3, calm=True,  steps=[['anim', 'toss_fish'], ['anim', 'fish_hug'], ['loop', 'eat', 3]]),
    'curious':      dict(weight=3, calm=True,  steps=[['anim', 'inspect']]),
    'bored':        dict(weight=2, calm=True,  steps=[['loop', 'wait', 4]]),
    'look_around':  dict(weight=4, calm=True,  steps=[['gaze', LOOK_AROUND, 0.22]]),
    'stargaze':     dict(weight=2, calm=True,  steps=[['gaze', [0, 1, 0, 15, 0, 1, 0], 0.6]]),
    'stroll':       dict(weight=6, calm=True,  steps=[['walk', 1.0]]),
    'patrol':       dict(weight=3, calm=False, steps=[['walk', 1.0], ['gaze', [12, 13, 14, 0, 2, 3, 4], 0.25],
                                                      ['home']]),
    'go_home':      dict(weight=3, calm=True,  steps=[['home']]),
    'flight':       dict(weight=3, calm=False, steps=[['fly', 1.4]]),
    'hover':        dict(weight=2, calm=False, steps=[['anim', 'takeoff'], ['loop', 'hover', 2.5], ['anim', 'land']]),
    'fly_and_wave': dict(weight=2, calm=False, steps=[['fly', 1.2], ['anim', 'wave']]),
    'dance':        dict(weight=2, calm=False, steps=[['anim', 'jump'], ['anim', 'wave'], ['anim', 'jump']]),
    'visit_cursor': dict(weight=3, calm=True,  steps=[['to_cursor'], ['anim', 'wave']]),
    'oops':         dict(weight=1, calm=False, steps=[['anim', 'fail'], ['anim', 'jump']]),
    'walk_and_eat': dict(weight=2, calm=True,  steps=[['walk', 0.8], ['loop', 'eat', 3]]),
    'rest':         dict(weight=5, calm=True,  steps=[]),       # просто постоять, глядя за курсором
}

KINDS = {'anim': 2, 'loop': 3, 'walk': 2, 'fly': 2, 'home': 1, 'to_cursor': 1, 'gaze': 3}


def valid(behavior, anims):
    """Проверить сценку из update.json: неизвестные шаги и анимации отбрасывают её целиком."""
    if not isinstance(behavior, dict) or not isinstance(behavior.get('steps'), list):
        return False
    w = behavior.get('weight', 1)
    if not isinstance(w, (int, float)) or not 0 <= w <= 20:
        return False
    for st in behavior['steps']:
        if not isinstance(st, list) or not st or KINDS.get(st[0]) != len(st):
            return False
        kind = st[0]
        if kind in ('anim', 'loop') and st[1] not in anims:
            return False
        if kind == 'loop' and not (isinstance(st[2], (int, float)) and 0 < st[2] <= 20):
            return False
        if kind in ('walk', 'fly') and not (isinstance(st[1], (int, float)) and 0 < st[1] <= 2):
            return False
        if kind == 'gaze' and not (isinstance(st[1], list) and st[1] and len(st[1]) <= 40
                                   and all(isinstance(a, int) and 0 <= a < 16 for a in st[1])
                                   and isinstance(st[2], (int, float)) and 0.05 <= st[2] <= 2):
            return False
    return len(behavior['steps']) <= 12


class Repertoire:
    def __init__(self, anims, remote_path):
        self.anims, self.remote_path = anims, remote_path
        self.recent = deque(maxlen=6)
        self.reload()

    def reload(self):
        self.all = {k: v for k, v in DEFAULT.items() if valid(v, self.anims)}
        try:
            with open(self.remote_path, encoding='utf-8') as fh:
                extra = json.load(fh).get('behaviors') or {}
        except (OSError, ValueError, AttributeError):
            extra = {}
        if isinstance(extra, dict):
            for name, b in extra.items():
                if isinstance(name, str) and valid(b, self.anims):
                    self.all[name] = b
        return len(self.all)

    def pick(self, hour=None):
        hour = datetime.datetime.now().hour if hour is None else hour
        night = hour >= 23 or hour < 7
        pool = [(k, v) for k, v in self.all.items() if k not in self.recent]
        if not pool:
            self.recent.clear()
            pool = list(self.all.items())
        weights = [v.get('weight', 1) * (0.25 if night and not v.get('calm', True) else 1) for _, v in pool]
        if not any(weights):
            weights = [1] * len(pool)
        name = random.choices([k for k, _ in pool], weights)[0]
        self.recent.append(name)
        return name, [list(s) for s in self.all[name]['steps']]

    def pause(self, hour=None):
        """Сколько отдыхать до следующей сценки: то коротко, то подольше; ночью дольше."""
        hour = datetime.datetime.now().hour if hour is None else hour
        night = hour >= 23 or hour < 7
        base = random.choice([(4, 8), (6, 12), (10, 20)])
        return random.uniform(*base) * (1.8 if night else 1)
