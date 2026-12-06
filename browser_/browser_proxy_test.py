"""Тесты проверки выходов браузером — офлайн: контейнер подменён, Chromium не открывается.

Проверяются договоры, на которых держится отбор прокси: пустой выход уходит пустой
СТРОКОЙ (схема контейнера отвергает `None` кодом 422), отпечаток раскладывается при
открытии сессии, сессия закрывается при любом исходе кроме удачи с `keep=True`, отказ
возвращается словами и никогда не бросается, а победителем становится первый годный по
порядку списка, а не тот, кто ответил быстрее.
"""
import asyncio

import pytest

import browser_.browser_proxy as proxy

TARGET = 'https://shop.test/'
BASE = 'http://container.test:8000'
AGENT = {'user_agent': 'Safari/18.6', 'viewport': {'width': 390, 'height': 844}}


class _Container:
    """Подменный контейнер: помнит походы и адреса, на которые они ушли."""

    def __init__(self, answers: dict, base: str = ''):
        self.answers = answers
        self.base = base
        self.calls = []

    async def __call__(self, method: str, path: str, payload=None,
                       timeout=None, base: str = ''):
        self.calls.append((method, path, payload, base))
        # Ответ ищется по самому длинному совпавшему началу: '/browser/session/s1/goto'
        # иначе попадал бы в '/browser/session' и отказ пути не показался бы вовсе.
        matched = [(name, answer) for name, answer in self.answers.items()
                   if path.startswith(name)]
        if not matched:
            return {}

        answer = max(matched, key=lambda item: len(item[0]))[1]
        if isinstance(answer, Exception):
            raise answer

        return answer

    def paths(self) -> list:
        return [call[1] for call in self.calls]

    def payload(self, method: str, path_start: str) -> dict:
        for mode, path, payload, _ in self.calls:
            if mode == method and path.startswith(path_start):
                return payload or {}

        raise AssertionError(f'{method} {path_start} не было: {self.paths()}')


def _ok(session_id: str = 's1'):
    return {'/browser/session': {'session': {'session_id': session_id}},
            '/browser/session/s1/goto': {'status': 'ok'},
            '/browser/session/s1': {'status': 'ok'}}


def _run(coro):
    return asyncio.run(coro)


def _wire(monkeypatch, answers: dict, base: str = '') -> _Container:
    container = _Container(answers, base)
    monkeypatch.setattr(proxy, 'browser_upstream_request', container)

    return container


# ————— одна проверка —————

def test_proxy_reach_sends_an_empty_proxy_as_a_string(monkeypatch):
    """`None` схема контейнера отвергает 422 — проверка без прокси перестала бы работать."""
    container = _wire(monkeypatch, _ok())

    _run(proxy.browser_proxy_reach('', TARGET))

    assert container.payload('POST', '/browser/session')['proxy'] == ''


def test_proxy_reach_passes_the_proxy_as_it_was_given(monkeypatch):
    container = _wire(monkeypatch, _ok())

    _run(proxy.browser_proxy_reach('203.0.113.7:8080', TARGET))

    assert container.payload('POST', '/browser/session')['proxy'] == '203.0.113.7:8080'


def test_proxy_reach_spreads_the_agent_into_the_session_opening(monkeypatch):
    """Отпечаток — свойство контекста: следующим походом его не задать уже никогда."""
    container = _wire(monkeypatch, _ok())

    _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET, agent=AGENT))

    assert container.payload('POST', '/browser/session') == {'proxy': '1.1.1.1:80', **AGENT}


def test_proxy_reach_waits_for_the_page_and_not_for_the_pager(monkeypatch):
    """`domcontentloaded` — общий договор всех проверок; ждали бы полную загрузку — тонули бы на счётчике."""
    container = _wire(monkeypatch, _ok())

    _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET, timeout_ms=1500))

    assert container.payload('POST', '/browser/session/s1/goto') == {
        'url': TARGET, 'wait_until': proxy.BROWSER_PROXY_WAIT, 'timeout_ms': 1500}


