"""
Тесты заставы «жди живого субагента» (`claude_gate_dsh_alive`).

Ни живого `dsh-board`, ни сети, ни живых процессов, ни настоящего диска: метки, «входящие»
и занятые моторы приходят аргументами `claude_gate_dsh_alive_check`, а всё остальное
машинное — из песочницы `_sandbox`: свои корни заставы, `HOME`, `DSH_HOME` (файлы pid
ждунов и метки), `TMPDIR` и рабочий каталог. Фича `_hermetic` ставит песочницу под каждый
тест, а `test_nothing_real_is_read` следит, чтобы так и осталось.

⚠ Песочница держит и **рабочий каталог**: относительный `x.py` застава разрешает от `cwd`,
и без присмотра за ним вердикт зависел от того, откуда запущен `pytest`. Запущенная из
каталога ждуна под `/tmp` — а он и есть рабочий, когда сессия ждёт ответа, — застава
считала любой относительный путь файлом ответа и молчала (2026-12-11, 4 теста шумели
только при живом `dsh-board wait`). Живьём `dsh_wait` читается в двух тестах, и только
через `DSH_HOME` песочницы.
"""
import builtins
import contextlib
import io
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from claude_.hook.gate import claude_gate_dsh_alive
from claude_.hook.gate.claude_gate_dsh_alive import claude_gate_dsh_alive_check, claude_gate_dsh_alive_format
from dsh_.dsh_api import DshApiError
from dsh_.dsh_wait import dsh_wait_expect

CARD = 'a1b2c3d4-1111-2222-3333-444444444444'
OWNER = 'owner-session-0001'
WORKING = [{'session': CARD, 'title': 'разбор логов'}]
ANSWERED = [{'session': CARD, 'title': 'разбор логов', 'turns': 2, 'brief': 'готово'}]


def test_no_marks_passes():
    """Сессия никого не ждёт — застава молчит: правило только про ожидание ответа."""
    assert not _check(file_path='x.py', marks={})['block']


def test_working_card_denies_read():
    """Карточка занята — чтение кода отменено с готовым текстом про фонового ждуна."""
    verdict = _check(file_path='deepseek/hook/x.py', working=WORKING)

    assert verdict['block'] is True and verdict['mode'] == 'wait'

    said = claude_gate_dsh_alive_format(verdict)

    assert 'run_in_background' in said and 'dsh-board wait' in said and 'разбор логов' in said
    assert 'сторож' in said and 'перестанет работать' in said


def test_working_card_denies_bash_cat():
    """`cat` — по общему правилу чтение; живой субагент отменяет и его."""
    assert _check('Bash', command='cat x.py', working=WORKING)['block'] is True


def test_working_card_denies_every_call():
    """Отказа «один на серию» нет: чтение не запрещено, а отложено — помнит ответ, не застава."""
    for _ in range(3):
        assert _check(file_path='x.py', working=WORKING)['block'] is True


def test_read_answer_file_passes(tmp_path):
    """Ответ субагента из scratch-каталога ждун кладёт в свой корень — читать его можно."""
    assert not _check(file_path=str(_scratch(tmp_path) / 'dsh-wait-ab12cd34' / 'resp.md'),
                      working=WORKING)['block']


def test_grep_memory_passes(tmp_path):
    """Память и настройки Claude, метки DSH — свои файлы, не разведка кода."""
    home = _sandbox(tmp_path, None)['home']

    assert not _check('Grep', path=str(home / '.claude' / 'projects' / 'x.jsonl'), working=WORKING)['block']
    assert not _check(file_path=str(home / '.dsh' / 'dsh-board.expected.json'), working=WORKING)['block']


def test_glob_tmp_passes(tmp_path):
    """`Glob` по каталогу ответов — тоже свои файлы."""
    assert not _check('Glob', path=str(_scratch(tmp_path)), pattern='*.md', working=WORKING)['block']


