"""Полосы-локаторы: где в кадре лежит нужная цветная плашка.

Скан здесь настоящий — строки перебираются пиксель за пикселем, — поэтому
тесты меряют арифметику сканера, а не вызовы мок'ов: границы полосы, долю
совпавших точек, склейку соседних строк, расширение `pad` и клампы по краю
кадра. Кадр собирается в памяти (`PIL.Image.new`), файлы кропов — только в
`tmp_path`: на диск тесты не пишут.
"""

from PIL import Image

from image_.image_band import image_band_crop, image_band_find

BEIGE = (240, 234, 216)
OTHER = (250, 250, 250)

WIDE, TALL = 80, 40


def _canvas(rows=(), wide=WIDE, tall=TALL, color=BEIGE, ground=OTHER):
    """Кадр `wide`x`tall`, где строки из `rows` залиты `color`, прочее — `ground`."""
    im = Image.new('RGB', (wide, tall), ground)
    for y in rows:
        for x in range(wide):
            im.putpixel((x, y), color)
    return im


def test_band_row_matches_by_color():
    """Строка нужного цвета — полоса, соседние чужие строки в неё не входят."""
    assert image_band_find(_canvas([5, 6, 7, 8, 20, 21, 22, 23]), BEIGE) == [(5, 8), (20, 23)]


def test_band_wrong_color_finds_nothing():
    """Другой эталон — пустой список: полоса ищется по цвету, а не по контрасту."""
    assert image_band_find(_canvas([5, 6, 7, 8]), (10, 20, 30)) == []


def test_band_tolerance_absorbs_near_colors():
    """Цвет в допуске `tol` — та же плашка: JPEG вокруг неё дрожит на единицы."""
    im = _canvas([5, 6, 7, 8], color=(244, 231, 213))
    assert image_band_find(im, BEIGE, tol=(6, 6, 6)) == [(5, 8)]
    assert image_band_find(im, BEIGE, tol=(0, 0, 0)) == []


def test_band_ratio_decides_whether_row_is_band():
    """Доля совпавших точек решает: половина строки — это полоса или уже нет."""
    im = Image.new('RGB', (WIDE, TALL), OTHER)
    for y in (10, 11, 12, 13):
        for x in range(WIDE // 2):
            im.putpixel((x, y), BEIGE)
    assert image_band_find(im, BEIGE, ratio=0.5) == [(10, 13)]
    assert image_band_find(im, BEIGE, ratio=0.9) == []


def test_band_y_step_merges_gap_within_two_steps():
    """Соседние строки через пропуск в один шаг шагомера — одна полоса."""
    assert image_band_find(_canvas([5, 7]), BEIGE, min_height=1) == [(5, 7)]


def test_band_y_step_splits_distant_rows():
    """Дыра больше двух шагов — две полосы, а не одна растянутая."""
    assert image_band_find(_canvas([5, 6, 9, 10]), BEIGE) == [(5, 6), (9, 10)]


def test_band_coarse_y_step_blurs_boundary_by_step():
    """Шаг `y_step` не рисует несуществующих границ: пропущенные строки входят в полосу."""
    assert image_band_find(_canvas([5, 6, 9, 10]), BEIGE, y_step=2) == [(6, 10)]


def test_band_min_height_drops_noise_rows():
    """Одиночная шумовая строка отсекается, с `min_height=1` она видна."""
    rows = [3, 30, 31, 32, 33, 34]
    assert image_band_find(_canvas(rows), BEIGE) == [(30, 34)]
    assert image_band_find(_canvas(rows), BEIGE, min_height=1) == [(3, 3), (30, 34)]


def test_band_pad_widens_and_clamps_to_frame():
    """`pad` расширяет полосу и не вылезает за кадр: нижняя плашка урезана."""
    assert image_band_find(_canvas([5, 6, 7, 8, 20, 21, 22, 23]), BEIGE, pad=3) == [(2, 11), (17, 26)]
    assert image_band_find(_canvas([37, 38, 39]), BEIGE, pad=5) == [(32, TALL - 1)]


def test_band_path_and_image_answer_same(tmp_path):
    """Путь и открытая картинка — один ответ: `src` принимается и так, и так."""
    im = _canvas([12, 13, 14])
    path = tmp_path / 'frame.png'
    im.save(str(path))
    assert image_band_find(str(path), BEIGE) == image_band_find(im, BEIGE) == [(12, 14)]


def test_band_crop_writes_numbered_files(tmp_path):
    """Каждая полоса — файл с номером; кроп равен полосе по высоте и ширине кадра."""
    out = tmp_path / 'b'
    got = image_band_crop(_canvas([5, 6, 7, 8, 20, 21, 22, 23]), str(out),
                          color=BEIGE)
    assert got['ok'] is True
    assert got['bands'] == [(5, 8), (20, 23)]
    assert [str(p) for p in got['files']] == [f'{out}_01.png', f'{out}_02.png']
    for path, (_, last) in zip(got['files'], got['bands']):
        crop = Image.open(path)
        assert crop.size == (WIDE, 4)
        assert crop.getpixel((0, 0)) == crop.getpixel((WIDE - 1, 3)) == BEIGE


def test_band_crop_pad_grows_files(tmp_path):
    """Кроп с `pad` шире полосы на `2 * pad` — ровно то, что вернул сканер."""
    got = image_band_crop(_canvas([20, 21, 22, 23]), str(tmp_path / 'p'),
                          color=BEIGE, pad=3)
    assert got['bands'] == [(17, 26)]
    assert Image.open(got['files'][0]).size == (WIDE, 10)


def test_band_crop_without_bands_reports_not_ok(tmp_path):
    """Ни одной полосы — `ok: False` и ни одного файла: молча пустой список тут не ответ."""
    got = image_band_crop(_canvas([5, 6]), str(tmp_path / 'none'), color=(1, 2, 3))
    assert got == {'ok': False, 'bands': [], 'files': []}
    assert list(tmp_path.iterdir()) == []


def test_band_crop_format_and_ext_name_files(tmp_path):
    """`fmt` задаёт формат и расширение, `ext` перебивает расширение."""
    jpeg = image_band_crop(_canvas([5, 6, 7, 8]), str(tmp_path / 'j'), fmt='jpeg',
                           color=BEIGE)
    assert jpeg['files'][0].endswith('_01.jpeg')
    png = image_band_crop(_canvas([5, 6, 7, 8]), str(tmp_path / 'k'), fmt='jpeg',
                          ext='jpg', color=BEIGE)
    assert png['files'][0].endswith('_01.jpg')
