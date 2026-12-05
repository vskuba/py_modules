"""Тесты `adb_input`: жесты по долям экрана, экранирование текста, ритуал пробуждения — офлайн.

Команды `adb shell input …` не выполняются: `adb_run` записывает аргументы, `adb_screen_size`
отдаёт фиксированный экран, `dumpsys` отвечает заранее написанным текстом, а время идут
подставные часы. Проверяется то, что решает исход проверки: куда пойдёт палец на чужом
экране, что уедет в оболочку и считается ли экран разбуженным.
"""
import subprocess
import sys
from pathlib import Path

import pytest

import adb_.adb_input as input_mod
from adb_.adb_input import (ADB_INPUT_EDGE, adb_input_key, adb_input_scroll, adb_input_stayon,
                            adb_input_tap, adb_input_tap_on, adb_input_text, adb_input_wake,
                            adb_input_wake_full)

REPO = Path(__file__).resolve().parents[1]

SCREEN = (1080, 2400)


# ————— нажатия и жесты —————

def test_adb_input_tap_sends_whole_pixels(monkeypatch):
    """Дробные координаты из `adb_ui` обрезаются до пикселей — `input tap` целые ждёт."""
    calls = _fake_run(monkeypatch)
    adb_input_tap(540.7, 1200.9, serial='S1')
    assert calls == [(('shell', 'input', 'tap', '540', '1200'), 'S1')]


def test_adb_input_tap_on_presses_found_element(monkeypatch):
    """Нажатие по надписи возвращает сам элемент — по нему видно, во что попали."""
    calls = _fake_run(monkeypatch)
    node = {'text': 'Далее', 'tap': (540, 2200), 'bounds': (400, 2150, 680, 2250)}
    seen = _fake_ui_wait(monkeypatch, node)
    assert adb_input_tap_on('Далее', serial='S9', exact=True) == node
    assert seen == [('Далее', 'S9', True)]
    assert calls[-1] == (('shell', 'input', 'tap', '540', '2200'), 'S9')


@pytest.mark.parametrize('direction, args', [
    # swipe идёт против движения содержимого: смотреть ниже — палец вверх
    ('down', ('540', '1800', '540', '600')),
    ('up', ('540', '600', '540', '1800')),
    ('right', ('810', '1200', '270', '1200')),
    ('left', ('270', '1200', '810', '1200')),
])
def test_adb_input_scroll_uses_screen_shares(direction, args, monkeypatch):
    """Прокрут считается от фактического размера экрана, а не от зашитых пикселей."""
    calls = _fake_run(monkeypatch)
    _fake_size(monkeypatch)
    adb_input_scroll(direction, serial='S1')
    assert calls == [(('shell', 'input', 'swipe', *args, '400'), 'S1')]


def test_adb_input_scroll_unknown_direction_lists_four(monkeypatch):
    """Направления ровно четыре — опечатка называется, а не крутит экран молча."""
    _fake_run(monkeypatch)
    _fake_size(monkeypatch)
    with pytest.raises(ValueError, match='sideways'):
        adb_input_scroll('sideways')


@pytest.mark.parametrize('size, part, sign, expected', [
    (2400, 0.5, 1, (1800, 600)),    # вниз: начать ниже середины, закончить выше
    (2400, 0.5, -1, (600, 1800)),   # вверх — зеркально
    (2400, 1.0, 1, (2160, 240)),    # весь экран — но с отступом от краёв
])
def test_adb_scroll_span_stays_inside_screen(size, part, sign, expected):
    """Жест целиком в пределах экрана с отступом `ADB_INPUT_EDGE`: край забирает система."""
    assert input_mod._scroll_span(size, part, sign) == expected
    low, high = int(size * ADB_INPUT_EDGE), int(size * (1 - ADB_INPUT_EDGE))
    assert all(low <= value <= high for value in expected)


def test_adb_key_code_accepts_short_names(monkeypatch):
    """`KEYCODE_` можно не писать, имя можно набрать с пробелом и в нижнем регистре."""
    calls = _fake_run(monkeypatch)
    for name, code in [('back', 'KEYCODE_BACK'), ('KEYCODE_HOME', 'KEYCODE_HOME'),
                       ('app switch', 'KEYCODE_APP_SWITCH'), (' menu ', 'KEYCODE_MENU'),
                       ('158', '158')]:
        adb_input_key(name, serial='S1')
    assert [args[-1] for args, _ in calls] == \
        ['KEYCODE_BACK', 'KEYCODE_HOME', 'KEYCODE_APP_SWITCH', 'KEYCODE_MENU', '158']


def test_adb_input_wake_uses_wakeup_not_power(monkeypatch):
    """Будить — `WAKEUP`: `POWER` на горящем экране его же и погасит."""
    calls = _fake_run(monkeypatch)
    adb_input_wake(serial='S1')
    assert calls == [(('shell', 'input', 'keyevent', 'KEYCODE_WAKEUP'), 'S1')]


