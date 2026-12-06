"""Тесты обвязки хуков Claude Code: ввод, коды возврата, журнал сессии, разбор транскрипта.

Ввод — `StringIO` вместо stdin, транскрипты и журнал — файлы во `tmp_path`, `zstd` и
дерево процессов подменены: ни сети, ни живого харнеса, ни `~/.dsh`. Проверяется договор:
сломанный ввод и собственная поломка заставы **пропускают** вызов, замечание — код `2`
с текстом в `stderr`, чужой инструмент — мгновенный выход без проверки.
"""
import io
import json
import os
import sys

import pytest

from claude_.hook import claude_hook as hook

UUID = 'e1b5b2cc-09f8-40e2-9295-fd8893da7643'


def _stdin(monkeypatch, text):
    """Stdin хука с готовым текстом (или с текстом, который не читается)."""
    monkeypatch.setattr(sys, 'stdin', io.StringIO(text))


def _boom(kind):
    """Stdin, который падает при чтении — так выглядит сломанная труба."""

    class _Broken:
        def read(self):
            raise kind

    return _Broken()


def _rows_file(tmp_path, rows, name='session.jsonl'):
    """`.jsonl` во временном каталоге: строки как есть, битые тоже."""
    path = tmp_path / name
    path.write_text(''.join(f'{row}\n' for row in rows), encoding='utf-8')
    return str(path)


# ————— разбор ввода —————

class TestInput:
    def test_valid_json_object_is_returned(self, monkeypatch):
        _stdin(monkeypatch, json.dumps({'tool_name': 'Edit', 'cwd': '/p'}))
        assert hook.claude_hook_input() == {'tool_name': 'Edit', 'cwd': '/p'}

    def test_empty_stdin_is_empty_dict(self, monkeypatch):
        """Ни байта — пустой словарь, а не `None`: обвязка по нему решит пропустить."""
        _stdin(monkeypatch, '')
        assert hook.claude_hook_input() == {}

    def test_broken_json_is_empty_dict(self, monkeypatch):
        _stdin(monkeypatch, '{"tool_name": ')
        assert hook.claude_hook_input() == {}

    def test_undecodable_bytes_are_empty_dict(self, monkeypatch):
        monkeypatch.setattr(sys, 'stdin', _boom(UnicodeDecodeError('utf-8', b'\xff', 0, 1, 'bad')))
        assert hook.claude_hook_input() == {}

    def test_read_error_is_empty_dict(self, monkeypatch):
        monkeypatch.setattr(sys, 'stdin', _boom(OSError('stdin закрыт')))
        assert hook.claude_hook_input() == {}


# ————— «этот ли инструмент» —————

class TestToolMatch:
    def test_name_matched_ignoring_case(self):
        """Claude зовёт `Edit`, DSH — `edit`: застава одна на оба харнеса."""
        assert hook.claude_hook_is_tool('edit', ('Write', 'Edit'))
        assert hook.claude_hook_is_tool('WRITE', ['write'])
        assert not hook.claude_hook_is_tool('Bash', ('Write', 'Edit'))

    def test_empty_name_never_matches(self):
        """Пустое имя — не наш случай: так выглядит неразобравшийся ввод."""
        for name in ('', None, 0, {}):
            assert not hook.claude_hook_is_tool(name, ('Edit', '')), name

    def test_wanted_reads_name_from_hook_input(self):
        assert hook.claude_hook_wanted({'tool_name': 'Edit'}, ('Edit',))
        assert not hook.claude_hook_wanted({'tool_input': {}}, ('Edit',))
        assert not hook.claude_hook_wanted(None, ('Edit',))


# ————— договор кодов возврата —————

