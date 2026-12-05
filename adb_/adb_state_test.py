"""Тесты `adb_state`: отпечаток экрана, ожидание покоя и разбор изменений — офлайн.

Устройство не дёргается: карта экрана и приложение на переднем плане подставные
(карта — в настоящем формате `adb_ui_text`, чтобы разбор надписей проверялся на нём),
файл замера живёт в `tmp_path`, время идут подставные часы. Проверяется то, ради чего
модуль существует: чем отличается «не шелохнулся» от «сдвинулось», и когда замер
имеет право называть экран замершим.
"""
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import adb_.adb_state as state_mod
from adb_.adb_state import (ADB_STATE_SETTLE_STEP, ADB_STATE_SETTLE_TIMEOUT, adb_state_diff,
                            adb_state_diff_text, adb_state_last, adb_state_read, adb_state_save,
                            adb_state_settle)

REPO = Path(__file__).resolve().parents[1]
APP = {'package': 'ua.gov.diia.app', 'activity': '.MainActivity'}


# ————— замер экрана —————

def test_adb_state_read_labels_are_without_coordinates(monkeypatch):
    """Надписи карты очищаются от координат: сдвиг экрана виден отдельно, а не в каждой строке."""
    _fake_screen(monkeypatch, [_map('Профиль', 'Настройки')])
    state = adb_state_read(serial='S1')
    assert state['labels'] == ['Профиль нажать', 'Настройки нажать']
    assert state['package'] == 'ua.gov.diia.app' and state['activity'] == '.MainActivity'
    assert state['settled'] is True


def test_adb_state_read_header_line_is_not_a_label(monkeypatch):
    """Первая строка карты — приложение, в надписи оно лишнее: иначе состав экрана навран."""
    _fake_screen(monkeypatch, [_map('Профиль')])
    assert 'MainActivity' not in ' '.join(adb_state_read()['labels'])


def test_adb_state_read_of_empty_screen_is_a_state(monkeypatch):
    """Экран без надписей (Canvas, WebView) — состояние есть, просто оно пустое."""
    _fake_screen(monkeypatch, [''])
    state = adb_state_read()
    assert state['map'] == '' and state['labels'] == [] and state['fingerprint']


def test_adb_state_read_fingerprint_follows_the_app(monkeypatch):
    """Карта одинакова у двух пустых экранов разных программ — отпечаток обязан различать их."""
    _fake_screen(monkeypatch, [''], app={'package': 'com.a', 'activity': '.A'})
    first = adb_state_read()['fingerprint']
    _fake_screen(monkeypatch, [''], app={'package': 'com.b', 'activity': '.B'})
    second = adb_state_read()['fingerprint']
    assert first != second and len(first) == 12


def test_adb_state_read_fingerprint_moves_with_every_coordinate(monkeypatch):
    """Те же надписи в других точках — другой отпечаток: прокрутка не назовётся покоем."""
    _fake_screen(monkeypatch, [_map('Профиль', coords=[(540, 400)])])
    here = adb_state_read()['fingerprint']
    _fake_screen(monkeypatch, [_map('Профиль', coords=[(540, 900)])])
    assert adb_state_read()['fingerprint'] != here


def test_adb_state_read_passes_dump_failure_through(monkeypatch):
    """Дамп сорвался (анимация, защищённое окно) — наружу уходит причина, а не пустой замер."""
    monkeypatch.setattr(state_mod, 'adb_ui_nodes', _raise_dump)
    with pytest.raises(RuntimeError, match='окно не отдаёт дамп'):
        adb_state_read()


# ————— ожидание покоя —————

def test_adb_state_settle_needs_two_identical_measurements(monkeypatch):
    """Покой — два замера с одним отпечатком: один ничего не значит, экран мог анимироваться."""
    _fake_screen(monkeypatch, [_map('Профиль'), _map('Профиль')])
    clock = _clock(monkeypatch)
    state = adb_state_settle()
    assert state['settled'] is True and clock.slept == [ADB_STATE_SETTLE_STEP]


def test_adb_state_settle_waits_out_the_animation(monkeypatch):
    """Пока экран перерисовывается, замер не покой: ждут столько шагов, сколько нужно."""
    _fake_screen(monkeypatch, [_map('Профиль'), _map('Профиль', 'Поиск'), _map('Профиль', 'Поиск')])
    clock = _clock(monkeypatch)
    assert adb_state_settle(timeout=30)['settled'] is True
    assert clock.slept == [ADB_STATE_SETTLE_STEP] * 2


