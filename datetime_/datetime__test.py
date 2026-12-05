"""`datetime__test`: разбор смещения, сдвиги меток и минуты суток — офлайн.

База не трогается: `setting_get` подменён двойником, а часы — фиксированной отметкой
через `datetime_utc_now`. Проверяется решение, а не мок: какие часы даёт строка
вида `'UTC+3'`, куда сдвигается метка и что бывает на мусоре и пустоте.
"""
import asyncio
import sys
from datetime import datetime, timedelta
from pathlib import Path

# pytest подсовывает в sys.path каталог этого файла, и `import datetime_` спотыкается
# о соседний `datetime_.py`; разворачиваем пути так же, как делают сами модули слоя.
_here = str(Path(__file__).resolve().parent)
sys.path[:] = [item for item in sys.path if item not in ('', '.', _here)]
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import datetime_.datetime_ as mod

# Фиксированные «сейчас»: пятница, 07:24 UTC.
BASE = datetime(2026, 5, 1, 7, 24)


def _frozen_clock(monkeypatch, moment=BASE):
    """Часы стоят: `datetime_utc_now` отдаёт фиксированный момент."""
    monkeypatch.setattr(mod, 'datetime_utc_now', lambda: moment)


def _setting(monkeypatch, value, box):
    """Настройка-подделка: отвечает `value` и запоминает, как её звали."""
    async def fake(key, default=None, user_id=None, node_id=None):
        box.append((key, default, user_id, node_id))
        return value
    monkeypatch.setattr(mod, 'setting_get', fake)


# ————— разбор смещения —————


def test_offset_hours_parses_signed_strings():
    """Строки вида '+3' / 'UTC-2' / '-2' дают часы с знаком."""
    assert mod.datetime_offset_hours('+3') == 3
    assert mod.datetime_offset_hours('3') == 3
    assert mod.datetime_offset_hours('-2') == -2
    assert mod.datetime_offset_hours('UTC+3') == 3
    assert mod.datetime_offset_hours('UTC-2') == -2
    assert mod.datetime_offset_hours('+0') == 0


def test_offset_hours_accepts_numbers():
    """Число принимается числом: 3 и -2 без строки."""
    assert mod.datetime_offset_hours(3) == 3
    assert mod.datetime_offset_hours(-2) == -2
    assert mod.datetime_offset_hours(0) == 0


def test_offset_hours_garbage_and_empty_are_zero():
    """Мусор, пустота и None — ноль, то есть UTC, а не исключение."""
    for junk in (None, '', '   ', 'garbage', 'UTC', '+', 'Europe/Kyiv'):
        assert mod.datetime_offset_hours(junk) == 0, junk


def test_offset_hours_ignores_sub_hour_part():
    """Смещение считается целыми часами: минуты из 'UTC+5:30' отбрасываются."""
    assert mod.datetime_offset_hours('UTC+5:30') == 5


# ————— часы —————


def test_utc_now_asks_the_clock_for_utc_and_returns_naive(monkeypatch):
    """`datetime_utc_now` берёт именно UTC и снимает отметку пояса."""
    calls = []

    class FakeDT:
        @staticmethod
        def now(tz):
            calls.append(tz)
            return datetime(2026, 5, 1, 7, 24, tzinfo=tz)

    monkeypatch.setattr(mod, 'datetime', FakeDT)

    got = mod.datetime_utc_now()
    assert calls == [mod.py_timezone.utc]
    assert got == datetime(2026, 5, 1, 7, 24)
    assert got.tzinfo is None


def test_offset_now_shifts_utc_now_by_parsed_hours(monkeypatch):
    """Текущее время сдвигается на разобранные часы, знак сохраняется."""
    _frozen_clock(monkeypatch)
    assert mod.datetime_offset_now('+3') == BASE + timedelta(hours=3)
    assert mod.datetime_offset_now('UTC-2') == BASE - timedelta(hours=2)


