"""Тесты `image_unique` — перцептивные хеши, точки-приметы и цена обработки.

Каждый кадр собирается в памяти и пишется только в `tmp_path`; `cv2` работает
над синтетикой, ни сети, ни живых кадров тесты не знают. Меряем настоящие
числа: инвариантность хешей к яркости, дополнение битов при отражении,
выживание ORB-точек при повороте и сверку зерен/резкости на ОБЩИХ пикселях
после кропа.
"""

import numpy as np
import pytest

cv2 = pytest.importorskip('cv2')

from image_.image_unique import image_unique_cost, image_unique_diff, image_unique_hash

FLAT_GRAY = 120
FLAT_AHASH = '0' * 16
FLAT_PHASH = '8' + '0' * 15          # только DC-бит: медиана считается без него


def _write(tmp_path, name, arr):
    path = tmp_path / name
    assert cv2.imwrite(str(path), arr)
    return str(path)


def _noise(tmp_path, name, shape=(64, 64), seed=7, lo=60, hi=170):
    """Пиксельный шум в среднем тоне — ни обреза, ни провалов в чёрный."""
    arr = np.random.default_rng(seed).integers(lo, hi, shape, dtype='uint8')
    return _write(tmp_path, name, arr)


def _scene(tmp_path, name, seed=7, shape=(256, 256)):
    """Кадр с реальными углами: размытый шум плюс случайные плашки — под ORB."""
    rng = np.random.default_rng(seed)
    im = np.clip(np.round(rng.normal(128, 12, shape)), 0, 255).astype('uint8')
    im = cv2.GaussianBlur(im, (0, 0), 2)
    for _ in range(12):
        x = int(rng.integers(0, shape[1] - 40))
        y = int(rng.integers(0, shape[0] - 40))
        cv2.rectangle(im, (x, y), (x + int(rng.integers(10, 40)),
                                   y + int(rng.integers(10, 40))), int(rng.integers(0, 255)), -1)
    return _write(tmp_path, name, im)


def _brighten(path, delta):
    im = cv2.imread(path)
    return np.clip(im.astype('int16') + delta, 0, 255).astype('uint8')


# -------------------------------------------------------------------- hash

def test_hash_format_and_determinism(tmp_path):
    """Три ключа, по 16 шестнадцатеричных цифр; второй замер — тот же."""
    path = _noise(tmp_path, 'a.png')
    res, again = image_unique_hash(path), image_unique_hash(path)
    assert set(res) == {'ahash', 'dhash', 'phash'}
    for key in res:
        assert len(res[key]) == 16 and int(res[key], 16) >= 0
    assert res == again


def test_hash_flat_frame_is_all_zeros_but_dc(tmp_path):
    """Плоский кадр: `ahash`/`dhash` нулевые, в `phash` горит только DC-бит."""
    res = image_unique_hash(_write(tmp_path, 'flat.png', np.full((64, 64), FLAT_GRAY, np.uint8)))
    assert res['ahash'] == FLAT_AHASH and res['dhash'] == FLAT_AHASH
    assert res['phash'] == FLAT_PHASH


def test_hash_invariant_to_uniform_brightness(tmp_path):
    """Осветление на константу не двигает ни один из трёх хешей.

    Порог `ahash` и `phash` считается от средней/медианы самого кадра, а знак
    перепада `dhash` от константы не меняется: сдвинулась бы яркость хоть на
    сорок — дедупликация обязана видеть тот же кадр.
    """
    before = _noise(tmp_path, 'a.png')
    assert image_unique_hash(before) == image_unique_hash(
        _write(tmp_path, 'b.png', _brighten(before, 40)))


def test_hash_unreadable_frame_raises(tmp_path):
    with pytest.raises(ValueError, match='не прочитан кадр'):
        image_unique_hash(str(tmp_path / 'nope.png'))


# -------------------------------------------------------------------- diff

def test_diff_same_frame_is_zero_and_fully_matched(tmp_path):
    """Тот же кадр: нули по всем хешам и все точки совпавшими."""
    path = _scene(tmp_path, 'a.png')
    res = image_unique_diff(path, path)
    assert set(res) == {'ahash', 'dhash', 'phash', 'mean_of', 'points',
                        'matched', 'points_share', 'recognizable', 'threshold'}
    assert res['ahash'] == res['dhash'] == res['phash'] == 0
    assert res['mean_of'] == 0.0 and res['recognizable'] is True and res['threshold'] == 10
    assert res['points'] > 0 and res['matched'] == res['points']
    assert res['points_share'] == 1.0


def test_diff_rotation_breaks_hashes_and_keeps_points(tmp_path):
    """Поворот: хеши сыпятся (дедупликация их не узнаёт), точки — держатся все.

    Ровно та пара чисел, ради которой модуль и пишут: по хешам кадр кажется
    другим, а ORB-дескрипторы, нормированные по углу, совпадают один в один.
    """
    before = _scene(tmp_path, 'a.png')
    res = image_unique_diff(before, _write(
        tmp_path, 'r.png', cv2.rotate(cv2.imread(before), cv2.ROTATE_90_COUNTERCLOCKWISE)))
    assert res['recognizable'] is False and res['mean_of'] > res['threshold']
    assert res['dhash'] > 0
    assert res['points'] > 0 and res['points_share'] >= 0.8