def test_adb_state_settle_reports_moving_screen_without_lying(monkeypatch):
    """Экран не замер (видео, индикатор) — `settled: False`, а не ошибка: снято на ходу."""
    _fake_screen(monkeypatch, [_map('Кадр', coords=[(540, y)]) for y in range(400, 2800, 100)])
    clock = _clock(monkeypatch)
    state = adb_state_settle()
    assert state['settled'] is False
    waited = clock.now - 1_000.0
    assert ADB_STATE_SETTLE_TIMEOUT <= waited < ADB_STATE_SETTLE_TIMEOUT + ADB_STATE_SETTLE_STEP


def test_adb_state_settle_ignores_dumps_lost_on_animation(monkeypatch):
    """Дамп посреди анимации — «ещё не замер», а не провал: покой считается после него."""
    _fake_screen(monkeypatch, [_map('Профиль'), _map('Профиль')])
    monkeypatch.setattr(state_mod, 'adb_ui_nodes', _first_dump_fails())
    _clock(monkeypatch)
    assert adb_state_settle()['settled'] is True


def test_adb_state_settle_without_a_single_dump_says_so(monkeypatch):
    """Ни один замер не удался — это ошибка, «пустой экран» тут неотличим от слепоты."""
    monkeypatch.setattr(state_mod, 'adb_ui_nodes', _raise_dump)
    _clock(monkeypatch)
    with pytest.raises(RuntimeError, match='не дался замеру'):
        adb_state_settle()


# ————— сравнение двух замеров —————

def _state(map_text: str, app: dict = APP) -> dict:
    """Замер как его вернул бы `adb_state_read`: отпечаток считается по-настоящему."""
    state = {'time': 0.0, 'package': app['package'], 'activity': app['activity'],
             'map': map_text, 'labels': [state_mod._line_label(line)
                                         for line in map_text.splitlines()[1:]], 'settled': True}
    state['fingerprint'] = state_mod._fingerprint(state)
    return state


def test_adb_state_diff_calls_unchanged_screen_a_miss(monkeypatch):
    """Отпечатки равны — экран не шелохнулся: так выглядит промах мимо кнопки."""
    before = _state(_map('Профиль', 'Настройки'))
    diff = adb_state_diff(before, before)
    assert diff['same'] is True and diff['moved'] is False
    assert 'не изменился' in adb_state_diff_text(diff)


def test_adb_state_diff_names_what_appeared_and_gone(monkeypatch):
    """Что появилось и что исчезло — по надписям, а не по ощущению «что-то поменялось»."""
    diff = adb_state_diff(_state(_map('Профиль', 'Настройки')), _state(_map('Профиль', 'Поиск')))
    assert diff['appeared'] == ['Поиск нажать'] and diff['gone'] == ['Настройки нажать']
    assert adb_state_diff_text(diff).splitlines() == \
        ['появилось: Поиск нажать', 'исчезло: Настройки нажать']


def test_adb_state_diff_calls_same_labels_new_places_a_shift(monkeypatch):
    """Надписи те же, координаты другие — содержимое сдвинулось: так выглядит конец списка."""
    diff = adb_state_diff(_state(_map('Профиль', 'Настройки', coords=[(540, 400), (540, 700)])),
                         _state(_map('Профиль', 'Настройки', coords=[(540, 900), (540, 1200)])))
    assert diff['moved'] is True and not diff['appeared'] and not diff['gone']
    assert 'сдвинулось' in adb_state_diff_text(diff)


def test_adb_state_diff_sees_the_app_change(monkeypatch):
    """Сменилось приложение — это отдельный факт, а не «появилось/исчезло»."""
    diff = adb_state_diff(_state(_map('Профиль')), _state(_map('Профиль'), {'package': 'com.bank',
                                                                            'activity': '.Home'}))
    assert diff['app_changed'] is True
    assert diff['from'] == 'ua.gov.diia.app/.MainActivity'
    assert adb_state_diff_text(diff).startswith(
        'приложение: ua.gov.diia.app/.MainActivity → com.bank/.Home')


def test_adb_state_diff_counts_repeated_labels_as_items(monkeypatch):
    """Одинаковых строк две, а стала одна — это исчезновение: как множество считать нельзя."""
    diff = adb_state_diff(_state(_map('Пункт', 'Пункт')), _state(_map('Пункт')))
    assert diff['gone'] == ['Пункт нажать'] and diff['appeared'] == []


@pytest.mark.parametrize('before, expected', [
    ({}, False),          # сравнивать не с чем — ничего не «изменилось»
    (None, False),
])
def test_adb_state_diff_without_previous_measurement(before, expected):
    """Первый замер в сессии: `same` и `moved` не выдумываются, текст сравнения пуст."""
    diff = adb_state_diff(before, _state(_map('Профиль')))
    assert diff['same'] is expected and diff['moved'] is expected
    assert diff['appeared'] == ['Профиль нажать'], 'всё новое — это «появилось», а не «изменилось»'
    assert adb_state_diff_text(adb_state_diff(before, _state(''))) == ''


