"""Тесты линейных замеров `image_scan` — офлайн, на PIL-картинках в tmp_path.

Канва строится прямоугольниками: «панель», «строки текста», «иконка» — чтобы
границы отрезков, строк и габаритов были точными числами, а не порогами.
"""
import numpy as np
import pytest
from PIL import Image

from image_.image_scan import (_merge_gaps, _offset, _rect, _windows,
                               image_scan_bbox, image_scan_glyph,
                               image_scan_runs, image_scan_rows,
                               image_scan_windows, image_scan_windows_diff)


def _save(tmp_path, img, name='shot.png'):
    path = str(tmp_path / name)
    img.save(path)
    return path


def _panel(tmp_path, w=120, h=200, band=(40, 140)):
    """Серый кадр с белой горизонтальной панелью y ∈ [band0, band1)."""
    img = Image.new('RGB', (w, h), (128, 128, 128))
    img.paste('white', (0, band[0], w, band[1]))
    return _save(tmp_path, img)


def _text_rows(tmp_path, gaps=(), bands=((20, 28), (40, 48))):
    """Белый кадр с тёмными горизонтальными полосами «строк»."""
    img = Image.new('RGB', (100, 200), 'white')
    for y0, y1 in bands:
        img.paste('black', (10, y0, 90, y1))
    for y in gaps:
        img.paste((200, 200, 200), (10, y, 90, y + 1))
    return _save(tmp_path, img)


# ————— runs —————

def test_runs_axis_must_be_x_or_y():
    with pytest.raises(ValueError):
        image_scan_runs('whatever.png', axis='z')


def test_runs_finds_white_panel_along_center_column(tmp_path):
    got = image_scan_runs(_panel(tmp_path))
    assert got['runs'] == [(40, 139)] and got['count'] == 1
    assert got['axis'] == 'y' and got['pos'] == 60      # разрез по центру


def test_runs_horizontal_axis_and_pos(tmp_path):
    got = image_scan_runs(_panel(tmp_path), axis='x', pos=100)
    assert got['runs'] == [(0, 119)]
    assert image_scan_runs(_panel(tmp_path), axis='x', pos=10)['runs'] == []


@pytest.mark.xfail(strict=True, reason='BUG: image_scan_runs с rect режет разрез по чужой паре '
               'координат: для axis=y берёт (y0, x1) вместо (y0, y1), для axis=x — (x0, y0) '
               'вместо (x0, x1): rect[1:3] / rect[0:2] — не та пара')
def test_runs_rect_limits_search_along_the_cut_axis(tmp_path):
    got = image_scan_runs(_panel(tmp_path), rect=(0, 0, 120, 100))
    assert got['runs'] == [(40, 99)]                    # низ окна y1=100 отсекает панель
    got = image_scan_runs(_panel(tmp_path), axis='x', pos=100, rect=(30, 0, 100, 200))
    assert got['runs'] == [(30, 99)]                    # правый край окна x1=100


def test_runs_min_len_drops_compression_noise(tmp_path):
    thin = _panel(tmp_path, band=(40, 50))
    assert image_scan_runs(thin)['runs'] == []          # 10 px < min_len
    assert image_scan_runs(thin, min_len=5)['runs'] == [(40, 49)]


def test_runs_tones_hex_black_chroma_and_junk(tmp_path):
    img = Image.new('RGB', (40, 200), 'black')
    img.paste((0, 255, 0), (0, 50, 40, 150))
    path = _save(tmp_path, img)
    assert image_scan_runs(path, tone='#00ff00')['runs'] == [(50, 149)]
    assert image_scan_runs(path, tone='black')['runs'] == [(0, 49), (150, 199)]
    assert image_scan_runs(path, tone='chroma')['runs'] == [(50, 149)]
    with pytest.raises(ValueError):
        image_scan_runs(path, tone='sepia')


# ————— bbox —————

def test_bbox_chroma_box_and_shares(tmp_path):
    img = Image.new('RGB', (100, 100), (128, 128, 128))
    img.paste((255, 0, 0), (10, 20, 31, 41))            # x 10..30, y 20..40
    got = image_scan_bbox(_save(tmp_path, img))
    assert got['box'] == (10, 20, 30, 40) and got['count'] == 21 * 21
    assert got['share_w'] == 0.21 and got['share_h'] == 0.21


