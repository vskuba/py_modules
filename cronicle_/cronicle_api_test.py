"""Тесты `cronicle_api`: адрес, ключ, тела запросов и разбор отказа — офлайн, транспорт подменён.

Сеть не поднимается: `httpx.AsyncClient` заменён записывателем, окружение —
словарём. Разбираем то, что решение живёт в коде: заголовок вместо параметра,
строковый `code` отказа, пустой `timing` как отказ, «сегодня» в поясе показа.
"""
import asyncio
import datetime
import httpx
import pytest
import types

import cronicle_.cronicle_api as api


# ————— подставные —————

class _Answer:
    """Ответ Cronicle: тело `body`, статус — `status`; `broken` — тело не JSON."""

    def __init__(self, body, status=200, broken=False):
        self._body, self.status_code, self._broken = body, status, broken

    def json(self):
        if self._broken:
            raise ValueError('not json')
        return self._body


class _Transport:
    """Подмена `httpx.AsyncClient`: вместо сети — запись походов и заготовленный ответ."""

    def __init__(self, answer, error=None):
        self.calls, self.answer, self.error = [], answer, error

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def _result(self):
        if self.error:
            raise self.error
        return self.answer

    async def get(self, url, params=None, headers=None):
        self.calls.append(('get', url, params, headers))
        return self._result()

    async def post(self, url, json=None, headers=None):
        self.calls.append(('post', url, json, headers))
        return self._result()


def _setup(monkeypatch, answer=None, error=None, key='k-1', **env):
    """Окружение — словарём, транспорт — подменой; ключ по умолчанию задан."""
    values = {'CRONICLE_API_KEY': key, **env}
    monkeypatch.setattr(api, 'config_get',
                        lambda name, default='': values.get(name.upper(), default))
    transport = _Transport(answer if answer is not None else _Answer({'code': 0}), error)
    monkeypatch.setattr(api, 'httpx', types.SimpleNamespace(
        AsyncClient=lambda **kw: transport, HTTPError=httpx.HTTPError))
    return transport


# ————— адрес и ключ —————

def test_base_default_and_override(monkeypatch):
    """Без `CRONICLE_URL` — имя сервиса compose; со слэшем на конце адрес чистится."""
    _setup(monkeypatch)
    assert api.cronicle_api_base() == 'http://cronicle:3012'

    _setup(monkeypatch, CRONICLE_URL='http://host:3013/')
    assert api.cronicle_api_base() == 'http://host:3013'


def test_key_absent_means_refusal_before_any_request(monkeypatch):
    """Без ключа ход не начинается вовсе — и в тексте сказано, где ключ завести."""
    transport = _setup(monkeypatch, key='')
    with pytest.raises(RuntimeError, match='CRONICLE_API_KEY'):
        asyncio.run(api.cronicle_api_schedule())
    assert transport.calls == []


# ————— расписание / история —————

def test_schedule_gets_rows_with_key_in_header(monkeypatch):
    """`get_schedule`: лимит параметром, ключ — заголовком (не в адресе!), rows — списком."""
    transport = _setup(monkeypatch, _Answer({'code': 0, 'rows': [{'id': 'e1'}]}))
    assert asyncio.run(api.cronicle_api_schedule(limit=7)) == [{'id': 'e1'}]

    method, url, params, headers = transport.calls[0]
    assert method == 'get' and url == 'http://cronicle:3012/api/app/get_schedule/v1'
    assert params == {'limit': 7}
    assert headers == {'X-API-Key': 'k-1'} and 'api_key' not in str(params)


def test_schedule_without_rows_is_empty_list(monkeypatch):
    """Ответ без `rows` — пустой список, а не `None`: вызывающий перебирает сразу."""
    _setup(monkeypatch, _Answer({'code': 0}))
    assert asyncio.run(api.cronicle_api_schedule()) == []


def test_history_passes_limit_default_hundred(monkeypatch):
    """История — тот же механизм: `get_history` с лимитом по умолчанию в сотню."""
    transport = _setup(monkeypatch, _Answer({'code': 0, 'rows': [{'id': 'r1'}]}))
    assert asyncio.run(api.cronicle_api_history()) == [{'id': 'r1'}]
    assert transport.calls[0][2] == {'limit': 100}


# ————— выключатель и расписание события —————