def test_adb_input_stayon_returns_power_to_timer(monkeypatch):
    """`stayon` включается и выключается тем же вызовом: вечно горящий экран греется."""
    calls = _fake_run(monkeypatch)
    adb_input_stayon(True)
    adb_input_stayon(False)
    assert [args[-1] for args, _ in calls] == ['true', 'false']


# ————— ввод текста —————

@pytest.mark.parametrize('value, quoted', [
    ('hello', "'hello'"),
    ('a b', "'a b'"),                      # пробел живёт в одинарных кавычках
    ('$HOME/x', "'$HOME/x'"),              # `$` внутри одинарных не раскрывается
    ("it's", "'it'\\''s'"),                # кавычка внутри — склейка через экранированную
])
def test_adb_input_text_survives_device_shell(value, quoted, monkeypatch):
    """Аргументы склеиваются в `sh` на телефоне — текст доезжает целиком, без потерь."""
    calls = _fake_run(monkeypatch)
    adb_input_text(value)
    assert calls == [(('shell', 'input', 'text', quoted), '')]


def test_adb_input_text_refuses_non_ascii_and_names_it(monkeypatch):
    """Кириллица в `input text` — отказ с перечислением символов, а не мусор на экране."""
    calls = _fake_run(monkeypatch)
    with pytest.raises(RuntimeError, match='IME') as err:
        adb_input_text('пароль aбв')
    assert 'абв' in str(err.value) and 'п' in str(err.value)
    assert calls == []


def test_adb_input_text_dedupes_reported_symbols(monkeypatch):
    """Один и тот же символ в сообщении один раз: список — набор, а не текст целиком."""
    with pytest.raises(RuntimeError) as err:
        adb_input_text('ыыы')
    assert str(err.value).partition('(')[2].partition(')')[0] == 'ы'


# ————— фокус экрана —————

@pytest.mark.parametrize('focus, stuck', [
    ('', True),                                          # фокуса нет — трогать рано
    ('Window{1 u0 com.android.systemui.NotificationShade}', True),
    ('Window{2 u0 com.miui.screenreader/.AOD}', True),
    ('Window{3 u0 com.example/.MainActivity}', False),
])
def test_adb_stuck_focus_recognizes_stealer_windows(focus, stuck):
    """Шторка и AOD держат фокус, даже когда приложение уже на экране."""
    assert input_mod._stuck_focus(focus) is stuck


def test_adb_current_focus_reads_mcurrentfocus_only(monkeypatch):
    """Берётся `mCurrentFocus`, а не соседняя `mFocusedApp`: та враньём показывает приложение."""
    _fake_run(monkeypatch, answers={('shell', 'dumpsys', 'window'): """
      mCurrentFocus=Window{7f9e u0 com.android.systemui.NotificationShade}
      mFocusedApp=Window{1a2b u0 com.example/.MainActivity}"""})
    assert input_mod._current_focus('').endswith('NotificationShade}')


def test_adb_current_focus_without_line_is_empty(monkeypatch):
    """Строки нет — пустая строка, а не `None`: `_stuck_focus` ждёт строку."""
    _fake_run(monkeypatch, answers={('shell', 'dumpsys', 'window'): 'no windows'})
    assert input_mod._current_focus('') == ''


# ————— полный ритуал пробуждения —————

def test_adb_input_wake_full_on_awake_screen_presses_nothing(monkeypatch):
    """Экран уже горит — `POWER` не жмём вовсе: одним нажатием он бы и погас."""
    calls = _wake_screen(monkeypatch, awake=True, focus='Window{1 u0 com.example/.Main}')
    assert adb_input_wake_full(serial='S1') == {'awake': True,
                                                'focus': 'Window{1 u0 com.example/.Main}',
                                                'shade': False}
    assert ('shell', 'input', 'keyevent', 'KEYCODE_POWER') not in [args for args, _ in calls]


def test_adb_input_wake_full_powers_until_awake(monkeypatch):
    """AOD (`Dozing`) с одного сигнала не встаёт: жмём POWER, пока `mWakefulness` не Awake."""
    calls = _wake_screen(monkeypatch, awake_after=3, focus='Window{1 u0 com.example/.Main}')
    assert adb_input_wake_full(tries=5, serial='S1')['awake'] is True
    assert [args for args, _ in calls].count(('shell', 'input', 'keyevent', 'KEYCODE_POWER')) == 3


def test_adb_input_wake_full_gives_up_with_reason(monkeypatch):
    """За `tries` нажатий экран не встал — ошибка, а не работа по чёрному кадру дальше."""
    calls = _wake_screen(monkeypatch, awake_after=99)
    with pytest.raises(RuntimeError, match='не разбужен за 2'):
        adb_input_wake_full(tries=2)
    assert [args for args, _ in calls].count(('shell', 'input', 'keyevent', 'KEYCODE_POWER')) == 2


