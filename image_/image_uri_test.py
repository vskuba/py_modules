"""Тесты `image_uri`: туда-обратно, голый base64 без заголовка и битый кадр как пустота."""
import base64

from image_.image_uri import IMAGE_URI_JPEG, image_uri_bytes, image_uri_make

RAW = bytes(range(256))


def test_make_wraps_bytes_with_jpeg_head():
    uri = image_uri_make(RAW)
    assert uri.startswith(IMAGE_URI_JPEG)
    assert uri == 'data:image/jpeg;base64,' + base64.b64encode(RAW).decode()


def test_make_custom_head():
    assert image_uri_make(b'ab', head='data:image/png;base64,') == \
        'data:image/png;base64,YWI='


def test_make_empty_bytes_gives_empty_string_not_broken_uri():
    """«Кадра нет» обязано отличаться от битой картинки: пустая строка, не заголовок."""
    assert image_uri_make(b'') == ''


def test_roundtrip_through_data_uri():
    assert image_uri_bytes(image_uri_make(RAW)) == RAW


def test_bytes_accepts_bare_base64_without_head():
    """Контейнер шлёт и голое тело — хвост после запятой равен всей строке."""
    assert image_uri_bytes(base64.b64encode(RAW).decode()) == RAW


def test_bytes_splits_on_first_comma_only():
    """Чужой заголовок (png) всё равно разбирается: важен хвост после первой запятой."""
    uri = 'data:image/png;base64,' + base64.b64encode(RAW).decode()
    assert image_uri_bytes(uri) == RAW


def test_broken_frame_returns_empty_not_exception():
    """Кадр не стоит прогона: ни на что не похоже — пусто; None и '' — тоже пусто."""
    assert image_uri_bytes('a') == b''         # длина вне кратности 4
    assert image_uri_bytes(None) == b''
    assert image_uri_bytes('') == b''


def test_empty_body_after_comma_decodes_to_empty():
    assert image_uri_bytes('data:image/jpeg;base64,') == b''
