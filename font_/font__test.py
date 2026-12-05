"""Тесты `font_`: паспорт, покрытие, сверка по upem, чернила и подбор кегля — офлайн.

Шрифты синтетические, собираются `fontTools.fontBuilder` в память: прямоугольный
глиф 50..550 x 0..700 при upem 1000 — все числа в проверках выводимы руками.
Ни одного системного шрифта, ни сети, ни диска кроме `tmp_path`.
"""
import io
import json
import os
import sys

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from PIL import Image

from font_.font_ import (font_baseline_top, font_compare, font_coverage, font_fit_size,
                         font_info, font_render_text, font_text_diff, font_text_ink,
                         main, _format, _image_stats, _norm)


def _font_bytes(upem: int = 1000, scale: int = 1, asc: int = 800, desc: int = -200,
                ps_name: str = 'TestFont:Regular', chars: dict | None = None,
                wide: bool = False, drop_os2: bool = False) -> bytes:
    """TTF в байтах: .notdef/space пустые, прочие глифы — прямоугольник; метрики заданы числами."""
    chars = chars or {32: 'space', 97: 'a'}
    fb = FontBuilder(upem, isTTF=True)
    order = ['.notdef'] + sorted(set(chars.values()))
    fb.setupGlyphOrder(order)
    empty = TTGlyphPen(None).glyph()
    glyphs = {'.notdef': empty}
    for name in order[1:]:
        if name == 'space':
            glyphs[name] = empty
            continue
        pen = TTGlyphPen(None)
        x1 = (900 if wide else 550) * scale
        pen.moveTo((50 * scale, 0)); pen.lineTo((x1, 0))
        pen.lineTo((x1, 700 * scale)); pen.lineTo((50 * scale, 700 * scale)); pen.closePath()
        glyphs[name] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap(chars)
    fb.setupHorizontalMetrics({name: (600, 0) for name in order})
    fb.setupHorizontalHeader(ascent=asc, descent=desc)
    fb.setupNameTable({'familyName': 'Test', 'styleName': 'Regular', 'psName': ps_name})
    fb.setupOS2(sTypoAscender=asc, sTypoDescender=desc, usWinAscent=asc, usWinDescent=-desc)
    fb.setupPost()
    if drop_os2:
        del fb.font['OS/2']
    buf = io.BytesIO()
    fb.save(buf)
    return buf.getvalue()


# ————— паспорт (font_info) —————

def test_info_reports_passport_fields():
    """Каждое поле паспорта — из своей таблицы, значения совпадают с заложенными."""
    info = font_info(_font_bytes())
    assert info['format'] == 'TrueType'
    assert (info['upem'], info['num_glyphs']) == (1000, 3)
    assert (info['ascender'], info['descender']) == (800, -200)
    assert (info['family'], info['subfamily'], info['postscript']) == ('Test', 'Regular', 'TestFont:Regular')
    assert info['chars'] == 2  # space + 'a'


def test_info_subset_prefix_by_postscript_name():
    """Префикс `ABCDEF+` в PostScript-имени — подмножество; строчный — нет, шаблон только A-Z."""
    assert font_info(_font_bytes(ps_name='ABCDEF+Test'))['subset_prefix'] is True
    assert font_info(_font_bytes(ps_name='abcdef+Test'))['subset_prefix'] is False
    assert font_info(_font_bytes())['subset_prefix'] is False


def test_info_same_from_path_and_bytes(tmp_path):
    """Вход общий: путь, байты и поток дают один паспорт (подмножество из PDF — байтами)."""
    data = _font_bytes()
    p = tmp_path / 'f.ttf'
    p.write_bytes(data)
    assert font_info(str(p)) == font_info(data) == font_info(io.BytesIO(data))


# ————— baseline от верха строки (font_baseline_top) —————

def test_baseline_top_hhea_when_typo_flag_off():
    """`(1 + asc + desc)/2` em от верха строки: (1 + 0.8 − 0.2)/2 = 0.8 em, при 28pt — 22.4."""
    assert font_baseline_top(_font_bytes(), 28.0) == pytest.approx(22.4)


