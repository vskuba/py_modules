"""Тесты `pdf_xobject` — офлайн: PDF из pypdf с картинным XObject'ом и потоком вручную.

Матричная часть (стек `q/Q`, пред-умножение `cm`, описывающий прямоугольник)
проверяется числами напрямую; токенизатор — на слипшемся `<</MCID 51 >>BDC`;
сквозной прогон читает документ, где картинка растянутой матрицей лежит рядом
с нетронутой копией того же `/Im1`.
"""
import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

from pdf_.pdf_xobject import (
    PDF_XOBJECT_MM_PER_PT as K,
    _PDF_XOBJECT_TOKENS, _apply, _is_operator, _mat_mul, _rect_mm,
    _resources_xobjects, pdf_xobject_get,
)

_HEIGHT = 842.0  # A4 по высоте, на нём считаются ожидаемые мм


# ————— токенизатор —————

def test_tokenizer_keeps_dict_delimiters_alone():
    """Word пишет `<</MCID 51 >>BDC` слитно: `>>` обязан отщепиться от BDC."""
    assert _PDF_XOBJECT_TOKENS.findall('<< /MCID 51 >>BDC') == \
        ['<<', '/MCID', '51', '>>', 'BDC']


def test_tokenizer_splits_names_numbers_strings():
    toks = _PDF_XOBJECT_TOKENS.findall(
        'q 50 0 0 30 100 200 cm /Im1 (sk) Do [1 0 0 1 0 0] <A0FF> Q')
    assert toks == ['q', '50', '0', '0', '30', '100', '200', 'cm', '/Im1',
                    '(sk)', 'Do', '[1 0 0 1 0 0]', '<A0FF>', 'Q']


def test_is_operator_separates_operands():
    for op in ('q', 'Q', 'cm', 'Do', 'BDC', 're'):
        assert _is_operator(op), op
    for not_op in ('/Im1', '50', '-1.5', '(sk)', '<A0FF>', '[1 2]', '<<', '>>'):
        assert not _is_operator(not_op), not_op


# ————— матрицы —————

def test_mat_mul_scales_then_translates():
    """Точка идёт сначала через первую матрицу, потом через вторую."""
    assert _mat_mul([2, 0, 0, 2, 0, 0], [1, 0, 0, 1, 10, 0]) == \
        pytest.approx([2, 0, 0, 2, 10, 0])


def test_mat_mul_rotated_scale():
    assert _mat_mul([0, 1, -1, 0, 0, 0], [20, 0, 0, 30, 0, 0]) == \
        pytest.approx([0, 30, -20, 0, 0, 0])


def test_rect_mm_stretched_image_measured_in_mm():
    """`50 0 0 30 100 200 cm`: прямоугольник от верхнего левого, в мм."""
    rect = _rect_mm([50, 0, 0, 30, 100, 200], _HEIGHT)
    assert rect == pytest.approx([100 * K, (_HEIGHT - 230) * K, 50 * K, 30 * K])


def test_rect_mm_rotated_gives_bounding_box():
    """Поворот на 90°: описание — по четырём углам, ширина и высота меняются."""
    rect = _rect_mm([0, 20, -30, 0, 100, 200], _HEIGHT)
    assert rect == pytest.approx([70 * K, (_HEIGHT - 220) * K, 30 * K, 20 * K])


# ————— обход операторов —————

def test_apply_q_pushes_and_Q_restores():
    ctm, stack = _apply('q', [], [1., 0., 0., 1., 0., 0.], [], {}, [], _HEIGHT)
    ctm, stack = _apply('cm', ['2', '0', '0', '2', '0', '0'], ctm, stack, {}, [], _HEIGHT)
    assert ctm == pytest.approx([2, 0, 0, 2, 0, 0])
    ctm, stack = _apply('Q', [], ctm, stack, {}, [], _HEIGHT)
    assert ctm == pytest.approx([1., 0., 0., 1., 0., 0.]) and stack == []


def test_apply_Q_on_empty_stack_resets_to_identity():
    ctm, stack = _apply('Q', [], [9, 0, 0, 9, 5, 5], [], {}, [], _HEIGHT)
    assert ctm == pytest.approx([1., 0., 0., 1., 0., 0.]) and stack == []


def test_apply_cm_needs_six_operands():
    """Недобранная матрица — не `cm`: текущая остаётся."""
    ctm, _ = _apply('cm', ['2', '0', '0'], [1., 0., 0., 1., 0., 0.], [], {}, [], _HEIGHT)
    assert ctm == pytest.approx([1., 0., 0., 1., 0., 0.])


def test_apply_do_draws_only_images():
    xo = {'Im1': {'/Subtype': '/Image', '/Width': 8, '/Height': 6},
          'Form1': {'/Subtype': '/Form', '/Width': 4, '/Height': 4}}
    results = []
    _apply('Do', ['/Im1'], [2., 0., 0., 2., 0., 0.], [], xo, results, _HEIGHT)
    _apply('Do', ['/Form1'], [1., 1., 0., 0., 0., 0.], [], xo, results, _HEIGHT)
    _apply('Do', ['/Ghost'], [1., 1., 0., 0., 0., 0.], [], xo, results, _HEIGHT)
    assert [r['name'] for r in results] == ['Im1']
    assert results[0]['width_px'] == 8 and results[0]['height_px'] == 6
    assert results[0]['transform'] == [2.0, 0.0, 0.0, 2.0, 0.0, 0.0]


