"""Тесты `adb_crop`: вырезка в натуральную величину, подрезка области, пересчёт точки — офлайн.

Телефона нет: кадр либо кладётся файлом в `source`, либо приходит байтами PNG из-под
подменённого `adb_capture`. Проверяется арифметика — границы, подрезка до экрана, масштаб
увиденного и обратный ход точки на экран; что вырезка не уменьшена, видно по пикселям.
"""
import io
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image

import adb_.adb_crop as crop_mod
from adb_.adb_crop import ADB_CROP_PAD, adb_crop_box, adb_crop_on, adb_crop_part, adb_crop_point

REPO = Path(__file__).resolve().parents[1]

SCREEN = (200, 400)


# ————— прямоугольник —————

def test_adb_crop_box_keeps_natural_pixels(tmp_path):
    """Вырезка в исходных пикселях: пиксель вырезки = пиксель экрана с тем же номером."""
    screen = _screen_file(tmp_path)
    cut = adb_crop_box((10, 20, 110, 120), path=str(tmp_path / 'cut.png'), source=screen)
    assert cut['path'] == str(tmp_path / 'cut.png')
    assert (cut['box'], cut['size']) == ((10, 20, 110, 120), (100, 100))
    with Image.open(cut['path']) as image:
        assert image.size == (100, 100)
        assert [image.getpixel(xy) for xy in ((0, 0), (37, 91))] == \
            [_pixel(10, 20), _pixel(47, 111)]


def test_adb_crop_box_saved_as_jpeg_by_extension(tmp_path):
    """Без расширения пути не спорят: формат берётся из него, JPEG читается целиком."""
    cut = adb_crop_box((0, 0, 200, 400), path=str(tmp_path / 'cut.jpg'),
                       source=_screen_file(tmp_path))
    with Image.open(cut['path']) as image:
        assert image.format == 'JPEG' and image.size == SCREEN


def test_adb_crop_box_clamped_to_screen(tmp_path):
    """Вылезающее за край подрезается до экрана, а не роняет вычисление на пустом rect."""
    cut = adb_crop_box((-30, -40, 260, 480), path=str(tmp_path / 'c.png'),
                       source=_screen_file(tmp_path))
    assert cut['box'] == (0, 0, 200, 400) and cut['size'] == SCREEN


@pytest.mark.parametrize('box', [
    (600, 10, 700, 100),      # целиком за правым краем
    (10, 500, 100, 600),      # целиком ниже экрана
    (100, 10, 100, 60),       # нулевая ширина
])
def test_adb_crop_box_empty_area_is_error(box, tmp_path):
    """Пустая после подрезки область — ValueError, а не файл нулевого размера."""
    with pytest.raises(ValueError, match='пуст'):
        adb_crop_box(box, path=str(tmp_path / 'c.png'), source=_screen_file(tmp_path))


def test_adb_crop_part_cuts_named_region(tmp_path):
    """Именованная область — доли экрана, посчитанные по фактическому размеру кадра."""
    expected = {'top': (0, 0, 200, 200), 'bottom': (0, 200, 200, 400),
                'left': (0, 0, 100, 400), 'right': (100, 0, 200, 400),
                'center': (50, 100, 150, 300)}
    for name, box in expected.items():
        cut = adb_crop_part(name, path=str(tmp_path / f'{name}.png'), source=_screen_file(tmp_path))
        assert cut['box'] == box, name
        assert cut['size'] == (box[2] - box[0], box[3] - box[1]), name


def test_adb_crop_part_unknown_name_lists_choices(tmp_path):
    """Опечатка в имени области называется списком вариантов, а не молчаливым `top`."""
    with pytest.raises(ValueError, match='top'):
        adb_crop_part('diagonal', source=_screen_file(tmp_path))


# ————— элемент по надписи —————

def test_adb_crop_on_pads_element_from_dump(tmp_path, monkeypatch):
    """Вырезка по элементу берёт границы из дампа с запасом `pad` вокруг."""
    _fake_screen(monkeypatch)
    _fake_node(monkeypatch, {'text': 'Профиль', 'bounds': (30, 40, 130, 80), 'tap': (80, 60)})
    cut = adb_crop_on('Профиль', path=str(tmp_path / 'c.png'))
    assert cut['box'] == (30 - ADB_CROP_PAD, 40 - ADB_CROP_PAD,
                          130 + ADB_CROP_PAD, 80 + ADB_CROP_PAD)
    assert cut['size'] == (148, 88)


def test_adb_crop_on_clamps_pad_at_screen_edge(tmp_path, monkeypatch):
    """Запас у самого края не уводит за экран: границы подрезаются до кадра."""
    _fake_screen(monkeypatch)
    _fake_node(monkeypatch, {'text': 'Низ', 'bounds': (150, 360, 200, 399), 'tap': (175, 380)})
    cut = adb_crop_on('Низ', path=str(tmp_path / 'c.png'))
    assert cut['box'] == (126, 336, 200, 400) and cut['size'] == (74, 64)


def test_adb_crop_on_asks_frame_at_full_scale(monkeypatch, tmp_path):
    """Кадр для вырезки снимается без уменьшения — иначе смысл вырезки теряется."""
    calls = []

    def capture(serial: str = '', max_side: int = 0) -> bytes:
        calls.append((serial, max_side))
        return _png_bytes()

    monkeypatch.setattr(crop_mod, 'adb_capture', capture)
    _fake_node(monkeypatch, {'text': 'X', 'bounds': (0, 0, 10, 10), 'tap': (5, 5)})
    adb_crop_on('X', serial='S7', path=str(tmp_path / 'c.png'))
    assert calls == [('S7', 0)]