def test_proxy_reach_turns_a_string_timeout_into_a_number(monkeypatch):
    """Адреса и таймауты приходят из конфига строками; Playwright ждёт число миллисекунд."""
    container = _wire(monkeypatch, _ok())

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET, timeout_ms='2500'))

    assert container.payload('POST', '/browser/session/s1/goto')['timeout_ms'] == 2500
    assert got['ok']


def test_proxy_reach_counts_a_bad_timeout_as_a_failure(monkeypatch):
    """Дробная строка — не число миллисекунд: ответ обязан быть словами, а не исключением."""
    _wire(monkeypatch, _ok())

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET, timeout_ms='2500.9'))

    assert not got['ok'] and '2500.9' in got['error'] and got['session_id'] == ''


def test_proxy_reach_closes_the_session_after_a_successful_probe(monkeypatch):
    """Брошенная сессия держит вкладку Chromium до перезапуска общего контейнера."""
    container = _wire(monkeypatch, _ok())

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert ('DELETE', '/browser/session/s1', None) == tuple(
        container.calls[-1][:3])
    assert got['ok'] and got['session_id'] == ''


def test_proxy_reach_keeps_the_session_when_somebody_asked(monkeypatch):
    """Сессию победителя забирают в работу: закрыть её здесь значило бы оборвать поход."""
    container = _wire(monkeypatch, _ok('s9'))

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET, keep=True))

    assert got['session_id'] == 's9'
    assert 'DELETE' not in [call[0] for call in container.calls]


def test_proxy_reach_closes_a_session_that_failed_to_open(monkeypatch):
    """Отказ — не повод бросать сессию: она уже заведена и уже держит вкладку."""
    container = _wire(monkeypatch, {'/browser/session': {'session': {'session_id': 's1'}},
                                    '/browser/session/s1/goto': TimeoutError('')})

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert not got['ok'] and ('DELETE', '/browser/session/s1') in [(c[0], c[1]) for c in container.calls]


def test_proxy_reach_reports_a_container_without_a_session(monkeypatch):
    """Без номера сессии идти некуда — и ходить не надо, ответ должен говорить об этом прямо."""
    container = _wire(monkeypatch, {'/browser/session': {'session': {}}})

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert got == {'ok': False, 'ms': got['ms'], 'error': 'контейнер не завёл сессию',
                   'session_id': ''}
    assert container.paths() == ['/browser/session']


def test_proxy_reach_keeps_only_the_first_line_of_the_reason(monkeypatch):
    """`Page.goto` приносит call log на двадцать строк: человеку нужна суть, а не трейсбек."""
    _wire(monkeypatch, {'/browser/session': {'session': {'session_id': 's1'}},
                        '/browser/session/s1/goto': RuntimeError(
                            'Timeout 20000ms exceeded.\nCall log:\n  - navigating to ' + TARGET)})

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert got['error'] == 'Timeout 20000ms exceeded.'


def test_proxy_reach_names_the_exception_when_it_said_nothing(monkeypatch):
    """У таймаута Playwright текст пустой — остаться с пустой причиной нельзя."""
    _wire(monkeypatch, {'/browser/session': {'session': {'session_id': 's1'}},
                        '/browser/session/s1/goto': TimeoutError('')})

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert got['error'] == 'TimeoutError'


def test_proxy_reach_never_raises(monkeypatch):
    """Проверку гоняют по списку: одна мёртвая строка не должна ронять остальные."""
    _wire(monkeypatch, {'/browser/session': ConnectionError('контейнер лег')})

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert got['ok'] is False and got['error'] == 'контейнер лег' and got['session_id'] == ''