def test_enable_switch_travels_as_flag(monkeypatch):
    """`update_event`: идентификатор строкой, выключатель — 1/0, служебный `code` срезан."""
    transport = _setup(monkeypatch, _Answer({'code': 0, 'result': 'ok'}))
    assert asyncio.run(api.cronicle_api_enable('e7', True)) == {'result': 'ok'}
    assert transport.calls[0][2] == {'id': 'e7', 'enabled': 1}

    asyncio.run(api.cronicle_api_enable('e7', False))
    assert transport.calls[1][2] == {'id': 'e7', 'enabled': 0}


def test_timing_empty_is_refusal_not_schedule(monkeypatch):
    """Пустой `timing` у Cronicle — «каждую минуту»: отдать его молча значит разогнать браузер."""
    transport = _setup(monkeypatch)
    for timing in ({}, {'hours': [], 'minutes': []}, None):
        with pytest.raises(ValueError, match='каждую'):
            asyncio.run(api.cronicle_api_timing('e7', timing))
    assert transport.calls == []


def test_timing_sends_given_schedule_untouched(monkeypatch):
    """Непустое расписание уходит как есть, полем `timing` того же `update_event`."""
    transport = _setup(monkeypatch)
    asyncio.run(api.cronicle_api_timing('e7', {'hours': [2], 'minutes': [0]}))
    assert transport.calls[0][2] == {'id': 'e7', 'timing': {'hours': [2], 'minutes': [0]}}


# ————— заведение события —————

def test_create_defaults_when_no_template(monkeypatch):
    """Без образца — дефолты `general/urlplug/allgrp`, событие заведено включённым."""
    transport = _setup(monkeypatch, _Answer({'code': 0, 'id': 'new1'}))
    created = asyncio.run(api.cronicle_api_create('My job', {'url': 'http://x'},
                                                  {'hours': [2]}))
    assert created == 'new1'
    body = transport.calls[0][2]
    assert body['title'] == 'My job' and body['enabled'] == 1
    assert (body['category'], body['plugin'], body['target']) == ('general', 'urlplug', 'allgrp')
    assert body['timing'] == {'hours': [2]} and body['params'] == {'url': 'http://x'}


def test_create_takes_identifiers_from_template(monkeypatch):
    """`category/plugin/target` — идентификаторы установки: берутся из образца, не из памяти."""
    transport = _setup(monkeypatch, _Answer({'code': 0, 'id': 'n2'}))
    asyncio.run(api.cronicle_api_create('j', {}, {},
                                        like={'category': 'cat9', 'plugin': 'urlplug',
                                              'target': 'main'},
                                        timeout=60, enabled=0))
    body = transport.calls[0][2]
    assert (body['category'], body['target']) == ('cat9', 'main')
    assert body['timeout'] == 60 and body['enabled'] == 0   # extra перекрывает дефолт


def test_create_without_id_in_answer_is_empty_string(monkeypatch):
    """Отказ без поля `id` не роняет разбор — пустая строка вместо падения."""
    _setup(monkeypatch, _Answer({'code': 0}))
    assert asyncio.run(api.cronicle_api_create('j', {}, {})) == ''


# ————— разбор ответа и отказы —————

def test_string_error_code_is_failure_not_crash(monkeypatch):
    """`code` бывает строкой (`session`, `api`): это отказ текстом Cronicle, а не `ValueError`."""
    _setup(monkeypatch, _Answer({'code': 'session', 'description': 'Invalid or missing API key'}))
    with pytest.raises(RuntimeError, match='session.*Invalid or missing API key'):
        asyncio.run(api.cronicle_api_schedule())


@pytest.mark.parametrize('code', [0, '0', None, ''])
def test_success_codes_pass_and_service_key_stripped(monkeypatch, code):
    """Удача — ноль в любом обличье; `code` из ответа вырезается, остальное — вызывающему."""
    _setup(monkeypatch, _Answer({'code': code, 'rows': []}))
    assert asyncio.run(api.cronicle_api_schedule()) == []


def test_non_json_answer_named(monkeypatch):
    """HTML вместо JSON (упавший прокси) — назван статус, а не `TypeError` разбора."""
    _setup(monkeypatch, _Answer(None, status=502, broken=True))
    with pytest.raises(RuntimeError, match='не JSON.*502'):
        asyncio.run(api.cronicle_api_history())