def test_bbox_rect_excluding_content_returns_none(tmp_path):
    img = Image.new('RGB', (100, 100), (128, 128, 128))
    img.paste((255, 0, 0), (10, 20, 31, 41))
    got = image_scan_bbox(_save(tmp_path, img), rect=(50, 0, 100, 100))
    assert got['box'] is None and got['count'] == 0 and got['share_w'] == 0.0


def test_bbox_alpha_thresh_ignores_buried_transparent_black(tmp_path):
    """Прозрачные углы RGBA-иконки не должны раздувать габарит 'black'."""
    img = Image.new('RGBA', (40, 40), (0, 0, 0, 0))
    img.paste((0, 0, 0, 255), (10, 10, 21, 21))         # видимое пятно 10..20
    path = _save(tmp_path, img, 'icon.png')
    assert image_scan_bbox(path, tone='black')['box'] == (0, 0, 39, 39)
    assert image_scan_bbox(path, tone='black', alpha_thresh=128)['box'] == (10, 10, 20, 20)


# ————— rows —————

def test_rows_centers_and_pitch(tmp_path):
    got = image_scan_rows(_text_rows(tmp_path))
    assert got['rows'] == [(20, 27), (40, 47)]
    assert got['centers'] == [23.5, 43.5] and got['pitch'] == 20.0


def test_rows_pitch_none_for_single_row(tmp_path):
    got = image_scan_rows(_text_rows(tmp_path, bands=((20, 28),)))
    assert got['pitch'] is None and len(got['rows']) == 1


def test_rows_merges_one_pixel_aa_gap_keeps_real_gap(tmp_path):
    """Щель 1 px внутри глифа склеивается, разрыв 5 px — две строки."""
    joined = image_scan_rows(_text_rows(tmp_path, gaps=(29,), bands=((20, 29), (30, 38))))
    assert joined['rows'] == [(20, 37)]
    split = image_scan_rows(_text_rows(tmp_path, bands=((20, 28), (34, 42))))
    assert split['rows'] == [(20, 27), (34, 41)]


def test_rows_min_height_drops_thin_strip(tmp_path):
    got = image_scan_rows(_text_rows(tmp_path, bands=((20, 21), (40, 48))), min_height=3)
    assert got['rows'] == [(40, 47)]


def test_merge_gaps_edge_of_granularity():
    """Щель длиной ровно gap склеивается, на пиксель длиннее — остаётся разрывом."""
    mask = np.array([True] * 4 + [False] * 2 + [True] * 4)
    assert _merge_gaps(mask, 2).tolist() == [True] * 10
    mask = np.array([True] * 4 + [False] * 3 + [True] * 4)
    assert _merge_gaps(mask, 2).tolist() == [True] * 4 + [False] * 3 + [True] * 4


# ————— glyph / windows —————

def test_glyph_bbox_of_dark_rect(tmp_path):
    img = Image.new('RGB', (100, 100), 'white')
    img.paste('black', (30, 10, 51, 26))                # тёмный блок x 30..50, y 10..25
    got = image_scan_glyph(_save(tmp_path, img), (0, 0, 100, 100))
    assert (got['x0'], got['y0'], got['x1'], got['y1']) == (30, 10, 50, 25)
    assert got['w'] == 21 and got['h'] == 16 and got['count'] == 21 * 16


def test_glyph_empty_window_raises(tmp_path):
    img = Image.new('RGB', (100, 100), 'white')
    with pytest.raises(ValueError):
        image_scan_glyph(_save(tmp_path, img), (0, 0, 50, 50))


def test_windows_batch_reports_empty_as_none(tmp_path):
    img = Image.new('RGB', (100, 100), 'white')
    img.paste('black', (10, 10, 20, 20))
    got = image_scan_windows(_save(tmp_path, img),
                             {'title': (0, 0, 50, 50), 'gap': (60, 60, 90, 90)})
    assert got['windows']['gap'] is None
    box = got['windows']['title']
    assert (box['x0'], box['y0'], box['x1'], box['y1']) == (10, 10, 19, 19)


def test_windows_window_over_edge_is_clipped_silently(tmp_path):
    """При смещённой сверке окно законно лезет за край — молча ограничивается."""
    img = Image.new('RGB', (100, 100), 'white')
    img.paste('black', (0, 0, 10, 10))
    box = image_scan_windows(_save(tmp_path, img), {'w': (-5, -5, 1000, 1000)})['windows']['w']
    assert (box['x0'], box['y0'], box['x1'], box['y1']) == (0, 0, 9, 9)


