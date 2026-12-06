"""Тесты `function_pace`: распознавание rate-limit, пережидания и checkpoint — офлайн.

Часы и джиттер подставные: паузы измеряются списком, а не временем, экспонента
и `Retry-After` проверяются ровно до секунды. Ни сети, ни файлов кроме tmp_path.
"""
import json

import pytest

import function_.function_pace as pace
from function_.function_pace import function_pace_rate, function_pace_run


@pytest.fixture
def clock(monkeypatch):
    """Паузы собираются в список, джиттер всегда ноль — паузы точные."""
    sleeps = []

    class _T:
        @staticmethod
        def sleep(seconds):
            sleeps.append(seconds)

    class _R:
        @staticmethod
        def uniform(a, b):
            return 0.0

    monkeypatch.setattr(pace, 'time', _T)
    monkeypatch.setattr(pace, 'random', _R)
    return sleeps


class _Resp:
    """Ответ-подделка у исключения: только заголовок Retry-After."""

    def __init__(self, headers):
        self.headers = headers


# ————— распознавание rate-limit —————

def test_rate_recognizes_429_under_any_status_key():
    """Код 429 в code/status/status_code — лимит, retry_after отдаётся как есть."""
    for key in ('code', 'status', 'status_code'):
        assert function_pace_rate({'ok': False, key: 429, 'retry_after': 30}) == (True, 30), key
    assert function_pace_rate({'status_code': '429'})[0] is True  # строковый код


def test_rate_error_text_recognized_only_with_failure_flag():
    """Текст-пометка ловится, лишь когда вызов сам сказал, что провалился."""
    assert function_pace_rate({'ok': False, 'error': 'Too Many Requests'})[0] is True
    assert function_pace_rate({'success': False, 'error': 'rate_limit hit'})[0] is True
    assert function_pace_rate({'ok': False, 'message': 'превышен лимит запросов'})[0] is True
    assert function_pace_rate({'ok': False, 'error': 'not found'}) == (False, None)


def test_rate_dict_without_failure_flag_is_not_limited():
    """Пометка есть, а провала вызов не объявлял — не выдумываем лимит."""
    assert function_pace_rate({'error': '429 rate limit'}) == (False, None)


def test_rate_non_dict_result_is_never_limited():
    """Не-словарные ответы классификатор не разбирает."""
    for value in (None, 'HTTP 429', ['429'], 429):
        assert function_pace_rate(value) == (False, None)


def test_rate_exception_status_and_retry_after_from_headers():
    """status_code (requests) и status (aiohttp) плюс Retry-After в секундах."""
    exc = Exception('quota'); exc.status_code = 429
    exc.response = _Resp({'Retry-After': '30'})
    assert function_pace_rate(exc=exc) == (True, 30.0)
    other = Exception('quota'); other.status = 429          # без status_code
    other.response = object()                              # и без заголовков
    assert function_pace_rate(exc=other) == (True, None)


def test_rate_exception_without_status_recognized_by_text():
    """Исключение без статуса узнается по тексту; посторонняя беда — не лимит."""
    assert function_pace_rate(exc=Exception('Rate limit exceeded'))[0] is True
    assert function_pace_rate(exc=Exception('HTTP 429 Too Many Requests'))[0] is True
    assert function_pace_rate(exc=RuntimeError('disk full')) == (False, None)


@pytest.mark.xfail(strict=True, reason='BUG: нечисловой Retry-After (HTTP-date по RFC 7231) '
                                       'роняет float() вместо (True, None)')
def test_rate_exception_http_date_retry_after_is_graceful():
    """HTTP-date в Retry-After законен; классификатор обязан вернуть None, а не осыпаться."""
    exc = Exception('slow down'); exc.status_code = 429
    exc.response = _Resp({'Retry-After': 'Fri, 31 Dec 1999 23:59:59 GMT'})
    assert function_pace_rate(exc=exc) == (True, None)


# ————— бегунок: обход и паузы —————

