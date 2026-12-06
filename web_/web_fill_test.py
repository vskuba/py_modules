"""Тесты наполнения витрины `web_fill`: ключи позиций, digest, движения — офлайн.

MySQL подменён kukl-транзакцией (async CM с очередью ответов), журналы `logger`
глушатся. Сравниваются решения: что считается новым/сдвигом/уходом, как
нормализуется ключ, почему digest не зависит от порядка выдачи.
"""
import asyncio
from datetime import date, datetime

import pytest

from web_ import web_fill


class _DB:
    """Кукла БД: execute кладёт запрос, fetchall/fetchone отдают scripted-строки."""

    def __init__(self, results):
        self.results = list(results)
        self.executed, self.many = [], []
        self._res = None

    async def execute(self, sql, params=()):
        self.executed.append((sql, params))
        self._res = self.results.pop(0) if self.results else None

    async def executemany(self, sql, rows):
        self.many.append((sql, list(rows)))

    async def fetchall(self):
        return self._res

    async def fetchone(self):
        return self._res

    def log_row(self):
        """Параметры последней вставки в web_fill_log."""
        for sql, params in reversed(self.executed):
            if 'INSERT INTO `web_fill_log`' in sql:
                return params
        raise AssertionError('лог не писан')


class _Ctx:
    def __init__(self, db):
        self.db = db

    async def __aenter__(self):
        return self.db

    async def __aexit__(self, *a):
        return False


def _patch(monkeypatch, db):
    monkeypatch.setattr(web_fill, 'mysql_get_db_async', lambda: _Ctx(db))
    monkeypatch.setattr(web_fill, 'logger_info', lambda *a, **kw: None)
    return db


# ————— ключ позиции —————

def test_item_id_normalizes_url_but_keeps_plain_id():
    """Ключ: схема/www/регистр/слэш/query — в мусор; чистый id — не трогать."""
    assert web_fill.web_fill_item_id('https://WWW.Shop.com/a/b/?utm=x#f') == 'shop.com/a/b'
    assert web_fill.web_fill_item_id('shop.com/a/b/') == 'shop.com/a/b'
    assert web_fill.web_fill_item_id('SKU-000123') == 'SKU-000123'


# ————— note: движения —————

def test_note_rejects_empty_name_and_faceless_item(monkeypatch):
    """Пустой name — не под чем кладти; позиция без url/id — тот же отказ."""
    _patch(monkeypatch, _DB([]))
    with pytest.raises(ValueError, match='пустой name'):
        asyncio.run(web_fill.web_fill_note('', [('x', None, None)]))
    with pytest.raises(ValueError, match='ни url, ни id'):
        asyncio.run(web_fill.web_fill_note('shop', [('   ', None, None)]))


def test_note_first_snapshot_counts_all_as_new(monkeypatch):
    """Памяти нет — весь срез новый; строка лога с digest на месте."""
    db = _patch(monkeypatch, _DB([[]]))
    res = asyncio.run(web_fill.web_fill_note('shop', [('a', 10, 1), ('b', 20, 0)],
                                            when=datetime(2026, 1, 10, 12)))
    assert res['n'] == 2 and res['new'] == 2 and res['changed'] == 0 and res['gone'] == 0
    assert db.log_row()[7] == res['digest']


def test_note_price_cents_kills_float_noise(monkeypatch):
    """1999.9999999 и 2000.0000001 — одна цена: сравнение в целых сотых."""
    mem = [{'item_id': 'a', 'price': 200000, 'in_stock': 1, 'first_seen': date(2026, 1, 1)}]
    db = _patch(monkeypatch, _DB([mem]))
    res = asyncio.run(web_fill.web_fill_note('shop', [('a', 1999.9999999, True)],
                                            when=datetime(2026, 1, 10)))
    assert res['changed'] == 0
    # а настоящий сдвиг цены — замечен
    db2 = _patch(monkeypatch, _DB([mem]))
    res = asyncio.run(web_fill.web_fill_note('shop', [('a', 2000.01, True)],
                                            when=datetime(2026, 1, 10)))
    assert res['changed'] == 1


def test_note_gone_only_for_whole_and_not_future(monkeypatch):
    """«Ушли»: только полный срез и только те, кого впервые видели не в будущем."""
    mem = [{'item_id': 'x', 'price': 1, 'in_stock': 1, 'first_seen': date(2026, 1, 1)},
           {'item_id': 'y', 'price': 1, 'in_stock': 1, 'first_seen': date(2026, 2, 1)}]
    _patch(monkeypatch, _DB([mem]))
    res = asyncio.run(web_fill.web_fill_note('shop', [], when=datetime(2026, 1, 10)))
    assert res['gone'] == 1           # y увидят позже — это не потеря
    _patch(monkeypatch, _DB([mem]))
    res = asyncio.run(web_fill.web_fill_note('shop', [], whole=False,
                                            when=datetime(2026, 1, 10)))
    assert res['gone'] == 0           # частичный срез потерь не считает


