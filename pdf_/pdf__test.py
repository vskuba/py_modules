"""Тесты `pdf_` — офлайн: PDF'ы из pypdf, растры из PIL, колёса живые, сеть и chrome — нет.

Паспорт документа, извлечение шрифтов и текстовой слой проверяются на настоящих
файлах из `PdfWriter`; рендер/сверка/беление — на страницах с залитым прямоугольником
(pypdfium2 — бинарное колесо, тот же путь, что в `pdf_sheet_test`). Печать через
chrome, поиск бинаря и разбор CLI-аргументов — с подменённым запуском процесса.
"""
import json
import subprocess
import sys
from types import SimpleNamespace

import pytest
from PIL import Image
from pypdf import PdfWriter
from pypdf.generic import (ArrayObject, DecodedStreamObject, DictionaryObject,
                           NameObject, NumberObject)

import pdf_.pdf_ as mod
from pdf_.pdf_ import (
    _chrome_print, _image_load, _stats, pdf_chrome, pdf_crop, pdf_diff,
    pdf_diff_multi, pdf_fonts_extract, pdf_info, pdf_print_html, pdf_render,
    pdf_seed_page, pdf_text, pdf_whiteout, main,
)

# ————— construction helpers —————

def _page_stream(data: bytes, writer: PdfWriter):
    stream = DecodedStreamObject()
    stream.set_data(data)
    return writer._add_object(stream)  # приватный реестр: pdfium не видит inline-потоки


def _doc(tmp_path, pages, name='doc.pdf'):
    """PDF: `pages` — список `(width, height, content_bytes|None)`."""
    writer = PdfWriter()
    for width, height, content in pages:
        page = writer.add_blank_page(width=width, height=height)
        if content is not None:
            page[NameObject('/Contents')] = _page_stream(content, writer)
    path = tmp_path / name
    with open(path, 'wb') as fh:
        writer.write(fh)
    return str(path)


def _fill(color: str, w=40, h=60):
    """Заливка всей страницы цветом rg (начало координат — снизу слева)."""
    return f'{color} rg 0 0 {w} {h} re f'.encode()


def _font(base='Helvetica', subtype='Type1', file_key=None,
          stream_subtype=None, type0=False):
    desc = DictionaryObject()
    if file_key:
        stream = DecodedStreamObject()
        stream.set_data(b'FONTBYTES')
        if stream_subtype:
            stream[NameObject('/Subtype')] = NameObject(stream_subtype)
        desc[NameObject(file_key)] = stream
    body = DictionaryObject({
        NameObject('/Type'): NameObject('/Font'),
        NameObject('/BaseFont'): NameObject('/' + base)})
    if type0:
        body[NameObject('/Subtype')] = NameObject('/Type0')
        kid = DictionaryObject({
            NameObject('/Type'): NameObject('/Font'),
            NameObject('/Subtype'): NameObject('/CIDFontType0')})
        if file_key:
            kid[NameObject('/FontDescriptor')] = desc
        body[NameObject('/DescendantFonts')] = ArrayObject([kid])
    else:
        body[NameObject('/Subtype')] = NameObject('/' + subtype)
        if file_key:
            body[NameObject('/FontDescriptor')] = desc
    return body


def _with_font(writer, font_key, font_obj):
    page = writer.pages[0]
    resources = page.get('/Resources') or DictionaryObject()
    fonts = resources.get('/Font') or DictionaryObject()
    fonts[NameObject('/' + font_key)] = font_obj
    resources[NameObject('/Font')] = fonts
    page[NameObject('/Resources')] = resources
    return writer


# ————— паспорт документа —————

def test_pdf_info_reports_pages_version_and_mediabox(tmp_path):
    path = _doc(tmp_path, [(595, 842, None), (500, 700, None)])
    got = pdf_info(path)
    assert got['version'] == '1.3'
    assert got['pages'] == 2
    assert got['mediabox'] == [[0.0, 0.0, 595.0, 842.0], [0.0, 0.0, 500.0, 700.0]]
    assert got['size_bytes'] > 0