def test_diff_unrelated_scenes_not_recognizable(tmp_path):
    """Два разных кадра: среднее расстояние далеко за порогом, точек мало."""
    res = image_unique_diff(_scene(tmp_path, 'a.png', seed=7),
                            _scene(tmp_path, 'b.png', seed=99))
    assert res['recognizable'] is False and res['mean_of'] > res['threshold']
    assert res['points'] > 0 and res['points_share'] < 0.5


def test_diff_gradient_and_flip_are_bit_complements(tmp_path):
    """Градиент и его отражение: `ahash`/`dhash` — полные дополнение, `phash` слеп.

    Знаки перепада и половина яркого переворачиваются — все биты, а низкие
    частоты DCT от зеркалирования почти не меняются — видно, что хеши тянут
    вердикт в разные стороны и `mean_of` берётся между ними.
    """
    grad = np.tile(np.linspace(0, 255, 64).astype('uint8'), (64, 1))
    res = image_unique_diff(_write(tmp_path, 'g.png', grad),
                            _write(tmp_path, 'f.png', np.fliplr(grad)))
    assert res['ahash'] == res['dhash'] == 64
    assert res['phash'] < 10
    assert res['recognizable'] is False and res['mean_of'] > res['threshold']


def test_diff_crop_breaks_hashes(tmp_path):
    """Кроп той же сцены — по хешам уже «другой кадр»: композиция поехала."""
    big = _scene(tmp_path, 'big.png', seed=11, shape=(480, 640))
    crop = _write(tmp_path, 'crop.png', cv2.imread(big)[120:360, 160:480])
    res = image_unique_diff(big, crop)
    assert res['recognizable'] is False and res['mean_of'] > res['threshold']


def test_diff_flat_frames_have_no_points(tmp_path):
    """Плоские кадры: хеши равны, а претектов ORB нет вовсе — ветка пустого списка."""
    flat = np.full((64, 64), FLAT_GRAY, np.uint8)
    res = image_unique_diff(_write(tmp_path, 'a.png', flat), _write(tmp_path, 'b.png', flat))
    assert res['mean_of'] == 0.0 and res['recognizable'] is True
    assert res['points'] == 0 and res['matched'] == 0 and res['points_share'] == 0.0


# -------------------------------------------------------------------- cost

def test_cost_same_frame_costs_nothing(tmp_path):
    """Тот же кадр: отношение зерна и резкости ровно 1, вердикт — фотореалистично."""
    path = _noise(tmp_path, 'a.png')
    res = image_unique_cost(path, path)
    assert res['grain'] == res['sharpness'] == 1.0
    assert res['brightness_before'] == res['brightness_after']
    assert res['photoreal'] is True


def test_cost_blur_costs_sharpness_and_grain(tmp_path):
    """Размытие — цена: резкость и зерно падают, кадр «глаже оригинала»."""
    before = _noise(tmp_path, 'a.png')
    res = image_unique_cost(before, _write(
        tmp_path, 'b.png', cv2.GaussianBlur(cv2.imread(before), (0, 0), 4)))
    assert res['sharpness'] < 0.8 and res['sharpness_after'] < res['sharpness_before']
    assert res['grain'] < 0.8 and res['photoreal'] is False


def test_cost_uniform_brightness_is_free(tmp_path):
    """Осветление не трогает зерно и резкость: ядра меряют только перепады."""
    before = _noise(tmp_path, 'a.png')
    res = image_unique_cost(before, _write(tmp_path, 'b.png', _brighten(before, 40)))
    assert res['grain'] == res['sharpness'] == 1.0 and res['photoreal'] is True
    assert res['brightness_after'] == round(res['brightness_before'] + 40.0, 1)


def test_cost_crop_measured_on_shared_pixels(tmp_path):
    """Кроп находится в исходном и сверяется на тех же пикселях: цена нулевая.

    Без привязки по `matchTemplate` кроп раздувался бы до размера исходного,
    и резкость показала бы интерполяцию, а не обработку.
    """
    before = _scene(tmp_path, 'big.png', seed=11, shape=(480, 640))
    crop = _write(tmp_path, 'crop.png', cv2.imread(before)[120:360, 160:480])
    res = image_unique_cost(before, crop)
    assert res['grain'] == res['sharpness'] == 1.0 and res['photoreal'] is True


def test_cost_upscaled_after_is_rescaled_back(tmp_path):
    """Увеличенный вдвое кадр приводится к исходному размеру — цена та же."""
    before = _scene(tmp_path, 'a.png', seed=11, shape=(480, 640))
    up = cv2.resize(cv2.imread(before), (1280, 960), interpolation=cv2.INTER_AREA)
    res = image_unique_cost(before, _write(tmp_path, 'up.png', up))
    assert res['grain'] == res['sharpness'] == 1.0 and res['photoreal'] is True
    assert res['brightness_after'] == res['brightness_before']


def test_cost_unreadable_frame_raises(tmp_path):
    """Не читается любой из пары — тот же ValueError, что и у хешей."""
    good = _noise(tmp_path, 'a.png')
    with pytest.raises(ValueError, match='не прочитан один из кадров'):
        image_unique_cost(good, str(tmp_path / 'nope.png'))
    with pytest.raises(ValueError, match='не прочитан один из кадров'):
        image_unique_cost(str(tmp_path / 'nope.png'), good)
