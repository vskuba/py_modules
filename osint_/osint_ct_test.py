"""Тесты `osint_ct` — офлайн: перепись CT-имён на подставном crt.sh.

Сеть и паузы выключены; проверяется нормализация корней, разбор мульти-SAN,
хлопок www, отсечение чужих имён, backoff и независимость ошибки одного корня.
"""
import pytest

import osint_.osint_ct as ct
from osint_.osint_ct import osint_ct_names

ERR_MARK = 'crt.sh: пусто, HTML-ошибка или бан корня'


# ————— имена одного корня —————

def test_root_normalized_and_queried(monkeypatch):
    """Корень моется (`%.` с краёв, регистр), запрос идёт маской `%.root`."""
    get = _get(_Resp(rows=[_row('live.auebox.shop')]))
    _patch(monkeypatch, get)
    res = osint_ct_names(' %.AueBox.Shop ')
    assert get.calls[0]['params']['q'] == '%.auebox.shop'
    assert res['roots']['auebox.shop']['names'] == ['live.auebox.shop']
    assert res['ok'] is True
    assert res['roots']['auebox.shop']['error'] == ''


def test_multisan_dedup_and_www_collapse(monkeypatch):
    """Мульти-SAN построчно, дедуп по регистру; `www.` схлопнут в голое имя."""
    _patch(monkeypatch, _get(_Resp(rows=[
        _row('www.auebox.shop\nAUEBOX.shop\nSUB.auebox.shop\nsub.auebox.shop')])))
    res = osint_ct_names('auebox.shop')
    assert res['roots']['auebox.shop']['names'] == ['auebox.shop', 'sub.auebox.shop']


def test_keep_www_keeps_both_names(monkeypatch):
    """`keep_www=True` — `www.x` живёт отдельным именем, не схлопнутым в `x`."""
    _patch(monkeypatch, _get(_Resp(rows=[_row('www.auebox.shop\nsub.auebox.shop')])))
    res = osint_ct_names('auebox.shop', keep_www=True)
    assert res['roots']['auebox.shop']['names'] == ['sub.auebox.shop', 'www.auebox.shop']


def test_foreign_names_are_dropped(monkeypatch):
    """Чужие домены (и домены-ловушки с чужим хвостом) в перепись не попадают."""
    _patch(monkeypatch, _get(_Resp(rows=[
        _row('evil.com\nauebox.shop.attacker.net\nok.auebox.shop')])))
    res = osint_ct_names('auebox.shop')
    assert res['roots']['auebox.shop']['names'] == ['ok.auebox.shop']


@pytest.mark.xfail(strict=True,
                   reason='BUG: nm.lstrip("*.") executed before the "*" not in nm check, '
                          'so wildcard "*.sub.root" loses its star and sneaks into the '
                          'census as a concrete name, contradicting the module docstring '
                          '(wildcard dedup) and the explicit star filter')
def test_wildcard_junk_is_not_counted_as_name(monkeypatch):
    """Wildcard-мусор (`*.deep.root`) не должен становиться «именем» `deep.root`."""
    _patch(monkeypatch, _get(_Resp(rows=[_row('*.deep.auebox.shop\nsub.auebox.shop')])))
    res = osint_ct_names('auebox.shop')
    assert res['roots']['auebox.shop']['names'] == ['sub.auebox.shop']


# ————— пачка и отказы —————

def test_broken_root_does_not_sink_the_batch(monkeypatch):
    """Бан/HTML одного корня — ошибка в его строке; остальные корни и общий список живы."""
    def route(url, params=None, **_):
        if params['q'] == '%.banned.shop':
            return _Resp(None, status=500)
        return _Resp(rows=[_row('a.' + params['q'].lstrip('%.%'))])
    calls = []
    get = _get(route)
    _patch(monkeypatch, get)
    _naps(monkeypatch)
    res = osint_ct_names(['ok.shop', 'banned.shop'])
    assert res['ok'] is True
    assert res['roots']['ok.shop']['error'] == ''
    assert res['roots']['banned.shop']['names'] == [] and ERR_MARK in res['roots']['banned.shop']['error']
    assert res['names'] == ['a.ok.shop']


def test_retries_backoff_and_pause_between_roots(monkeypatch):
    """Попытки с exponential backoff на провале; между корнями — пауза workers_hint."""
    naps = _naps(monkeypatch)
    _patch(monkeypatch, _get(_Resp(rows=[], status=500),
                             _Resp(rows=[], status=500),
                             _Resp(rows=[_row('x.one.shop')]),
                             _Resp(rows=[_row('y.two.shop')])))
    res = osint_ct_names(['one.shop', 'two.shop'], attempts=3, retries_wait=6.0,
                         workers_hint=1.5)
    # первый корень: три попытки — паузы 6 и 12; затем пауза 1.5 между корнями
    assert naps == [6.0, 12.0, 1.5]
    assert res['names'] == ['x.one.shop', 'y.two.shop']


def test_transient_failure_then_success_clears_error(monkeypatch):
    """Первая попытка — пустой JSON (это ещё не успех), вторая — данные: ошибки нет."""
    _naps(monkeypatch)
    _patch(monkeypatch, _get(_Resp(rows=[], status=200), _Resp(rows=[_row('a.one.shop')])))
    res = osint_ct_names('one.shop')
    assert res['roots']['one.shop']['error'] == ''
    assert res['roots']['one.shop']['names'] == ['a.one.shop']


# ————— подставные —————


def _row(*names):
    return {'name_value': '\n'.join(names)}


class _Resp:
    def __init__(self, rows=None, status=200):
        self._rows, self.status_code = rows, status

    def json(self):
        if self._rows is None:
            raise ValueError('не JSON')
        return self._rows


def _get(*replies):
    """Очередь ответов (или одна функция-маршрут); вызовы пишутся в `.calls`."""
    calls, seq = [], list(replies)

    def fake(url, params=None, timeout=None, follow_redirects=False, **_):
        calls.append({'url': url, 'params': params or {}})
        item = seq.pop(0) if not callable(seq[0]) else seq[0](url, params)
        if isinstance(item, Exception):
            raise item
        return item

    fake.calls = calls
    return fake


def _patch(monkeypatch, get):
    monkeypatch.setattr(ct.httpx, 'get', get)


def _naps(monkeypatch):
    sleeps = []
    monkeypatch.setattr(ct.time, 'sleep', lambda s: sleeps.append(s))
    return sleeps