def test_pdf_info_text_chars_sums_nonempty_pages(tmp_path):
    writer = PdfWriter()
    for text in ('SCUBA DIVER', None):
        page = writer.add_blank_page(width=595, height=842)
        if text is not None:
            s = DecodedStreamObject()
            s.set_data(b'BT /F1 12 Tf 40 700 Td (' + text.encode() + b') Tj ET')
            page[NameObject('/Contents')] = writer._add_object(s)
            page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject(
                {NameObject('/F1'): DictionaryObject({
                    NameObject('/Type'): NameObject('/Font'),
                    NameObject('/BaseFont'): NameObject('/Helvetica')})})})
    path = tmp_path / 'doc.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    assert pdf_info(str(path))['text_chars'] == len('SCUBA DIVER')


def test_pdf_info_flags_embedded_and_subset(tmp_path):
    """Подмножество с FontFile2 — embedded+subset; Helvetica из набора — ни то ни другое."""
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    _with_font(writer, 'F1', _font())
    _with_font(writer, 'F2', _font(base='ABCDEF+DejaVuSans', subtype='TrueType',
                                   file_key='/FontFile2'))
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    fonts = {f['basefont']: f for f in pdf_info(str(path))['fonts']}
    assert fonts['ABCDEF+DejaVuSans'] == {'basefont': 'ABCDEF+DejaVuSans',
                                          'subtype': 'TrueType', 'embedded': True, 'subset': True}
    assert fonts['Helvetica']['embedded'] is False
    assert fonts['Helvetica']['subset'] is False


def test_pdf_info_unwraps_type0_descendant_descriptor(tmp_path):
    """У Type0 дескриптор у потомка: без разворота вложенный шрифт выглядел бы внешним."""
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    _with_font(writer, 'F1', _font(base='ABCDEF+Foo', type0=True, file_key='/FontFile2'))
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    [only] = pdf_info(str(path))['fonts']
    assert only == {'basefont': 'ABCDEF+Foo', 'subtype': 'Type0',
                    'embedded': True, 'subset': True}


def test_pdf_info_lists_shared_font_once(tmp_path):
    writer = PdfWriter()
    for _ in range(2):
        writer.add_blank_page(width=595, height=842)
        _with_font(writer, 'F1', _font(base='ABCDEF+X', file_key='/FontFile'))
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    assert len(pdf_info(str(path))['fonts']) == 1


# ————— текстовый слой —————

def test_pdf_text_blank_pages_give_empty_string_not_newlines(tmp_path):
    """Две пустые страницы — '', а не '\n' (документировано в pdf_text)."""
    assert pdf_text(_doc(tmp_path, [(595, 842, None)] * 2)) == ''


def test_pdf_text_joins_only_nonempty_pages(tmp_path):
    writer = PdfWriter()
    for i, text in enumerate((None, 'PAGE TWO', None)):
        page = writer.add_blank_page(width=595, height=842)
        if text is not None:
            s = DecodedStreamObject()
            s.set_data(b'BT /F1 12 Tf 40 700 Td (' + text.encode() + b') Tj ET')
            page[NameObject('/Contents')] = writer._add_object(s)
            page[NameObject('/Resources')] = DictionaryObject({NameObject('/Font'): DictionaryObject(
                {NameObject('/F1'): DictionaryObject({
                    NameObject('/Type'): NameObject('/Font'),
                    NameObject('/BaseFont'): NameObject('/Helvetica')})})})
    path = tmp_path / 'doc.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    assert pdf_text(str(path)) == 'PAGE TWO'


def test_pdf_text_single_page_and_absent_page(tmp_path):
    path = _doc(tmp_path, [(595, 842, b'BT /F1 12 Tf 40 700 Td (ONE) Tj ET'),
                           (595, 842, None)])
    assert pdf_text(path, page=1) == ''
    with pytest.raises(IndexError):
        pdf_text(path, page=2)


# ————— извлечение шрифтов —————