def test_proxy_reach_swallows_a_refusal_to_close(monkeypatch):
    """Сессия могла умереть вместе с контейнером: подменять ответ про прокси жалобой нельзя."""
    _wire(monkeypatch, {'/browser/session': {'session': {'session_id': 's1'}},
                        '/browser/session/s1/goto': {'status': 'ok'},
                        '/browser/session/s1': ConnectionError('уже закрыта')})

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert got['ok'] is True and got['error'] == ''


def test_proxy_reach_sends_every_hop_to_the_same_container(monkeypatch):
    container = _wire(monkeypatch, _ok(), BASE)

    _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET, base=BASE))

    assert [call[3] for call in container.calls] == [BASE] * 3


def test_proxy_reach_measures_its_own_visit(monkeypatch):
    _wire(monkeypatch, _ok())

    got = _run(proxy.browser_proxy_reach('1.1.1.1:80', TARGET))

    assert isinstance(got['ms'], int) and got['ms'] >= 0


# ————— причина словами —————

def test_proxy_why_cuts_the_call_log_and_the_whole_line():
    assert proxy._why(RuntimeError('первая\nвторая\nтретья')) == 'первая'


def test_proxy_why_falls_back_to_the_class_name():
    assert proxy._why(RuntimeError('   \n  ')) == 'RuntimeError'


def test_proxy_why_caps_the_reason_at_two_hundred():
    assert len(proxy._why(RuntimeError('x' * 500))) == 200


# ————— выбор по списку —————

class _Checker:
    """Подменные проверки: значение в словаре — причина отказа, пусто — выход годный."""

    def __init__(self, verdicts: dict, delay: float = 0.0):
        self.verdicts = verdicts
        self.delay = delay
        self.checked = []
        self.live = 0
        self.max_live = 0

    async def __call__(self, one, target, timeout_ms=proxy.BROWSER_PROXY_TIMEOUT_MS,
                       keep=False, agent=None, base=''):
        self.checked.append(one)
        self.live += 1
        self.max_live = max(self.max_live, self.live)
        try:
            await asyncio.sleep(self.delay)
            reason = self.verdicts.get(one, '')
            if reason:
                return {'ok': False, 'ms': 5, 'error': reason, 'session_id': ''}

            return {'ok': True, 'ms': 5, 'error': '',
                    'session_id': f'sess-{one}' if keep else ''}
        finally:
            self.live -= 1


def _pick_wire(monkeypatch, checker: _Checker) -> _Checker:
    async def close(session_id: str, base: str = ''):
        checker.closed.append(session_id)

    checker.closed = []
    monkeypatch.setattr(proxy, 'browser_proxy_reach', checker)
    monkeypatch.setattr(proxy, '_close', close)

    return checker


def test_proxy_pick_without_anything_to_try(monkeypatch):
    _pick_wire(monkeypatch, _Checker({}))

    got = _run(proxy.browser_proxy_pick([], TARGET))

    assert got == {'proxy': '', 'ms': 0, 'tried': 0, 'errors': {}, 'session_id': ''}


def test_proxy_pick_takes_the_first_workable_not_the_fastest(monkeypatch):
    """Порядок списка — знание, собранное кругом проверки; скорость одного похода его не отменяет."""
    checked = []

    async def reach(one, target, timeout_ms=proxy.BROWSER_PROXY_TIMEOUT_MS, keep=False,
                    agent=None, base=''):
        checked.append(one)
        await asyncio.sleep(0.05 if one == 'a' else 0)

        return {'ok': one in ('a', 'b'), 'ms': 5, 'error': '' if one == 'a' else 'молчит',
                'session_id': ''}

    monkeypatch.setattr(proxy, 'browser_proxy_reach', reach)

    got = _run(proxy.browser_proxy_pick(['a', 'b', 'c'], TARGET, limit=3))

    assert got['proxy'] == 'a' and got['tried'] == 3 and len(checked) == 3


