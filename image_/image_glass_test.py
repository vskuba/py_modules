"""Тесты `image_glass` — маски стекла, пластины RGBA и запекание плитки с глифами."""
import sys

import numpy as np
import pytest
from PIL import Image

from image_.image_glass import (image_glass_bake, image_glass_plate,
                                image_glass_rim_mask, image_glass_rounded_mask,
                                main)

RECT = [(4, 4, 36, 26)]                                # плита в холсте 40x30


def _source(tmp_path, name='src.png', w=60, h=40):
    """Экран-дамп: светлое поле 180 и тёмные глифы 30 прямоугольником."""
    img = np.full((h, w, 3), 180, np.uint8)
    img[15:25, 20:30] = 30
    path = str(tmp_path / name)
    Image.fromarray(img).save(path)
    return path


# ---------------------------------------------------------------- маски

def test_rounded_mask_values(tmp_path):
    mask = image_glass_rounded_mask((40, 30), RECT, radius=6, ss=2)
    assert mask.shape == (30, 40)
    assert mask[15, 20] == 1.0                          # центр плиты
    assert mask[0, 0] == 0.0                            # вне
    partial = ((mask > 0.0) & (mask < 1.0)).mean()      # периметр дуг — мягкий край
    assert 0.01 < partial < 0.5
    with pytest.raises(ValueError, match='не лежит'):
        image_glass_rounded_mask((40, 30), [(0, 0, 41, 20)], radius=4)


def test_rim_mask_is_band_only():
    rim = image_glass_rim_mask((40, 30), RECT, radius=6, rim_w=2, ss=2)
    assert rim[4, 20] > 0.9                             # верхняя кромка
    assert rim[15, 20] == 0.0                           # середина — не кромка


# ------------------------------------------------------------------ пластины

def test_plate_alpha_and_fill_underneath():
    plate = image_glass_plate((40, 30), RECT, fill=(200, 180, 160, 128), radius=6)
    arr = np.asarray(plate)
    assert arr.shape == (30, 40, 4) and plate.mode == 'RGBA'
    assert arr[15, 20, 3] == 128                        # альфа = fill alpha на маске 1
    assert arr[0, 0, 3] == 0                            # вне плит — ровно ноль
    assert tuple(arr[0, 0, :3]) == (200, 180, 160)      # под альфой — цвет заливки
    assert tuple(arr[15, 20, :3]) == (200, 180, 160)


def test_plate_without_alpha_is_opaque_and_rim_lands_on_edge():
    plate = image_glass_plate((40, 30), RECT, fill=(10, 20, 30),
                              rim=(255, 255, 255, 255), rim_w=2, radius=6)
    arr = np.asarray(plate)
    assert arr[15, 20, 3] == 255                        # fill без альфы — 255
    assert arr[4, 20, 3] == 255 and tuple(arr[4, 20, :3]) == (255, 255, 255)


def test_plate_rejects_bad_fill():
    with pytest.raises(ValueError, match='альфа fill вне 0..255'):
        image_glass_plate((40, 30), RECT, fill=(0, 0, 0, 300))
    with pytest.raises(ValueError, match='fill'):
        image_glass_plate((40, 30), RECT, fill=(1, 2))


# ------------------------------------------------------------------- bake

def test_bake_ink_from_dark_glyphs(tmp_path):
    src = _source(tmp_path)
    res = image_glass_bake(src, str(tmp_path / 'tile.webp'), RECT_CARDS,
                           fill=(200, 180, 160, 100))
    assert res['size'] == (60, 40) and res['bytes'] > 0
    assert res['alpha_share'] > 0.99                    # плита закрывает весь холст
    arr = np.asarray(Image.open(res['out']))            # lossless — пиксели точные
    assert arr[20, 25, 3] == 255                        # глиф поднят в непрозрачный
    assert tuple(arr[20, 25, :3]) == (30, 30, 30)       # цвет глифа — из дампа
    assert arr[5, 5, 3] == 100                          # фон — ровно альфа плиты
    assert tuple(arr[5, 5, :3]) == (200, 180, 160)


RECT_CARDS = [(0, 0, 60, 40)]


def test_bake_ink_off_keeps_plate_alpha(tmp_path):
    src = _source(tmp_path)
    res = image_glass_bake(src, str(tmp_path / 'tile.webp'), RECT_CARDS,
                           fill=(200, 180, 160, 100), ink=False)
    arr = np.asarray(Image.open(res['out']))
    assert arr[20, 25, 3] == 100                        # глифы не подняты


def test_bake_crop_shifts_canvas(tmp_path):
    src = _source(tmp_path, w=80)
    res = image_glass_bake(src, str(tmp_path / 'tile.webp'), [(0, 0, 60, 40)],
                           fill=(200, 180, 160, 100), crop=(20, 0, 80, 40))
    assert res['size'] == (60, 40)


def test_bake_rect_outside_canvas(tmp_path):
    src = _source(tmp_path)
    with pytest.raises(ValueError, match='не лежит'):
        image_glass_bake(src, str(tmp_path / 'tile.webp'), [(0, 0, 61, 40)],
                         fill=(1, 2, 3, 100))


# --------------------------------------------------------------------- CLI

def test_cli_bake_prints_share(tmp_path, monkeypatch, capsys):
    src = _source(tmp_path)
    out = str(tmp_path / 'tile.webp')
    monkeypatch.setattr(sys, 'argv',
                        ['prog', src, out, '--rects', '0,0,60,40',
                         '--fill', '200,180,160,100'])
    main()
    assert '60×40' in capsys.readouterr().out


def test_cli_bake_bad_fill_exits(tmp_path, monkeypatch):
    src = _source(tmp_path)
    monkeypatch.setattr(sys, 'argv',
                        ['prog', src, str(tmp_path / 't.webp'), '--rects',
                         '0,0,60,40', '--fill', '200,180,160,300'])
    with pytest.raises(SystemExit, match='ошибка:'):
        main()