class TestRun:
    def test_note_blocks_and_goes_to_stderr(self, monkeypatch, capsys):
        _stdin(monkeypatch, json.dumps({'tool_name': 'Edit'}))
        assert hook.claude_hook_run(['Edit'], lambda data: 'проверь скобки') == hook.CLAUDE_HOOK_BLOCK
        assert 'проверь скобки' in capsys.readouterr().err

    def test_empty_note_passes_quietly(self, monkeypatch, capsys):
        _stdin(monkeypatch, json.dumps({'tool_name': 'Edit'}))
        assert hook.claude_hook_run(['Edit'], lambda data: '') == hook.CLAUDE_HOOK_PASS
        assert capsys.readouterr().err == ''

    def test_other_tool_exits_without_running_the_check(self, monkeypatch):
        called = []
        _stdin(monkeypatch, json.dumps({'tool_name': 'Bash'}))
        code = hook.claude_hook_run(['Edit'], lambda data: called.append(1) or 'текст')
        assert (code, called) == (hook.CLAUDE_HOOK_PASS, [])

    def test_single_tool_may_be_given_as_a_string(self, monkeypatch):
        """`claude_hook_run('Bash', ...)` — тот же список из одного имени, а не посимвольно."""
        _stdin(monkeypatch, json.dumps({'tool_name': 'Bash'}))
        assert hook.claude_hook_run('Bash', lambda data: 'а') == hook.CLAUDE_HOOK_BLOCK

    def test_broken_check_passes_the_call_and_says_so(self, monkeypatch, capsys):
        """⚠⚠ Своя поломка не имеет права запрещать всё: код 0, но текст виден."""

        def look(data):
            raise RuntimeError('нет журнала')

        _stdin(monkeypatch, json.dumps({'tool_name': 'Edit'}))
        assert hook.claude_hook_run(['Edit'], look) == hook.CLAUDE_HOOK_PASS
        err = capsys.readouterr().err
        assert 'пропущен' in err and 'нет журнала' in err

    def test_check_receives_the_whole_parsed_input(self, monkeypatch, capsys):
        """Проверка видит и `tool_input`, и служебные поля — разбором JSON занимается обвязка."""
        _stdin(monkeypatch, json.dumps({'tool_name': 'Edit', 'cwd': '/p',
                                        'tool_input': {'file_path': '/a.py'}}))
        assert hook.claude_hook_run(['Edit'], lambda d: f"{d['cwd']} {d['tool_input']['file_path']}") \
            == hook.CLAUDE_HOOK_BLOCK
        assert '/p /a.py' in capsys.readouterr().err


class TestStopRun:
    def test_stop_blocks_the_turn_end_with_note(self, monkeypatch, capsys):
        _stdin(monkeypatch, json.dumps({'session_id': 's', 'stop_hook_active': False}))
        assert hook.claude_hook_stop_run(lambda data: 'доделай') == hook.CLAUDE_HOOK_BLOCK
        assert 'доделай' in capsys.readouterr().err

    def test_stop_without_input_passes_without_checking(self, monkeypatch):
        called = []
        _stdin(monkeypatch, 'не json')
        assert hook.claude_hook_stop_run(lambda data: called.append(1) or 'а') == hook.CLAUDE_HOOK_PASS
        assert called == []

    def test_broken_check_lets_the_turn_end(self, monkeypatch, capsys):
        def look(data):
            raise KeyError('stop_hook_active')

        _stdin(monkeypatch, json.dumps({'session_id': 's'}))
        assert hook.claude_hook_stop_run(look) == hook.CLAUDE_HOOK_PASS
        assert 'ход отпущен' in capsys.readouterr().err


# ————— журнал сессии: Claude Code и DSH —————

class TestJournalPath:
    def test_stated_transcript_path_wins(self, tmp_path):
        data = {'transcript_path': str(tmp_path / 'a.jsonl'), 'session_id': UUID}
        assert hook.claude_hook_journal_path(data) == str(tmp_path / 'a.jsonl')

    def test_dsh_journal_found_by_both_id_forms(self, tmp_path, monkeypatch):
        """Мост не даёт `transcript_path` — журнал добирается по `session_id`, с префиксом и без."""
        monkeypatch.setattr(hook, 'CLAUDE_HOOK_DSH_SESSIONS', tmp_path)
        seat = tmp_path / 'proj' / f'session-{UUID}'
        seat.mkdir(parents=True)
        journal = seat / 'session.v3.jsonl.zstd'
        journal.write_text('x', encoding='utf-8')

        for session_id in (UUID, f'session-{UUID}'):
            assert hook.claude_hook_journal_path({'session_id': session_id}) == str(journal), session_id

    def test_newest_journal_version_wins(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hook, 'CLAUDE_HOOK_DSH_SESSIONS', tmp_path)
        old = tmp_path / 'proj' / UUID / 'session.v1.jsonl.zstd'
        fresh = tmp_path / 'proj2' / f'session-{UUID}' / 'session.v2.jsonl.zstd'
        for path in (old, fresh):
            path.parent.mkdir(parents=True)
            path.write_text('x', encoding='utf-8')
        os.utime(old, (1_000_000, 1_000_000))

        assert hook.claude_hook_journal_path({'session_id': UUID}) == str(fresh)

    def test_unsafe_missing_or_card_id_stays_silent(self, tmp_path, monkeypatch):
        """Спецсимволы сломали бы glob, чужой id — просто «сегодня без истории»."""
        monkeypatch.setattr(hook, 'CLAUDE_HOOK_DSH_SESSIONS', tmp_path)
        for session_id in ('', None, f'../../etc/{UUID}', 'session-no-such',
                           'continuous-aaaa1111-2222-3333-4444-555566667777'):
            assert hook.claude_hook_journal_path({'session_id': session_id}) == '', session_id


