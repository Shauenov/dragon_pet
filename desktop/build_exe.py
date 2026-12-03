"""Собрать Bezzubik.exe — один файл, который можно просто отдать человеку.

Нужен PyInstaller (лучше в отдельном окружении):
    python -m venv .venv-build
    .venv-build\\Scripts\\pip install pyinstaller pillow
    .venv-build\\Scripts\\python desktop/build_exe.py

Результат: dist/Bezzubik.exe и dist/Как пользоваться.txt — их и отдавать
"""
import os
import subprocess
import sys

from PIL import Image

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
OUT = os.path.join(ROOT, 'sprite_env', 'out')
WORK = os.path.join(ROOT, 'build')


def make_icon():
    """Иконка из кадра покоя: обрезать по силуэту, сделать квадрат, несколько размеров."""
    import json
    with open(os.path.join(OUT, 'manifest.json'), encoding='utf-8') as fh:
        m = json.load(fh)
    fw, fh_ = m['frameWidth'], m['frameHeight']
    row = m['animations']['idle']['row']
    fr = Image.open(os.path.join(OUT, m['atlas'])).convert('RGBA').crop((0, row * fh_, fw, (row + 1) * fh_))
    fr = fr.crop(fr.getbbox())
    side = max(fr.size)
    sq = Image.new('RGBA', (side, side), (0, 0, 0, 0))
    sq.paste(fr, ((side - fr.width) // 2, (side - fr.height) // 2))
    os.makedirs(WORK, exist_ok=True)
    path = os.path.join(WORK, 'bezzubik.ico')
    sq.save(path, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    return path


def main():
    if not os.path.exists(os.path.join(OUT, 'manifest.json')):
        subprocess.run([sys.executable, os.path.join(ROOT, 'sprite_env', 'build.py')], check=True)
    icon = make_icon()
    sep = os.pathsep
    subprocess.run([
        sys.executable, '-m', 'PyInstaller', '--noconfirm', '--clean', '--onefile', '--windowed',
        '--name', 'Bezzubik', '--icon', icon,
        '--paths', HERE,
        '--add-data', f'{os.path.join(OUT, "atlas.png")}{sep}assets',
        '--add-data', f'{os.path.join(OUT, "manifest.json")}{sep}assets',
        '--exclude-module', 'numpy', '--exclude-module', 'scipy',
        '--workpath', os.path.join(WORK, 'pyinstaller'), '--specpath', WORK,
        '--distpath', os.path.join(ROOT, 'dist'),
        os.path.join(HERE, 'pet_app.py'),
    ], check=True, cwd=ROOT)
    exe = os.path.join(ROOT, 'dist', 'Bezzubik.exe')
    import shutil
    shutil.copy2(os.path.join(HERE, 'Как пользоваться.txt'), os.path.join(ROOT, 'dist'))
    print(exe, f'{os.path.getsize(exe) / 1e6:.1f} MB')


if __name__ == '__main__':
    main()
