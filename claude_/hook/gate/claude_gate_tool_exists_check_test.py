"""
Тесты заставы «сперва посмотри, нет ли этого в общем слое» (`claude_gate_tool_exists_check`).

Память заставы везде указана — в `tmp_path`: настоящая `~/.cache/` в тестах не
трогается. Приметы (`tool_instead`) подставлены почти везде — иначе каждый тест
собирал бы опись слоя полтора секунды; один тест зовёт её по-настоящему, чтобы
проверить, что застава и правда стоит на приметах, а не на заглушке.
"""
import json
from pathlib import Path

import pytest

from claude_.hook.gate import claude_gate_tool_exists_check as gate
from claude_.hook.gate.claude_gate import CLAUDE_GATE_SEEN_FOR
from claude_.hook.gate.claude_gate_tool_exists_check import (claude_gate_tool_exists_check,
                                                             claude_gate_tool_exists_check_format)

NOW = 1_800_000_000.0

# Куда застава вправе писать: нейтральный путь вне слепых мест.
FILE = '/repo/app/send.py'

# Код с приметой браузера и без неё.
CODE_WITH_MARK = 'import playwright\npage.goto(url)\n'
CODE_CLEAN = 'def add(a, b):\n    return a + b\n'

# Кандидат формы `tool_instead` — его возвращает заглушка вместо описи слоя.
CANDIDATES = [{'mark': 'страница скрипт снимок вход', 'line': 'import playwright',
               'tools': [{'where': 'web_/web_drive_page.py', 'name': 'web_drive_page',
                          'summary': 'Прогнать скрипт на живой странице.'}]}]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    """Ни клапана, ни чужого места памяти из окружения — застава смотрит только на аргументы."""
    monkeypatch.delenv(gate.CLAUDE_GATE_TOOL_EXISTS_CHECK_PASS, raising=False)
    monkeypatch.delenv('CLAUDE_GATE_SPOT_DIR', raising=False)


@pytest.fixture
def stub_marks(monkeypatch):
    """`tool_instead` заглушкой: находка — если в коде есть слово-примета."""
    calls = []

    def fake(code, root=None):
        calls.append(code)

        return CANDIDATES if 'playwright' in str(code) else []

    monkeypatch.setattr(gate, 'tool_instead', fake)

    return calls


def _seen(tmp_path) -> Path:
    return tmp_path / 'seen.json'


def _check(tmp_path, path=FILE, code=CODE_WITH_MARK, now=NOW) -> dict:
    return claude_gate_tool_exists_check(path, code, seen_path=_seen(tmp_path), now=now)


def _memory(tmp_path) -> dict:
    return json.loads(_seen(tmp_path).read_text(encoding='utf-8'))


class TestWhatItWatches:
    def test_clean_code_passes(self, tmp_path, stub_marks):
        got = _check(tmp_path, code=CODE_CLEAN)

        assert got['block'] is False
        assert got['found'] == []
        assert got['why'] == 'примет нет'

    @pytest.mark.parametrize('path', ['/repo/README.md', '/repo/notes.txt',
                                      '/repo/config.json', '/repo/index.html', '/repo/app'])
    def test_prose_is_not_code(self, tmp_path, stub_marks, path):
        got = _check(tmp_path, path=path)

        assert got['block'] is False
        assert got['why'] == 'не код'
        assert stub_marks == []                     # ⚠ опись ради прозы не зовётся

    @pytest.mark.parametrize('suffix', ['.py', '.sh', '.sql', '.js'])
    def test_scripts_are_code(self, tmp_path, stub_marks, suffix):
        assert _check(tmp_path, path=f'/repo/app/run{suffix}')['block'] is True

    def test_no_path_is_not_code(self, tmp_path, stub_marks):
        assert _check(tmp_path, path=None)['block'] is False

    @pytest.mark.parametrize('path', [
        '/repo/py_modules/tool_/x.py',              # общий слой
        '/repo/scratchpad/x.py',                    # черновики
        '/repo/app/.venv/lib/site.py',              # чужой код в песочнице
        '/repo/web/node_modules/lib.js',
        '/repo/db/migrations/0001_init.py',         # own commit
        str(Path(gate.__file__).resolve().parent / 'x.py'),   # ⚠⚠ собственный дом
    ])
    def test_blind_paths_pass(self, tmp_path, stub_marks, path):
        got = _check(tmp_path, path=path)

        assert got['block'] is False
        assert got['why'] == 'слепой путь'
        assert stub_marks == []                     # ⚠⚠ о себя приметы не ищутся

    def test_valve_passes(self, tmp_path, monkeypatch):
        monkeypatch.setenv(gate.CLAUDE_GATE_TOOL_EXISTS_CHECK_PASS, '1')
        got = _check(tmp_path)

        assert got['block'] is False
        assert gate.CLAUDE_GATE_TOOL_EXISTS_CHECK_PASS in got['why']