def test_bash_dsh_board_passes():
    """Вызов `dsh-board` — делегирование, а не чтение: застава его не трогает вовсе."""
    assert not _check('Bash', command='dsh-board inbox', working=WORKING)['block']


def test_bash_answer_file_passes(tmp_path):
    """Bash-чтение, у которого все пути — в scratch ждуна, проходит."""
    assert not _check('Bash', command=f"grep -n итог {_scratch(tmp_path) / 'dsh-wait-ab12cd34' / 'resp.md'}",
                      working=WORKING)['block']


def test_bash_relative_file_denies(tmp_path):
    """Без путей команда читает из рабочего каталога; относительный файл вперемешку — тоже."""
    assert not _check('Bash', command=f"head -n 5 {_scratch(tmp_path) / 'a.md'}", working=WORKING)['block']
    assert _check('Bash', command=f"cat {_scratch(tmp_path) / 'a.md'} x.py", working=WORKING)['block'] is True


def test_relative_path_follows_working_dir(tmp_path, monkeypatch):
    """Относительный путь застава разрешает от рабочего каталога — в нём и есть «своё».

    Из каталога проекта `x.py` — код, из scratch-каталога ждуна (там и живёт сессия, пока
    ждёт ответа) — тот же `x.py` файл ответа. Половина песочницы, из-за которой шумели
    тесты, — именно этот `cwd`; вторая — свои корни (см. `_sandbox`).
    """
    box = _sandbox(tmp_path, monkeypatch)

    monkeypatch.chdir(box['code'])
    assert _check(file_path='x.py', working=WORKING)['block'] is True

    monkeypatch.chdir(box['scratch'])
    assert not _check(file_path='x.py', working=WORKING)['block']


def test_other_owner_passes(tmp_path, monkeypatch):
    """Метка чужой сессии — не наши ожидания: живьём, через метки в `DSH_HOME` = tmp_path."""
    monkeypatch.setenv('DSH_HOME', str(tmp_path))
    _expect_mark('chuzhaya-sessiya')
    verdict = claude_gate_dsh_alive_check(_data(file_path='x.py'), answered=[], working=WORKING)

    assert not verdict['block'] and 'не ждёт' in verdict['why']


def test_marks_read_from_sandbox_dsh_home(tmp_path, monkeypatch):
    """Метки этой сессии читаются живьём из `DSH_HOME` песочницы — застава блокирует чтение."""
    _sandbox(tmp_path, monkeypatch)
    _expect_mark(OWNER)

    verdict = claude_gate_dsh_alive_check(_data(file_path='x.py'), answered=[], working=WORKING)

    assert verdict['block'] is True and verdict['mode'] == 'wait'


def test_answer_ready_denies_to_take():
    """Ответ пришёл и не забран — отмена не «жди», а «забери его: dsh-board wait / collect / inbox»."""
    verdict = _check(file_path='x.py', answered=ANSWERED)

    assert verdict['block'] is True and verdict['mode'] == 'take'

    assert 'забери' in claude_gate_dsh_alive_format(verdict)


def test_dead_card_passes():
    """Ни ответа, ни признаков жизни: ни занятого мотора, ни running — действуй сама."""
    assert not _check(file_path='x.py', answered=[], working=[])['block']


def test_valve_passes(monkeypatch):
    """Клапан снимает заставу целиком, как и у заставы делегирования."""
    monkeypatch.setenv('CLAUDE_GATE_DSH_ALIVE_PASS', '1')

    assert not _check(file_path='x.py', working=WORKING)['block']


def test_main_denies_read(monkeypatch, capsys):
    """Хук оформляет отказ по договору `PreToolUse` и молчит кодом возврата."""
    monkeypatch.setattr(claude_gate_dsh_alive, 'dsh_wait_marks', lambda owner: _marks())
    monkeypatch.setattr(claude_gate_dsh_alive, 'dsh_wait_answered', lambda sessions, **kw: [])
    monkeypatch.setattr(claude_gate_dsh_alive, '_working', lambda keys: WORKING)
    monkeypatch.setattr(sys, 'stdin', _stdin(_data(file_path='x.py')))

    assert claude_gate_dsh_alive.main() == 0
    assert json.loads(capsys.readouterr().out)['hookSpecificOutput']['permissionDecision'] == 'deny'


