"""Тесты `image_probe`: геометрия зон и замер заплатки — офлайн, на сгенерированных кадрах.

Кадры рисуются PIL в tmp_path: плоские тона, чтобы медиана зоны была точным числом,
а Δ — разницей тонов, а не статистикой живого снимка.
"""
import pytest
from PIL import Image

from image_.image_probe import image_probe_diff, image_probe_zones


def _frame(tmp_path, name, color, patch=None, patch_color=None):
    """Кадр 100x100 заданного тона; опционально заплатка 20,20–80,80 своего цвета."""
    img = Image.new('RGB', (100, 100), color)
    if patch:
        for x in range(patch[0], patch[2]):
            for y in range(patch[1], patch[3]):
                img.putpixel((x, y), patch_color)
    path = str(tmp_path / name)
    img.save(path)
    return path


BOX = [20, 20, 80, 80]
GRAY, RED = (200, 200, 200), (255, 0, 0)


def test_zones_without_kps_cut_box_by_fixed_ratios():
    """Без точек: top 30 %, core 30–85 % по высоте и по четверти сбоку, bottom 15 %."""
    z = image_probe_zones([0, 0, 100, 200])
    assert z['top'] == (0, 0, 100, 60)
    assert z['core'] == (25, 60, 75, 170)
    assert z['bottom'] == (0, 170, 100, 200)


def test_zones_with_kps_follow_eyes_and_mouth():
    """С точками: лоб между глаз и рот, овал и тело — по тем же долям маски."""
    kps = [[10, 40], [30, 40], [20, 60], [12, 90], [28, 90]]   # глаза y=40, рот y=90
    z = image_probe_zones([0, 0, 100, 200], kps, body=0.45)
    # fh = 90-40 = 50: above_oval до 40-17.5=22, лоб 22..85, щёки 90..160.
    assert z['above_oval'] == (0, 0, 100, 22)
    assert z['forehead'] == (60, 22, 40, 85)
    assert z['cheeks'] == (60, 90, 40, 160)
    assert z['below_oval'] == (0, 120, 100, 200)
    assert z['body_zone'] == (0, 200, 100, 290)


def test_identical_frames_are_zero_everywhere(tmp_path):
    """Тот же файл с двух сторон: ни Δ, ни следа вне бокса, ни шва."""
    a = _frame(tmp_path, 'a.png', GRAY)
    got = image_probe_diff(a, a, BOX)
    assert got['outside'] == 0 and got['seam'] == 0
    for zone in got['zones'].values():
        assert zone['delta'] == pytest.approx([0.0, 0.0, 0.0])


def test_patch_inside_box_shows_rgb_delta_and_clean_outside(tmp_path):
    """Заплата внутри бокса: медианы зон — новый тон против старого, вне бокса 0."""
    src = _frame(tmp_path, 'src.png', GRAY)
    comp = _frame(tmp_path, 'comp.png', GRAY, patch=(20, 20, 80, 80), patch_color=RED)
    got = image_probe_diff(comp, src, BOX)
    # Порядок RGB, не BGR: красный — [255, 0, 0].
    assert got['zones']['top']['now'] == pytest.approx([255.0, 0.0, 0.0])
    assert got['zones']['top']['was'] == pytest.approx([200.0, 200.0, 200.0])
    assert got['zones']['core']['delta'] == pytest.approx([55.0, -200.0, -200.0])
    assert got['outside'] == 0


def test_touch_outside_box_is_caught(tmp_path):
    """Затронутый столбец вне бокса — outside обязан показать величину задевания."""
    src = _frame(tmp_path, 'src.png', GRAY)
    comp = _frame(tmp_path, 'comp.png', GRAY)
    img = Image.open(comp)
    for y in range(100):
        img.putpixel((0, y), (100, 100, 100))
    img.save(comp)
    got = image_probe_diff(comp, src, BOX)
    assert got['outside'] == 100


def test_seam_is_jump_on_top_band_of_box(tmp_path):
    """Шов: заплатка начинается ровно у границы бокса — скачок 200 на полосе 2 px."""
    src = _frame(tmp_path, 'src.png', GRAY)
    comp = _frame(tmp_path, 'comp.png', GRAY, patch=(20, 20, 80, 80), patch_color=RED)
    assert image_probe_diff(comp, src, BOX)['seam'] == 200


def test_whole_frame_box_never_falls_over_edges(tmp_path):
    """box=None — весь кадр: верхний срез пуст, seam=0, зоны без точек на месте."""
    a = _frame(tmp_path, 'a.png', GRAY)
    got = image_probe_diff(a, a)
    assert got['seam'] == 0 and got['outside'] == 0
    assert set(got['zones']) == {'top', 'core', 'bottom'}


def test_unreadable_pair_raises(tmp_path):
    """Не картинка, а мусор: явная ValueError, а не молчаливый None-кадр."""
    bad = tmp_path / 'bad.png'
    bad.write_bytes(b'not an image')
    good = _frame(tmp_path, 'good.png', GRAY)
    with pytest.raises(ValueError):
        image_probe_diff(str(bad), good)
