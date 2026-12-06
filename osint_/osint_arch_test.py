"""Тесты `osint_arch` — офлайн: CDX-перепись и сырая копия на подставном httpx.

Сеть и паузы выключены (httpx.get и time.sleep подменены); проверяется разбор
ответа CDX (заголовок-строка, мусор, offline-заглушка), сборка параметров
collapse/from/to/backoff и адрес сырой копии с `id_`.
"""
import httpx

import osint_.osint_arch as arch
from osint_.osint_arch import osint_arch_fetch, osint_arch_snapshots

ROW_2020 = ['20200101000000', 'http://site/', '200']
ROW_2021 = ['20210615000000', 'http://site/', '200']
CDX_OK = [['timestamp', 'original', 'statuscode'], ROW_2020, ROW_2021]


# ————— перепись CDX —————

def test_snapshots_collapse_yearly_by_default(monkeypatch):
    """По умолчанию — по снимку на год: collapse `timestamp:6` и limit=-1000 в запросе."""
    get = _get(_Resp(CDX_OK))
    _patch(monkeypatch, get)
    res = osint_arch_snapshots('site.com/x')
    assert get.calls[0]['params']['collapse'] == 'timestamp:6'
    assert get.calls[0]['params']['limit'] == '-1000'
    assert get.calls[0]['params']['filter'] == 'statuscode:200'
    assert get.calls[0]['params']['url'] == 'site.com/x'
    assert res['ok'] and res['count'] == 2 and res['error'] == ''


def test_snapshots_all_versions_and_window_params(monkeypatch):
    """`everything` снимает collapse/limit; `from_`/`to` едут в запрос только заданные."""
    get = _get(_Resp(CDX_OK))
    _patch(monkeypatch, get)
    osint_arch_snapshots('site.com', from_='2019', to='20220101', everything=True)
    params = get.calls[0]['params']
    assert 'collapse' not in params and 'limit' not in params
    assert params['from'] == '2019' and params['to'] == '20220101'

    get2 = _get(_Resp(CDX_OK))
    _patch(monkeypatch, get2)
    osint_arch_snapshots('site.com')
    assert 'from' not in get2.calls[0]['params'] and 'to' not in get2.calls[0]['params']


def test_snapshots_header_and_ragged_rows_dropped(monkeypatch):
    """Строка заголовка и не-строки в мусоре отбрасываются; first/last — по краю списка."""
    _patch(monkeypatch, _get(_Resp([ROW_2020, 'мусор', None, ROW_2021])))
    res = osint_arch_snapshots('site.com')
    assert res['count'] == 2
    assert res['first'] == {'ts': ROW_2020[0], 'url': ROW_2020[1], 'status': '200'}
    assert res['last']['ts'] == ROW_2021[0]
    assert [r['ts'] for r in res['rows']] == [ROW_2020[0], ROW_2021[0]]


def test_snapshots_html_stub_is_offline_retried_then_given_up(monkeypatch):
    """HTML-заглушка вместо JSON — это offline: backoff线性, на исходе попыток ok=False с ошибкой."""
    sleeps = _naps(monkeypatch)
    get = _get(*[_Resp(None, ctype='text/html')] * 3)
    _patch(monkeypatch, get)
    res = osint_arch_snapshots('site.com', attempts=3, retries_wait=2.0)
    assert not res['ok'] and res['count'] == 0 and res['first'] is None
    assert res['error'] == 'CDX: offline или мусор'
    assert len(get.calls) == 3 and sleeps == [2.0, 4.0]


def test_snapshots_recovers_after_transient_network_error(monkeypatch):
    """Сбой сети на первой попытке — не провал: вторая попытка даёт данные, ошибка стёрта."""
    naps = _naps(monkeypatch)
    _patch(monkeypatch, _get(httpx.ConnectError('boom'), _Resp(CDX_OK)))
    res = osint_arch_snapshots('site.com', retries_wait=2.0)
    assert res['ok'] and res['error'] == '' and naps == [2.0]


def test_snapshots_valid_json_empty_list_is_ok_without_error(monkeypatch):
    """Пустой, но валидный JSON — не «offline»: список снимков пуст, ошибки нет."""
    _patch(monkeypatch, _get(_Resp([['timestamp', 'original', 'statuscode']])))
    res = osint_arch_snapshots('site.com')
    assert not res['ok'] and res['rows'] == [] and res['error'] == ''


# ————— сырая копия —————

def test_fetch_builds_raw_url_with_modifier(monkeypatch):
    """Ссылка копии: база + снимок + `id_` + url; без снимка — заглушка `2026`."""
    get = _get(_Resp(None, text='RAW'), _Resp(None, text='RAW2'))
    _patch(monkeypatch, get)
    res = osint_arch_fetch('https://site/', '20240101120000')
    assert get.calls[0]['url'] == 'https://web.archive.org/web/20240101120000id_/https://site/'
    assert res == {'ok': True, 'url': 'https://site/', 'ts': '20240101120000',
                   'body': 'RAW', 'error': ''}

    osint_arch_fetch('https://site/')
    assert get.calls[1]['url'] == 'https://web.archive.org/web/2026id_/https://site/'


def test_fetch_reports_status_and_network_error(monkeypatch):
    """Не-200 — `HTTP <код>` в ошибке, тело всё равно приезжает; сетевой сбой — имя класса."""
    _patch(monkeypatch, _get(_Resp(None, status=404, text='nope')))
    res = osint_arch_fetch('https://site/', '20240101120000')
    assert not res['ok'] and res['error'] == 'HTTP 404' and res['body'] == 'nope'

    _patch(monkeypatch, _get(httpx.ConnectTimeout('slow')))
    res = osint_arch_fetch('https://site/', '20240101120000')
    assert not res['ok'] and res['body'] == '' and res['error'] == 'ConnectTimeout'


# ————— подставные —————


class _Resp:
    """Ответ как у httpx: json() только когда content-type json — как в модуле."""

    def __init__(self, js=None, ctype='application/json', status=200, text=''):
        self._js = js
        self.headers = {'content-type': ctype}
        self.status_code = status
        self.text = text

    def json(self):
        if self._js is None:
            raise ValueError('не JSON')
        return self._js


def _get(*replies):
    """Очередь ответов get: элемент — исключение (бросается) или `_Resp`; вызовы пишутся."""
    calls, seq = [], list(replies)

    def fake(url, params=None, timeout=None, follow_redirects=False, **_):
        calls.append({'url': url, 'params': params or {}})
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    fake.calls = calls
    return fake


def _patch(monkeypatch, get):
    monkeypatch.setattr(arch.httpx, 'get', get)


def _naps(monkeypatch):
    sleeps = []
    monkeypatch.setattr(arch.time, 'sleep', lambda s: sleeps.append(s))
    return sleeps
