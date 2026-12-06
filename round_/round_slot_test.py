"""Тесты `round_slot`: отметка в общей памяти — ключ, срок, сомнение, release. Офлайн.

Redis подставлен таблицей `get`/`ttl` и списком вызовов `setex`/`delete`: живая
общая память тут не нужна, важны решения слоя — самогасимость отметки, сверка
срока с настройкой сегодня (`every`), «не пора» при недоступности, и что mark
никогда не роняет обход.
"""

# импорт `round_` спотыкается о соседний `round_.py`, когда pytest выставляет каталог
# в `sys.path`; разворачиваем пути так же, как делает `mysql_/mysql__test.py`.
import sys
from pathlib import Path

_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest

import round_.round_slot as mod


# ————— ключ —————


def test_key_substitutes_unit_only_where_marked():
    """Шаблон с `{id}` подставляется, ключ без метки остаётся как есть."""
    assert mod.round_slot_key('slot:site{id}', 7) == 'slot:site7'
    assert mod.round_slot_key('slot:site{id}', 'a-b') == 'slot:sitea-b'
    assert mod.round_slot_key('common:key', 7) == 'common:key'
    assert mod.round_slot_key('a{id}b{id}', 1) == 'a1b1'
    assert mod.round_slot_key('plain') == 'plain'


# ————— пора / не пора без срока —————


def test_no_mark_is_due(monkeypatch):
    """Отметки нет — `get` пуст, до `ttl` дело не доходит: пора на ближайшем тике."""
    fake = _wire(monkeypatch, gets={}, ttls={})

    assert mod.round_slot_due('slot:{id}', 7) is True
    assert fake.ttl_calls == []                   # первый вопрос — есть ли отметка


def test_mark_holds_without_every(monkeypatch):
    """Без `every` ответ старый — «есть отметка»: живёт ключ или нет."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': 30})

    assert mod.round_slot_due('slot:{id}', 7) is False


def test_due_reads_own_term_from_mark(monkeypatch):
    """Срок живёт значением отметки: пометили на 60, прошло 30 — при `every=60` не пора."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': 30})

    assert mod.round_slot_due('slot:{id}', 7, every=60) is False


def test_shortened_setting_takes_effect_immediately(monkeypatch):
    """Поправил 60 на 20 — если последний заход дальше 20 минут, круг идёт сразу."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': 30})   # прошло 30

    assert mod.round_slot_due('slot:{id}', 7, every=20) is True
    assert mod.round_slot_due('slot:{id}', 7, every=30) is True       # ровно в срок — пора
    assert mod.round_slot_due('slot:{id}', 7, every=45) is False


def test_extended_setting_delays_next_visit(monkeypatch):
    """Поправил 20 на 60: старая отметка доживает свой ttl и держит — темп новый с нового захода."""
    _wire(monkeypatch, gets={'slot:7': b'20'}, ttls={'slot:7': 15})   # ставили на 20, прошло 5

    assert mod.round_slot_due('slot:{id}', 7, every=60) is False      # старый ttl ещё жив
    _wire(monkeypatch, gets={}, ttls={})                              # ttl догас

    assert mod.round_slot_due('slot:{id}', 7, every=60) is True       # дальше — по новому сроку


# ————— крайние значения ttl —————


def test_race_between_get_and_ttl_is_due(monkeypatch):
    """Ключ погас между `get` и `ttl` (`-2`) — отвечаем «пора», а не осыпаемся на `None`."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': -2})

    assert mod.round_slot_due('slot:{id}', 7, every=60) is True


def test_mark_without_expiry_holds(monkeypatch):
    """`ttl=-1` (ключ без выдержки) — отметка есть, и она держит."""
    _wire(monkeypatch, gets={'slot:7': b'1'}, ttls={'slot:7': -1})

    assert mod.round_slot_due('slot:{id}', 7) is False
    assert mod.round_slot_due('slot:{id}', 7, every=60) is False


def test_legacy_unit_mark_holds_by_presence(monkeypatch):
    """Старая отметка `'1'` без срока: с `every` она не «зашедшая давно», а живая."""
    _wire(monkeypatch, gets={'slot:7': b'1'}, ttls={'slot:7': 1})

    assert mod.round_slot_due('slot:{id}', 7, every=60) is False


# ————— сомнение: память недоступна —————


def test_redis_down_answers_not_due_by_default(monkeypatch):
    """База молчит — по умолчанию «не пора»: лишний заход дороже пропущенного."""
    _wire(monkeypatch, fail='get')

    assert mod.round_slot_due('slot:{id}', 7) is False


def test_redis_down_unknown_true_is_due(monkeypatch):
    """Где цена перевёрнута, `unknown=True` решает сомнение в сторону захода."""
    _wire(monkeypatch, fail='get')

    assert mod.round_slot_due('slot:{id}', 7, unknown=True) is True


