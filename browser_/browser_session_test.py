"""Тесты живой сессии со стороны клиента: кадр и закрытие — офлайн.

Контейнер-браузер подменён записывателем вызовов: проверяется договор клиента —
куда и с чем идём, и что отказ контейнера не роняет работу. Кадр раскручивается
настоящим `image_uri_bytes`: и `data:`-строка, и голый base64 от старых версий.
"""
import asyncio
import base64

from fastapi import HTTPException

import browser_.browser_session as session

# Рамка как от контейнера: важны не пиксели, а что байты доходят целыми.
PNG = b'\x89PNG\r\n\x1a\nframe'


class _Upstream:
    """Замена `browser_upstream_request`: помнит походы, отвечает по скрипту."""

    def __init__(self, answer=None, error=None):
        self.answer = answer if answer is not None else {}
        self.error = error
        self.reqs = []

    async def __call__(self, method, path, payload=None, timeout=0.0, base=''):
        self.reqs.append({'method': method, 'path': path, 'payload': payload,
                          'timeout': timeout, 'base': base})
        if self.error is not None:
            raise self.error
        return self.answer

    def one(self):
        assert len(self.reqs) == 1, self.reqs
        return self.reqs[0]


def _patch(monkeypatch, **kwargs):
    fake = _Upstream(**kwargs)
    monkeypatch.setattr(session, 'browser_upstream_request', fake)
    return fake


# ————— кадр —————

def test_shot_blank_session_returns_empty_without_request(monkeypatch):
    """Пустой номер — не поход в контейнер, а пустой байт сразу: нечего снимать."""
    fake = _patch(monkeypatch, answer={'image': base64.b64encode(PNG).decode()})

    for blank in ('', '   ', None):
        assert asyncio.run(session.browser_session_shot(blank)) == b''
    assert fake.reqs == []


def test_shot_posts_capture_with_selector_and_flags(monkeypatch):
    """Кадр — POST на `/capture` с селектором и флагом целиком, ждём минуту."""
    fake = _patch(monkeypatch, answer={'image': base64.b64encode(PNG).decode()})

    shot = asyncio.run(session.browser_session_shot(
        's7', selector='#hero', full_page=True, base='http://pool:8000'))

    assert shot == PNG
    req = fake.one()
    assert req['method'] == 'POST'
    assert req['path'] == '/browser/session/s7/capture'
    assert req['payload'] == {'selector': '#hero', 'full_page': True}
    assert req['timeout'] == 60.0  # снимок большой страницы — секунды, не миллисекунды
    assert req['base'] == 'http://pool:8000'


def test_shot_defaults_are_visible_part_of_page(monkeypatch):
    """Без аргументов — видимая часть: пустой селектор, страница не целиком."""
    fake = _patch(monkeypatch)

    asyncio.run(session.browser_session_shot('s7'))

    assert fake.one()['payload'] == {'selector': '', 'full_page': False}
    assert fake.one()['base'] == ''  # пусто — общий `BROWSER_UPSTREAM_URL`, решает транспорт


def test_shot_full_page_normalized_to_bool(monkeypatch):
    """JSON-договор: флаг — строго bool, а не truthy-мусор от зовущего."""
    for raw, expected in ((0, False), (1, True), (None, False)):
        fake = _patch(monkeypatch)

        asyncio.run(session.browser_session_shot('s7', full_page=raw))

        assert fake.one()['payload']['full_page'] is expected, raw


def test_shot_decodes_data_uri_and_bare_base64(monkeypatch):
    """Контейнер отдаёт кадр и `data:`-строкой, и голым base64 — обе версии нужны."""
    for image in ('data:image/png;base64,' + base64.b64encode(PNG).decode(),
                  base64.b64encode(PNG).decode()):
        _patch(monkeypatch, answer={'image': image})

        assert asyncio.run(session.browser_session_shot('s7')) == PNG, image


def test_shot_missing_or_empty_image_is_empty_bytes(monkeypatch):
    """Пустая страница или ответ без кадра — пустые байты, а не исключение."""
    for answer in ({}, {'image': ''}, {'image': None}):
        _patch(monkeypatch, answer=answer)

        assert asyncio.run(session.browser_session_shot('s7')) == b'', answer


def test_shot_broken_base64_is_empty_not_error(monkeypatch):
    """Битая строка кадра не должна долетать до зовущего: кадр — свидетельство, не цель."""
    _patch(monkeypatch, answer={'image': 'A'})  # длина, которой не бывает у base64

    assert asyncio.run(session.browser_session_shot('s7')) == b''


def test_shot_any_upstream_failure_is_empty_bytes(monkeypatch):
    """Нет сессии (404), контейнер молчит — всё один ответ: пустой кадр."""
    for error in (HTTPException(status_code=404, detail='нет сессии'),
                  ConnectionError('контейнер лёг')):
        _patch(monkeypatch, error=error)

        assert asyncio.run(session.browser_session_shot('s7')) == b'', error


# ————— закрытие —————

def test_close_blank_session_sends_nothing(monkeypatch):
    """Закрывать нечего — и не идём в контейнер: лишний DELETE на пустом месте."""
    fake = _patch(monkeypatch)

    for blank in ('', '  ', None):
        assert asyncio.run(session.browser_session_close(blank)) is None
    assert fake.reqs == []


def test_close_deletes_session_once_with_moderate_timeout(monkeypatch):
    fake = _patch(monkeypatch)

    asyncio.run(session.browser_session_close('s7', base='http://pool:8000'))

    req = fake.one()
    assert req['method'] == 'DELETE'
    assert req['path'] == '/browser/session/s7'
    assert req['payload'] is None
    assert req['timeout'] == 30
    assert req['base'] == 'http://pool:8000'


def test_close_swallows_any_failure(monkeypatch):
    """Сессия могла протухнуть сама — жаловаться на уже закрытое значит шуметь."""
    for error in (HTTPException(status_code=404, detail='нет сессии'),
                  ConnectionError('контейнер лёг')):
        _patch(monkeypatch, error=error)

        assert asyncio.run(session.browser_session_close('s7')) is None, error
