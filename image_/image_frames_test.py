"""Тесты `image_frames` — монтаж скролла, дрейф по полосам, период серии, сетка плиток."""
import sys

import numpy as np
import pytest
from PIL import Image

from image_.image_frames import (image_frames_cycle, image_frames_delta,
                                 image_frames_drift, image_frames_grid,
                                 image_frames_shift, image_frames_stitch, main)

DOC_ROWS, DOC_COLS = 1120, 200


def _doc(rows=DOC_ROWS):
    """«Документ» для монтажа: каждая строка — своё постоянное значение.

    Сумма двух синусов плюс остаток от 7: без локальной периодичности, чтобы
    поиск дельты имел единственный нуль на верном сдвиге.
    """
    i = np.arange(rows, dtype=np.float64)
    f = (60 + 40 * np.sin(i / 9.0) + 30 * np.sin(i / 71.0 + 1.7) + (i % 7)).clip(0, 255)
    return np.repeat(np.round(f)[:, None], DOC_COLS, axis=1).astype(np.uint8)


def _png(tmp_path, name, arr):
    path = str(tmp_path / name)
    Image.fromarray(arr).save(path)
    return path


def _canvas(res):
    """Полотно из результата: стич пишет RGB, сверяем по нулевому каналу."""
    arr = np.asarray(Image.open(res['file']))
    return arr[..., 0] if arr.ndim == 3 else arr


# --------------------------------------------------------------------- delta

def test_delta_finds_scroll_shift(tmp_path):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1120])
    assert image_frames_delta(a, b) == 120


def test_delta_zero_for_same_frame(tmp_path):
    a = _png(tmp_path, 'a.png', _doc()[:1000])
    assert image_frames_delta(a, a) == 0


def test_delta_accepts_arrays_and_images(tmp_path):
    doc = _doc()
    a, b = doc[:1000], doc[120:1120]
    assert image_frames_delta(a, b) == 120
    assert image_frames_delta(Image.fromarray(a), Image.fromarray(b)) == 120


def test_delta_capped_by_max_delta(tmp_path):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1120])
    assert 0 <= image_frames_delta(a, b, max_delta=40) <= 40


# -------------------------------------------------------------------- stitch

def test_stitch_restores_document(tmp_path):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1120])
    res = image_frames_stitch([a, b], str(tmp_path / 'out.png'))
    assert res['frames'] == 2 and res['height'] == 1120
    np.testing.assert_array_equal(_canvas(res), doc)


def test_stitch_identical_frames_do_not_grow(tmp_path):
    a = _png(tmp_path, 'a.png', _doc()[:1000])
    res = image_frames_stitch([a, a], str(tmp_path / 'out.png'))
    assert res['height'] == 1000
    np.testing.assert_array_equal(_canvas(res), _doc()[:1000])


def test_stitch_start_row_skips_header(tmp_path):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1120])
    res = image_frames_stitch([a, b], str(tmp_path / 'out.png'), start_row=50)
    assert res['height'] == 1070
    np.testing.assert_array_equal(_canvas(res),
                                  np.vstack([doc[50:1000], doc[1000:1120]]))


def test_stitch_crop_shortens_frames(tmp_path):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1020])
    res = image_frames_stitch([a, b], str(tmp_path / 'out.png'), crop=(0, 900))
    assert res['height'] == 1020
    np.testing.assert_array_equal(_canvas(res), doc[:1020])


def test_stitch_prefer_last_takes_later_pixels(tmp_path):
    """prefer_last: спорные строки — из позднего кадра; иначе остаются из раннего."""
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    # сдвиг на константу: high-pass профиля её снимает — дельта та же 120
    b = _png(tmp_path, 'b.png', np.clip(doc[120:1120].astype(int) + 60,
                                        0, 255).astype(np.uint8))
    keep = image_frames_stitch([a, b], str(tmp_path / 'keep.png'))
    last = image_frames_stitch([a, b], str(tmp_path / 'last.png'),
                               prefer_last=True)
    assert Image.open(keep['file']).load()[0, 550][0] == int(doc[550, 0])
    assert (Image.open(last['file']).load()[0, 550][0]
            == int(doc[550, 0]) + 60)


# --------------------------------------------------------------------- drift

def test_drift_named_bands(tmp_path):
    a = np.full((64, 64, 3), 90, np.uint8)
    b = a.copy()
    b[24:, :, 0] = 120                                  # нижняя полоса: +30 по красному
    pa, pb = _png(tmp_path, 'a.png', a), _png(tmp_path, 'b.png', b)
    res = image_frames_drift(pa, pb,
                             bands=[('top', (0, 0, 64, 24)),
                                    ('bottom', (0, 24, 64, 64))])
    top, bottom = res['bands']
    assert top['shift'] == (0, 0, 0) and top['mean_abs'] == 0.0
    assert bottom['shift'] == (30, 0, 0)
    assert bottom['mean_abs'] == 10.0 and bottom['max_abs'] == 30
    assert bottom['box'] == (0, 24, 64, 64)


