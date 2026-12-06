"""Тесты разведки страницы — офлайн: контейнер подменён, живой браузер не нужен.

Проверяются решения, которые не требуют Chromium: порядок обхода (переход добавляется
сам), снимок в той же сессии, что и шаги, закрытие сессии при любом исходе, отказ
полем вместо исключения и обрезка роли. Сами походы в контейнер перехвачены на
`browser_upstream_request` — наружу не уходит ни одного запроса.
"""
import asyncio

import pytest

import browser_.browser_probe as probe

URL = 'https://shop.test/cart'
PROXY = '1.2.3.4:8080'


class _Container:
    """Подменный контейнер: помнит все походы, отвечает заготовленным."""

    def __init__(self, answers: dict):
        self.answers = answers
        self.calls = []

    async def __call__(self, method: str, path: str, payload=None,
                       timeout=None, base: str = ''):
        self.calls.append({'method': method, 'path': path, 'payload': payload,
                           'timeout': timeout, 'base': base})
        answer = self.answers[path]
        if isinstance(answer, Exception):
            raise answer

        return answer

    def paths(self) -> list:
        return [call['path'] for call in self.calls]

    def payload(self, path: str) -> dict:
        for call in self.calls:
            if call['path'] == path:
                return call['payload']

        raise AssertionError(f'в {path} не ходили: {self.paths()}')


def _close_spy(kept: list):
    async def close(session_id: str, base: str = ''):
        kept.append(session_id)

    return close


def _wire(monkeypatch, answers: dict, kept: list | None = None) -> _Container:
    container = _Container(answers)
    monkeypatch.setattr(probe, 'browser_upstream_request', container)
    monkeypatch.setattr(probe, 'browser_session_close', _close_spy(kept if kept is not None else []))

    return container


def _run(coro):
    return asyncio.run(coro)


def _elements(*rows: dict) -> dict:
    return {'url': URL, 'title': 'Корзина', 'elements': list(rows)}


SHOT = {'url': URL, 'title': 'Корзина', 'elements': [
    {'role': 'textbox', 'name': 'E-mail', 'selector': '#email'},
    {'role': 'button', 'name': 'Оформить', 'selector': 'button.checkout'},
]}


# ————— отбор элементов —————

def test_probe_fit_keeps_named_roles_with_a_selector():
    """Без селектора элемент не о чём спросить сценарий, чужая роль не нужна вовсе."""
    rows = [{'role': 'textbox', 'name': 'E-mail', 'selector': '#email'},
            {'role': 'img', 'name': 'Логотип', 'selector': 'img.logo'},
            {'role': 'button', 'name': 'Молчит', 'selector': ''}]

    assert probe._probe_fit(rows, ('textbox',)) == [
        {'role': 'textbox', 'name': 'E-mail', 'selector': '#email'}]


def test_probe_fit_without_roles_shows_everything():
    """Пустой список ролей — «показывай все»: человек сам отберёт лишнее."""
    rows = [{'role': 'img', 'name': 'Логотип', 'selector': 'img.logo'}]

    assert probe._probe_fit(rows, ()) == [
        {'role': 'img', 'name': 'Логотип', 'selector': 'img.logo'}]


def test_probe_fit_keeps_the_page_order():
    """Порядок снимка — порядок на странице; сортировка спрятала бы, что за чем идёт."""
    rows = [{'role': 'button', 'name': 'Вторая', 'selector': '.b'},
            {'role': 'textbox', 'name': 'Первая', 'selector': '.a'}]

    assert [row['selector'] for row in probe._probe_fit(rows, ())] == ['.b', '.a']


# ————— шаги до снимка —————

def test_probe_page_walk_starts_with_the_goto(monkeypatch):
    """Получила адрес — значит и открывает: без перехода первый шаг падает на пустой вкладке."""
    container = _wire(monkeypatch, {'/browser/scenario/run': {'status': 'ok', 'session_id': 's1'},
                                    '/browser/snapshot': SHOT})

    _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.fast-order'},
                                             {'action': 'fill', 'selector': '#qty', 'value': '2'}]))

    walk = container.payload('/browser/scenario/run')['scenario']['steps']
    assert walk[0] == {'action': 'goto', 'url': URL}
    assert [step['action'] for step in walk[1:]] == ['click', 'fill']
    assert container.payload('/browser/scenario/run')['keep_session'] is True


def test_probe_page_snapshot_is_taken_in_the_same_session(monkeypatch):
    """Модалка, открытая шагом, к моменту снимка живёт в той же сессии."""
    container = _wire(monkeypatch, {'/browser/scenario/run': {'status': 'ok', 'session_id': 's1'},
                                    '/browser/snapshot': SHOT})

    _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.fast-order'}],
                                  selector='.modal'))

    assert container.payload('/browser/snapshot') == {'session_id': 's1', 'url': '',
                                                      'selector': '.modal'}


