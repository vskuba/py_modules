"""
Тесты заставы ревизии кода (`claude_gate_code_review`): партия правок, порог из трёх
файлов, бюджет придирок и механические находки — на фиктивном транскрипте в
`tmp_path`, без сети и без живой памяти хозяина.

Память — файл под `tmp_path`, часы настоящие (в привязке `covered` их подставить
нельзя — проверок на протухание нет, они в `claude_gate_test.py`).
"""
import json

import pytest

from claude_.hook.gate import claude_gate
from claude_.hook.gate import claude_gate_code_review as gate
from claude_.hook.gate.claude_gate_code_review import (claude_gate_code_review,
                                                      claude_gate_code_review_edits,
                                                      claude_gate_code_review_format)

PASS = 'CLAUDE_GATE_CODE_REVIEW_PASS'
SESSION = 'sess-code-1'


@pytest.fixture(autouse=True)
def _hermetic(monkeypatch):
    """Ни клапана, ни подмены места из окружения хозяина."""
    monkeypatch.delenv(PASS, raising=False)
    monkeypatch.delenv(claude_gate.CLAUDE_GATE_SPOT_DIR, raising=False)


def test_edits_keeps_code_files_once_each_in_order(tmp_path):
    """Порог по файлам, не по правкам: повтор в тот же файл — одна запись, проза и свалка — мимо."""
    rows = [
        _call('Edit', tmp_path / 'a.py'),
        _call('Write', tmp_path / 'docs' / 'readme.md'),          # проза — не партия
        _call('Edit', tmp_path / 'node_modules' / 'x' / 'lib.js'),  # чужое собранное — мимо
        _call('Edit', tmp_path / 'a.py'),                          # повтор — не второй файл
        _call('MultiEdit', tmp_path / 'b.js'),
        _call('Edit', tmp_path / 'a.html'),                        # вёрстку судит не эта застава
        _call('Bash', command='pytest -q'),
    ]

    assert claude_gate_code_review_edits('', rows=rows) == \
        [str(tmp_path / 'a.py'), str(tmp_path / 'b.js')]


def test_edits_reads_notebook_and_dsh_rows():
    """`notebook_path` — тоже правка; форма строк DSH (имя в нижнем регистре) разбирается так же."""
    rows = [
        {'type': 'tool/call', 'data': {'name': 'edit',
                                       'arguments': json.dumps({'file_path': 'srv/deep.py'})}, 'time': '1'},
        _call('NotebookEdit', notebook_path='nb.ipynb'),
    ]

    assert claude_gate_code_review_edits('', rows=rows) == ['srv/deep.py', 'nb.ipynb']


def test_no_code_edits_clears_episode(tmp_path):
    """Сессия кода не трогала — эпизод забывается: счётчик вчерашних придирок не должен ждать новую партию."""
    seen = tmp_path / 'seen.json'
    claude_gate.claude_gate_note(SESSION, seen, {'asks': 2})                  # вчерашний долг
    transcript = _transcript(tmp_path, [_call('Write', tmp_path / 'docs' / 'note.md')])

    verdict = claude_gate_code_review(str(tmp_path / 'note.md'), transcript, SESSION, seen_path=seen)

    assert verdict['block'] is False and verdict['why'] == 'правок кода нет'
    assert claude_gate.claude_gate_asked(SESSION, seen) == 0


def test_two_files_are_quiet_below_threshold(tmp_path):
    """Два файла — ещё не партия: правило «три файла уже не читаются как целое» порога не берёт."""
    seen = tmp_path / 'seen.json'
    files = [_touch(tmp_path, f'{name}.py') for name in ('one', 'two')]
    transcript = _transcript(tmp_path, [_call('Edit', one) for one in files])

    verdict = claude_gate_code_review(str(files[1]), transcript, SESSION, seen_path=seen)

    assert verdict['block'] is False and 'порог 3' in verdict['why']
    assert claude_gate.claude_gate_asked(SESSION, seen) == 0                 # вопрос не задаривался


def test_three_files_block_once_and_repeat_is_quiet(tmp_path):
    """Партия из трёх держит вопрос ровно один раз: второй вызов той же партии молчит."""
    seen = tmp_path / 'seen.json'
    files = [_touch(tmp_path, f'{name}.py') for name in ('alpha', 'beta', 'gamma')]
    transcript = _transcript(tmp_path, [_call('Edit', one) for one in files])

    first = claude_gate_code_review(str(files[2]), transcript, SESSION, seen_path=seen)
    second = claude_gate_code_review(str(files[2]), transcript, SESSION, seen_path=seen)

    assert first['block'] is True and len(first['found']) == 3
    assert 'файлов кода в партии: 3' in first['why']
    assert second['block'] is False and 'новых файлов 0' in second['why']
    assert claude_gate.claude_gate_asked(SESSION, seen) == 1