# ————— чтение хвоста транскрипта —————

class TestTranscriptRows:
    def test_last_records_in_order(self, tmp_path):
        path = _rows_file(tmp_path, [json.dumps({'i': n}) for n in range(5)])
        assert hook.claude_hook_transcript_rows(path, 3) == [{'i': 2}, {'i': 3}, {'i': 4}]

    def test_limit_above_file_size_returns_everything(self, tmp_path):
        path = _rows_file(tmp_path, [json.dumps({'i': n}) for n in range(2)])
        assert hook.claude_hook_transcript_rows(path, 50) == [{'i': 0}, {'i': 1}]

    def test_zero_and_negative_limit_read_nothing(self, tmp_path):
        """Отрицательный срез отдал бы весь хвост: мегабайты вместо ничего."""
        path = _rows_file(tmp_path, [json.dumps({'i': n}) for n in range(3)])
        for limit in (0, -3):
            assert hook.claude_hook_transcript_rows(path, limit) == [], limit

    def test_broken_line_skipped_others_kept(self, tmp_path):
        path = _rows_file(tmp_path, ['{"i": 1}', '}{ битая', '{"i": 2}'])
        assert hook.claude_hook_transcript_rows(path, 10) == [{'i': 1}, {'i': 2}]

    def test_short_file_keeps_its_first_line(self, tmp_path, monkeypatch):
        monkeypatch.setattr(hook, 'CLAUDE_HOOK_TAIL_BYTES', 1024)
        path = _rows_file(tmp_path, [json.dumps({'i': n}) for n in range(3)])
        assert hook.claude_hook_transcript_rows(path, 10)[0] == {'i': 0}

    def test_cut_inside_a_line_drops_the_partial_one(self, tmp_path, monkeypatch):
        """Встали в середину строки — её хвост не парсится и отбрасывается молча."""
        monkeypatch.setattr(hook, 'CLAUDE_HOOK_TAIL_BYTES', 20)
        path = _rows_file(tmp_path, [json.dumps({'i': n}) for n in range(5)])
        assert hook.claude_hook_transcript_rows(path, 10) == [{'i': 3}, {'i': 4}]

    def test_missing_file_is_empty(self, tmp_path):
        assert hook.claude_hook_transcript_rows(str(tmp_path / 'нет.jsonl'), 10) == []

    def test_zstd_journal_unpacked_by_external_tool(self, monkeypatch):
        """Сжатый журнал DSH — unpack'ом в pipe, путь уходит аргументом, а не в shell-строку."""
        calls = []

        class Got:
            stdout = b'{"i": 1}\n{"i": 2}\n'

        def run(cmd, **kw):
            calls.append((cmd, kw))
            return Got()

        monkeypatch.setattr(hook.subprocess, 'run', run)
        assert hook.claude_hook_transcript_rows('/j/session.v2.jsonl.zstd', 10) == [{'i': 1}, {'i': 2}]
        cmd, kw = calls[0]
        assert 'zstd -dc' in cmd[2] and cmd[0] == 'sh' and cmd[-2] == '/j/session.v2.jsonl.zstd'
        assert kw['check'] is False and kw['timeout'] == hook.CLAUDE_HOOK_ZSTD_TIMEOUT

    def test_zstd_without_the_binary_stays_silent(self, monkeypatch):
        def run(cmd, **kw):
            raise FileNotFoundError('zstd')

        monkeypatch.setattr(hook.subprocess, 'run', run)
        assert hook.claude_hook_transcript_rows('/j/session.v1.jsonl.zstd', 10) == []

    def test_zstd_partial_first_line_dropped_like_plain(self, tmp_path, monkeypatch):
        """Признак «мы встали в середину» считается и для распакованного хвоста."""
        monkeypatch.setattr(hook, 'CLAUDE_HOOK_TAIL_BYTES', 1)

        class Got:
            stdout = b'{"i": 1}\n{"i": 2}\n'

        monkeypatch.setattr(hook.subprocess, 'run', lambda cmd, **kw: Got())
        assert hook.claude_hook_transcript_rows(str(tmp_path / 's.jsonl.zstd'), 10) == [{'i': 2}]


# ————— разбор записей на вызовы инструментов —————