def test_proxy_pick_skips_the_ones_that_failed_and_says_why(monkeypatch):
    _pick_wire(monkeypatch, _Checker({'a': 'таймаут', 'b': 'контейнер лег', 'c': ''}))

    got = _run(proxy.browser_proxy_pick(['a', 'b', 'c'], TARGET, limit=2))

    assert got['proxy'] == 'c' and got['tried'] == 3
    assert got['errors'] == {'a': 'таймаут', 'b': 'контейнер лег'}


def test_proxy_pick_stops_after_the_batch_that_found_one(monkeypatch):
    """Пачка доводится до конца, а следующие — нет: лишний поход в живую вкладку дорог."""
    checker = _pick_wire(monkeypatch, _Checker({'a': '', 'b': 'молчит', 'c': '', 'd': ''}))

    _run(proxy.browser_proxy_pick(['a', 'b', 'c', 'd'], TARGET, limit=2))

    assert sorted(checker.checked) == ['a', 'b']


def test_proxy_pick_batches_no_more_than_the_limit(monkeypatch):
    """Каждая проверка — живая вкладка Chromium; двадцать разом съедают общий контейнер."""
    checker = _pick_wire(monkeypatch, _Checker({one: 'молчит' for one in 'abcde'}))

    _run(proxy.browser_proxy_pick(list('abcde'), TARGET, limit=2))

    assert checker.max_live <= 2 and checker.max_live > 0


def test_proxy_pick_closes_the_extra_winning_sessions(monkeypatch):
    """Победитель один, а вкладок в пачке открылось несколько — их обязан закрыть кто-то."""
    checker = _pick_wire(monkeypatch, _Checker({'a': '', 'b': ''}))

    got = _run(proxy.browser_proxy_pick(['a', 'b'], TARGET, keep=True, limit=2))

    assert got['proxy'] == 'a' and got['session_id'] == 'sess-a'
    assert checker.closed == ['sess-b']


def test_proxy_pick_passes_keep_and_the_agent_down(monkeypatch):
    """Отпечаток надо разложить при открытии: сессия победителя уезжает в работу как есть."""
    seen = []

    async def reach(one, target, timeout_ms=proxy.BROWSER_PROXY_TIMEOUT_MS, keep=False,
                    agent=None, base=''):
        seen.append((keep, agent))

        return {'ok': True, 'ms': 1, 'error': '', 'session_id': ''}

    monkeypatch.setattr(proxy, 'browser_proxy_reach', reach)

    _run(proxy.browser_proxy_pick(['a'], TARGET, keep=True, agent=AGENT))

    assert seen == [(True, AGENT)]


def test_proxy_pick_ignores_empty_rows_and_stringifies_the_rest(monkeypatch):
    """Список приходит из конфига: пустые строки и числа не должны становиться выходом."""
    checker = _pick_wire(monkeypatch, _Checker({'8080': 'молчит', 'a': ''}))

    got = _run(proxy.browser_proxy_pick(['', None, 'a', 8080], TARGET, limit=4))

    assert got['proxy'] == 'a' and got['tried'] == 2


def test_proxy_pick_survives_a_zero_limit(monkeypatch):
    """Нулевой лимит не должен превращаться в бесконечный цикл на пустом шаге."""
    checker = _pick_wire(monkeypatch, _Checker({'a': 'молчит', 'b': ''}))

    got = _run(proxy.browser_proxy_pick(['a', 'b'], TARGET, limit=0))

    assert got['proxy'] == 'b' and got['tried'] == 2 and checker.max_live == 1


def test_proxy_pick_says_nothing_worked_when_nothing_worked(monkeypatch):
    _pick_wire(monkeypatch, _Checker({'a': 'молчит', 'b': 'таймаут'}))

    got = _run(proxy.browser_proxy_pick(['a', 'b'], TARGET, limit=2))

    assert got['proxy'] == '' and got['tried'] == 2 and got['session_id'] == ''
    assert got['errors'] == {'a': 'молчит', 'b': 'таймаут'}