def test_adb_state_app_of_off_screen_is_empty(monkeypatch):
    """Фокуса нет (экран погашен, замок) — приложение пустой строкой, а не `/`."""
    assert state_mod._app_of({'package': '', 'activity': ''}) == ''
    assert state_mod._app_of({}) == ''


# ————— память между процессами —————

def test_adb_state_remembers_measurement_between_processes(monkeypatch, tmp_path):
    """Каждая команда оболочки — свой процесс: замер передаётся дальше только через файл."""
    _tempdir(monkeypatch, tmp_path)
    state = _state(_map('Профиль'))
    saved = adb_state_save(state, serial='emulator-5554')
    assert saved == str(tmp_path / 'adb_state_emulator-5554.json')
    assert adb_state_last(serial='emulator-5554') == state


def test_adb_state_files_of_two_devices_do_not_collide(monkeypatch, tmp_path):
    """У каждого устройства свой файл: иначе замер одного сравнивается с чужим экраном."""
    _tempdir(monkeypatch, tmp_path)
    adb_state_save(_state(_map('Профиль')), serial='AAA')
    assert adb_state_last(serial='BBB') == {}


@pytest.mark.parametrize('serial, name', [
    ('', 'default'),
    ('emulator-5554\t-x', 'emulator-5554_-x'),     # табуляция в имя файла не пролезает
    ('10.0.0.1:5555', '10.0.0.1_5555'),
])
def test_adb_state_filename_survives_any_serial(serial, name, monkeypatch, tmp_path):
    """Сериал попадает в имя файла очищенным: произвольный адрес не создаёт файл не там."""
    _tempdir(monkeypatch, tmp_path)
    assert Path(adb_state_save(_state(_map()), serial=serial)).name == f'adb_state_{name}.json'


def test_adb_state_last_of_broken_file_is_no_measurement(monkeypatch, tmp_path):
    """Файл замера испорчен или его нет — пустой словарь: первый замер, а не падение."""
    _tempdir(monkeypatch, tmp_path)
    (tmp_path / 'adb_state_default.json').write_text('{обрывок', encoding='utf-8')
    assert adb_state_last() == {}


# ————— CLI —————

def test_adb_state_cli_last_without_measurements_says_so(tmp_path):
    """Первый запуск — «замеров ещё не было» и код 0, сравнения не выдумывается."""
    proc = subprocess.run([sys.executable, '-m', 'adb_.adb_state', 'last'], cwd=str(REPO),
                          env={'PYTHONPATH': str(REPO), 'TMPDIR': str(tmp_path)},
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0 and 'замеров ещё не было' in proc.stdout


# ————— подставные —————


class _Clock:
    """Часы теста: `sleep` передвигает стрелку и записывается — по нему видно число шагов."""

    def __init__(self):
        self.now = 1_000.0
        self.slept: list = []

    def monotonic(self):
        return self.now

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.slept.append(seconds)
        self.now += seconds


def _clock(monkeypatch) -> _Clock:
    clock = _Clock()
    monkeypatch.setattr(state_mod, 'time', clock)
    return clock


def _tempdir(monkeypatch, tmp_path):
    """`tempfile.gettempdir()` — в `tmp_path`: `gettempdir` кэшируется на весь процесс."""
    monkeypatch.setattr(state_mod, 'tempfile', SimpleNamespace(gettempdir=lambda: str(tmp_path)))


def _map(*labels, coords=(), app='ua.gov.diia.app/.MainActivity') -> str:
    """Карта экрана в формате `adb_ui_text`: первой строкой приложение, дальше цели."""
    lines = [app]
    for i, label in enumerate(labels):
        x, y = coords[i] if i < len(coords) else (540, 400 + 100 * i)
        lines.append('[{:>4},{:>4}] {:<40} {}'.format(x, y, label, 'нажать'))
    return '\n'.join(lines)


def _fake_screen(monkeypatch, maps: list, app: dict = None) -> None:
    """Экран по списку карт: каждый замер берёт следующую, последняя повторяется."""
    picked: list = []

    def text(serial='', nodes=None):
        value = maps[min(len(picked), len(maps) - 1)]
        picked.append(1)
        return value

    monkeypatch.setattr(state_mod, 'adb_ui_text', text)
    monkeypatch.setattr(state_mod, 'adb_ui_nodes', lambda serial='', **kwargs: [{}])
    monkeypatch.setattr(state_mod, 'adb_app_current', lambda serial='', **kwargs: dict(app or APP))


def _raise_dump(serial='', **kwargs):
    raise RuntimeError('окно не отдаёт дамп')


def _first_dump_fails():
    """Первый дамп срывается на анимации, дальше — порядок."""
    attempts = []

    def nodes(serial='', **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError('дамп пустой — экран анимируется')
        return [{}]

    return nodes