# ————— Resources страницы —————

class _Ref:
    """Имитация косвенной ссылки pypdf: `get_object` разворачивает в значение."""

    def __init__(self, obj):
        self.obj = obj

    def get_object(self):
        return self.obj


def test_resources_xobjects_strips_slash_and_resolves_refs():
    page = {'/Resources': {'/XObject': _Ref({'/Im1': _Ref('IMG'), '/Im2': 'RAW'})}}
    assert _resources_xobjects(page) == {'Im1': 'IMG', 'Im2': 'RAW'}


def test_resources_xobjects_empty_cases():
    assert _resources_xobjects({}) == {}
    assert _resources_xobjects({'/Resources': {}}) == {}


# ————— сквозной прогон по настоящему PDF —————

def _image_obj(writer, subtype='/Image', width=8, height=6):
    """Картинка без байтов: pdf_xobject читает только словарь, поток не трогает."""
    return writer._add_object(DictionaryObject({  # приватный реестр: нужен косвенный объект
        NameObject('/Type'): NameObject('/XObject'),
        NameObject('/Subtype'): NameObject(subtype),
        NameObject('/Width'): NumberObject(width),
        NameObject('/Height'): NumberObject(height),
    }))


def _doc(tmp_path, content: bytes):
    """Страница A4 (595x842) с потоком `content`; XObject'ы вешает вызывающий, потом write."""
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=int(_HEIGHT))
    stream = DecodedStreamObject()
    stream.set_data(content)
    page[NameObject('/Contents')] = writer._add_object(stream)
    page[NameObject('/Resources')] = DictionaryObject(
        {NameObject('/XObject'): DictionaryObject()})
    return writer, str(tmp_path / 'doc.pdf')


def test_pdf_xobject_get_stretched_and_plain_placements(tmp_path):
    """Один `/Im1` дважды: матричный — 50x30 pt в (100,200), после `Q` — единичный."""
    writer, path = _doc(tmp_path, b'q 50 0 0 30 100 200 cm /Im1 Do Q /Im1 Do')
    writer.pages[0]['/Resources']['/XObject'][NameObject('/Im1')] = _image_obj(writer)
    with open(path, 'wb') as fh:
        writer.write(fh)
    got = pdf_xobject_get(path)
    assert [g['name'] for g in got] == ['Im1', 'Im1']
    assert got[0]['rect_mm'] == pytest.approx([100 * K, (842 - 230) * K, 50 * K, 30 * K])
    assert got[0]['transform'] == [50.0, 0.0, 0.0, 30.0, 100.0, 200.0]
    assert got[0]['width_px'] == 8 and got[0]['height_px'] == 6
    # без матрицы — квадрат 1x1 pt в левом нижнем углу, то есть внизу листа
    assert got[1]['rect_mm'] == pytest.approx([0.0, (842 - 1) * K, K, K])
    assert got[1]['transform'] == [1.0, 0.0, 0.0, 1.0, 0.0, 0.0]


def test_pdf_xobject_get_skips_forms_and_unknown_names(tmp_path):
    writer, path = _doc(tmp_path, b'q 1 0 0 1 10 10 cm /Im1 Do /Form9 Do /Ghost Do Q')
    xo = writer.pages[0]['/Resources']['/XObject']
    xo[NameObject('/Im1')] = _image_obj(writer)
    xo[NameObject('/Form9')] = _image_obj(writer, subtype='/Form')
    with open(path, 'wb') as fh:
        writer.write(fh)
    assert [g['name'] for g in pdf_xobject_get(path)] == ['Im1']


def test_pdf_xobject_get_survives_bdc_and_strings(tmp_path):
    """`<</MCID 1 >>BDC` и `/Im1 Do` внутри строки: вызовов не потерять и не придумать."""
    writer, path = _doc(tmp_path, b'q << /MCID 1 >>BDC (/Im1 Do) Tj /Im1 Do Q')
    writer.pages[0]['/Resources']['/XObject'][NameObject('/Im1')] = _image_obj(writer)
    with open(path, 'wb') as fh:
        writer.write(fh)
    got = pdf_xobject_get(path)
    assert len(got) == 1 and got[0]['name'] == 'Im1'


def test_pdf_xobject_get_rotated_reports_matrix(tmp_path):
    """Повёрнутая матрица: rect — описание, честный поворот виден в transform."""
    writer, path = _doc(tmp_path, b'q 0 20 -30 0 100 200 cm /Im1 Do Q')
    writer.pages[0]['/Resources']['/XObject'][NameObject('/Im1')] = _image_obj(writer)
    with open(path, 'wb') as fh:
        writer.write(fh)
    [got] = pdf_xobject_get(path)
    assert got['transform'] == [0.0, 20.0, -30.0, 0.0, 100.0, 200.0]
    assert got['rect_mm'] == pytest.approx([70 * K, (842 - 220) * K, 30 * K, 20 * K])
