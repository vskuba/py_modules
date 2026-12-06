"""Тесты хука `UserPromptSubmit`: префикс `t ` — название сессии, а не задача модели.

Разбор сообщения настоящий, состояние подставное: таблицы сессий и `~/.dsh` не трогаем.
"""
import io
import json
import sys

from claude_.hook import claude_hook_session_name as gate


def _main(monkeypatch, capsys, stdin, fail=None):
    """`main` на подставных соседах; возвращает код, stdout, stderr и журнал вызовов."""
    calls = []
    monkeypatch.setattr(gate, 'claude_hook_claude_pid', lambda: 777)
    monkeypatch.setattr(gate, 'claude_session_ready_seen', lambda session, pid: calls.append(('seen', session, pid)))
    monkeypatch.setattr(gate, 'claude_session_name_set', lambda name, session, pid: calls.append(('set', name, session, pid)))
    if fail:
        monkeypatch.setattr(gate, 'claude_session_ready_seen', lambda session, pid: (_ for _ in ()).throw(fail))
    monkeypatch.setattr(sys, 'stdin', io.StringIO(stdin))
    code = gate.main()
    out, err = capsys.readouterr()
    return code, out, err, calls


def test_prefix_names_the_session():
    assert gate.claude_hook_session_name_match('t Ссылки в статусной строке') == 'Ссылки в статусной строке'
    assert gate.claude_hook_session_name_match('  t   Обрезано   ') == 'Обрезано'


def test_capital_t_and_plain_words_are_not_names():
    # Заглавная «T» — обычное начало фразы; `task` — слово, а не префикс.
    for prompt in ('To the moon', 'T Название', 'task runner', 'этот t тест', 'тест t'):
        assert gate.claude_hook_session_name_match(prompt) == ''


def test_name_must_be_a_single_non_empty_line():
    assert gate.claude_hook_session_name_match('t Название\nвторая строка') == ''
    assert gate.claude_hook_session_name_match('t') == ''
    assert gate.claude_hook_session_name_match('t ') == ''
    assert gate.claude_hook_session_name_match('') == ''
    assert gate.claude_hook_session_name_match(None) == ''


def test_name_longer_than_the_limit_is_not_a_name():
    assert gate.claude_hook_session_name_match('t ' + 'ы' * 120) == 'ы' * 120
    assert gate.claude_hook_session_name_match('t ' + 'ы' * 121) == ''


def test_name_command_blocks_the_prompt_and_is_remembered(monkeypatch, capsys):
    code, out, err, calls = _main(monkeypatch, capsys, json.dumps({'prompt': 't Мой проект', 'session_id': 'x'}))
    assert code == 0 and err == ''
    assert json.loads(out) == {'decision': 'block', 'reason': 'Название сессии: «Мой проект»'}
    assert calls == [('seen', 'x', 777), ('set', 'Мой проект', 'x', 777)]


def test_plain_prompt_passes_to_the_model_and_marks_the_session_seen(monkeypatch, capsys):
    code, out, err, calls = _main(monkeypatch, capsys, json.dumps({'prompt': 'Собери отчёт', 'session_id': 'x'}))
    assert code == 0 and out == '' and err == ''
    assert calls == [('seen', 'x', 777)]                         # «Ready» снят, названия нет


def test_too_long_name_goes_to_the_model_as_text(monkeypatch, capsys):
    code, out, err, calls = _main(monkeypatch, capsys, json.dumps({'prompt': 't ' + 'ы' * 121, 'session_id': 'x'}))
    assert code == 0 and out == ''
    assert calls == [('seen', 'x', 777)]                         # set не зван — это текст, не название


def test_session_without_id_is_still_named(monkeypatch, capsys):
    code, out, err, calls = _main(monkeypatch, capsys, json.dumps({'prompt': 't Имя'}))
    assert code == 0 and json.loads(out)['decision'] == 'block'
    assert ('set', 'Имя', '', 777) in calls


def test_broken_json_passes_silently(monkeypatch, capsys):
    code, out, err, calls = _main(monkeypatch, capsys, 'не json')
    assert code == 0 and out == '' and err == ''
    assert calls == []                                          # сломанная труба — пропускать


def test_hook_breaks_and_the_prompt_still_passes(monkeypatch, capsys):
    """Своя поломка — не застава: сообщение уходит модели, block не печатается."""
    code, out, err, calls = _main(monkeypatch, capsys, json.dumps({'prompt': 't Имя', 'session_id': 'x'}),
                                 fail=OSError('диск кончился'))
    assert code == 0 and out == ''
    assert 'claude_hook_session_name' in err
    assert calls == []