def test_adb_crop_on_without_label_names_the_label(monkeypatch):
    """Надписи на экране нет — названа она, а не абстрактная «ошибка дампа»."""
    _fake_screen(monkeypatch)
    _fake_node(monkeypatch, {})
    with pytest.raises(RuntimeError, match='Профиль'):
        adb_crop_on('Профиль')


def test_adb_crop_on_element_without_bounds_points_to_tap(monkeypatch):
    """Ярлык вкладки без своих границ — ошибка с точкой нажатия, режь по области."""
    _fake_screen(monkeypatch)
    _fake_node(monkeypatch, {'text': 'Щоденник', 'bounds': (), 'tap': (306, 261)})
    with pytest.raises(RuntimeError, match='306, 261'):
        adb_crop_on('Щоденник')


# ————— пересчёт точки с вырезки —————

@pytest.mark.parametrize('seen, expected', [
    ((), (160, 240)),           # вырезку не уменьшали — только сдвиг
    ((400, 500), (160, 240)),  # «увиденный» размер равен вырезке — множитель единичный
    ((200, 250), (220, 280)),  # вдвое уменьшенный кадр: каждая координата удваивается
])
def test_adb_crop_point_maps_back_to_screen(seen, expected):
    """Точка с вырезки — в координатах экрана; масштаб по `seen` только когда он нужен."""
    cut = {'path': 'x', 'box': (100, 200, 500, 700), 'size': (400, 500)}
    assert adb_crop_point(cut, 60, 40, seen=seen) == expected


@pytest.mark.parametrize('broken', [(), [], (0, 0), (300,), 'abc', (0, 250)])
def test_adb_crop_point_ignores_useless_seen(broken):
    """`seen` без двух настоящих размеров множителя не задаёт — остаётся только сдвиг."""
    cut = {'path': 'x', 'box': (100, 200, 500, 700), 'size': (400, 500)}
    assert adb_crop_point(cut, 60, 40, seen=broken) == (160, 240)


def test_adb_crop_point_truncates_toward_crop_origin():
    """Дробный множитель округляется к началу вырезки, а не к её дальнему краю."""
    cut = {'path': 'x', 'box': (10, 20, 110, 120), 'size': (100, 100)}
    assert adb_crop_point(cut, 60, 60, seen=(33, 33)) == (191, 201)


def test_adb_crop_point_of_own_crop_lands_inside_box(tmp_path):
    """Обратный ход замкнут: точка своей вырезки возвращается точкой исходного кадра."""
    screen = _screen_file(tmp_path)
    cut = adb_crop_box((100, 200, 300, 380), path=str(tmp_path / 'c.png'), source=screen)
    x, y = adb_crop_point(cut, 37, 91)
    assert (x, y) == (137, 291)
    with Image.open(screen) as whole, Image.open(cut['path']) as piece:
        assert whole.getpixel((x, y)) == piece.getpixel((37, 91))


# ————— CLI —————

def test_adb_crop_cli_point_prints_screen_coordinates():
    """`point x y --box …` печатает экранные координаты — офлайн, без устройства."""
    out = _cli('point', '60', '40', '--box', '100,200,500,700')
    assert out[0] == 0 and out[1].split() == ['160', '240']
    _rc, err = _cli('point', '60', '40')
    assert '--box' in err


def test_adb_crop_cli_point_scales_seen_pixels():
    """`--seen WxH` — тот же пересчёт с множителем, какой делает `adb_crop_point`."""
    out = _cli('point', '60', '40', '--box', '100,200,500,700', '--seen', '200x250')[1]
    assert out.split() == ['220', '280']


def test_adb_crop_cli_bad_part_exits_with_options():
    """Неверная область в CLI — код возврата 1 и перечень допустимых имён."""
    code, err = _cli('part', 'diagonal')
    assert code == 1 and 'ошибка в аргументах' in err and 'top' in err


# ————— подставные —————


def _pixel(x: int, y: int):
    return (x * 7 % 256, y * 11 % 256, (x + y) % 256)


_PATTERN = {}


def _pattern(size=SCREEN):
    """Кадр с узором: пиксель зависит от координат, по нему видно, откуда взята вырезка."""
    if size not in _PATTERN:
        raw = bytes(value
                    for y in range(size[1])
                    for x in range(size[0])
                    for value in _pixel(x, y))
        _PATTERN[size] = Image.frombytes('RGB', size, raw)
    return _PATTERN[size]


def _screen_file(tmp_path, size=SCREEN) -> str:
    """Снимок экрана файлом в `tmp_path` — тот вход, который `source` читает без adb."""
    path = tmp_path / 'screen.png'
    _pattern(size).save(path)
    return str(path)


def _png_bytes(size=SCREEN) -> bytes:
    """Тот же кадр байтами PNG — ответ подменённого `adb_capture`."""
    buffer = io.BytesIO()
    _pattern(size).save(buffer, 'PNG')
    return buffer.getvalue()


def _fake_screen(monkeypatch, size=SCREEN):
    """Экран устройства — байты из памяти; `adb` не зовём."""
    monkeypatch.setattr(crop_mod, 'adb_capture', lambda serial='', max_side=0: _png_bytes(size))


def _fake_node(monkeypatch, node: dict):
    """Ответ `adb_ui_find` — готовый узел дампа."""
    monkeypatch.setattr(crop_mod, 'adb_ui_find', lambda query, serial='', exact=False: node)


def _cli(*args):
    """Вызов `python -m adb_.adb_crop` без устройства; вернуть (код, stderr или stdout)."""
    proc = subprocess.run([sys.executable, '-m', 'adb_.adb_crop', *args], cwd=str(REPO),
                          env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    return proc.returncode, (proc.stdout if proc.returncode == 0 else proc.stderr)