def test_baseline_top_switches_to_typo_metrics_with_flag():
    """Бит 0x80 в fsSelection — движок берёт sTypo-выступы, раздутые hhea не читаются."""
    data = _font_bytes()
    t = TTFont(io.BytesIO(data))
    t['OS/2'].fsSelection |= 0x80
    t['OS/2'].sTypoAscender, t['OS/2'].sTypoDescender = 500, -200
    buf = io.BytesIO(); t.save(buf)
    # (1 + 0.5 − 0.2)/2 = 0.65 em → 18.2pt, а не 22.4 по hhea.
    assert font_baseline_top(buf.getvalue(), 28.0) == pytest.approx(18.2)


def test_baseline_top_without_os2_falls_to_hhea():
    """Шрифт без OS/2 вовсе — та же формула по hhea, без отказа."""
    assert font_baseline_top(_font_bytes(drop_os2=True), 28.0) == pytest.approx(22.4)


# ————— покрытие cmap (font_coverage) —————

def test_coverage_missing_chars_in_order_deduped():
    """Дырки cmap — списком в порядке появления, без повторов: 'aaéàa' даёт ['é','à']."""
    assert font_coverage(_font_bytes(), 'aaéàa') == ['é', 'à']


def test_coverage_full_covered_is_empty():
    """Символы из cmap (и повтор пробелом) — пустой список дырок."""
    assert font_coverage(_font_bytes(), 'a a') == []


# ————— сверка контуров (font_compare) —————

def test_compare_identical_font_no_differences():
    same = _font_bytes()
    res = font_compare(same, same)
    assert res['count_a'] == res['count_b'] == 2  # .notdef не считается
    assert res['outlines_differ'] == [] and res['only_a'] == res['only_b'] == []
    assert res['upems'] == [1000, 1000] and res['formats'] == ['TrueType', 'TrueType']


def test_compare_upem_scaled_contours_are_equal():
    """Суть функции: те же контуры x2 при upem x2 — тот же шрифт (PDF-перекодировка)."""
    a = _font_bytes(upem=1000, scale=1)
    b = _font_bytes(upem=2000, scale=2)
    res = font_compare(a, b)
    assert res['outlines_differ'] == [] and res['common'] == 2


def test_compare_shifted_contour_flagged():
    """Тот же upem, другой контур — глиф назван по имени, а не «всё различается»."""
    res = font_compare(_font_bytes(), _font_bytes(wide=True))
    assert res['outlines_differ'] == ['a'] and res['common'] == 2


def test_compare_glyph_set_exclusives():
    """Разные наборы глифов: расхождение названо в only_a / only_b, общее — только space."""
    a = _font_bytes()  # глифы space, a
    b = _font_bytes(chars={32: 'space', 98: 'b'})  # глифы space, b
    res = font_compare(a, b)
    assert res['only_a'] == ['a'] and res['only_b'] == ['b'] and res['common'] == 1
    assert res['outlines_differ'] == []  # сравнивать нечего


# ————— растр и чернила (font_render_text / font_text_ink) —————

def test_render_text_canvas_formula(tmp_path):
    """Холст `max(2s, 2*s*len) x 3s`, PNG на диске — по формуле шапки функции."""
    out = str(tmp_path / 'sub' / 'x.png')
    path = font_render_text(_font_bytes(), 'aa', out, size=40)
    assert path == out and os.path.isfile(out)
    with Image.open(out) as img:
        assert img.size == (160, 120)  # max(80, 40*2*2) x 40*3


def test_ink_box_relative_to_baseline():
    """Чернила над базовой линией: y0 < 0, `ascent == -y0`, `h == y1 - y0`, кегль echo."""
    ink = font_text_ink(_font_bytes(), 'a', size=32)
    assert ink['y0'] < 0 and ink['w'] > 0 and ink['h'] > 0
    assert ink['ascent'] == -ink['y0']
    assert ink['h'] == ink['y1'] - ink['y0'] and ink['w'] == ink['x1'] - ink['x0']
    assert ink['size'] == 32 and ink['x0'] >= 0


def test_ink_empty_text_raises():
    with pytest.raises(ValueError):
        font_text_ink(_font_bytes(), '', 32)


def test_ink_whitespace_only_raises():
    """Строка без чернил (пробелы — пустой глиф) — отказ, а не нулевой габарит."""
    with pytest.raises(ValueError):
        font_text_ink(_font_bytes(), '   ', 32)


# ————— подбор кегля (font_fit_size) —————