class TestToolCalls:
    def test_claude_row_yields_tool_use_parts(self):
        rows = [{'type': 'assistant', 'timestamp': '2026-09-25T11:49:26.264Z',
                 'message': {'content': [{'type': 'text', 'text': 'думаю'},
                                         {'type': 'tool_use', 'name': 'Edit',
                                          'input': {'file_path': '/a.py'}}]}}]
        assert hook.claude_hook_tool_calls(rows) == [
            {'name': 'Edit', 'input': {'file_path': '/a.py'}, 'at': '2026-09-25T11:49:26.264Z'}]

    def test_dsh_row_is_one_line_with_arguments_as_json_string(self):
        rows = [{'type': 'tool/call', 'time': '2026-09-25T12:00:00Z',
                 'data': {'name': 'edit', 'arguments': '{"file_path":"/a.py"}'}}]
        assert hook.claude_hook_tool_calls(rows) == [
            {'name': 'edit', 'input': {'file_path': '/a.py'}, 'at': '2026-09-25T12:00:00Z'}]

    def test_both_forms_keep_transcript_order(self):
        rows = [{'type': 'tool/call', 'data': {'name': 'read', 'arguments': '{}'}},
                {'message': {'content': [{'type': 'tool_use', 'name': 'Edit', 'input': {}}]}}]
        assert [one['name'] for one in hook.claude_hook_tool_calls(rows)] == ['read', 'Edit']

    def test_service_rows_and_odd_shapes_skipped(self):
        """Служебные строки (`file-history-*`, `system`) и запись не-словарь — молча мимо."""
        rows = [None, 'строка', {}, {'type': 'file-history-snapshot'},
                {'message': None}, {'message': {'content': 'не список'}},
                {'message': {'content': [{'type': 'text', 'text': 'нет зова'}]}}]
        assert hook.claude_hook_tool_calls(rows) == []
        assert hook.claude_hook_tool_calls(None) == []

    def test_dsh_arguments_dict_or_garbage(self):
        rows = [{'type': 'tool/call', 'data': {'name': 'a', 'arguments': {'x': 1}}},
                {'type': 'tool/call', 'data': {'name': 'b', 'arguments': 'не json'}},
                {'type': 'tool/call', 'data': {'name': 'c'}}]
        assert [one['input'] for one in hook.claude_hook_tool_calls(rows)] == [{'x': 1}, {}, {}]

    def test_row_without_time_has_empty_stamp(self):
        rows = [{'type': 'tool/call', 'data': {'name': 'a', 'arguments': {}}}]
        assert hook.claude_hook_tool_calls(rows)[0]['at'] == ''


# ————— процесс claude, запустивший хук —————

class TestClaudePid:
    @pytest.fixture
    def proc(self, monkeypatch):
        """Дерево процессов и comm-файлы подставные: `/proc` живого хоста не читаем."""
        stage = {'chain': [], 'comm': {}, 'unreadable': set()}

        def ancestors(pid, depth=16, root='/proc'):
            return list(stage['chain'])

        def fake_open(path, *args, **kw):
            pid = int(path.split('/')[2])
            if pid in stage['unreadable']:
                raise OSError('нет доступа')
            return io.StringIO(stage['comm'][pid])

        monkeypatch.setattr('proc_.proc_ps.proc_ps_ancestors', ancestors)
        monkeypatch.setattr(hook, 'open', fake_open, raising=False)
        return stage

    def test_nearest_claude_ancestor_wins(self, proc):
        proc['chain'] = [5, 7, 9]
        proc['comm'] = {5: 'bash\n', 7: 'claude\n', 9: 'systemd\n'}
        assert hook.claude_hook_claude_pid() == 7

    def test_claude_code_variant_name_counts(self, proc):
        proc['chain'] = [7]
        proc['comm'] = {7: 'claude-code\n'}
        assert hook.claude_hook_claude_pid() == 7

    def test_no_claude_ancestor_is_zero(self, proc):
        proc['chain'] = [5, 7]
        proc['comm'] = {5: 'python3.14\n', 7: 'node\n'}
        assert hook.claude_hook_claude_pid() == 0

    def test_dead_ancestor_skipped_not_fatal(self, proc):
        """Предок мог умереть между снимком дерева и чтением comm — цепочка идёт дальше."""
        proc['chain'] = [5, 7]
        proc['comm'] = {7: 'claude\n'}
        proc['unreadable'] = {5}
        assert hook.claude_hook_claude_pid() == 7

    def test_empty_chain_is_zero(self, proc):
        proc['chain'] = []
        assert hook.claude_hook_claude_pid() == 0