def test_run_happy_path_paces_between_items_not_after_last(clock):
    """Все элементы пройдут по порядку, пауза — между, но не после последнего."""
    seen = []

    def fn(item):
        seen.append(item)
        return {'ok': True, 'got': item}

    got = function_pace_run(['a', 'b', 'c'], fn, every=1.5, jitter=0.4)
    assert seen == ['a', 'b', 'c']
    assert got['ok'] is True and got['done'] == 3 and got['resumed'] == 0
    assert got['rows'][0] == {'index': 0, 'item': 'a', 'tries': 1,
                              'result': {'ok': True, 'got': 'a'}}
    assert [r['index'] for r in got['rows']] == [0, 1, 2]
    assert clock == [1.5, 1.5]  # две паузы на три элемента


def test_run_empty_items_is_clean_noop(clock):
    """Пустая пачка — пустые строки, ok и ни одной паузы."""
    assert function_pace_run([], lambda i: None) == \
        {'ok': True, 'done': 0, 'resumed': 0, 'rows': []}
    assert clock == []


def test_run_failure_dict_lands_in_error_not_result(clock):
    """Провал без пометки лимита: словарь уходит в error, ok пачки — False."""
    def fn(item):
        return {'ok': False, 'error': 'bad item'} if item == 'b' else {'ok': True}

    got = function_pace_run(['a', 'b'], fn, every=0)
    assert got['ok'] is False
    assert 'result' in got['rows'][0]
    assert got['rows'][1]['error'] == {'ok': False, 'error': 'bad item'}
    assert 'result' not in got['rows'][1]


@pytest.mark.xfail(strict=True, reason='BUG: не-rate-limit исключение не попадает в строку — '
                                       'строка получает result=None и вся пачка ok=True, '
                                       'хотя контракт обещает «прочее — в строку»')
def test_run_records_plain_exception_in_row(clock):
    """Исключение, не похожее на лимит, должно быть видно в строке как ошибка."""
    def fn(item):
        if item == 'b':
            raise RuntimeError('disk full')
        return {'ok': True}

    got = function_pace_run(['a', 'b'], fn)
    assert got['ok'] is False
    assert 'error' in got['rows'][1] and 'disk full' in repr(got['rows'][1]['error'])


# ————— бегунок: пережидания —————

def test_run_rate_limited_element_is_retried_in_place(clock):
    """429 на элементе — тот же элемент ещё раз; Retry-After правит паузу."""
    seen, attempts = [], {}

    def fn(item):
        seen.append(item)
        attempts[item] = attempts.get(item, 0) + 1
        if item == 'b' and attempts[item] == 1:
            return {'ok': False, 'code': 429, 'retry_after': 7}
        return {'ok': True, 'got': item}

    got = function_pace_run(['a', 'b', 'c'], fn, every=2.0)
    assert seen == ['a', 'b', 'b', 'c']
    assert got['ok'] is True and got['done'] == 3
    assert got['rows'][1]['tries'] == 2
    # пауза a→b, пережидание 7 (>= пола 5), b→c; после c — ничего
    assert clock == [2.0, 7.0, 2.0]


def test_run_short_retry_after_uses_five_second_floor(clock):
    """API назвал 2 секунды — не меньше пола в 5, иначе пережидание впустую."""
    attempts = {}

    def fn(item):
        attempts[item] = attempts.get(item, 0) + 1
        if attempts[item] == 1:
            return {'ok': False, 'code': 429, 'retry_after': 2}
        return {'ok': True}

    assert function_pace_run(['a'], fn)['ok'] is True
    assert clock == [5.0]


def test_run_backoff_grows_exponentially_to_cap(clock):
    """Без Retry-After пауза удваивается от retry_base и упирается в retry_cap."""
    attempts = {}

    def fn(item):
        attempts[item] = attempts.get(item, 0) + 1
        if attempts[item] <= 3:
            return {'ok': False, 'code': 429}
        return {'ok': True}

    got = function_pace_run(['x'], fn, retry_base=10, retry_cap=25)
    assert clock == [10, 20, 25]
    assert got['rows'][0]['tries'] == 4 and got['ok'] is True


def test_run_gives_up_after_retries_and_marks_row_error(clock):
    """После `retries` пережиданий элемент сломан: error в строке, ok пачки — False."""
    calls = []

    def fn(item):
        calls.append(item)
        return {'ok': False, 'code': 429}

    got = function_pace_run(['a'], fn, retries=2, retry_base=1)
    assert calls == ['a', 'a', 'a']                           # 2 пережидания + проверка
    assert got['ok'] is False
    assert got['rows'][0]['tries'] == 3
    assert got['rows'][0]['error']['ok'] is False
    assert 'rate-limit' in got['rows'][0]['error']['error']