def test_batch_with_cyrillic_name_shows_finding(tmp_path):
    """Механика говорит сама: кириллица в имени функции партии — находка с файлом и строкой в замечании."""
    seen = tmp_path / 'seen.json'
    dirty = tmp_path / 'ai_face.py'
    dirty.write_text('def ai_лицо():\n    return 1\n', encoding='utf-8')
    files = [dirty, _touch(tmp_path, 'beta.py'), _touch(tmp_path, 'gamma.py')]
    transcript = _transcript(tmp_path, [_call('Edit', one) for one in files])

    verdict = claude_gate_code_review(str(files[0]), transcript, SESSION, seen_path=seen)

    assert verdict['block'] is True
    hits = [one for one in verdict['lint']['cyrillic'] if one['file'] == str(dirty)]
    assert hits and 'лицо' in hits[0]['word']
    text = claude_gate_code_review_format(verdict)
    assert str(dirty) in text and 'лицо' in text


def test_budget_three_batches_then_silence(tmp_path):
    """Три вопроса в сутки — и тишина: на четвёртую партию застава молчит, хоть порог и взят."""
    seen = tmp_path / 'seen.json'
    transcript = tmp_path / 'transcript.jsonl'

    for batch in range(1, 5):
        files = [_touch(tmp_path, f'b{batch}_f{i}.py') for i in range(3)]
        _write_rows(transcript, [_call('Edit', one) for one in files])

        verdict = claude_gate_code_review(str(files[0]), str(transcript), SESSION, seen_path=seen)

        if batch <= 3:
            assert verdict['block'] is True, f'партия {batch} обязана держать вопрос'
        else:
            assert verdict['block'] is False and 'бюджет исчерпан' in verdict['why']
            assert len(verdict['found']) == 3                    # партию видно, вопроса нет

    assert claude_gate.claude_gate_asked(SESSION, seen) == 3


def test_unwritable_memory_self_disarms(tmp_path, monkeypatch):
    """⚠ Память не пишется — застава снимает себя сама: без счёта вопрос кричал бы на каждую правку."""
    afile = tmp_path / 'afile'
    afile.write_text('x', encoding='utf-8')                      # каталога не будет
    monkeypatch.chdir(tmp_path)                                  # и git-подсказки тоже
    files = [_touch(tmp_path, f'{name}.py') for name in ('u1', 'u2', 'u3')]
    transcript = _transcript(tmp_path, [_call('Edit', one) for one in files])

    verdict = claude_gate_code_review(str(files[0]), transcript, SESSION,
                                      seen_path=afile / 'seen.json')

    assert verdict['block'] is False and 'не записалась' in verdict['why']


def test_valve_releases_without_reading_transcript(tmp_path, monkeypatch):
    """Клапан `CLAUDE_GATE_CODE_REVIEW_PASS=1` — одна правка без вопроса, память не тронута."""
    monkeypatch.setenv(PASS, '1')
    seen = tmp_path / 'seen.json'
    files = [_touch(tmp_path, f'{name}.py') for name in ('v1', 'v2', 'v3')]
    transcript = _transcript(tmp_path, [_call('Edit', one) for one in files])

    verdict = claude_gate_code_review(str(files[0]), transcript, SESSION, seen_path=seen)

    assert verdict['block'] is False and PASS in verdict['why']
    assert claude_gate.claude_gate_asked(SESSION, seen) == 0


def test_format_names_files_and_cuts_after_six(tmp_path):
    """В замечании — первые шесть файлов партии и честное «и ещё N»; не держим — пусто."""
    found = [f'pkg/deep/module_{i}.py' for i in range(8)]
    text = claude_gate_code_review_format({'block': True, 'found': found, 'lint': {}})

    assert found[5] in text and found[6] not in text and '… и ещё 2' in text
    assert 'CLAUDE_GATE_CODE_REVIEW_PASS' in text
    assert claude_gate_code_review_format({'block': False, 'found': found, 'lint': {}}) == ''


def test_look_passes_on_prose_edit(tmp_path):
    """Обвязка на не-код не тратит транскрипт: путь есть, а партии нет — замечания нет."""
    assert gate._look({'session_id': SESSION, 'transcript_path': str(tmp_path / 't.jsonl'),
                       'tool_input': {'file_path': str(tmp_path / 'note.md')}}) == ''


# --- Приватные: ниже всех публичных (code_rules.md, §3) -----------------------

def _call(name, path=None, command=None, notebook_path=None):
    """Строка транскрипта Claude Code: зов инструмента правки (или `Bash`)."""
    tool_input = {}
    if path is not None:
        tool_input['file_path'] = str(path)
    if notebook_path is not None:
        tool_input['notebook_path'] = str(notebook_path)
    if command is not None:
        tool_input['command'] = command

    return {'timestamp': '2026-01-01T00:00:00.000Z',
            'message': {'content': [{'type': 'tool_use', 'name': name, 'input': tool_input}]}}


def _write_rows(spot, rows):
    spot.write_text('\n'.join(json.dumps(one) for one in rows) + '\n', encoding='utf-8')
    return str(spot)


def _transcript(tmp_path, rows):
    return _write_rows(tmp_path / 'transcript.jsonl', rows)


def _touch(tmp_path, name):
    spot = tmp_path / name
    spot.write_text('def helper():\n    return 1\n', encoding='utf-8')
    return spot


if __name__ == '__main__':
    raise SystemExit(pytest.main([__file__, '-q']))
