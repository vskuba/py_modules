"""Плёнка из кадров: сравнение по dHash и сборка GIF.

Здесь проверяется то, что можно пощупать без браузера и без диска: перцептивное
равенство кадров, приведение их к общей высоте, подписи, заставка и длительности
в файле. Кадры — байты PNG в памяти, файл плёнки пишется только в `tmp_path`.
"""

import io
import pathlib
import sys

import pytest
from PIL import Image, ImageDraw

from image_.image_film import (
    IMAGE_FILM_BADGE_PART,
    IMAGE_FILM_DARK,
    IMAGE_FILM_COLORS,
    IMAGE_FILM_FRAME_MS,
    IMAGE_FILM_LAST_MS,
    IMAGE_FILM_TITLE,
    IMAGE_FILM_TITLE_MS,
    IMAGE_FILM_TITLE_Y_MAX,
    _film_align,
    _film_badge,
    _film_fit,
    _film_hash,
    _film_label,
    _film_palette,
    _film_title,
    _hamming,
    _pillow,
    image_film_gif,
    image_film_same,
)

RED = (200, 30, 30)
BLUE = (30, 30, 200)


def _png_of(shot):
    """Байты PNG готового кадра."""
    field = io.BytesIO()
    shot.save(field, 'PNG')
    return field.getvalue()


def _png(color=RED, wide=120, tall=80):
    """Байты PNG — однотонный кадр заданного размера."""
    field = io.BytesIO()
    Image.new('RGB', (wide, tall), color).save(field, 'PNG')
    return field.getvalue()


def _stripes(color=RED, wide=120, tall=80):
    """Кадры с полосами: у однотонной картинки хеш не различает краски вовсе."""
    shot = Image.new('RGB', (wide, tall), (255, 255, 255))
    draw = ImageDraw.Draw(shot)
    for x in range(0, wide, 30):
        draw.rectangle((x, 10, x + 15, tall - 10), fill=color)
    return shot


