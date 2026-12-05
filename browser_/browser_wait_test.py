"""Тесты ожиданий по признаку — офлайн: страница — подмена, живётся реальными миллисекундами.

Окна тишины берутся маленькими (десятки мс), чтобы файл бегал быстро; проверяются
решения: нормализация ответа страницы, «в полёте» не считает страницу спокойной,
requestfailed отпускает страницу, а пустое ожидание — это ошибка вызывающего.
"""
import asyncio

import pytest

import browser_.browser_wait as wait


def test_dom_stable_normalizes_page_answer():
    page_calls = []

    class _Page:
        async def evaluate(self, js, arg):
            page_calls.append((js, arg))
            return {'waited_ms': 1234, 'mutations': '34', 'calm': 1}

    result = asyncio.run(wait.browser_wait_dom_stable(_Page(), quiet_ms=250, timeout_ms=9000))
    assert result == {'waited_ms': 1234, 'mutations': 34, 'calm': True}
    js, arg = page_calls[0]
    assert js is wait.BROWSER_WAIT_STABLE_JS and arg == [250, 9000, wait.BROWSER_WAIT_POLL_MS]


def test_dom_stable_missing_fields_are_zeros():
    class _Page:
        async def evaluate(self, js, arg):
            return {'calm': None}

    assert asyncio.run(wait.browser_wait_dom_stable(_Page())) == \
        {'waited_ms': 0, 'mutations': 0, 'calm': False}


def test_dom_stable_hung_page_is_not_an_error():
    """Страница не ответила вовсе — `calm: False`, не исключение: вызывающий решает сам."""
    class _Page:
        async def evaluate(self, js, arg):
            raise RuntimeError('Execution context was destroyed')

    result = asyncio.run(wait.browser_wait_dom_stable(_Page()))
    assert result['calm'] is False and result['mutations'] == 0


class _NetPage:
    """Страница с руками: тест сам дёргает слушателей, будто это сеть Chromium."""

    def __init__(self):
        self.handlers = {}
        self.removed = []

    def on(self, event, handler):
        self.handlers[event] = handler

    def remove_listener(self, event, handler):
        self.removed.append(event)

    def emit(self, event, request):
        self.handlers[event](request)


def _idle(quiet_ms, timeout_ms, driver=None):
    page = _NetPage()

    async def drive():
        # слушатели встают синхронно, до первого await, — гонки с драйвером нет
        task = asyncio.create_task(driver(page)) if driver else None
        result = await wait.browser_wait_network_idle(page, quiet_ms, timeout_ms)
        if task:
            await task
        return page, result

    return asyncio.run(drive())


def test_network_idle_quiet_page_becomes_idle():
    page, result = _idle(30, 500)
    assert result['idle'] is True and result['requests'] == 0
    assert sorted(page.removed) == sorted(page.handlers), 'слушатели обязаны сниматься'


def test_network_idle_in_flight_request_never_becomes_idle():
    """Запрошенный час назад и не закончившийся — страница не спокойна, предел сработал."""
    async def driver(page):
        await asyncio.sleep(0.01)
        page.emit('request', 'r1')

    page, result = _idle(30, 150, driver)
    assert result['idle'] is False
    assert result['requests'] == 1
    assert result['waited_ms'] >= 100
    assert page.removed, 'слушатели снимаются и по таймауту'


def test_network_idle_failed_request_counts_as_finished():
    """requestfailed — тоже конец: сокет умер, но страница больше не спрашивает."""
    async def driver(page):
        await asyncio.sleep(0.01)
        page.emit('request', 'r1')
        await asyncio.sleep(0.01)
        page.emit('requestfailed', 'r1')
        await asyncio.sleep(0.05)

    page, result = _idle(30, 1000, driver)
    assert result['idle'] is True and result['requests'] == 1
    assert result['waited_ms'] < 1000, 'ждать весь предел после конца запроса незачем'


def test_network_idle_orphan_finishes_do_not_go_negative():
    """События конца без запроса не уводят счётчик в минус и не вешают ожидание."""
    async def driver(page):
        for event in ('requestfinished', 'requestfailed', 'requestfinished'):
            await asyncio.sleep(0.01)
            page.emit(event, 'ghost')

    page, result = _idle(30, 1000, driver)
    assert result['idle'] is True and result['requests'] == 0
    assert result['waited_ms'] < 1000


# ————— ожидание текста —————

def test_wait_text_empty_needle_is_caller_error():
    class _Page:
        pass

    for empty in ('', '   ', None):
        with pytest.raises(ValueError):
            asyncio.run(wait.browser_wait_text(_Page(), empty))


def test_wait_text_passes_needle_as_argument_not_code():
    seen = {}

    class _Page:
        async def wait_for_function(self, js, arg=None, timeout=None):
            seen['arg'] = arg
            seen['timeout'] = timeout
            assert 'innerText' in js and 'indexOf(needle)' in js

    assert asyncio.run(wait.browser_wait_text(_Page(), 'Сохране"но', selector='main',
                                             timeout_ms=100)) is True
    assert seen['arg'] == ['main', 'Сохране"но']
    assert seen['timeout'] == 100


def test_wait_text_timeout_reports_reason():
    class _Page:
        async def wait_for_function(self, js, arg=None, timeout=None):
            raise RuntimeError('Timeout 5000ms exceeded\nCall log:\n  waiting for function')

    with pytest.raises(TimeoutError) as exc:
        asyncio.run(wait.browser_wait_text(_Page(), 'Готово', timeout_ms=5000))
    message = str(exc.value)
    assert 'Готово' in message and '5000' in message
    assert 'Timeout 5000ms exceeded' in message and 'Call log' not in message


def test_wait_text_empty_exception_message_shows_class():
    class _Page:
        async def wait_for_function(self, js, arg=None, timeout=None):
            raise RuntimeError('')

    with pytest.raises(TimeoutError, match='RuntimeError'):
        asyncio.run(wait.browser_wait_text(_Page(), 'Готово', timeout_ms=100))