def test_adb_input_wake_full_order_of_actions(monkeypatch):
    """Порядок фиксирован: будить → stayon → свернуть шторку → снять keyguard → HOME."""
    calls = _wake_screen(monkeypatch, awake=True, focus='Window{1 u0 com.example/.Main}')
    adb_input_wake_full(serial='S1')
    kinds = [args for args, _ in calls if args[:2] != ('shell', 'dumpsys')]
    assert kinds == [('shell', 'svc', 'power', 'stayon', 'true'),
                     ('shell', 'cmd', 'statusbar', 'collapse'),
                     ('shell', 'wm', 'dismiss-keyguard'),
                     ('shell', 'input', 'keyevent', 'KEYCODE_HOME')]


def test_adb_input_wake_full_flags_skip_their_commands(monkeypatch):
    """`no-unlock`/`no-home`/`no-stayon` убирают ровно свои команды, остальное остаётся."""
    calls = _wake_screen(monkeypatch, awake=True, focus='Window{1 u0 com.example/.Main}')
    adb_input_wake_full(unlock=False, home=False, stayon=False)
    kinds = [args for args, _ in calls if args[:2] != ('shell', 'dumpsys')]
    assert kinds == [('shell', 'cmd', 'statusbar', 'collapse')]


def test_adb_input_wake_full_clears_stolen_focus_with_gesture(monkeypatch):
    """Шторка удержала фокус после collapse — повторяем жестом вверх, этим делает человек."""
    calls = _wake_screen(monkeypatch, awake=True, focus='NotificationShade',
                         then='com.example/.Main')
    report = adb_input_wake_full(serial='S1')
    assert report['shade'] is False, 'шторка открыта — читать экран рано'
    assert report['focus'] == 'com.example/.Main'
    assert ('shell', 'input', 'swipe', '540', '1920', '540', '720', '400') in \
        [args for args, _ in calls], 'AOD снимается свайпом вверх по нижней трети'


def test_adb_input_wake_full_reports_focus_that_stayed_stuck(monkeypatch):
    """Повтор не помог — `shade=True`: проверка читает причину, а не жмет вслепую."""
    shade = 'Window{9 u0 com.android.systemui.NotificationShade}'
    _wake_screen(monkeypatch, awake=True, focus=shade)
    assert adb_input_wake_full()['shade'] is True


# ————— CLI —————

def test_adb_input_cli_without_key_exits_with_arg_error():
    """`key` без имени — код 1 и «ошибка в аргументах», без стека и без обращения к adb."""
    proc = subprocess.run([sys.executable, '-m', 'adb_.adb_input', 'key'], cwd=str(REPO),
                          env={'PYTHONPATH': str(REPO)}, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and 'ошибка в аргументах' in proc.stderr


def test_adb_input_cli_refuses_non_ascii_text():
    """Отказ печатать не-ASCII доходит до оператора, adb не вызывается."""
    proc = subprocess.run([sys.executable, '-m', 'adb_.adb_input', 'text', 'привет'],
                          cwd=str(REPO), env={'PYTHONPATH': str(REPO)},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 1 and 'ошибка:' in proc.stderr and 'набрать нечем' in proc.stderr


# ————— подставные —————


class _Clock:
    """Часы теста: `sleep` передвигает стрелку, `monotonic` её показывает."""

    def __init__(self, start: float = 1_000.0):
        self.now = start

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _fake_run(monkeypatch, answers: dict | None = None) -> list:
    """Журнал adb-вызовов; ответы — по началу команды, остальное пустой вывод."""
    calls: list = []
    table = answers or {}

    def run(*args, serial: str = '', **kwargs):
        calls.append((args, serial))
        for prefix, value in table.items():
            if args[:len(prefix)] == prefix:
                return value() if callable(value) else value
        return ''

    monkeypatch.setattr(input_mod, 'adb_run', run)
    return calls


def _fake_size(monkeypatch, size=SCREEN):
    monkeypatch.setattr(input_mod, 'adb_screen_size', lambda serial='', **kwargs: size)


def _fake_ui_wait(monkeypatch, node: dict) -> list:
    seen: list = []

    def wait(query, serial='', timeout=0.0, exact=False):
        seen.append((query, serial, exact))
        return node

    monkeypatch.setattr(input_mod, 'adb_ui_wait', wait)
    return seen


def _wake_screen(monkeypatch, awake: bool = False, awake_after: int = 0,
                 focus: str = '', then: str = '') -> list:
    """Экран либо уже горит, либо встаёт после N нажатий POWER; фокус — по списку вызовов."""
    monkeypatch.setattr(input_mod, 'time', _Clock())
    _fake_size(monkeypatch)
    reads = []

    def power_state():
        # каждое обращение к `dumpsys power` — один круг цикла; после N кругов экран встаёт
        if awake or len(reads) > awake_after:
            return '  mWakefulness=Awake'
        return '  mWakefulness=Dozing'

    def answers():
        reads.append(1)
        return power_state()

    calls = _fake_run(monkeypatch, answers={('shell', 'dumpsys', 'power'): answers})
    focuses = [focus, then] if then else [focus]
    picked = []

    def settled(serial=''):
        value = focuses[min(len(picked), len(focuses) - 1)]
        picked.append(1)
        return value

    monkeypatch.setattr(input_mod, '_settled_focus', settled)
    return calls