def _blocks(color=RED, wide=120, tall=80):
    """Другая раскладка яркости: тёмный квадрат в левом верхнем углу."""
    shot = Image.new('RGB', (wide, tall), (255, 255, 255))
    ImageDraw.Draw(shot).rectangle((0, 0, wide // 2, tall // 2), fill=color)
    return shot


def _flip(raw, which):
    """Тот же кадр, перевёрнутый в ту же сторону: раскладка яркости другая."""
    out = io.BytesIO()
    Image.open(io.BytesIO(raw)).transpose(which).save(out, 'PNG')
    return out.getvalue()


def _jpeg(raw, quality=40):
    """Тот же кадр, перечитанный JPEG'ом: шум сжатия без изменения картинки."""
    shot = Image.open(io.BytesIO(raw))
    out = io.BytesIO()
    shot.save(out, 'JPEG', quality=quality)
    return out.getvalue()


# ── image_film_same ──────────────────────────────────────────────────────────

def test_film_same_identical_bytes_are_same():
    """Один и тот же кадр — «ничего не изменилось»: плёнка такой кадр выбросит."""
    assert image_film_same(_png(), _png()) is True


def test_film_same_different_picture_is_change():
    """Другая раскладка яркости — изменение: кадр обязан остаться в плёнке."""
    assert image_film_same(_png_of(_stripes(RED)), _png_of(_blocks(RED))) is False


def test_film_same_ignores_jpeg_noise():
    """Тот же кадр другим JPEG'ом — не изменение: иначе каждый снимок был бы новым."""
    raw = _png_of(_stripes(RED))
    assert image_film_same(raw, _jpeg(raw, quality=40)) is True
    assert image_film_same(raw, _jpeg(raw, quality=60)) is True


def test_film_same_structural_change_is_not_noise():
    """Зеркальный кадр — та же краска в других местах: это перерисовка, а не шум."""
    raw = _png_of(_stripes(RED))
    assert image_film_same(raw, _flip(raw, Image.FLIP_LEFT_RIGHT)) is False


def test_film_same_tolerance_moves_threshold():
    """Порог в битах: тот же расхождение при большом допуске «равно», при нуле — «нет»."""
    raw = _png_of(_stripes(RED))
    other = _flip(raw, Image.FLIP_LEFT_RIGHT)
    apart = _hamming(_film_hash(raw), _film_hash(other))
    assert apart > 0
    assert image_film_same(raw, other, tolerance=0) is False
    assert image_film_same(raw, other, tolerance=apart) is True


def test_film_same_empty_frame_is_not_same():
    """Пустой кадр — не «одинаково»: потерянный снимок не должен съесть кадр плёнки."""
    raw = _png()
    assert image_film_same(b'', raw) is False
    assert image_film_same(raw, b'') is False
    assert image_film_same(b'', b'') is False


def test_film_same_broken_frame_does_not_raise():
    """Нечитаемый кадр — ответ `False`, а не исключение: прогон не рушится из-за кадра."""
    assert image_film_same(_png(), b'not an image at all') is False
    assert image_film_same(b'garbage', b'more garbage') is False


def test_film_hash_is_stable_and_hamming_counts_bits():
    """Хеш детерминирован, `distance` считает расходящиеся биты."""
    raw = _png()
    assert _film_hash(raw) == _film_hash(raw)
    assert _hamming(0, 0) == 0
    assert _hamming(0b1011, 0b0001) == 2


def test_film_pillow_missing_reports_words(tmp_path, monkeypatch):
    """Нет Pillow — отказ словами, а не `ImportError`: вывод клинка читаем."""
    monkeypatch.setitem(sys.modules, 'PIL', None)
    with pytest.raises(RuntimeError, match='Pillow'):
        _pillow()


# ── приведение кадров к общему размеру ───────────────────────────────────────

def test_film_align_levels_heights_to_median():
    """Все кадры одной высоты — медианной, и ширины общей: GIF кладёт кадр на кадр."""
    shots = _film_align([Image.new('RGB', (60, 40), RED),
                         Image.new('RGB', (60, 300), BLUE),
                         Image.new('RGB', (60, 50), (10, 10, 10))])
    assert [one.size for one in shots] == [(60, 50)] * 3
    assert all(one.mode == 'RGB' for one in shots)


def test_film_align_pads_short_frame_below():
    """Короткий кадр дотягивается белым СНИЗУ: содержимое остаётся на своих местах."""
    short, tall = Image.new('RGB', (30, 10), RED), Image.new('RGB', (30, 30), BLUE)
    first = _film_align([short, tall, Image.new('RGB', (30, 20), BLUE)])[0]
    assert first.size == (30, 20)
    assert first.getpixel((15, 5)) == RED
    assert first.getpixel((15, 19)) == (255, 255, 255)


def test_film_align_shrinks_tall_frame_whole():
    """Высокий кадр ужимается ЦЕЛИКОМ, а не режется: низ кадра — кнопки и итоги."""
    shots = _film_align([Image.new('RGB', (10, 20), RED),
                         Image.new('RGB', (10, 60), BLUE),
                         Image.new('RGB', (10, 30), BLUE)])
    assert [one.size for one in shots] == [(10, 30)] * 3
    assert shots[1].getpixel((5, 2)) == BLUE


def test_film_fit_scales_by_width_and_keeps_height():
    """Кадр сжимается до ширины плёнки, высота сохраняется: `height=0` — не резать."""
    assert _film_fit(Image.new('RGB', (1200, 900), RED), 600, 0).size == (600, 450)
    assert _film_fit(Image.new('RGB', (1200, 900), RED), 600, 100).size == (600, 100)


def test_film_fit_leaves_narrow_frame():
    """Уже запрошенной ширины кадр не растягивается: вверх по качеству не прыгают."""
    assert _film_fit(Image.new('RGB', (120, 80), RED), 600, 0).size == (120, 80)


# ── подписи, заставка, палитра ───────────────────────────────────────────────

def test_film_label_prefers_given_number():
    """Переданный номер шага важнее собственного счёта; пустая подпись — запасная."""
    assert _film_label(None, 2) == 'Шаг 3'
    assert _film_label(['a'], 1) == 'Шаг 2'
    assert _film_label(['  ', 'X'], 0) == 'Шаг 1'
    assert _film_label(['  Step 3 '], 0) == 'Step 3'


def test_film_badge_overlays_strip_on_top():
    """Полоса подписи НАКЛАДЫВАЕТСЯ сверху и растёт от ширины кадра, низ не тронут."""
    for wide in (300, 600):
        shot = Image.new('RGB', (wide, 100), (255, 255, 255))
        _film_badge(shot, 'Шаг 3')
        high = max(14, round(wide * IMAGE_FILM_BADGE_PART))
        dark_rows = [y for y in range(100) if shot.getpixel((0, y)) == IMAGE_FILM_DARK]
        assert dark_rows == list(range(high + 1))
        assert shot.getpixel((wide // 2, 99)) == (255, 255, 255)


def test_film_title_dark_frame_with_text_centered():
    """Заставка — тёмный кадр того же размера, текст по центру, ниже `Y_MAX` не опускается."""
    small = _film_title((200, 200), IMAGE_FILM_TITLE)
    assert small.size == (200, 200) and small.mode == 'RGB'
    assert small.getpixel((0, 0)) == IMAGE_FILM_DARK
    rows = [y for y in range(200) if any(small.getpixel((x, y)) != IMAGE_FILM_DARK
                                         for x in range(200))]
    assert abs((rows[0] + rows[-1]) / 2 - 100) <= 6

    tall = _film_title((200, 2000), IMAGE_FILM_TITLE)
    lines = [y for y in range(2000) if any(tall.getpixel((x, y)) != IMAGE_FILM_DARK
                                           for x in range(200))]
    center = (lines[0] + lines[-1]) / 2
    assert abs(center - IMAGE_FILM_TITLE_Y_MAX) <= 12


def test_film_palette_reduces_colors_for_gif():
    """Кадры уходят в палитру GIF с потолком цветов из шапки модуля."""
    source = Image.new('RGB', (64, 64))
    pixels = [((x * 4) % 256, (y * 4) % 256, (x * y) % 256)
              for y in range(64) for x in range(64)]
    assert len(set(pixels)) > IMAGE_FILM_COLORS
    source.putdata(pixels)
    frame = _film_palette([source])[0]
    assert frame.mode == 'P'
    assert len(frame.getpalette()) // 3 <= IMAGE_FILM_COLORS


# ── image_film_gif ───────────────────────────────────────────────────────────

def test_film_gif_writes_file_and_reports_it(tmp_path):
    """Плёнка записана, `bytes` — реальный размер файла, `path` — куда попали кадры."""
    out = tmp_path / 'film.gif'
    got = image_film_gif([_png(RED), _png(BLUE), _png((10, 200, 10))], str(out))
    assert got['error'] == '' and got['frames'] == 3
    assert got['path'] == str(out) and got['bytes'] == out.stat().st_size > 0
    assert Image.open(got['path']).n_frames == got['frames'] + 1  # + заставка


def test_film_gif_durations_step_by_step(tmp_path):
    """Длительности: заставка, обычные кадры, долгий последний."""
    got = image_film_gif([_png(RED), _png(BLUE), _png((10, 200, 10))],
                         str(tmp_path / 'd.gif'))
    gif = Image.open(got['path'])
    durations = []
    for at in range(gif.n_frames):
        gif.seek(at)
        durations.append(gif.info['duration'])
    assert durations == [IMAGE_FILM_TITLE_MS, IMAGE_FILM_FRAME_MS,
                         IMAGE_FILM_FRAME_MS, IMAGE_FILM_LAST_MS]


def test_film_gif_without_title_has_no_extra_frame(tmp_path):
    """Пустой `title` — без заставки: кадров в файле ровно столько, сколько снято."""
    got = image_film_gif([_png(RED), _png(BLUE)], str(tmp_path / 't.gif'), title='')
    assert Image.open(got['path']).n_frames == 2


def test_film_gif_frames_count_shots_not_pictures(tmp_path):
    """`frames` — число снятых кадров, а не картинок в файле: сверка прогоном."""
    got = image_film_gif([_png(RED), _png(BLUE)], str(tmp_path / 'c.gif'))
    assert got['frames'] == 2 and Image.open(got['path']).n_frames == 3


def test_film_gif_single_frame_writes_nothing(tmp_path):
    """Один кадр — никакого файла: плёнка из одного кадра это просто кадр."""
    out = tmp_path / 'one.gif'
    got = image_film_gif([_png()], str(out))
    assert got['error'] == 'кадров меньше двух — плёнки не выйдет'
    assert got['frames'] == 1 and got['bytes'] == 0 and got['path'] == ''
    assert not out.exists()


def test_film_gif_broken_frame_is_skipped(tmp_path):
    """Битый кадр выпадает, остальные собираются: прогон не из-за одного кадра."""
    got = image_film_gif([_png(RED), b'zzz', _png(BLUE)], str(tmp_path / 'b.gif'))
    assert got['error'] == '' and got['frames'] == 2
    assert pathlib.Path(got['path']).exists()


def test_film_gif_all_frames_broken_reports_words(tmp_path):
    """Ни одного читаемого кадра — отказ словами, файл не пишется."""
    out = tmp_path / 'bad.gif'
    got = image_film_gif([b'x', b'y'], str(out))
    assert got['error'] == 'читаемых кадров меньше двух' and not out.exists()


def test_film_gif_creates_missing_folder(tmp_path):
    """Каталог плёнки создаётся: `out` в несуществующем пути — не ошибка."""
    out = tmp_path / 'runs' / 'first' / 'film.gif'
    got = image_film_gif([_png(RED), _png(BLUE)], str(out))
    assert out.exists() and got['path'] == str(out)


def test_film_gif_frames_share_one_size(tmp_path):
    """Кадры разной высоты в файле одного размера: короткий не показывается с хвостом."""
    got = image_film_gif([_png(RED, 120, 80), _png(BLUE, 120, 400)],
                         str(tmp_path / 's.gif'))
    gif = Image.open(got['path'])
    assert gif.size == (120, 400) and gif.n_frames == 3