def test_offset_now_garbage_offset_stays_utc(monkeypatch):
    """Мусор в смещении — то же время, что UTC: сдвига нет."""
    _frozen_clock(monkeypatch)
    assert mod.datetime_offset_now('не пояс') == mod.datetime_utc_now()


# ————— минуты местных суток —————


def test_day_minutes_counts_local_clock(monkeypatch):
    """07:24 UTC при '+3' — это 10:24 местных, то есть 624-я минута."""
    _frozen_clock(monkeypatch)
    assert mod.datetime_day_minutes('+0') == 7 * 60 + 24
    assert mod.datetime_day_minutes('+3') == 10 * 60 + 24


def test_day_minutes_rolls_across_midnight(monkeypatch):
    """Перевал за полночь считается по местным часам, а не остатком от UTC."""
    _frozen_clock(monkeypatch)
    assert mod.datetime_day_minutes('-8') == 23 * 60 + 24    # вчера, 23:24
    assert mod.datetime_day_minutes('+17') == 24             # завтра, 00:24


def test_day_minutes_boundaries_midnight_and_last_minute(monkeypatch):
    """Границы дня: 0 в полночь, 1439 в 23:59."""
    _frozen_clock(monkeypatch, datetime(2026, 5, 1, 0, 0))
    assert mod.datetime_day_minutes('+0') == 0
    _frozen_clock(monkeypatch, datetime(2026, 5, 1, 23, 59))
    assert mod.datetime_day_minutes('+0') == 1439


def test_day_minutes_without_offset_is_utc(monkeypatch):
    """Пустое смещение — сутки по UTC."""
    _frozen_clock(monkeypatch)
    assert mod.datetime_day_minutes() == 7 * 60 + 24
    assert mod.datetime_day_minutes(None) == 7 * 60 + 24


# ————— сдвиг хранимой метки —————


def test_offset_apply_shifts_stored_utc_value():
    """Метка из базы сдвигается на часы настройки, в обе стороны."""
    assert mod.datetime_offset_apply(BASE, '+3') == BASE + timedelta(hours=3)
    assert mod.datetime_offset_apply(BASE, 'UTC-2') == BASE - timedelta(hours=2)
    assert mod.datetime_offset_apply(BASE, 1) == BASE + timedelta(hours=1)


def test_offset_apply_empty_value_stays_empty():
    """У пустой колонки нет времени — None проходит как есть, без «сейчас»."""
    assert mod.datetime_offset_apply(None, '+3') is None


def test_offset_apply_garbage_offset_leaves_value_intact():
    """Мусор в смещении не двигает метку: часы дают ноль."""
    assert mod.datetime_offset_apply(BASE, 'не пояс') == BASE


# ————— чтение настройки —————


def test_now_reads_timezone_setting_and_shifts_by_it(monkeypatch):
    """`datetime_now` зовёт настройку `timezone` с дефолтом '+0' и сдвигает UTC."""
    box = []
    _frozen_clock(monkeypatch)
    _setting(monkeypatch, '+3', box)

    got = asyncio.run(mod.datetime_now(user_id=7, node_id=2))

    assert got == BASE + timedelta(hours=3)
    assert box == [('timezone', '+0', 7, 2)]


def test_now_garbage_setting_falls_back_to_utc(monkeypatch):
    """В настройке мусор — время по UTC, а не падение."""
    _setting(monkeypatch, 'Europe/Kyiv', [])
    _frozen_clock(monkeypatch)

    assert asyncio.run(mod.datetime_now()) == BASE


def test_local_shifts_value_by_setting(monkeypatch):
    """`datetime_local` сдвигает метку на смещение из настройки."""
    _setting(monkeypatch, 'UTC-2', [])

    assert asyncio.run(mod.datetime_local(BASE)) == BASE - timedelta(hours=2)


def test_local_none_passes_through_without_fabricating_now(monkeypatch):
    """Пустая метка в `datetime_local` остаётся пустой — «сейчас» не подставляется."""
    _setting(monkeypatch, '+3', [])

    assert asyncio.run(mod.datetime_local(None)) is None