def test_setting_read_failure_also_decides_by_unknown(monkeypatch):
    """Сбой на втором вопросе (срок при заданном `every`) — та же пара решений."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': 30}, fail='ttl')

    assert mod.round_slot_due('slot:{id}', 7, every=60) is False
    assert mod.round_slot_due('slot:{id}', 7, every=60, unknown=True) is True


# ————— сколько ждать —————


def test_left_without_mark_is_zero(monkeypatch):
    """Нет ключа — ждать нечего, ноль (тот же ответ, что «пора»)."""
    _wire(monkeypatch, gets={}, ttls={})

    assert mod.round_slot_left('slot:{id}', 7) == 0


def test_left_honours_own_term_when_asked(monkeypatch):
    """С `every` остаток меряется от нового срока: отметка на 60, ttl 40, срок 30 — осталось 10."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': 40})

    assert mod.round_slot_left('slot:{id}', 7) == 40              # без довода — чистый ttl
    assert mod.round_slot_left('slot:{id}', 7, every=30) == 10
    assert mod.round_slot_left('slot:{id}', 7, every=15) == 0     # не отрицательный остаток


def test_left_without_expiry_is_zero(monkeypatch):
    """Ключ без выдержки: завести нельзя, но и время не возвращаем — ноль."""
    _wire(monkeypatch, gets={'slot:7': b'1'}, ttls={'slot:7': -1})

    assert mod.round_slot_left('slot:{id}', 7) == 0


def test_left_of_failed_ask_is_minus_one(monkeypatch):
    """Спросить не удалось — `-1`: не путать с нулём («иди сейчас»)."""
    _wire(monkeypatch, fail='ttl')

    assert mod.round_slot_left('slot:{id}', 7) == -1


def test_left_and_due_agree_under_every(monkeypatch):
    """Дверь и счётчик считают один срок: остаток нулевой — и на тике пора."""
    _wire(monkeypatch, gets={'slot:7': b'60'}, ttls={'slot:7': 5})

    assert mod.round_slot_left('slot:{id}', 7, every=60) == 5
    assert mod.round_slot_due('slot:{id}', 7, every=60) is False
    assert mod.round_slot_left('slot:{id}', 7, every=55) == 0
    assert mod.round_slot_due('slot:{id}', 7, every=55) is True


# ————— постановка и снятие —————


def test_mark_stores_term_as_value_and_ttl(monkeypatch):
    """Выдержка = срок, значение = тот же срок строкой: отметка знает, на сколько ставилась."""
    fake = _wire(monkeypatch, gets={}, ttls={})

    mod.round_slot_mark('slot:{id}', 7, 120, 'letters')

    assert fake.marks == [('slot:7', 120, '120')]


def test_mark_floor_is_one_second(monkeypatch):
    """Нулевой и отрицательный срок общая память не примет: нижняя граница — 1."""
    fake = _wire(monkeypatch, gets={}, ttls={})

    mod.round_slot_mark('slot:7', None, 0)
    mod.round_slot_mark('slot:8', None, -5)
    mod.round_slot_mark('slot:9', None, 12.9)

    assert [(k, t) for k, t, _ in fake.marks] == [('slot:7', 1), ('slot:8', 1), ('slot:9', 12)]


def test_mark_failure_is_logged_not_raised(monkeypatch):
    """Поставить не удалось — журнал и идём дальше: заход важнее отметки."""
    logs = []
    _wire(monkeypatch, fail='setex', logs=logs)

    mod.round_slot_mark('slot:{id}', 7, 60, 'letters')    # не летит

    assert logs and 'letters' in logs[0] and 'не поставилась' in logs[0]


def test_release_deletes_marked_key(monkeypatch):
    """Заход впустую — слот снимают по тому же шаблону ключа."""
    fake = _wire(monkeypatch, gets={}, ttls={})

    mod.round_slot_release('slot:{id}', 7, 'letters')

    assert fake.deleted == ['slot:7']


def test_release_failure_is_silent(monkeypatch):
    """Снять не удалось — молчим: отметка погаснет по сроку сама, обход не роняем."""
    logs = []
    _wire(monkeypatch, fail='delete', logs=logs)

    mod.round_slot_release('slot:{id}', 7, 'letters')    # не летит

    assert logs and 'не снялась' in logs[0]


# ————— подставные —————


class _Redis:
    """Redis-подделка: `get`/`ttl` по таблицам, `setex`/`delete` — в списки вызовов."""

    def __init__(self, gets=None, ttls=None, fail=None, logs=None):
        self.gets, self.ttls, self.fail = gets or {}, ttls or {}, fail
        self.marks, self.deleted, self.logs = [], [], logs
        self.ttl_calls = []

    def _boom(self, op):
        if self.fail == op:
            raise ConnectionError('redis down')

    def get(self, key):
        self._boom('get')
        return self.gets.get(key)

    def ttl(self, key):
        self.ttl_calls.append(key)
        self._boom('ttl')
        return self.ttls.get(key, -2)

    def setex(self, key, ttl, value):
        self._boom('setex')
        self.marks.append((key, ttl, value))

    def delete(self, *keys):
        self._boom('delete')
        self.deleted.extend(keys)


def _wire(monkeypatch, gets=None, ttls=None, fail=None, logs=None):
    fake = _Redis(gets, ttls, fail)
    sink = [] if logs is None else logs
    monkeypatch.setattr(mod, 'redis_conn_get', lambda: fake)
    monkeypatch.setattr(mod, 'logger_info', lambda msg, **kw: sink.append(msg))
    return fake
