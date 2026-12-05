"""Тесты `font_pick`: выбор системного шрифта под текст и проверка покрытия растром — офлайн.

Списки путей и каталогов подменены на `tmp_path` со синтетическими TTF:
настоящих системных шрифтов тесты не читают. Ответы проверяются по отрисовке
(чернила есть / чернил нет), а не по тому, что мок дёрнулся.
"""
import sys

import pytest
from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen

import font_.font_pick as pick_mod
from font_.font_pick import _font_load, _font_scan, _pillow_font, font_pick, font_pick_covers


def _font_file(tmp_path, name: str, chars: dict) -> str:
    """TTF на диске в tmp_path: именованные глифы — прямоугольник, .notdef пустой."""
    fb = FontBuilder(1000, isTTF=True)
    order = ['.notdef'] + sorted(set(chars.values()))
    fb.setupGlyphOrder(order)
    empty = TTGlyphPen(None).glyph()
    glyphs = {'.notdef': empty}
    for glyph in order[1:]:
        pen = TTGlyphPen(None)
        pen.moveTo((50, 0)); pen.lineTo((550, 0)); pen.lineTo((550, 700))
        pen.lineTo((50, 700)); pen.closePath()
        glyphs[glyph] = pen.glyph()
    fb.setupGlyf(glyphs)
    fb.setupCharacterMap(chars)
    fb.setupHorizontalMetrics({g: (600, 0) for g in order})
    fb.setupHorizontalHeader(ascent=800, descent=-200)
    fb.setupNameTable({'familyName': name, 'styleName': 'Regular', 'psName': name})
    fb.setupOS2(sTypoAscender=800, sTypoDescender=-200, usWinAscent=800, usWinDescent=200)
    fb.setupPost()
    path = tmp_path / name
    with open(path, 'wb') as fh:
        fb.save(fh)
    return str(path)


@pytest.fixture
def latin_font(tmp_path):
    """Шрифт, умеющий только латинскую 'a' (кириллицы в cmap нет)."""
    return _font_file(tmp_path, 'latin.ttf', {97: 'latinA'})


@pytest.fixture
def cyr_font(tmp_path):
    """Шрифт, умеющий 'Я' (0x042f) и 'a'."""
    return _font_file(tmp_path, 'cyr.ttf', {97: 'cyrA', 0x042F: 'cyrYa'})


# ————— font_pick_covers: покрытие растром —————

def test_covers_true_for_glyph_having_font(latin_font):
    assert font_pick_covers(_font_load(latin_font, 20), 'a') is True


def test_covers_flags_char_drawn_as_notdef(latin_font):
    """Символ вне cmap рисуется тем же .notdef, что и заведомо отсутствующий знак — False."""
    assert font_pick_covers(_font_load(latin_font, 20), 'Я') is False


def test_covers_ignores_whitespace_and_empty_text(latin_font):
    """Пробелы и переводы пропускаются (глиф пустой и так), пустой текст — всегда True."""
    font = _font_load(latin_font, 20)
    assert font_pick_covers(font, '') is True
    assert font_pick_covers(font, 'a \n\t') is True


def test_covers_broken_font_answers_false_not_raising():
    """Шрифт, на котором getmask бросает, — ответ False: подпись не стоит прогона."""
    class Boom:
        def getmask(self, ch):
            raise RuntimeError('битый шрифт')

    assert font_pick_covers(Boom(), 'текст') is False
    assert font_pick_covers(Boom(), '') is True  # пустой текст проверяется до растра


def test_covers_duplicate_chars_checked_once(latin_font):
    """Множество символов: дубликаты не меняют ответ, отсутствие — меняет."""
    font = _font_load(latin_font, 20)
    assert font_pick_covers(font, 'aaaa') is True
    assert font_pick_covers(font, 'aaaaЯ') is False


# ————— font_pick: выбор из путей и отказ на встроенный —————

def test_pick_prefers_first_covering_candidate(monkeypatch, latin_font, cyr_font):
    """Порядок путей — порядок предпочтения: под 'a' берёт первый, под 'Я' — второго кандидата."""
    monkeypatch.setattr(pick_mod, 'FONT_PICK_PATHS', [latin_font, cyr_font])
    picked = font_pick(20, 'a')
    assert bytes(picked.getmask('a')) == bytes(_font_load(latin_font, 20).getmask('a'))
    picked = font_pick(20, 'Я')
    assert font_pick_covers(picked, 'Я') is True