def test_broken_internals_passes(monkeypatch, capsys):
    """Своя поломка пропускает вызов с заметкой в stderr: застава — не стена."""
    def boom(*args, **kwargs):
        raise RuntimeError('нет хоста')

    monkeypatch.setattr(claude_gate_dsh_alive, 'dsh_wait_marks', boom)
    monkeypatch.setattr(sys, 'stdin', _stdin(_data(file_path='x.py')))

    assert claude_gate_dsh_alive.main() == 0
    captured = capsys.readouterr()

    assert 'пропущен' in captured.err and not captured.out


def test_live_waiter_changes_no_verdict(tmp_path, monkeypatch):
    """Живой ждун по соседству вердикт не меняет: пидов и процессов застава не читает.

    Поддельный ждун — обычный `sleep` с файлами pid песочницы, общего ряда и покарточного
    (`dsh-board.waiter.<сессия>.pid` и `…<сессия>.<карточка>.pid`); губит тест только свой
    собственный процесс, чужих не касается.
    """
    box = _sandbox(tmp_path, monkeypatch)
    _expect_mark(OWNER)
    before = _verdicts() + _live_verdicts()
    waiter = _fake_waiter(box)

    try:
        assert _verdicts() + _live_verdicts() == before
    finally:
        waiter.terminate()
        waiter.wait(timeout=5)


def test_nothing_real_is_read(tmp_path, monkeypatch):
    """Ни один вызов заставы не трогает машину: путь вне песочницы, процесс, сокет — провал теста.

    Последний шаг — вызов с забытой инъекцией (`working`/`answered` не поданы): путь к
    живому хосту обязан подняться прямо на тесте — пинком файла секрета в песочнице либо
    блокировкой сокета, а не пропуститься молча.
    """
    _sandbox(tmp_path, monkeypatch)

    with _no_machine(str(tmp_path)):
        assert _verdicts() == _verdicts_expected()

        assert _live_verdicts() == [(False, '', 'эта сессия ответов не ждёт')] * 2, \
            'без меток в песочнице сессия никого не ждёт; живой `DSH_HOME` не прочитан'

        with pytest.raises((DshApiError, _Touched)):
            claude_gate_dsh_alive_check(_data(file_path='x.py'), marks=_marks())


# --- Приватные: ниже всех публичных (code_rules.md, §3) -----------------------

@pytest.fixture(autouse=True)
def _hermetic(tmp_path, monkeypatch):
    """Под каждый тест — песочница вместо машины; ни одного вердикта из живого окружения."""
    _sandbox(tmp_path, monkeypatch)


def _sandbox(tmp_path, monkeypatch) -> dict:
    """Песочница вместо машины: свои корни, `HOME`, `DSH_HOME`, `TMPDIR` и рабочий каталог.

    Args:
        tmp_path: каталог теста.
        monkeypatch: куда вернуть настройки обратно; нет — только собрать каталоги (фича
            `_hermetic` ставит их сама, тесту остаётся путь).

    Returns:
        dict: {'scratch', 'code', 'home', 'dsh'} — каталог ответов ждуна (как
        `/tmp/dsh-wait-<сессия>`), каталог кода (рабочий), дом и его `.dsh`.

    Свои корни заставы (`/tmp`, `~/.claude`, `~/.dsh`) переводятся внутрь песочницы: с
    настоящим `/tmp` любой относительный путь из-под него считался файлом ответа.
    """
    box = {'scratch': tmp_path / 'dsh-wait-00000000', 'code': tmp_path / 'repo',
           'home': tmp_path / 'home', 'dsh': tmp_path / 'home' / '.dsh'}
    for place in (box['scratch'], box['code'], box['home'] / '.claude', box['dsh']):
        place.mkdir(parents=True, exist_ok=True)

    if monkeypatch is not None:
        monkeypatch.setenv('HOME', str(box['home']))
        monkeypatch.setenv('DSH_HOME', str(box['dsh']))
        monkeypatch.setenv('TMPDIR', str(box['scratch']))
        monkeypatch.delenv('CLAUDE_GATE_DSH_ALIVE_PASS', raising=False)
        monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)
        monkeypatch.setattr(claude_gate_dsh_alive, 'CLAUDE_GATE_DSH_ALIVE_ROOTS',
                            (str(box['scratch']), '~/.claude', '~/.dsh'))
        monkeypatch.chdir(box['code'])

    return box