def test_probe_page_without_steps_takes_a_temporary_shot(monkeypatch):
    container = _wire(monkeypatch, {'/browser/snapshot': SHOT})

    got = _run(probe.browser_probe_page(URL))

    assert container.paths() == ['/browser/snapshot']
    assert container.payload('/browser/snapshot') == {'session_id': '', 'url': URL, 'selector': ''}
    assert got['error'] == '' and got['title'] == 'Корзина'


def test_probe_page_waits_the_long_way_round(monkeypatch):
    """Разведка медленнее обычного запроса — на живом сайте это норма, а не зависание."""
    container = _wire(monkeypatch, {'/browser/scenario/run': {'status': 'ok', 'session_id': 's1'},
                                    '/browser/snapshot': SHOT})

    _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}]))

    assert [call['timeout'] for call in container.calls] == [probe.BROWSER_PROBE_TIMEOUT] * 2


def test_probe_page_carries_the_proxy_into_the_walk(monkeypatch):
    """Разведка с выходом идёт тем же выходом, которым потом пойдёт сценарий."""
    container = _wire(monkeypatch, {'/browser/scenario/run': {'status': 'ok', 'session_id': 's1'},
                                    '/browser/snapshot': SHOT})

    _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}],
                                  proxy=PROXY))

    assert container.payload('/browser/scenario/run')['proxy'] == PROXY


def test_probe_page_shows_only_the_asked_roles(monkeypatch):
    _wire(monkeypatch, {'/browser/snapshot': _elements(
        {'role': 'textbox', 'name': 'E-mail', 'selector': '#email'},
        {'role': 'button', 'name': 'В корзину', 'selector': '.add'},
        {'role': 'img', 'name': 'Баннер', 'selector': 'img.banner'})})

    got = _run(probe.browser_probe_page(URL, roles=('textbox', 'button')))

    assert [row['role'] for row in got['elements']] == ['textbox', 'button']


# ————— исход —————

def test_probe_page_closes_the_session_after_the_shot(monkeypatch):
    """Брошенная сессия держит вкладку Chromium до перезапуска контейнера."""
    kept: list = []
    _wire(monkeypatch, {'/browser/scenario/run': {'status': 'ok', 'session_id': 's1'},
                        '/browser/snapshot': SHOT}, kept)

    _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}]))

    assert kept == ['s1']


def test_probe_page_closes_the_session_when_the_shot_fails(monkeypatch):
    kept: list = []
    _wire(monkeypatch, {'/browser/scenario/run': {'status': 'ok', 'session_id': 's1'},
                        '/browser/snapshot': RuntimeError('снимок не вышел')}, kept)

    got = _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}]))

    assert kept == ['s1'] and got['error'].startswith('снимок не вышел')


def test_probe_page_never_raises(monkeypatch):
    """Разведку зовут из панели: чужой сайт не обязан отвечать и ронять страницу не должен."""
    _wire(monkeypatch, {'/browser/snapshot': ConnectionError('контейнер молчит' + '!' * 300)})

    got = _run(probe.browser_probe_page(URL))

    assert got['elements'] == [] and len(got['error']) == 200


def test_probe_page_reports_the_steps_that_did_not_pass(monkeypatch):
    """Отказ шагов — это ответ про шаги, а не пустой список элементов."""
    _wire(monkeypatch, {'/browser/scenario/run': {'status': 'error',
                                                  'error': 'шаг 2: локатор не найден'}})

    got = _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}]))

    assert got['error'] == 'шаг 2: локатор не найден' and got['elements'] == []


def test_probe_page_falls_back_to_words_when_the_walk_gave_no_reason(monkeypatch):
    _wire(monkeypatch, {'/browser/scenario/run': {'status': 'timeout'}})

    got = _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}]))

    assert got['error'] == 'шаги не прошли'


@pytest.mark.xfail(strict=True, reason='BUG: сессию, оставленную живым неудачным обходом '
                                       '(`keep_session: True`), разведка не закрывает — номер '
                                       'присваивается только после проверки статуса, а `finally` '
                                       'видит пустую строку; вкладка висит до перезапуска контейнера')
def test_probe_page_closes_the_session_of_a_failed_walk(monkeypatch):
    kept: list = []
    _wire(monkeypatch, {'/browser/scenario/run': {'status': 'error', 'session_id': 's1',
                                                  'error': 'шаг 2 не прошёл'}}, kept)

    _run(probe.browser_probe_page(URL, steps=[{'action': 'click', 'selector': '.x'}]))

    assert kept == ['s1']


@pytest.mark.xfail(strict=True, reason='BUG: без шагов `proxy` теряется — `body` с прокси '
                                       'собирается и не отправляется, снимок идёт через общий '
                                       'выход; разведка показывает разметку другой страны')
def test_probe_page_carries_the_proxy_without_steps(monkeypatch):
    """Обещание докстринга: разведка идёт туда же, куда потом пойдёт сценарий."""
    container = _wire(monkeypatch, {'/browser/snapshot': SHOT})

    _run(probe.browser_probe_page(URL, proxy=PROXY))

    assert any(call['payload'].get('proxy') == PROXY for call in container.calls)
