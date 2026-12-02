"""
Тесты заставы «сперва поиск» (`claude_gate_find_first`).

Стенограмма — настоящий `.jsonl` во временном каталоге той же формы, что пишет Claude
Code: строка `assistant` с `message.content[].type == 'tool_use'`. Время — отметкой строки.
"""
import json
from datetime import datetime, timezone

import pytest

from claude_.hook.gate import claude_gate_find_first as gate
from claude_.hook.gate.claude_gate_find_first import (claude_gate_find_first_check,
                                                      claude_gate_find_first_format,
                                                      claude_gate_find_first_kind)

NOW = 1_800_000_000.0


def _stamp(ago_sec: float) -> str:
    return datetime.fromtimestamp(NOW - ago_sec, tz=timezone.utc).isoformat().replace('+00:00', 'Z')


def _transcript(tmp_path, calls: list) -> str:
    """Стенограмма из вызовов `(name, input, ago_sec)`."""
    path = tmp_path / 'session.jsonl'
    rows = [{'type': 'user', 'message': {'content': 'привет'}, 'timestamp': _stamp(9999)}]
    for name, given, ago in calls:
        rows.append({'type': 'assistant', 'timestamp': _stamp(ago),
                     'message': {'content': [{'type': 'tool_use', 'name': name, 'input': given}]}})
    path.write_text('\n'.join(json.dumps(r, ensure_ascii=False) for r in rows) + '\n')

    return str(path)


def _call(tool: str, given: dict, transcript: str) -> dict:
    return {'tool_name': tool, 'tool_input': given, 'transcript_path': transcript,
            'session_id': 's'}


@pytest.fixture(autouse=True)
def _no_valve(monkeypatch):
    monkeypatch.delenv(gate.CLAUDE_GATE_FIND_FIRST_PASS, raising=False)


EARLIER = [('Bash', {'command': 'ls'}, 30)]
SEARCHED = [('Bash', {'command': 'PYTHONPATH=py_modules python -m tool_.tool_find "запрос к базе"'}, 120)]


class TestWhatItWatches:
    @pytest.mark.parametrize('tool, given, kind', [
        ('Write', {'file_path': '/p/src/a.py'}, 'код'),
        ('Edit', {'file_path': '/p/bin/run.sh'}, 'код'),
        ('Write', {'file_path': '/p/docs/a.md'}, ''),
        ('Write', {'file_path': '/tmp/claude-1/scratchpad/t.py'}, ''),
        # ⚠⚠ Дорога, которой прошла сессия 02.12.2026: правка кода через Bash.
        ('Bash', {'command': "python3 - <<'EOF'\np='src/dating/send.py'; s=open(p).read()\n"
                             "open(p,'w').write(s)\nEOF"}, 'код'),
        ('Bash', {'command': "sed -i 's/a/b/' src/x.py"}, 'код'),
        ('Bash', {'command': 'cat > tools/run.sh <<EOF\necho\nEOF'}, 'код'),
        ('Bash', {'command': 'ssh rhapsody-prod "docker exec dating_mysql mysql -e \'SELECT 1\'"'},
         'чужая машина'),
        ('Bash', {'command': 'gh run list -L 3'}, 'чужая машина'),
        # Чтение и прогон кода — не запись.
        ('Bash', {'command': '.venv/bin/python -m pytest tests/test_x.py -q'}, ''),
        ('Bash', {'command': 'cat src/x.py | head'}, ''),
        ('Bash', {'command': 'python run.py > out.txt'}, ''),
    ])
    def test_kind(self, tool, given, kind):
        assert claude_gate_find_first_kind({'tool_name': tool, 'tool_input': given}) == kind


class TestItHoldsUntilSearched:
    def test_code_without_search_is_held(self, tmp_path):
        got = claude_gate_find_first_check(
            _call('Write', {'file_path': '/p/src/a.py'}, _transcript(tmp_path, EARLIER)), now=NOW)

        assert got['block'] is True
        assert 'tool_find' in claude_gate_find_first_format(got)

    def test_second_try_is_still_held(self, tmp_path):
        """⚠⚠ Не «один раз»: напоминание здесь уже не сработало."""
        data = _call('Write', {'file_path': '/p/src/a.py'}, _transcript(tmp_path, EARLIER))

        assert claude_gate_find_first_check(data, now=NOW)['block'] is True
        assert claude_gate_find_first_check(data, now=NOW)['block'] is True

    def test_a_fresh_search_lets_it_through(self, tmp_path):
        got = claude_gate_find_first_check(
            _call('Write', {'file_path': '/p/src/a.py'}, _transcript(tmp_path, EARLIER + SEARCHED)),
            now=NOW)

        assert got['block'] is False

    @pytest.mark.parametrize('search', [
        ('Bash', {'command': 'cd /var/www/app && bin/cai find "войти на прод"'}, 60),
        ('Skill', {'skill': 'py-modules-first'}, 60),
    ])
    def test_project_search_and_skill_count(self, tmp_path, search):
        got = claude_gate_find_first_check(
            _call('Bash', {'command': 'gh run list'}, _transcript(tmp_path, [search])), now=NOW)

        assert got['block'] is False

    def test_an_old_search_does_not_count(self, tmp_path):
        old = [('Bash', {'command': 'python -m tool_.tool_find "x"'},
                gate.CLAUDE_GATE_FIND_FIRST_WINDOW + 60)]
        got = claude_gate_find_first_check(
            _call('Write', {'file_path': '/p/src/a.py'}, _transcript(tmp_path, old)), now=NOW)

        assert got['block'] is True


class TestItNeverBreaksWork:
    def test_prose_passes(self, tmp_path):
        got = claude_gate_find_first_check(
            _call('Write', {'file_path': '/p/README.md'}, _transcript(tmp_path, EARLIER)), now=NOW)

        assert got['block'] is False

    def test_no_transcript_passes(self):
        got = claude_gate_find_first_check(
            {'tool_name': 'Write', 'tool_input': {'file_path': '/p/a.py'}}, now=NOW)

        assert got['block'] is False

    def test_valve_passes(self, tmp_path, monkeypatch):
        monkeypatch.setenv(gate.CLAUDE_GATE_FIND_FIRST_PASS, '1')
        got = claude_gate_find_first_check(
            _call('Write', {'file_path': '/p/src/a.py'}, _transcript(tmp_path, EARLIER)), now=NOW)

        assert got['block'] is False