def _scratch(tmp_path) -> Path:
    """Каталог ответов ждуна внутри песочницы — то, чем в жизни служит `/tmp`."""
    return _sandbox(tmp_path, None)['scratch']


def _expect_mark(owner: str, card: str = CARD) -> None:
    """Метка «ждём ответ» в `DSH_HOME` песочницы — её застава читает живьём, без готовых данных."""
    dsh_wait_expect(card, owner)


def _verdicts() -> list:
    """Снимок решений на готовых метках; `age` карточек в него не входит — он тикает."""
    calls = [('Read', dict(file_path='x.py'), dict(working=WORKING)),
             ('Read', dict(file_path='deepseek/hook/x.py'), dict(working=WORKING)),
             ('Read', dict(file_path='x.py'), dict(answered=ANSWERED)),
             ('Read', dict(file_path='x.py'), dict(answered=[], working=[])),
             ('Bash', dict(command='cat x.py'), dict(working=WORKING)),
             ('Glob', dict(path='.', pattern='*.py'), dict(working=WORKING)),
             ('Grep', dict(pattern='it'), dict(working=WORKING))]

    return [_shot(_check(name, **state, **tool_input)) for name, tool_input, state in calls]


def _live_verdicts() -> list:
    """Те же решения, но метки читаются из `DSH_HOME`, а не поданы готовыми."""
    calls = [('Read', dict(file_path='x.py')), ('Bash', dict(command='cat x.py'))]

    return [_shot(claude_gate_dsh_alive_check(_data(name, **tool_input), answered=[], working=WORKING))
            for name, tool_input in calls]


def _shot(verdict: dict) -> tuple:
    """Вердикт без меняющихся от запуска полей: блок, режим и почему."""
    return (verdict['block'], verdict['mode'], verdict['why'])


def _verdicts_expected() -> list:
    """Что должен отвечать застава на вызовы `_verdicts` — независимый от машины эталон."""
    wait, dead = (True, 'wait', 'субагент работает, ответа ещё нет'), (False, '', 'карточки не работают — действуй сама')

    return [wait, wait, (True, 'take', 'ответ пришёл — его надо забрать'), dead, wait, wait, wait]


def _fake_waiter(box, owner: str = OWNER, card: str = CARD) -> subprocess.Popen:
    """Поддельный ждун: живой `sleep` и файлы pid общего ряда и покарточного рядом с ним."""
    waiter = subprocess.Popen(['sleep', '120'])

    for slot in ('', f'.{card}'):
        (box['dsh'] / f'dsh-board.waiter.{owner}{slot}.pid').write_text(f'{waiter.pid}\n', encoding='utf-8')

    return waiter


class _Touched(BaseException):
    """Застава тронула живую машину.

    Не `Exception`, а `BaseException`: `main` по договору глотает `Exception` и пропускает
    вызов, поэтому обычное исключение выглядело бы как «всё чисто», а не как провал теста.
    """


