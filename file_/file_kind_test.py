"""Тесты `file_kind`: настоящий формат по первым байтам и враньё расширения — офлайн.

Файлы собираются байтами в `tmp_path`: голова называет формат, ярлыку не верим.
Отдельно — текстовое семейство (его расширение не правят никогда) и один
известный промах: честный `.jpeg` помечается враньём из-за склейки jpg/jpeg.
"""
import pytest

from file_.file_kind import file_kind

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 24
JPG = b'\xff\xd8\xff\xe0' + b'\x00' * 24
GIF = b'GIF89a' + b'\x00' * 24
BMP = b'BM' + b'\x00' * 28
TIF_LE = b'II*\x00' + b'\x00' * 24
TIF_BE = b'MM\x00*' + b'\x00' * 24
ZIP = b'PK\x03\x04' + b'\x00' * 24
WEBP = b'RIFF\x10\x00\x00\x00WEBPVP8 '
WAVE = b'RIFF\x10\x00\x00\x00WAVEfmt '
MP4 = b'\x00\x00\x00\x18ftypmvis' + b'\x00' * 16
PDF = b'%PDF-1.7' + b'\x00' * 24


def _put(tmp_path, name, body):
    p = tmp_path / name
    p.write_bytes(body)
    return str(p)


# ————— ярлык врёт: формат называют байты —————

def test_file_kind_jpeg_named_png_says_jpg_and_suggests(tmp_path):
    """Кадр из докстринга: лежит .png, а внутри JPEG — правый путь с .jpg."""
    path = _put(tmp_path, '1525.png', JPG)
    got = file_kind(path)
    assert got['kind'] == 'jpg' and got['mime'] == 'image/jpeg'
    assert got['ok'] is False and got['ext'] == '.png'
    assert got['suggest'] == str(tmp_path / '1525.jpg')


def test_file_kind_honest_files_pass(tmp_path):
    """Честная пара «ярлык — голова»: ok True, править нечего."""
    for name, body in [('a.png', PNG), ('b.jpg', JPG), ('c.gif', GIF), ('d.bmp', BMP),
                       ('e.tif', TIF_LE), ('f.tif', TIF_BE), ('g.zip', ZIP),
                       ('h.webp', WEBP), ('i.mp4', MP4), ('j.pdf', PDF)]:
        got = file_kind(_put(tmp_path, name, body))
        assert got['ok'] is True and got['suggest'] == '', name


def test_file_kind_uppercase_extension_is_not_a_lie(tmp_path):
    """.JPG — то же jpg: расширение сравнивается без регистра."""
    assert file_kind(_put(tmp_path, 'A.JPG', JPG))['ok'] is True


@pytest.mark.xfail(strict=True, reason='BUG: перевернутая таблица магий канонизирует '
                                       'jpg/jpeg в один ярлык — честный .jpeg помечен '
                                       'враньем и получил suggest на .jpg, хотя '
                                       'FILE_CHECK_MAGIC считает .jpeg равным')
def test_file_kind_honest_jpeg_extension_is_not_flagged(tmp_path):
    """.jpeg — законное расширение JPEG, сверять надо с обоими, а не с одним."""
    got = file_kind(_put(tmp_path, 'photo.jpeg', JPG))
    assert got['ok'] is True and got['suggest'] == ''


def test_file_kind_mp4_named_avi_suggests_mp4(tmp_path):
    """Формат назван по боксу ftyp, каким бы ярлык ни подписали."""
    path = _put(tmp_path, 'clip.avi', MP4)
    got = file_kind(path)
    assert got['kind'] == 'mp4' and got['mime'] == 'video/mp4'
    assert got['suggest'] == str(tmp_path / 'clip.mp4')


def test_file_kind_riff_without_webp_is_binary(tmp_path):
    """RIFF без WEBP — не webp: WAV в реестре нет, остаётся octet-stream, ok."""
    got = file_kind(_put(tmp_path, 'sound.webp', WAVE))
    assert got['kind'] == 'binary' and got['mime'] == 'application/octet-stream'
    assert got['ok'] is True and got['suggest'] == ''


def test_file_kind_apk_shares_zip_kind(tmp_path):
    """apk и zip — один формат по договору модуля: kind zip, ярлык правится на .zip."""
    got = file_kind(_put(tmp_path, 'app.apk', ZIP))
    assert got['kind'] == 'zip' and got['ok'] is False
    assert got['suggest'] == str(tmp_path / 'app.zip')


def test_file_kind_no_extension_binary_gets_suggestion(tmp_path):
    """Файл без ярлыка — не «ок по умолчанию»: предлагаемое расширение придумано."""
    path = _put(tmp_path, 'photo', JPG)
    got = file_kind(path)
    assert got['ok'] is False and got['ext'] == ''
    assert got['suggest'] == path + '.jpg'


def test_file_kind_empty_file_is_binary_but_ok(tmp_path):
    """Пустышка не названа ничем: kind binary, спорить с ярлыком не о чем."""
    got = file_kind(_put(tmp_path, 'e.png', b''))
    assert got['kind'] == 'binary' and got['ok'] is True and got['suggest'] == ''


# ————— текстовое семейство: расширение не правят никогда —————

def test_file_kind_text_family_never_corrected(tmp_path):
    """.txt/.json/.html читаются равно: ok True и пустой suggest, даже с ярлыком .png."""
    cases = [('x.png', b'hello, world\nsecond line\n', 'txt', 'text/plain'),
             ('y.png', b'{"a": 1}', 'json', 'application/json'),
             ('z.bin', b'[1, 2, 3]', 'json', 'application/json'),
             ('w.png', b'<!DOCTYPE html><p>hi</p>', 'html', 'text/html')]
    for name, body, kind, mime in cases:
        got = file_kind(_put(tmp_path, name, body))
        assert (got['kind'], got['ok'], got['suggest'], got['mime']) == \
            (kind, True, '', mime), name


def test_file_kind_bom_does_not_hide_json(tmp_path):
    """BOM срезается перед разбором: JSON в UTF-8 с меткой — всё ещё json."""
    got = file_kind(_put(tmp_path, 'b.bin', b'\xef\xbb\xbf{"a": 1}'))
    assert got['kind'] == 'json' and got['ok'] is True


def test_file_kind_svg_is_txt_but_xml_is_html(tmp_path):
    """Разметка без doctype — текстовая доля; `<?xml` и `<html` — html-доля."""
    assert file_kind(_put(tmp_path, 's.bin', b'<svg xmlns="x"><rect/></svg>'))['kind'] == 'txt'
    assert file_kind(_put(tmp_path, 'v.bin', b'<?xml version="1.0"?><a/>'))['kind'] == 'html'


def test_file_kind_printable_first_line_is_txt(tmp_path):
    """Нет сигнатуры, но первая строка печатная — это текст, а не бинарь."""
    got = file_kind(_put(tmp_path, 'data.csv', b'name\tsize\r\na,1\x00\x01\x02'))
    assert got['kind'] == 'txt' and got['ok'] is True


def test_file_kind_unrecognized_bytes_are_binary(tmp_path):
    """Мусорные байты: не текст, не формат — octet-stream без правки ярлыка."""
    got = file_kind(_put(tmp_path, 'q.bin', b'\x00\x01\x02\xff\xfe\x00\x9c'))
    assert got['kind'] == 'binary' and got['mime'] == 'application/octet-stream'


def test_file_kind_missing_file_raises(tmp_path):
    """Файла нет — FileNotFoundError, а не молчаливый binary."""
    with pytest.raises(FileNotFoundError):
        file_kind(str(tmp_path / 'ghost.png'))