def test_drift_default_grid_names_rows(tmp_path):
    a = np.full((64, 64, 3), 90, np.uint8)
    b = a.copy()
    b[32:40, :, :] = 110                                # полоса row5 при rows=8
    pa, pb = _png(tmp_path, 'a.png', a), _png(tmp_path, 'b.png', b)
    bands = image_frames_drift(pa, pb)['bands']
    assert [z['name'] for z in bands] == [f'row{i}' for i in range(1, 9)]
    changed = [z for z in bands if z['mean_abs'] > 0]
    assert [z['name'] for z in changed] == ['row5']


def test_drift_rejects_ragged_pair(tmp_path):
    a = _png(tmp_path, 'a.png', np.full((64, 64, 3), 90, np.uint8))
    b = _png(tmp_path, 'b.png', np.full((64, 72, 3), 90, np.uint8))
    with pytest.raises(ValueError, match='кадры разного размера'):
        image_frames_drift(a, b)


# --------------------------------------------------------------------- shift

def _ticker(width=240, height=60, x_shift=0):
    """Бегущая строка: колоночный узор уезжает, строчный стоит на месте."""
    x = np.arange(width)
    y = np.arange(height)
    cols = (128 + 12 * np.sin(2 * np.pi * x / 23)
            + 8 * np.sin(2 * np.pi * x / 57 + 2))
    rows = 10 * np.sin(2 * np.pi * y / 31)
    gray = np.clip(np.round(cols[None, :] + rows[:, None]), 0, 255)
    return np.repeat(gray[..., None], 3, axis=2).astype(np.uint8)


def test_shift_reports_right_shift_and_speed():
    a = _ticker()
    b = np.roll(a, 5, axis=1)                           # контент уехал вправо
    res = image_frames_shift(a, b, search=15, dt=0.5)
    assert res['dx'] == 5 and res['dy'] == 0
    assert res['corr'] > 0.9
    assert res['px_per_s'] == {'x': 10.0, 'y': 0.0}


def test_shift_left_and_band():
    a = _ticker()
    b = np.roll(a, -7, axis=1)
    res = image_frames_shift(a, b, band=(0, 10, 240, 50), search=15)
    assert res['dx'] == -7
    assert res['band'] == (0, 10, 240, 50)


def test_shift_rejects_band_outside_frame():
    a = _ticker()
    with pytest.raises(ValueError, match='не лежит в кадре'):
        image_frames_shift(a, a.copy(), band=(0, 0, 300, 60))


# --------------------------------------------------------------------- cycle

def _grays(tmp_path, names):
    return [_png(tmp_path, f'{n}.png', np.full((20, 20, 3), v, np.uint8))
            for n, v in names]


def test_cycle_finds_period_of_gray_levels(tmp_path):
    paths = _grays(tmp_path, [(n, v) for n, v in
                              zip(range(6), [60, 90, 120] * 2)])
    res = image_frames_cycle(paths, interval=0.5)
    assert res['period_frames'] == 3 and res['period_s'] == 1.5
    assert res['frames'] == 6


def test_cycle_none_when_no_repeat(tmp_path):
    paths = _grays(tmp_path, [(n, v) for n, v in
                              zip(range(5), [10, 40, 70, 100, 130])])
    res = image_frames_cycle(paths)
    assert res['period_frames'] is None and res['period_s'] is None
    assert res['frames'] == 5


def test_cycle_tol_absorbs_drift(tmp_path):
    paths = _grays(tmp_path, [(n, v) for n, v in zip(range(3), [60, 90, 61])])
    assert image_frames_cycle(paths)['period_frames'] == 2


def test_cycle_rect_ignores_overlay(tmp_path):
    """Фон мигает периодом 2, поверх — оверлей со своим периодом 3: без окна цикла нет."""
    frames = []
    for i in range(6):
        img = np.full((20, 20, 3), 50 if i % 2 == 0 else 80, np.uint8)
        img[:, :4] = [255, 40, 99][i % 3]               # бегущий оверлей, cols 0..3
        frames.append(img)
    paths = [str(tmp_path / f'c{i}.png') for i in range(6)]
    for p, img in zip(paths, frames):
        Image.fromarray(img).save(p)
    assert image_frames_cycle(paths)['period_frames'] is None
    assert image_frames_cycle(paths, rect=(4, 0, 20, 20))['period_frames'] == 2


def test_cycle_needs_two_frames():
    with pytest.raises(ValueError, match='хотя бы два'):
        image_frames_cycle(['/tmp/whatever.png'])


# ---------------------------------------------------------------------- grid