def test_pdf_fonts_extract_covers_all_four_formats(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    _with_font(writer, 'F1', _font(base='TT', subtype='TrueType', file_key='/FontFile2'))
    _with_font(writer, 'F2', _font(base='OT', file_key='/FontFile3', stream_subtype='/OpenType'))
    _with_font(writer, 'F3', _font(base='CF', file_key='/FontFile3'))
    _with_font(writer, 'F4', _font(base='T1', file_key='/FontFile'))
    _with_font(writer, 'F5', _font(base='Plain'))  # невложенный — вне списка
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    got = pdf_fonts_extract(str(path))
    assert {e['basefont']: e['format'] for e in got} == \
        {'TT': 'TrueType', 'OT': 'OpenType', 'CF': 'CFF', 'T1': 'Type1'}
    assert all(e['bytes'] == b'FONTBYTES' for e in got)
    assert all(e['file'] is None and not e['subset'] for e in got)


def test_pdf_fonts_extract_writes_files_with_extension(tmp_path):
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    _with_font(writer, 'F1', _font(base='ABCDEF+A/B', subtype='TrueType', file_key='/FontFile2'))
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    out = tmp_path / 'fonts'
    [entry] = pdf_fonts_extract(str(path), out_dir=str(out))
    assert entry['subset'] is True
    assert entry['file'].endswith('ABCDEF+A_B.ttf')  # косая черта в имени гарнитуры — в имя файла
    assert open(entry['file'], 'rb').read() == b'FONTBYTES'


def test_pdf_fonts_extract_dedupes_same_font_across_pages(tmp_path):
    writer = PdfWriter()
    for _ in range(3):
        writer.add_blank_page(width=595, height=842)
        _with_font(writer, 'F1', _font(base='Dup', subtype='TrueType', file_key='/FontFile2'))
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    assert len(pdf_fonts_extract(str(path))) == 1


def test_pdf_fonts_extract_key_without_stream_is_formal_empty(tmp_path):
    """Ключ FontFile2 есть, байтов нет — пустые байты, а не выдуманное содержимое."""
    writer = PdfWriter()
    writer.add_blank_page(width=595, height=842)
    font = _font(base='Hollow', subtype='TrueType')
    font[NameObject('/FontDescriptor')] = DictionaryObject(
        {NameObject('/FontFile2'): DictionaryObject()})
    _with_font(writer, 'F1', font)
    path = tmp_path / 'w.pdf'
    with open(path, 'wb') as fh:
        writer.write(fh)
    [entry] = pdf_fonts_extract(str(path))
    assert entry['format'] == 'TrueType' and entry['bytes'] == b''


# ————— рендер, сверка, беление, кроп —————

def test_pdf_render_names_files_and_creates_dir(tmp_path):
    path = _doc(tmp_path, [(40, 60, None), (40, 60, None)])
    out = tmp_path / 'fresh' / 'dir'  # CLI так и передаёт: каталога нет
    files = pdf_render(path, str(out), dpi=72)
    assert [f.rsplit('/', 1)[-1] for f in files] == ['page-0.png', 'page-1.png']
    assert Image.open(files[0]).size == (40, 60)


def test_pdf_render_single_page(tmp_path):
    path = _doc(tmp_path, [(40, 60, None), (40, 60, None)])
    files = pdf_render(path, str(tmp_path / 'r'), dpi=72, page=1)
    assert files == [str(tmp_path / 'r' / 'page-1.png')]


def test_pdf_diff_identical_documents_is_zero(tmp_path):
    path = _doc(tmp_path, [(40, 60, _fill('0.2 0.4 0.6'))])
    got = pdf_diff(path, path, dpi=72)
    assert got['pages_match'] and got['max_diff'] == 0
    assert got['mean_abs'] == 0 and got['pct_pixels']['pct'] == 0
    assert got['side_by_side'] is None


def test_pdf_diff_region_localizes_the_change(tmp_path):
    a = _doc(tmp_path, [(40, 60, _fill('1 1 1'))])
    b = str(tmp_path / 'b.pdf')  # тот же лист, но нижняя половина залита чёрным
    writer = PdfWriter()
    writer.add_blank_page(width=40, height=60)
    writer.pages[0][NameObject('/Contents')] = _page_stream(
        b'1 1 1 rg 0 0 40 60 re f 0 0 0 rg 0 0 40 30 re f', writer)
    with open(b, 'wb') as fh:
        writer.write(fh)
    got = pdf_diff(a, b, dpi=72, regions=[
        {'name': 'top', 'x': 0, 'y': 5, 'w': 10, 'h': 10},        # белая половина сверху
        {'name': 'whole', 'x': 0, 'y': 0, 'w': 40, 'h': 60}])
    assert got['max_diff'] == 255
    by_name = {r['name']: r for r in got['regions']}
    assert by_name['top']['max_diff'] == 0
    assert by_name['whole']['max_diff'] == 255 and by_name['whole']['page'] == 0


def test_pdf_diff_rejects_region_outside_document(tmp_path):
    path = _doc(tmp_path, [(40, 60, None)])
    with pytest.raises(ValueError, match='вне документа'):
        pdf_diff(path, path, dpi=72, regions=[{'x': 0, 'y': 0, 'w': 4, 'h': 4, 'page': 3}])


def test_pdf_diff_flags_page_count_mismatch(tmp_path):
    a = _doc(tmp_path, [(40, 60, None)], name='a.pdf')
    b = _doc(tmp_path, [(40, 60, None), (40, 60, None)], name='b.pdf')
    got = pdf_diff(a, b, dpi=72)
    assert not got['pages_match'] and got['pages_a'] == 1 and got['pages_b'] == 2


def test_pdf_diff_out_dir_writes_three_panels(tmp_path):
    path = _doc(tmp_path, [(40, 60, None)])
    got = pdf_diff(path, path, dpi=72, out_dir=str(tmp_path / 'viz'))
    assert Image.open(got['side_by_side']).size == (120, 60)  # A | B | теплокарта


def test_pdf_diff_multi_maps_windows_and_defaults(tmp_path, monkeypatch):
    seen = {}

    def fake_diff(a, b, dpi=150, regions=None):
        seen.update(dpi=dpi, regions=regions)
        return {'max_diff': 0, 'mean_abs': 0.0,
                'pct_pixels': {'threshold': 24, 'pct': 0.0}, 'pages_match': True,
                'regions': [dict(r, max_diff=0, mean_abs=0.0,
                                 pct_pixels={'threshold': 24, 'pct': 0.0})
                            for r in regions]}

    monkeypatch.setattr(mod, 'pdf_diff', fake_diff)
    got = pdf_diff_multi('a.pdf', 'b.pdf', {'stamp': (1, 2, 3, 4), 'head': (5, 6, 7, 8, 2)})
    assert seen['regions'][0] == {'name': 'stamp', 'x': 1, 'y': 2, 'w': 3, 'h': 4, 'page': 0}
    assert seen['regions'][1]['page'] == 2
    assert set(got) == {'full', 'windows'} and got['full']['pages_match'] is True
    assert got['windows']['head']['page'] == 2


def test_pdf_diff_multi_short_window_is_named(tmp_path):
    with pytest.raises(ValueError, match="окно 'x'"):
        pdf_diff_multi('a', 'b', {'x': (1, 2, 3)})


def test_pdf_whiteout_whitens_boxes_on_chosen_page(tmp_path):
    path = _doc(tmp_path, [(400, 300, _fill('1 0 0', 400, 300)),
                           (400, 300, _fill('0 1 0', 400, 300))])
    out = tmp_path / 'frame.png'
    pdf_whiteout(path, str(out), [{'x': 100, 'y': 100, 'w': 50, 'h': 30}],
                 dpi=72, page=1)
    img = Image.open(out)
    assert img.size == (400, 300)
    assert img.getpixel((125, 115)) == (255, 255, 255)  # окно выбито
    assert img.getpixel((300, 200))[1] > 200            # остальной лист — страница 1, зелёная


def test_pdf_crop_from_raster_uses_mm_and_scale(tmp_path):
    src = tmp_path / 'raster.png'
    img = Image.new('RGB', (400, 400))
    img.paste('white', (200, 0, 400, 400))  # правая половина белая
    img.save(src)
    out = tmp_path / 'c.png'
    box = (50.8, 0, 76.2, 25.4)  # px: 200..300 по x, 0..100 по y — ровно белая половина
    got = pdf_crop(str(src), box, str(out), dpi=100)
    crop = Image.open(got)
    assert crop.size == (100, 100) and crop.convert('L').tobytes() == b'\xff' * 10000
    got2 = pdf_crop(str(src), box, str(tmp_path / 'c2.png'), dpi=100, scale=2)
    assert Image.open(got2).size == (200, 200)


def test_pdf_crop_from_pdf_pages_outside(tmp_path):
    path = _doc(tmp_path, [(40, 60, _fill('0 1 0'))])
    out = tmp_path / 'c.png'
    pdf_crop(path, (0, 0, 10, 10), str(out), dpi=72)
    img = Image.open(out)
    assert img.size == (28, 28)  # round(10 mm * 72/25.4)
    assert img.getpixel((5, 5))[1] > 200


# ————— статистика и загрузка растра —————

def test_stats_zero_and_threshold_math():
    white = Image.new('RGB', (16, 16), 'white')
    assert _stats(white, white) == {'max_diff': 0, 'mean_abs': 0.0,
                                    'pct_pixels': {'threshold': 24, 'pct': 0.0}}
    black = Image.new('RGB', (16, 16), 'black')
    got = _stats(white, black)
    assert got['max_diff'] == 255 and got['pct_pixels']['pct'] == 100.0
    noisy = white.copy()
    noisy.putpixel((0, 0), (235, 235, 235))  # разность 20 < порога 24 — шум, не различие
    got = _stats(white, noisy)
    assert got['max_diff'] == 20 and got['pct_pixels']['pct'] == 0.0


def test_image_load_detaches_pixels_from_file(tmp_path):
    src = tmp_path / 'p.png'
    Image.new('RGB', (4, 4), 'red').save(src)
    img = _image_load(str(src))
    src.unlink()
    assert img.getpixel((1, 1)) == (255, 0, 0)  # файл можно удалять сразу после чтения


# ————— chrome: поиск бинаря, флаги, отказ —————

def test_pdf_chrome_returns_path_or_none(tmp_path, monkeypatch):
    import web_.web_shot as ws
    monkeypatch.setattr(ws, 'web_shot_browser', lambda: '/bin/chrome')
    assert pdf_chrome() == '/bin/chrome'

    def _missing():
        raise FileNotFoundError('chrome не найден в PATH и в кэше playwright')

    monkeypatch.setattr(ws, 'web_shot_browser', _missing)
    assert pdf_chrome() is None


def test_chrome_print_builds_flags(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, 'run',
                        lambda cmd, **kw: calls.append((cmd, kw)) or SimpleNamespace(stderr=b''))
    profile = str(tmp_path / 'profile')
    proc = _chrome_print('http://x/y', str(tmp_path / 'o.pdf'), '/bin/chrome', profile,
                         15000, 30)
    cmd = calls[0][0]
    assert cmd[0] == '/bin/chrome' and cmd[-1] == 'http://x/y'
    assert '--headless=new' in cmd and '--no-pdf-header-footer' in cmd
    assert f'--user-data-dir={profile}' in cmd
    assert '--virtual-time-budget=15000' in cmd
    assert f'--print-to-pdf={tmp_path}/o.pdf' in cmd
    assert calls[0][1]['timeout'] == 30 and proc is not None


def test_chrome_print_warmup_omits_print_flag(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, 'run',
                        lambda cmd, **kw: calls.append(cmd) or SimpleNamespace(stderr=b''))
    _chrome_print('http://x/seed', None, '/bin/chrome', '/tmp/prof', 8000, 60)
    assert not any(c.startswith('--print-to-pdf') for c in calls[0])


def test_pdf_print_html_without_chrome_names_the_cure(tmp_path, monkeypatch):
    monkeypatch.setattr(mod, 'pdf_chrome', lambda: None)
    with pytest.raises(RuntimeError, match='chrome не найден'):
        pdf_print_html(str(tmp_path / 'p.html'), str(tmp_path / 'p.pdf'))


def test_pdf_print_html_success_and_stderr_tail(tmp_path, monkeypatch):
    binary = tmp_path / 'chrome'
    binary.write_bytes(b'\x00')  # существование пути проверяется os.path.exists
    monkeypatch.setattr(mod, 'pdf_chrome', lambda: str(binary))
    out = tmp_path / 'p.pdf'
    monkeypatch.setattr(mod, '_chrome_print',
                        lambda url, o, b, prof, vtb, t: (open(o, 'wb').write(b'%PDF' + b'0' * 2000),
                                                         SimpleNamespace(stderr=b''))[0])
    pdf_print_html(str(tmp_path / 'p.html'), str(out))  # не бросает
    assert out.stat().st_size > 1024

    def _crash(url, o, b, prof, vtb, t):
        return SimpleNamespace(stderr=b'ERR-42 renderer died')

    monkeypatch.setattr(mod, '_chrome_print', _crash)
    with pytest.raises(RuntimeError, match='ERR-42'):
        pdf_print_html(str(tmp_path / 'p.html'), str(tmp_path / 'gone.pdf'))


# ————— seed-страница localStorage —————

def test_seed_page_stays_ascii_and_escapes_script_close():
    page = pdf_seed_page('цель.html', {'ключ': {'a': '</script>'}, 'raw': 'plain value'})
    page.encode('ascii')  # весь вывод — ASCII, иначе chrome угадает charset и соберёт mojibake
    assert '\\u003c/script\\u003e' in page  # значение dict: скобка спасена внутри JSON-в-строке
    assert page.count('</script>') == 1
    assert 'plain value' in page  # str хранится как есть, без JSON-кавычек
    assert 'location.href' in page and 'setItem' in page


# ————— разбор CLI —————

def _main(monkeypatch, *argv):
    monkeypatch.setattr(sys, 'argv', ['pdf_.pdf_', *argv])
    main()


def test_cli_whiteout_parses_boxes(tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(mod, 'pdf_whiteout',
                        lambda pdf, out, boxes, dpi=300, page=0: seen.update(
                            pdf=pdf, out=out, boxes=boxes, dpi=dpi) or out)
    _main(monkeypatch, 'whiteout', 'in.pdf', 'out.png', '--box', '1,2.5,3,4')
    assert seen['boxes'] == [{'x': 1.0, 'y': 2.5, 'w': 3.0, 'h': 4.0}]
    assert seen['dpi'] == 300  # каркас печатают фоном — плотность по умолчанию 300


def test_cli_diff_multi_window_specs(tmp_path, monkeypatch):
    seen = {}

    def fake(a, b, windows, dpi=150):
        seen.update(windows=windows, dpi=dpi)
        return {}

    monkeypatch.setattr(mod, 'pdf_diff_multi', fake)
    _main(monkeypatch, 'diff-multi', 'a.pdf', 'b.pdf',
          '--window', 'stamp=1,2,3,4', '--window', 'fine=0.5,0,2,2,1')
    assert seen['windows']['stamp'] == (1, 2, 3, 4)
    assert seen['windows']['fine'] == (0.5, 0, 2, 2, 1)


def test_cli_print_seed_errors_before_chrome(monkeypatch):
    monkeypatch.setattr(mod, 'pdf_chrome', lambda: pytest.fail('chrome трогать нельзя'))
    with pytest.raises(SystemExit, match='ждём КЛЮЧ=JSON'):
        _main(monkeypatch, 'print', 'p.html', 'p.pdf', '--seed', 'nokey')
    with pytest.raises(SystemExit, match='не JSON'):
        _main(monkeypatch, 'print', 'p.html', 'p.pdf', '--seed', 'k=не json(')


def test_cli_extract_summarizes_without_bytes(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(mod, 'pdf_fonts_extract',
                        lambda path, out_dir=None: [
                            {'basefont': 'F', 'format': 'TrueType', 'subset': False,
                             'bytes': b'1234', 'file': None}])
    _main(monkeypatch, 'extract', 'x.pdf')
    [entry] = json.loads(capsys.readouterr().out)
    assert entry == {'basefont': 'F', 'format': 'TrueType', 'subset': False,
                     'file': None, 'size': 4}
