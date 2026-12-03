"""Сборка питомца из готовых кадров.

Источник правды:
  * out/frames/<анимация>_NN.png — кадры (их пишут slice_refs.py и add_fish_scene.py);
  * pet.json — порядок и скорость анимаций, состояния ИИ, раскладка листа Codex.

Пишет (всё это можно удалить и пересобрать):
  * out/atlas.png, out/sheets/*.png, out/manifest.json — для pet.html / preview.html
    и любых интеграций (в manifest попадают состояния ИИ из pet.json);
  * out/codex_pet.png (1536×2288, со взглядом) и out/codex_pet_1872.png
    (1536×1872, официальный размер для загрузки) — листы для ChatGPT/Codex Pets.

Запуск:  python sprite_env/build.py
"""
import json
import os
import re
import sys

import numpy as np
from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import pixelkit as pk  # noqa: E402

OUT = os.path.join(HERE, 'out')
FRAMES = os.path.join(OUT, 'frames')


def load_pet():
    with open(os.path.join(HERE, 'pet.json'), encoding='utf-8') as fh:
        return json.load(fh)


def frame_count(name):
    pat = re.compile(re.escape(name) + r'_(\d+)\.png$')
    idx = sorted(int(m.group(1)) for f in os.listdir(FRAMES) if (m := pat.match(f)))
    assert idx and idx == list(range(len(idx))), f'кадры {name}: нет или есть пропуски {idx}'
    return len(idx)


def load_frame(name, i):
    return Image.open(os.path.join(FRAMES, f'{name}_{i:02d}.png')).convert('RGBA')


def check(pet):
    names = [a['name'] for a in pet['animations']]
    for st, s in pet['states'].items():
        for a in s['play']:
            assert a in names, f'состояние {st}: нет анимации {a}'
    counts = {n: frame_count(n) for n in names}
    for row in pet['codex']['rows']:
        for a, idx in row['frames']:
            assert a in counts and max(idx) < counts[a], f'Codex «{row["state"]}»: нет кадра {a} {idx}'
    on_disk = {re.sub(r'_\d+\.png$', '', f) for f in os.listdir(FRAMES)}
    extra = on_disk - set(names)
    if extra:
        print('кадры без анимации в pet.json (пропущены):', ', '.join(sorted(extra)))
    return counts


def build_atlas(pet, counts):
    anims = []
    for a in pet['animations']:
        frames = [np.array(load_frame(a['name'], i)) for i in range(counts[a['name']])]
        anims.append((a['name'], frames, a['fps'], a['loop'], a.get('description', '')))
    pk.set_frame_size(pet['frameSize'])
    bad = pk.export(anims, OUT, name=pet['name'], anchor=tuple(pet['anchor']),
                    extra={'states': pet['states']})
    print('atlas:', len(anims), 'анимаций,', sum(counts.values()), 'кадров')
    if bad:
        print('кадры касаются края ячейки:', ', '.join(bad))


def build_codex(pet):
    """Прозрачный лист: строка = состояние, кадры слева, лишние ячейки пустые.
    Персонаж масштабируется одинаково во всех кадрах, лапы на одной линии."""
    cx_cfg = pet['codex']
    fw, fh = cx_cfg['frame']
    cols = cx_cfg['cols']
    margin = cx_cfg['margin']
    src = pet['frameSize']
    layout = [(r['state'], [(a, i) for a, idx in r['frames'] for i in idx]) for r in cx_cfg['rows']]

    imgs = {k: load_frame(*k) for _, fr in layout for k in fr}
    # общая рамка содержимого по всем кадрам (в координатах исходной ячейки)
    boxes = [b for im in imgs.values() if (b := im.getbbox())]
    x0 = min(b[0] for b in boxes); y0 = min(b[1] for b in boxes)
    x1 = max(b[2] for b in boxes); y1 = max(b[3] for b in boxes)
    cx = src / 2
    half_w = max(cx - x0, x1 - cx)            # симметрично от центра, чтобы не сдвигать персонажа
    s = min((fw - 2 * margin) / (2 * half_w), (fh - 2 * margin) / (y1 - y0))

    # масштаб общий для всех рядов, поэтому оба листа одинаковы в общих рядах
    sheet = Image.new('RGBA', (fw * cols, fh * len(layout)), (0, 0, 0, 0))
    for r, (state, frames) in enumerate(layout):
        assert len(frames) <= cols, f'«{state}»: кадров больше {cols}'
        for c, key in enumerate(frames):
            big = imgs[key].resize((round(src * s), round(src * s)), Image.LANCZOS)
            a = np.array(big)
            a[..., 3] = np.where(a[..., 3] > 110, 255, 0)   # жёсткий пиксельный край
            a[a[..., 3] == 0] = 0
            big = Image.fromarray(a, 'RGBA')
            # центр по X, нижняя граница содержимого — на нижнем отступе
            ox = round(fw / 2 - cx * s)
            oy = round(fh - margin - y1 * s)
            l, t = max(0, -ox), max(0, -oy)
            rr, bb = min(big.width, fw - ox), min(big.height, fh - oy)
            sheet.alpha_composite(big.crop((l, t, rr, bb)), (c * fw + ox + l, r * fh + oy + t))
    for name, rows in cx_cfg['outputs'].items():
        assert rows <= len(layout), f'{name}: рядов {rows}, а в раскладке {len(layout)}'
        path = os.path.join(OUT, name)
        sheet.crop((0, 0, fw * cols, fh * rows)).save(path, optimize=True)
        print(f'codex: {name} {fw * cols}x{fh * rows}, масштаб {s:.3f}, {os.path.getsize(path) / 1e6:.2f} MB')


def main():
    pet = load_pet()
    counts = check(pet)
    build_atlas(pet, counts)
    build_codex(pet)


if __name__ == '__main__':
    main()