class TestItHoldsOnlyOnce:
    def test_first_attempt_is_cancelled(self, tmp_path, stub_marks):
        got = _check(tmp_path)

        assert got['block'] is True
        assert got['why'] == 'кандидаты показаны впервые'
        assert got['found'] == CANDIDATES

    def test_second_attempt_passes(self, tmp_path, stub_marks):
        assert _check(tmp_path)['block'] is True
        again = _check(tmp_path)

        assert again['block'] is False
        assert again['why'] == 'кандидаты уже показаны'
        assert again['found'] == CANDIDATES         # кандидаты приложены и к пропуску

    def test_memory_is_written_by_check_itself(self, tmp_path, stub_marks):
        """⚠⚠ Память пишет сама застава: забудет вызывающий — встанет насмерть."""
        _check(tmp_path)
        record = _memory(tmp_path)[FILE]

        assert record['asks'] == 1
        assert record['at'] == NOW

    def test_other_files_keep_being_asked(self, tmp_path, stub_marks):
        assert _check(tmp_path, path=FILE)['block'] is True
        assert _check(tmp_path, path='/repo/app/other.py')['block'] is True

    def test_memory_expires_after_a_day(self, tmp_path, stub_marks):
        """Через сутки тот же файл снова отменяется один раз — эпизод заново."""
        assert _check(tmp_path)['block'] is True
        assert _check(tmp_path)['block'] is False
        assert _check(tmp_path, now=NOW + CLAUDE_GATE_SEEN_FOR + 60)['block'] is True

    def test_forgotten_when_markers_leave(self, tmp_path, stub_marks):
        """Эпизод закрыт (примет больше нет) — завтра та же запись опять отменена."""
        assert _check(tmp_path)['block'] is True
        assert _check(tmp_path, code=CODE_CLEAN)['block'] is False
        assert _memory(tmp_path) == {}              # эпизод снят, а не просрочен
        assert _check(tmp_path)['block'] is True


class TestWhatItSays:
    def test_silent_when_passing(self):
        assert claude_gate_tool_exists_check_format({'block': False, 'found': []}) == ''

    def test_shows_candidates_and_way_out(self):
        said = claude_gate_tool_exists_check_format({'block': True, 'found': CANDIDATES})

        assert 'Запись отменена' in said
        assert 'web_/web_drive_page.py:web_drive_page' in said
        assert 'tool_find' in said                  # ⚠ выход словами тоже показан
        assert 'вторая' in said                     # ⚠ сказано, что повтор пройдёт


class TestWrittenFields:
    @pytest.mark.parametrize('tool_input, where, code', [
        ({'file_path': '/p/a.py', 'content': 'new whole file'}, '/p/a.py', 'new whole file'),
        # ⚠ У Edit — новый кусок, не старый: иначе правка любой строки в старом
        # файле отменялась бы из-за приметы в старом коде.
        ({'file_path': '/p/a.py', 'old_string': 'import playwright', 'new_string': 'fixed'},
         '/p/a.py', 'fixed'),
        ({'notebook_path': '/p/n.ipynb', 'new_source': 'import playwright'},
         '/p/n.ipynb', 'import playwright'),
        ({}, '', ''),
        ({'file_path': '/p/a.py'}, '/p/a.py', ''),
    ])
    def test_written(self, tool_input, where, code):
        assert gate._written({'tool_input': tool_input}) == (where, code)

    def test_written_without_input(self):
        assert gate._written({}) == ('', '')


class TestHookView:
    """`_look` — то, что передаётся `claude_hook_run`: память по умолчанию тоже в tmp."""

    @pytest.fixture(autouse=True)
    def _seen_in_tmp(self, tmp_path, monkeypatch):
        monkeypatch.setattr(gate, 'CLAUDE_GATE_TOOL_EXISTS_CHECK_SEEN', _seen(tmp_path))

    def test_first_write_warned_second_allowed(self, stub_marks):
        data = {'tool_name': 'Write', 'tool_input': {'file_path': FILE, 'content': CODE_WITH_MARK}}

        assert 'Запись отменена' in gate._look(data)
        assert gate._look(data) == ''

    def test_prose_silent(self, stub_marks):
        data = {'tool_name': 'Write', 'tool_input': {'file_path': '/p/README.md',
                                                     'content': CODE_WITH_MARK}}

        assert gate._look(data) == ''


class TestRealMarks:
    def test_browser_script_finds_real_candidate(self, tmp_path):
        """Застава стоит на настоящих приметах `tool_instead`, не на заглушке."""
        got = _check(tmp_path, code=CODE_WITH_MARK)

        assert got['block'] is True
        assert any('web_' in tool['where'] for one in got['found'] for tool in one['tools'])