def test_run_retries_exception_with_429_status(clock):
    """Исключение со status_code=429 — тот же retry по тому же элементу."""
    class Limited(Exception):
        status_code = 429

    attempts = {}

    def fn(item):
        attempts[item] = attempts.get(item, 0) + 1
        if attempts[item] == 1:
            raise Limited()
        return {'ok': True}

    got = function_pace_run(['a'], fn, retry_base=5)
    assert attempts['a'] == 2 and got['ok'] is True
    assert got['rows'][0]['tries'] == 2
    assert clock == [5.0]


def test_run_custom_rate_when_owns_the_decision(clock):
    """Свой классификатор решает сам: его лимит пережидается, стандартный — нет."""
    class Throttled(Exception):
        pass

    def fn(item):
        fn.seen[item] = fn.seen.get(item, 0) + 1
        if item == 'b' and fn.seen[item] == 1:
            raise Throttled()
        return {'ok': True, 'code': 429}   # стандартный классификатор счёл бы лимитом — свой нет
    fn.seen = {}

    got = function_pace_run(['a', 'b'], fn, every=2.0, retry_base=60,
                            rate_when=lambda result, exc: (isinstance(exc, Throttled), None))
    assert fn.seen == {'a': 1, 'b': 2}
    assert got['ok'] is True
    assert clock == [2.0, 60.0]     # после b — последний элемент, паузы нет


# ————— бегунок: checkpoint —————

def test_run_resumes_from_checkpoint_and_rewrites_it(tmp_path, clock):
    """Есть done=N — старт с N-го, файл переписан новым счётчиком."""
    cp = tmp_path / 'cp.json'
    cp.write_text(json.dumps({'done': 2}))
    seen = []

    got = function_pace_run(['a', 'b', 'c', 'd'], lambda i: seen.append(i) or {'ok': True},
                            checkpoint=str(cp))
    assert seen == ['c', 'd']
    assert got['resumed'] == 2 and got['done'] == 4
    assert [r['index'] for r in got['rows']] == [2, 3]        # строки — только за запуск
    assert json.loads(cp.read_text()) == {'done': 4}


def test_run_checkpoint_survives_interrupt(tmp_path, clock):
    """Обрыв посреди пачки: счётчик уже записан, продолжение — с оборванного."""
    cp = tmp_path / 'cp.json'

    def fn(item):
        if item == 'c':
            raise KeyboardInterrupt('обрыв посреди пачки')
        return {'ok': True}

    with pytest.raises(KeyboardInterrupt):
        function_pace_run(['a', 'b', 'c'], fn, checkpoint=str(cp))
    assert json.loads(cp.read_text()) == {'done': 2}


def test_run_resume_past_the_end_calls_nothing(tmp_path, clock):
    """done за концом пачки — ни вызова, ни строк, счётчик не уменьшается."""
    cp = tmp_path / 'cp.json'
    cp.write_text(json.dumps({'done': 5}))
    calls = []
    got = function_pace_run(['a', 'b'], lambda i: calls.append(i), checkpoint=str(cp))
    assert calls == [] and got['rows'] == []
    assert got == {'ok': True, 'done': 5, 'resumed': 5, 'rows': []}


def test_run_broken_checkpoint_starts_from_scratch(tmp_path, clock):
    """Мусор или нецелый счётчик — не повод падать: идём с нуля."""
    cp = tmp_path / 'cp.json'
    for garbage in ('не json вовсе', json.dumps({'done': 'много'})):
        cp.write_text(garbage)
        got = function_pace_run(['a', 'b'], lambda i: {'ok': True}, checkpoint=str(cp))
        assert got['resumed'] == 0 and got['done'] == 2


def test_run_unwritable_checkpoint_does_not_break_the_run(tmp_path, clock):
    """Checkpoint — каталог: запись мимо, но пачка проходит целиком."""
    cp = tmp_path / 'dir_cp'
    cp.mkdir()
    got = function_pace_run(['a', 'b'], lambda i: {'ok': True}, checkpoint=str(cp))
    assert got['done'] == 2 and got['ok'] is True
