"""Тесты `image_pair` — построчная/постолбцовая сверка кадров и вшивка части."""
import sys

import numpy as np
import pytest
from PIL import Image

from image_.image_pair import image_pair_diff_rows, image_pair_splice, main


def _png(tmp_path, name, arr, mode=None):
    im = Image.fromarray(arr)
    if mode:
        im = im.convert(mode)
    path = str(tmp_path / name)
    im.save(path)
    return path


def _pair(tmp_path):
    """Пара 30x40: во втором кадре блок cols 25..29, rows 5..9 инвертирован."""
    a = np.full((30, 40, 3), 200, np.uint8)
    b = a.copy()
    b[5:10, 25:30] = 40
    return _png(tmp_path, 'a.png', a), _png(tmp_path, 'b.png', b)


# ---------------------------------------------------------------- diff_rows

def test_diff_rows_groups_and_bbox(tmp_path):
    a, b = _pair(tmp_path)
    res = image_pair_diff_rows(a, b)
    assert res['axis'] == 'y' and res['pixels'] == 25
    assert res['groups'] == [(5, 9)]                    # включительно
    assert res['bbox'] == (25, 5, 30, 10)
    assert res['max'] == 160


def test_diff_rows_axis_x(tmp_path):
    a, b = _pair(tmp_path)
    res = image_pair_diff_rows(a, b, axis='x')
    assert res['groups'] == [(25, 29)]
    assert res['bbox'] == (25, 5, 30, 10)


def test_diff_rows_identical_and_thresh(tmp_path):
    a, _ = _pair(tmp_path)
    res = image_pair_diff_rows(a, a)
    assert res['pixels'] == 0 and res['groups'] == [] and res['bbox'] is None
    assert res['max'] == 0
    a2, b2 = _pair(tmp_path)                            # тот же блок, но слабее
    b2 = str(tmp_path / 'soft.png')
    base = np.full((30, 40, 3), 200, np.uint8)
    soft = base.copy()
    soft[5:10, 25:30] = 190                             # дельта 10
    Image.fromarray(soft).save(b2)
    assert image_pair_diff_rows(a2, b2, thresh=2)['pixels'] == 25
    assert image_pair_diff_rows(a2, b2, thresh=50)['pixels'] == 0


def test_diff_rows_rect(tmp_path):
    a, b = _pair(tmp_path)
    outside = image_pair_diff_rows(a, b, rect=(0, 0, 20, 30))
    assert outside['pixels'] == 0 and outside['bbox'] is None
    inside = image_pair_diff_rows(a, b, rect=(20, 0, 40, 30))
    assert inside['pixels'] == 25
    assert inside['groups'] == [(5, 9)] and inside['bbox'] == (25, 5, 30, 10)


def test_diff_rows_errors(tmp_path):
    a, _ = _pair(tmp_path)
    with pytest.raises(ValueError, match="axis — 'y'"):
        image_pair_diff_rows(a, a, axis='z')
    gray = _png(tmp_path, 'g.png', np.full((30, 40, 3), 200, np.uint8), mode='L')
    with pytest.raises(ValueError, match='кадры не пара'):
        image_pair_diff_rows(a, gray)
    with pytest.raises(ValueError, match='не лежит в кадре'):
        image_pair_diff_rows(a, a, rect=(0, 0, 41, 30))


# -------------------------------------------------------------------- splice

def test_splice_takes_tail_from_patch(tmp_path):
    base = np.full((30, 40, 3), 100, np.uint8)
    patch = np.full((30, 40, 3), 200, np.uint8)
    pb = _png(tmp_path, 'base.png', base)
    pp = _png(tmp_path, 'patch.png', patch)
    res = image_pair_splice(pb, pp, str(tmp_path / 'o.png'), 15)
    assert res['size'] == [40, 30] and res['mode'] == 'RGB'
    arr = np.asarray(Image.open(res['out']))
    assert arr[10, 0, 0] == 100 and arr[20, 0, 0] == 200


def test_splice_axis_x_and_in_place(tmp_path):
    base = np.full((30, 40, 3), 100, np.uint8)
    patch = np.full((30, 40, 3), 200, np.uint8)
    pb = _png(tmp_path, 'base.png', base)
    res = image_pair_splice(pb, _png(tmp_path, 'p.png', patch), pb, 10, axis='x')
    assert res['out'] == pb
    arr = np.asarray(Image.open(pb))
    assert arr[0, 5, 0] == 100 and arr[0, 30, 0] == 200


def test_splice_keeps_alpha(tmp_path):
    base = np.dstack([np.full((20, 20, 3), 90, np.uint8),
                      np.full((20, 20), 120, np.uint8)])
    patch = np.dstack([np.full((20, 20, 3), 50, np.uint8),
                       np.full((20, 20), 255, np.uint8)])
    res = image_pair_splice(_png(tmp_path, 'b.png', base),
                            _png(tmp_path, 'p.png', patch),
                            str(tmp_path / 'o.png'), 10)
    assert res['mode'] == 'RGBA'
    arr = np.asarray(Image.open(res['out']))
    assert arr[5, 5, 3] == 120 and arr[15, 5, 3] == 255
    assert tuple(arr[15, 5, :3]) == (50, 50, 50)


def test_splice_pos_bounds(tmp_path):
    a = _png(tmp_path, 'b.png', np.full((30, 40, 3), 100, np.uint8))
    res = image_pair_splice(a, a, str(tmp_path / 'o.png'), 30)   # весь из base
    assert np.array_equal(np.asarray(Image.open(res['out'])),
                          np.full((30, 40, 3), 100, np.uint8))
    with pytest.raises(ValueError, match='вне оси'):
        image_pair_splice(a, a, str(tmp_path / 'o.png'), 31)


def test_splice_errors(tmp_path):
    a = _png(tmp_path, 'b.png', np.full((30, 40, 3), 100, np.uint8))
    with pytest.raises(ValueError, match="axis — 'y'"):
        image_pair_splice(a, a, '', 5, axis='q')
    small = _png(tmp_path, 's.png', np.full((30, 20, 3), 100, np.uint8))
    with pytest.raises(ValueError, match='не пара'):
        image_pair_splice(a, small, str(tmp_path / 'o.png'), 5)


# ---------------------------------------------------------------------- CLI

def test_cli_splice(tmp_path, monkeypatch):
    base = _png(tmp_path, 'base.png', np.full((30, 40, 3), 100, np.uint8))
    patch = _png(tmp_path, 'patch.png', np.full((30, 40, 3), 200, np.uint8))
    out = str(tmp_path / 'o.png')
    monkeypatch.setattr(sys, 'argv', ['prog', 'splice', base, patch,
                                      '--out', out, '--pos', '15'])
    main()
    arr = np.asarray(Image.open(out))
    assert arr[20, 0, 0] == 200 and arr[0, 0, 0] == 100


def test_cli_diff_rows_needs_two(tmp_path, monkeypatch):
    a = _png(tmp_path, 'a.png', np.zeros((10, 10, 3), np.uint8))
    monkeypatch.setattr(sys, 'argv', ['prog', 'diff-rows', a, a, a])
    with pytest.raises(SystemExit, match='нужно ровно два кадра'):
        main()
