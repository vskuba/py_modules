"""Тесты `image_sheet` — офлайн: сетка строится из PIL-квадратов в tmp_path.

Порядок по mtime проверяется цветом ячейки (а не чтением подписей): превью каждого
файла — свой сплошной тон, так что порядок читается прямо из растра листа.
"""
import os
from datetime import datetime, timedelta
from pathlib import Path

from PIL import Image

from image_.image_sheet import IMAGE_SHEET_BAR, image_sheet, image_sheet_crops

NOW = datetime(2026, 5, 1, 12, 0)
COLORS = {'old.png': (200, 0, 0), 'mid.png': (0, 200, 0), 'new.png': (0, 0, 200)}


def _frames(tmp_path, names=('old.png', 'mid.png', 'new.png'), age_h=(2.0, 1.0, 0.0),
            size=(40, 40), color=None):
    """Сплошные квадратные кадры с заданным возрастом mtime."""
    paths = []
    for name, age in zip(names, age_h):
        img = Image.new('RGB', size, color or COLORS[name])
        path = tmp_path / name
        img.save(path)
        ts = (NOW - timedelta(hours=age)).timestamp()
        os.utime(path, (ts, ts))
        paths.append(str(path))
    return paths


def _cell_px(sheet, col, row=0, thumb=30):
    """Пиксель середины превью ячейки (i,j) листа."""
    return sheet.getpixel((col * thumb + thumb // 2,
                           row * (thumb + IMAGE_SHEET_BAR) + IMAGE_SHEET_BAR + thumb // 2))


def test_sheet_orders_cells_by_mtime_and_sizes_grid(tmp_path):
    """Слева направо — от старого к новому; размер листа = сетка с полями подписей."""
    files = _frames(tmp_path)
    got = image_sheet(files, str(tmp_path / 'sheet.png'), cols=3, thumb=30)
    assert got['n'] == 3 and Path(got['out']).exists()
    sheet = Image.open(got['out'])
    assert sheet.size == (3 * 30, 1 * (30 + IMAGE_SHEET_BAR))
    assert _cell_px(sheet, 0) == COLORS['old.png']      # самый старый — первый
    assert _cell_px(sheet, 1) == COLORS['mid.png']
    assert _cell_px(sheet, 2) == COLORS['new.png']


def test_sheet_wraps_rows_left_to_right(tmp_path):
    """Четыре кадра в две колонки: второй ряд добирает остальные по mtime."""
    files = []
    for name, c, age in zip((f'{c}.png' for c in 'abcd'),
                            [(200, 0, 0), (0, 200, 0), (0, 0, 200), (200, 200, 0)],
                            (4.0, 3.0, 2.0, 1.0)):
        img = Image.new('RGB', (40, 40), c)
        img.save(tmp_path / name)
        ts = (NOW - timedelta(hours=age)).timestamp()
        os.utime(tmp_path / name, (ts, ts))
        files.append(str(tmp_path / name))
    sheet = Image.open(image_sheet(files, str(tmp_path / 's.png'),
                                   cols=2, thumb=30)['out'])
    assert sheet.size == (60, 2 * (30 + IMAGE_SHEET_BAR))
    assert _cell_px(sheet, 0, 0) == (200, 0, 0)         # a — самый старый
    assert _cell_px(sheet, 1, 1) == (200, 200, 0)       # d — самый новый


def test_sheet_keeps_aspect_when_thumbing(tmp_path):
    """Широкий кадр в ячейке не сплющен: превью 30x15, ниже — белый доливка."""
    path = tmp_path / 'wide.png'
    Image.new('RGB', (400, 200), (10, 10, 10)).save(path)
    got = image_sheet([str(path)], str(tmp_path / 's.png'), cols=1, thumb=30)
    sheet = Image.open(got['out'])
    assert sheet.getpixel((15, IMAGE_SHEET_BAR + 8)) == (10, 10, 10)
    assert sheet.getpixel((15, IMAGE_SHEET_BAR + 28)) == (255, 255, 255)


def test_crops_by_box_lay_side_by_side(tmp_path):
    """Кроп одного бокса с двух кадров в ряд: тон области каждого — на своей позиции."""
    a = Image.new('RGB', (40, 40), (128, 128, 128))
    a.paste((200, 0, 0), (10, 10, 30, 30))
    b = Image.new('RGB', (40, 40), (128, 128, 128))
    b.paste((0, 0, 200), (10, 10, 30, 30))
    files = []
    for name, img, age in (('a.png', a, 1.0), ('b.png', b, 0.0)):
        img.save(tmp_path / name)
        ts = (NOW - timedelta(hours=age)).timestamp()
        os.utime(tmp_path / name, (ts, ts))
        files.append(str(tmp_path / name))
    out = tmp_path / 'crops.png'
    got = image_sheet_crops(files, str(out), box=(10, 10, 30, 30), cols=2, thumb=30)
    assert got['n'] == 2
    sheet = Image.open(out)
    assert _cell_px(sheet, 0) == (200, 0, 0)            # a — старее, идёт первой
    assert _cell_px(sheet, 1) == (0, 0, 200)            # b — новее, второй ячейкой


def test_crops_of_smaller_frame_are_clipped_not_burst(tmp_path):
    """Кадр меньше кропа не лопается: берётся фактическая область, без дыр."""
    path = tmp_path / 'small.png'
    Image.new('RGB', (12, 12), (5, 100, 5)).save(path)
    out = tmp_path / 'c.png'
    image_sheet_crops([str(path)], str(out), box=(-5, -5, 1000, 1000), cols=1, thumb=30)
    assert Image.open(out).getpixel((5, IMAGE_SHEET_BAR + 5)) == (5, 100, 5)


def test_crops_skip_unreadable_frame(tmp_path):
    """Битый файл пропускается молча, живой кадр попадает на первую ячейку."""
    good = _frames(tmp_path, names=('good.png',), age_h=(0.0,), color=(7, 7, 7))
    bad = tmp_path / 'bad.png'
    bad.write_bytes(b'not an image')
    got = image_sheet_crops([str(bad), *good], str(tmp_path / 's.png'),
                            box=(0, 0, 40, 40), cols=2, thumb=30)
    assert got['n'] == 1
    assert _cell_px(Image.open(got['out']), 0) == (7, 7, 7)