def test_pick_ignores_text_when_not_given(monkeypatch, latin_font, cyr_font):
    """Без текста покрытие не нужно — берётся первый читаемый путь."""
    monkeypatch.setattr(pick_mod, 'FONT_PICK_PATHS', [latin_font, cyr_font])
    picked = font_pick(20)
    assert bytes(picked.getmask('a')) == bytes(_font_load(latin_font, 20).getmask('a'))


def test_pick_skips_missing_and_broken_files(monkeypatch, tmp_path, cyr_font):
    """Пусть нет / файл не шрифт — молча пропускаются, доходит до рабочего кандидата."""
    junk = tmp_path / 'junk.ttf'
    junk.write_text('это не шрифт')
    monkeypatch.setattr(pick_mod, 'FONT_PICK_PATHS', [str(tmp_path / 'nope.ttf'), str(junk), cyr_font])
    assert font_pick_covers(font_pick(20, 'Я'), 'Я') is True


def test_pick_falls_back_to_builtin(monkeypatch, tmp_path):
    """Ни путей, ни каталогов — всегда объект шрифта: подпись латиницей лучше отказа рисовать."""
    monkeypatch.setattr(pick_mod, 'FONT_PICK_PATHS', [str(tmp_path / 'nope.ttf')])
    monkeypatch.setattr(pick_mod, 'FONT_PICK_DIRS', (str(tmp_path / 'no_such_dir'),))
    font = font_pick(18, 'abc')
    assert font is not None and len(bytes(font.getmask('a'))) > 0


def test_font_load_returns_none_for_non_font(tmp_path):
    bad = tmp_path / 'bad.ttf'
    bad.write_bytes(b'definitely not a font')
    assert _font_load(str(bad), 10) is None
    assert _font_load(str(tmp_path / 'missing.ttf'), 10) is None


# ————— обход каталогов —————

def test_scan_sorted_and_capped(monkeypatch, tmp_path):
    """Повторяемость важнее скорости: имена по сортировке, предел — отсечка, .otf мимо."""
    root = tmp_path / 'fonts'
    (root / 'sub').mkdir(parents=True)
    for rel in ('z.ttf', 'a.ttf', 'm.ttc', 'ignored.otf', 'sub/n1.ttf'):
        (root / rel).write_bytes(b'x')
    monkeypatch.setattr(pick_mod, 'FONT_PICK_DIRS', (str(root), str(tmp_path / 'no_dir')))
    assert [p.rsplit('/', 1)[-1] for p in _font_scan()] == ['a.ttf', 'm.ttc', 'n1.ttf', 'z.ttf']
    monkeypatch.setattr(pick_mod, 'FONT_PICK_SCAN_MAX', 2)
    assert [p.rsplit('/', 1)[-1] for p in _font_scan()] == ['a.ttf', 'm.ttc']


def test_scan_covers_text_after_paths_miss(monkeypatch, tmp_path, cyr_font):
    """Известные пути мимо — вторая очередь обхода каталогов находит рабочий шрифт."""
    fonts_dir = tmp_path / 'usr_fonts'
    fonts_dir.mkdir()
    moved = str(fonts_dir / 'cyr.ttf')
    import shutil
    shutil.copy(cyr_font, moved)
    monkeypatch.setattr(pick_mod, 'FONT_PICK_PATHS', [])
    monkeypatch.setattr(pick_mod, 'FONT_PICK_DIRS', (str(fonts_dir), str(tmp_path / 'no_dir')))
    assert font_pick_covers(font_pick(20, 'Я'), 'Я') is True


# ————— отказ без Pillow —————

def test_pillow_missing_raises_runtime_error(monkeypatch):
    """Нет Pillow — RuntimeError словами про pip install, а не сырой ImportError."""
    monkeypatch.setitem(sys.modules, 'PIL', None)
    with pytest.raises(RuntimeError, match='Pillow'):
        _pillow_font()