def test_grid_tiles_and_canvas(tmp_path):
    paths = [_png(tmp_path, f't{i}.png',
                  np.full((20, 20, 3), 40 + 30 * i, np.uint8)) for i in range(3)]
    res = image_frames_grid(paths, str(tmp_path / 'g.png'), cols=2)
    assert res['tiles'] == 3
    assert res['size'] == (52, 52)                      # 20+12+20 на 20+12+20
    canvas = np.asarray(Image.open(res['file']))
    assert tuple(canvas[0, 0]) == (40, 40, 40)
    assert tuple(canvas[30, 30]) == (32, 32, 32)        # подложка в кресте швов


def test_grid_box_and_scale(tmp_path):
    full = _png(tmp_path, 't.png', np.zeros((20, 20, 3), np.uint8))
    res = image_frames_grid([(full, (0, 0, 10, 20))], str(tmp_path / 'g1.png'),
                            cols=1)
    assert res['size'] == (10, 20)
    res = image_frames_grid([full], str(tmp_path / 'g2.png'), cols=1, scale=2.0)
    assert res['size'] == (40, 40)


def test_grid_tile_width_wins_over_scale(tmp_path):
    full = _png(tmp_path, 't.png', np.zeros((20, 20, 3), np.uint8))
    res = image_frames_grid([(full, (0, 0, 10, 20))], str(tmp_path / 'g.png'),
                            cols=1, scale=0.5, tile_width=40)
    assert res['size'] == (40, 80)                      # 10-ширина поднята до 40


def test_grid_empty_raises():
    with pytest.raises(ValueError, match='пустой список плиток'):
        image_frames_grid([], '/tmp/none.png')


def test_grid_labels_draw(tmp_path):
    paths = [_png(tmp_path, f't{i}.png', np.full((40, 60, 3), 200, np.uint8))
             for i in range(2)]
    res = image_frames_grid(paths, str(tmp_path / 'g.png'), cols=2,
                            labels=['a', 'b'])
    canvas = np.asarray(Image.open(res['file']))
    assert res['tiles'] == 2
    assert np.any((canvas[:, :, 0] == 255) & (canvas[:, :, 1] == 64))


# ----------------------------------------------------------------------- CLI

def test_cli_delta_prints_rows(tmp_path, monkeypatch, capsys):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1120])
    monkeypatch.setattr(sys, 'argv', ['prog', 'delta', a, b])
    main()
    assert '120 строк' in capsys.readouterr().out


def test_cli_stitch_requires_out(tmp_path, monkeypatch):
    a = _png(tmp_path, 'a.png', _doc()[:1000])
    monkeypatch.setattr(sys, 'argv', ['prog', 'stitch', a])
    with pytest.raises(SystemExit, match='--out'):
        main()


def test_cli_stitch_and_cycle(tmp_path, monkeypatch, capsys):
    doc = _doc()
    a = _png(tmp_path, 'a.png', doc[:1000])
    b = _png(tmp_path, 'b.png', doc[120:1120])
    monkeypatch.setattr(sys, 'argv',
                        ['prog', 'stitch', a, b, '--out', str(tmp_path / 'o.png')])
    main()
    assert '1120 строк из 2 кадров' in capsys.readouterr().out
    grays = _grays(tmp_path, [(n, v) for n, v in zip(range(4), [60, 90, 120, 60])])
    monkeypatch.setattr(sys, 'argv', ['prog', 'cycle', *grays])
    main()
    assert 'период 3 кадров' in capsys.readouterr().out


def test_cli_cycle_no_period(tmp_path, monkeypatch, capsys):
    grays = _grays(tmp_path, [(n, v) for n, v in zip(range(3), [10, 40, 70])])
    monkeypatch.setattr(sys, 'argv', ['prog', 'cycle', *grays])
    main()
    assert 'цикла не видно за серию из 3 кадров' in capsys.readouterr().out


def test_cli_grid_with_box_specs(tmp_path, monkeypatch, capsys):
    full = _png(tmp_path, 't.png', np.zeros((20, 20, 3), np.uint8))
    out = str(tmp_path / 'g.png')
    monkeypatch.setattr(sys, 'argv', ['prog', 'grid', f'{full}@0,0,10,20', full,
                                      '--out', out, '--cols', '2'])
    main()
    assert 'плиток 2' in capsys.readouterr().out
    assert Image.open(out).size == (42, 20)             # 10+12+20 на 20


def test_cli_error_wrapped_in_systemexit(tmp_path, monkeypatch):
    a = _png(tmp_path, 'a.png', np.full((64, 64, 3), 90, np.uint8))
    b = _png(tmp_path, 'b.png', np.full((72, 64, 3), 90, np.uint8))
    monkeypatch.setattr(sys, 'argv', ['prog', 'drift', a, b])
    with pytest.raises(SystemExit, match='ошибка:'):
        main()