def test_fit_size_largest_within_target():
    """Возвращает наибольший кегль, чьи чернила не шире цели: у result+1 уже шире."""
    data = _font_bytes()
    target = font_text_ink(data, 'a', 40)['w']
    size = font_fit_size(data, 'a', target, max_size=96)
    assert size >= 40  # цели достичь обязаны
    assert font_text_ink(data, 'a', size)['w'] <= target
    assert font_text_ink(data, 'a', size + 1)['w'] > target


def test_fit_size_unreachable_target_raises():
    """Даже кегль 1 оставляет чернила — цель недостижима, это ValueError со словами."""
    with pytest.raises(ValueError):
        font_fit_size(_font_bytes(), 'a', 0, max_size=96)


# ————— спор растром (font_text_diff) —————

def test_text_diff_identical_fonts_are_zero():
    res = font_text_diff(_font_bytes(), _font_bytes(), 'aa')
    assert res['max_diff'] == 0 and res['mean_abs'] == 0.0
    assert res['pct_pixels'] == {'threshold': 24, 'pct': 0.0} and res['images'] is None


def test_text_diff_different_glyphs_nonzero():
    res = font_text_diff(_font_bytes(), _font_bytes(wide=True), 'aa', size=40)
    assert res['max_diff'] > 0 and res['pct_pixels']['pct'] > 0


def test_text_diff_out_dir_writes_three_images(tmp_path):
    out = str(tmp_path / 'diff')
    res = font_text_diff(_font_bytes(), _font_bytes(wide=True), 'aa', size=40, out_dir=out)
    assert sorted(os.listdir(out)) == ['a.png', 'b.png', 'diff.png']
    assert res['images'] == {'a': f'{out}/a.png', 'b': f'{out}/b.png', 'diff': f'{out}/diff.png'}
    for p in res['images'].values():
        assert os.path.isfile(p)


# ————— приватные детали —————

def test_norm_divides_coordinates_by_upem():
    """Записи пера к upem: координаты делятся и округляются, имена операций целы."""
    norm = _norm([('moveTo', ((100, 200),)), ('lineTo', ((300, 400), (500, 600)))], 1000)
    assert norm == [('moveTo', ((0.1, 0.2),)), ('lineTo', ((0.3, 0.4), (0.5, 0.6)))]
    assert _norm([('lineTo', ((1, 1),))], 3) == [('lineTo', ((0.3333, 0.3333),))]  # round 4 знака


def test_format_detects_cff_table():
    assert _format({'CFF ': object()}) == 'CFF'
    assert _format({'glyf': object()}) == 'TrueType'


def test_image_stats_identical_and_opposite():
    white, black = Image.new('RGB', (4, 4), (255, 255, 255)), Image.new('RGB', (4, 4), (0, 0, 0))
    assert _image_stats(white, white)['max_diff'] == 0
    stats = _image_stats(white, black)
    assert stats['max_diff'] == 255 and stats['mean_abs'] == 255.0
    assert stats['pct_pixels']['pct'] == 100.0


# ————— CLI —————

def test_cli_info_prints_json(tmp_path, monkeypatch, capsys):
    p = tmp_path / 'f.ttf'
    p.write_bytes(_font_bytes())
    monkeypatch.setattr(sys, 'argv', ['font_.font_', 'info', str(p)])
    main()
    assert json.loads(capsys.readouterr().out)['upem'] == 1000


def test_cli_fit_prints_bare_number(tmp_path, monkeypatch, capsys):
    """`fit` — целое число, не JSON: значение подставляют в CSS/шаблон."""
    p = tmp_path / 'f.ttf'
    p.write_bytes(_font_bytes())
    target = font_text_ink(str(p), 'a', 40)['w']
    monkeypatch.setattr(sys, 'argv', ['font_.font_', 'fit', str(p), 'a',
                                      '--target-w', str(target), '--max-size', '96'])
    main()
    assert capsys.readouterr().out.strip() == str(font_fit_size(str(p), 'a', target, max_size=96))


def test_cli_baseline_top_prints_three_decimals(tmp_path, monkeypatch, capsys):
    p = tmp_path / 'f.ttf'
    p.write_bytes(_font_bytes())
    monkeypatch.setattr(sys, 'argv', ['font_.font_', 'baseline-top', str(p), '28'])
    main()
    assert capsys.readouterr().out.strip() == '22.400'
