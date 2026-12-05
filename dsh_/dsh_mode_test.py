"""Тесты режима оркестратора `dsh_mode`: разбор переключателя, файлы режима, жизнь внутри harness'а.

Дом — `tmp_path` (через `HOME`), процесс harness'а подменён: ни `~/.claude`, ни `/proc`
не трогаются. Проверяется решение — чей файл важнее, что делает мусор в файле и
признак «мы внутри субагента».
"""
import os

import pytest

from dsh_ import dsh_mode
from dsh_.dsh_mode import dsh_mode_get, dsh_mode_inside, dsh_mode_rule, dsh_mode_set, dsh_mode_switch


@pytest.fixture
def home(tmp_path, monkeypatch):
    """`~` — в tmp; признак harness'а (окружение и предок `dsh`) убран: тесты не внутри него."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv(dsh_mode.DSH_MODE_INSIDE_ENV, raising=False)
    monkeypatch.setattr(dsh_mode, '_ancestor_is_dsh', lambda limit=12: False)
    return tmp_path


# ————— сообщение-переключатель —————

def test_switch_recognizes_the_three_commands():
    """`/dsh high`, `dsh free`, `/DSH OFF` — переключатель; слэш и регистр не важны."""
    assert dsh_mode_switch('/dsh high') == 'high'
    assert dsh_mode_switch('dsh free') == 'free'
    assert dsh_mode_switch('/DSH OFF') == 'off'
    assert dsh_mode_switch('  /dsh off \n') == 'off'


def test_switch_rejects_everything_else():
    """Не переключатель — пусто: обычное сообщение не должно молча менять режим."""
    for prompt in ('', 'dsh', '/dsh', 'dsh turbo', '/dsh high now',
                   'проверь dsh high', 'x dsh off', 'dshhigh'):
        assert dsh_mode_switch(prompt) == '', prompt


# ————— правило режима —————

def test_rule_names_the_mode_and_unknown_falls_back_to_high():
    """У каждого режима своё правило; неизвестный режим — правило умолчания, а не падение."""
    rules = {mode: dsh_mode_rule(mode) for mode in dsh_mode.DSH_MODE_ALL}
    assert len(set(rules.values())) == 3
    assert 'HIGH' in rules['high'] and 'FREE' in rules['free'] and 'OFF' in rules['off']
    assert dsh_mode_rule('turbo') == rules['high']


# ————— файлы режима —————

def test_set_and_get_round_trip_for_a_session(home):
    """Режим сессии ложится в файл под `~/.cache/dsh-mode` и читается обратно."""
    path = dsh_mode_set('free', session='abc-123')
    assert path == os.path.join(str(home / '.cache/dsh-mode'), 'abc-123')
    assert dsh_mode_get(session='abc-123') == 'free'


def test_default_file_covers_sessions_without_their_own(home):
    """Нет файла сессии — действует общее умолчание; свой файл сессии его перекрывает."""
    dsh_mode_set('off', default=True)
    assert dsh_mode_get(session='other-1') == 'off'
    assert dsh_mode_get() == 'off'
    dsh_mode_set('free', session='abc')
    assert dsh_mode_get(session='abc') == 'free'
    assert dsh_mode_get(session='other-2') == 'off'


def test_no_files_at_all_gives_high(home):
    """Ни сессии, ни умолчания — `high`: режим по умолчанию живёт не в коде молча."""
    assert dsh_mode_get(session='abc') == 'high'


def test_junk_in_mode_file_is_not_a_mode(home):
    """Мусор в файле — не режим, чтитель откатывается к следующему источнику."""
    dsh_mode_set('high', default=True)
    session_path = dsh_mode_set('free', session='abc')
    with open(session_path, 'w', encoding='utf-8') as handle:
        handle.write('bogus\n')
    assert dsh_mode_get(session='abc') == 'high'
    # регистр и пробелы в файле не важны
    with open(session_path, 'w', encoding='utf-8') as handle:
        handle.write('  FREE  ')
    assert dsh_mode_get(session='abc') == 'free'


def test_set_validates_mode_and_target(home):
    """Режим вне списка — ValueError; без сессии и без `--default` — тоже ValueError."""
    with pytest.raises(ValueError):
        dsh_mode_set('turbo', session='abc')
    with pytest.raises(ValueError):
        dsh_mode_set('off')
    with pytest.raises(ValueError):
        dsh_mode_set('off', session='///')   # id без допустимых знаков
    assert not (home / '.cache').exists()   # ни одна отказная запись ничего не создала


def test_session_id_is_sanitized_into_the_file_name(home):
    """Символы вне `[A-Za-z0-9-]` из имени выкидываются: путь остаётся внутри каталога."""
    path = dsh_mode_set('off', session='../etc/pa!ss')
    assert path == os.path.join(str(home / '.cache/dsh-mode'), 'etcpass')
    assert dsh_mode_get(session='../etc/pa!ss') == 'off'


def test_set_leaves_no_temp_file(home):
    """Запись атомарная: после `set` в каталоге только файл режима."""
    dsh_mode_set('free', session='abc')
    assert [entry.name for entry in (home / '.cache/dsh-mode').iterdir()] == ['abc']


# ————— жизнь внутри harness'а —————

def test_inside_harness_mode_is_off_whatever_files_say(home):
    """Внутри агента harness'а режим всегда `off`: свой файл и умолчание не в счёт."""
    dsh_mode_set('high', default=True)
    dsh_mode_set('free', session='abc')
    assert dsh_mode_inside('continuous-77')
    assert dsh_mode_get('continuous-77') == 'off'
    assert dsh_mode_get('abc') == 'free'      # не карточка — обычный разбор файлов


def test_inside_by_environment_or_by_parent_process(home, monkeypatch):
    """Две остальные приметы: переменная `DSH_PERMISSION_MODE` и предок-процесс `dsh`."""
    monkeypatch.setenv(dsh_mode.DSH_MODE_INSIDE_ENV, 'danger-full-access')
    assert dsh_mode_inside('')
    assert dsh_mode_get('abc') == 'off'
    monkeypatch.delenv(dsh_mode.DSH_MODE_INSIDE_ENV)
    monkeypatch.setattr(dsh_mode, '_ancestor_is_dsh', lambda limit=12: True)
    assert dsh_mode_inside('claude-session')