@contextlib.contextmanager
def _no_machine(inside: str):
    """На время блока любое прикосновение к живой машине — провал теста; снято сразу же.

    Пути проверяются на выход за песочницу — песочница при этом живёт и дышит, а процессы,
    сокеты и подпроцессы запрещены вовсе: застава их не зовёт, и появление здесь — значит,
    в тест вернулось живое состояние машины. Патч висит только пока идёт блок, чтобы не
    запутать сам `pytest`.
    """
    real_path, real_open, base = os.path.realpath, builtins.open, os.path.realpath(inside)

    def probe_path(path, *args, **kwargs):
        return outside(path, *args, **kwargs)

    def probe_open(file, *args, **kwargs):
        if isinstance(file, (str, bytes, os.PathLike)) and str(file)[:1] == '/':
            outside(file)

        return real_open(file, *args, **kwargs)

    def probe_stat(what):
        """Разведка файлом (`exists`, `isdir`, `stat`, …): песочницу меряет, живое — не смеет."""
        def probe(item, *args, **kwargs):
            if isinstance(item, (str, bytes, os.PathLike)):
                outside(item)

            return what(item, *args, **kwargs)

        return probe

    def probe_node(what):
        """То же для методов `Path`: путь живёт в самом объекте, а не в аргументе."""
        def probe(self, *args, **kwargs):
            outside(self)

            return what(self, *args, **kwargs)

        return probe

    def forbid(*args, **kwargs):
        raise _Touched('застава тронула живую машину, а должна — только песочницу')

    probes = [(os.path, 'realpath', probe_path), (os.path, 'exists', probe_stat(os.path.exists)),
              (os.path, 'isdir', probe_stat(os.path.isdir)), (os.path, 'isfile', probe_stat(os.path.isfile)),
              (os.path, 'getmtime', probe_stat(os.path.getmtime)), (os, 'stat', probe_stat(os.stat)),
              (os, 'lstat', probe_stat(os.lstat)), (pathlib.Path, 'exists', probe_node(pathlib.Path.exists)),
              (pathlib.Path, 'is_dir', probe_node(pathlib.Path.is_dir)),
              (pathlib.Path, 'is_file', probe_node(pathlib.Path.is_file)),
              (pathlib.Path, 'stat', probe_node(pathlib.Path.stat)), (builtins, 'open', probe_open),
              (os, 'kill', forbid), (os, 'scandir', forbid), (os, 'listdir', forbid),
              (socket, 'socket', forbid), (subprocess, 'Popen', forbid), (subprocess, 'run', forbid),
              (subprocess, 'call', forbid)]
    original = [(where, what, getattr(where, what)) for where, what, _ in probes]

    def outside(path, *args, **kwargs) -> str:
        """Канонический путь, а вне песочницы — `_Touched`.

        Свои пробы на время молчат: `realpath` сам зовёт `lstat`/`stat`, и без этого замирания
        проверка вызвала бы сама себя до дна стека.
        """
        for where, what, how in original:
            setattr(where, what, how)

        try:
            got = real_path(os.path.expanduser(str(path)), *args, **kwargs)
        finally:
            for where, what, how in probes:
                setattr(where, what, how)

        if got != base and not got.startswith(base + os.sep):
            raise _Touched(f'тест полез в живую машину: {got}')

        return got

    for where, what, how in probes:
        setattr(where, what, how)

    try:
        yield
    finally:
        for where, what, how in original:
            setattr(where, what, how)


def _marks(seconds: float = 300.0, owner: str = OWNER) -> dict:
    return {CARD: {'owner': owner, 'at': time.time() - seconds}}


def _data(name: str = 'Read', **tool_input) -> dict:
    return {'session_id': OWNER, 'tool_name': name, 'tool_input': tool_input}


def _check(name: str = 'Read', marks=None, answered=(), working=(), **tool_input) -> dict:
    return claude_gate_dsh_alive_check(_data(name, **tool_input), marks=_marks() if marks is None else marks,
                                       answered=list(answered), working=list(working))


def _stdin(data: dict):
    """Ввод хука как поток."""
    return io.StringIO(json.dumps(data, ensure_ascii=False))