# ————— windows_diff —————

def _pair_shifted(tmp_path, dx=10):
    """Пара кадров: тёмный блок тот же, но в b сдвинут на dx по x."""
    a = Image.new('RGB', (120, 60), 'white')
    a.paste('black', (20, 20, 40, 30))
    b = Image.new('RGB', (120, 60), 'white')
    b.paste('black', (20 + dx, 20, 40 + dx, 30))
    return _save(tmp_path, a, 'a.png'), _save(tmp_path, b, 'b.png')


def test_diff_identical_frames_agree_with_zero_offset(tmp_path):
    a = _save(tmp_path, Image.new('RGB', (120, 60), 'white'), 'a.png')
    got = image_scan_windows_diff(a, a, {'void': (0, 0, 50, 50)})
    assert got['ok'] and tuple(got['offset']) == (0, 0)


def test_diff_auto_finds_constant_shift(tmp_path):
    a, b = _pair_shifted(tmp_path)
    got = image_scan_windows_diff(a, b, {'block': (10, 10, 60, 40)})
    assert got['ok'] and got['bad'] == [] and tuple(got['offset']) == (10, 0)


def test_diff_offset_none_marks_residual(tmp_path):
    a, b = _pair_shifted(tmp_path)
    got = image_scan_windows_diff(a, b, {'block': (10, 10, 60, 40)}, offset=None)
    assert got['offset'] is None and not got['ok'] and got['bad'] == ['block']
    assert got['windows']['block']['delta'] == (10, 0)


def test_diff_median_offset_survives_one_moved_window(tmp_path):
    """Три точки: две сдвинуты на 10, одна уехала на 40 — медиана берёт 10,
    съехавшая видна по resid и попадает в bad."""
    a = Image.new('RGB', (220, 60), 'white')
    b = Image.new('RGB', (220, 60), 'white')
    for x in (20, 80, 140):
        a.paste('black', (x, 20, x + 20, 30))
    for x, dx in ((20, 10), (80, 10), (140, 40)):
        b.paste('black', (x + dx, 20, x + dx + 20, 30))
    windows = {'p1': (10, 10, 60, 40), 'p2': (70, 10, 120, 40), 'p3': (130, 10, 180, 40)}
    got = image_scan_windows_diff(_save(tmp_path, a, 'a.png'),
                                  _save(tmp_path, b, 'b.png'), windows)
    assert tuple(got['offset']) == (10, 0)
    assert got['bad'] == ['p3'] and got['windows']['p3']['resid'] == (30, 0)
    assert got['windows']['p1']['ok'] and got['windows']['p2']['ok']


def test_diff_empty_both_sides_agrees_empty_one_side_fails(tmp_path):
    a, b = _pair_shifted(tmp_path)
    both = image_scan_windows_diff(a, b, {'void': (80, 40, 100, 60)})
    assert both['ok'] and both['windows']['void']['delta'] is None
    one = image_scan_windows_diff(a, b, {'gone': (10, 10, 60, 40)}, offset=(-200, 0))
    assert not one['ok'] and one['windows']['gone']['ok'] is False


# ————— CLI-парсеры —————

def test_rect_and_windows_parse_specs():
    assert _rect('1,2,3,4') == (1, 2, 3, 4)
    assert _windows(['a=0,0,1,1', 'b=2,3,4,5']) == {'a': (0, 0, 1, 1), 'b': (2, 3, 4, 5)}
    with pytest.raises(SystemExit):
        _windows(['a:0,0,1,1'])                        # нет «=»
    with pytest.raises(SystemExit):
        _windows([])                                   # ни одного окна


@pytest.mark.xfail(strict=True, reason='BUG: _windows принимает урезанный бокс: проверка '
               "',' not in box не считает части — 'a=0,0' даёт {'a': (0, 0)} вместо "
               'SystemExit, и разваливается позже на rect[3]')
def test_windows_rejects_short_box():
    with pytest.raises(SystemExit):
        _windows(['a=0,0'])                            # два числа вместо четырёх


def test_offset_accepts_auto_none_and_pair():
    assert _offset('auto') == 'auto'
    assert _offset('none') is None
    assert _offset('3,4') == (3, 4)
    with pytest.raises(SystemExit):
        _offset('3,4,5')