def test_note_dict_items_and_explicit_ids_skip_url_normalization(monkeypatch):
    """id задан вручную — не нормализуется; url без id — проходит через ключ."""
    db = _patch(monkeypatch, _DB([]))
    asyncio.run(web_fill.web_fill_note('shop', [
        {'id': 'a/b?c', 'price': 1},
        {'url': 'https://Shop.com/p/1?utm=9', 'price': 2, 'in_stock': None}],
        when=datetime(2026, 1, 10)))
    keys = {row[1] for row in db.many[0][1]}
    assert keys == {'a/b?c', 'shop.com/p/1'}


def test_digest_ignores_order_but_feels_price_move(monkeypatch):
    """digest: порядок выдачи не важен, сдвиг цены или наличия — другой след."""
    _patch(monkeypatch, _DB([]))
    when = datetime(2026, 1, 10)
    r1 = asyncio.run(web_fill.web_fill_note('s', [('b', 2, 1), ('a', 1, 0)], when=when))
    r2 = asyncio.run(web_fill.web_fill_note('s', [('a', 1, 0), ('b', 2, 1)], when=when))
    r3 = asyncio.run(web_fill.web_fill_note('s', [('a', 1, 1), ('b', 2, 1)], when=when))
    assert r1['digest'] == r2['digest'] != r3['digest']


# ————— report: приговор —————

def test_report_empty_when_no_slices(monkeypatch):
    """Ни одного среза за окно — статус empty, каталог виден."""
    db = _patch(monkeypatch, _DB([{'n': 40, 'new_day': 2}, {'n': 0}]))
    res = asyncio.run(web_fill.web_fill_report('s'))
    assert res['status'] == 'empty' and res['n_items'] == 40 and res['new_day'] == 2


def test_report_recent_move_is_live_whole_days_only(monkeypatch):
    """Сдвиг 10 минут назад — live, since_move 0 (не −1 от .days на отрицательном остатке)."""
    recent = datetime.now()
    db = _patch(monkeypatch, _DB(
        [{'n': 5, 'new_day': 0},
         {'n': 3, 'first_at': recent, 'last_at': recent, 'new': 1,
          'changed': 2, 'gone': 0, 'moved_at': recent}]))
    res = asyncio.run(web_fill.web_fill_report('s'))
    assert res['status'] == 'live' and res['since_move'] == 0
    assert res['changed'] == 2 and res['notes'] == 3


def test_report_long_silence_is_frozen(monkeypatch):
    """Движение 20 дней назад — склад заморожен; без движения вовсе — тоже frozen."""
    old = datetime.now()
    for moved, want in ((None, 'frozen'), (old, 'live')):
        db = _patch(monkeypatch, _DB(
            [{'n': 1, 'new_day': 0},
             {'n': 1, 'first_at': old, 'last_at': old, 'new': 0,
              'changed': 0, 'gone': 0, 'moved_at': None if moved is None
              else moved}]))
        res = asyncio.run(web_fill.web_fill_report('s'))
        assert res['status'] == want, moved
    db = _patch(monkeypatch, _DB(
        [{'n': 1, 'new_day': 0},
         {'n': 1, 'first_at': old, 'last_at': old, 'new': 0, 'changed': 0,
          'gone': 0, 'moved_at': None}]))
    assert asyncio.run(web_fill.web_fill_report('s'))['since_move'] is None


def test_report_frozen_by_threshold(monkeypatch):
    """20 суток тишины — за порогом WEB_FILL_FROZEN_DAYS: статус frozen, дни посчитаны."""
    from datetime import timedelta
    moved_at = datetime.now() - timedelta(days=20)
    db = _patch(monkeypatch, _DB(
        [{'n': 1, 'new_day': 0},
         {'n': 1, 'first_at': moved_at, 'last_at': moved_at, 'new': 0,
          'changed': 1, 'gone': 0, 'moved_at': moved_at}]))
    res = asyncio.run(web_fill.web_fill_report('s'))
    assert res['since_move'] == 20 and res['status'] == 'frozen'


# ————— days: подневка —————

def test_days_rows_cast_types_and_keep_order(monkeypatch):
    """Дни как есть из БД: None-суммы → 0, даты — строки, порядок не трогается."""
    db = _patch(monkeypatch, _DB([[
        {'day': date(2026, 1, 9), 'notes': 2, 'views': 10, 'new': 1,
         'changed': None, 'gone': None},
        {'day': date(2026, 1, 8), 'notes': 1, 'views': None, 'new': None,
         'changed': 3, 'gone': 4}]]))
    res = asyncio.run(web_fill.web_fill_days('s'))
    assert res['rows'][0] == {'day': '2026-01-09', 'notes': 2, 'views': 10,
                              'new': 1, 'changed': 0, 'gone': 0}
    assert res['rows'][1] == {'day': '2026-01-08', 'notes': 1, 'views': 0,
                              'new': 0, 'changed': 3, 'gone': 4}