def test_connection_error_names_class(monkeypatch):
    """Соединение не встало — в тексте тип ошибки httpx и адрес, поиск начинает с этого."""
    _setup(monkeypatch, error=httpx.ConnectError('boom'))
    with pytest.raises(RuntimeError, match='Cronicle недоступен.*ConnectError'):
        asyncio.run(api.cronicle_api_schedule())


def test_connection_error_with_public_port_adds_hint(monkeypatch):
    """Порт извне в `CRONICLE_URL` — вероятная причина: к тексту добавляется подсказка про 3012."""
    _setup(monkeypatch, error=httpx.ConnectError('boom'), CRONICLE_URL='http://cronicle:3013')
    with pytest.raises(RuntimeError, match='Проверьте порт'):
        asyncio.run(api.cronicle_api_schedule())


def test_port_hint_quiet_on_correct_address(monkeypatch):
    """Подсказка молчит на верном адресе: ни на умолчании, ни при явном 3012."""
    _setup(monkeypatch)
    assert api._cronicle_api_port_hint() == ''
    _setup(monkeypatch, CRONICLE_URL='http://whatever:3012')
    assert api._cronicle_api_port_hint() == ''


# ————— «сегодня» по истории —————

class _Now(datetime.datetime):
    """Часы по стоянке: `now` отвечает зафиксированный момент, остальное `datetime` настоящее."""
    moment = None

    @classmethod
    def now(cls, tz=None):
        return cls.moment


def _clock(monkeypatch, moment):
    _Now.moment = moment
    monkeypatch.setattr(api, 'datetime', types.SimpleNamespace(
        datetime=_Now, timedelta=datetime.timedelta, timezone=datetime.timezone))


def _ts(text):
    return datetime.datetime.fromisoformat(text).replace(tzinfo=datetime.timezone.utc).timestamp()


def test_last_ok_today_picks_freshest_success_per_event(monkeypatch):
    """История свежим вперёд: на событие — первый удачный прогон, провалы и чужие дни мимо."""
    today = datetime.datetime(2026, 6, 15, 12, 0, tzinfo=datetime.timezone.utc)
    history = [
        {'event': 'e1', 'code': 0, 'time_start': _ts('2026-06-15T09:00')},   # свежий успех — берём
        {'event': 'e1', 'code': 0, 'time_start': _ts('2026-06-15T02:00')},   # тот же день, старше
        {'event': 'e2', 'code': 1, 'time_start': _ts('2026-06-15T10:00')},   # провал — не вердикт
        {'event': 'e2', 'code': 0, 'time_start': _ts('2026-06-15T08:00')},   # ниже есть успех
        {'event': 'e3', 'code': 0, 'time_start': _ts('2026-06-14T23:00')},   # вчера — мимо
        {'event': '', 'code': 0, 'time_start': _ts('2026-06-15T06:00')},     # без идентификатора
        {'event': 'e4', 'code': 0},                                          # без времени старта
        {'event': 'e5', 'code': '0', 'time_start': _ts('2026-06-15T07:30')}, # код строкой — успех
    ]
    _clock(monkeypatch, today)

    out = api.cronicle_api_last_ok_today(history)

    assert set(out) == {'e1', 'e2', 'e5'}
    assert out['e1']['time_start'] == _ts('2026-06-15T09:00'), 'берётся свежий, не первый встречный'
    assert out['e2']['code'] == 0, 'провал события не засчитывается вместо позднего успеха'


def test_last_ok_today_counts_day_in_display_tz(monkeypatch):
    """«Сегодня» — в поясе показа: пояс +3 в 01:30 по местным уже другой день, чем в UTC."""
    today = datetime.datetime(2026, 6, 15, 12, 0, tzinfo=datetime.timezone.utc)
    history = [{'event': 'e1', 'code': 0, 'time_start': _ts('2026-06-15T22:30')},
               {'event': 'e2', 'code': 0, 'time_start': _ts('2026-06-14T22:30')}]
    _clock(monkeypatch, today)

    assert set(api.cronicle_api_last_ok_today(history)) == {'e1'}               # пояс UTC
    assert set(api.cronicle_api_last_ok_today(history, offset_minutes=180)) == {'e2'}
    # +3: прогон 15-го в 22:30 UTC — уже 16-е по местным (не сегодня),
    # прогон 14-го в 22:30 — 15-е по местным (сегодня).


def test_last_ok_today_empty_history():
    """Пустая история — пустой словарь, без делёжа и падений."""
    assert api.cronicle_api_last_ok_today([]) == {}
