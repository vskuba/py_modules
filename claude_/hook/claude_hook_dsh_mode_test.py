"""Тесты хука режима DSH на `UserPromptSubmit`: что класть в контекст хода и когда менять режим.

Дом — `tmp_path` через `HOME`, признак «зовут из агента самого harness'а» подменён: ни
`~/.claude`, ни `~/.cache`, ни `/proc` не трогаются. Проверяется решение хука — какое
правило попало в контекст и записи ли переключатель, — а не то, что моки были вызваны.
"""
import io
import json
import sys

import pytest

from claude_.hook import claude_hook_dsh_mode as hook
from dsh_ import dsh_mode
from dsh_.dsh_mode import DSH_MODE_RULE_INSIDE, dsh_mode_get, dsh_mode_rule, dsh_mode_set

SID = 'abc-123'
CARD = 'continuous-aaaa1111-2222-3333-4444-555566667777'


@pytest.fixture(autouse=True)
def home(tmp_path, monkeypatch):
    """`~` — в tmp; обе приметы harness'а (окружение и предок `dsh`) выключены."""
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.delenv(dsh_mode.DSH_MODE_INSIDE_ENV, raising=False)
    monkeypatch.setattr(dsh_mode, '_ancestor_is_dsh', lambda limit=12: False)
    return tmp_path


def _run_main(monkeypatch, capsys, stdin_text):
    monkeypatch.setattr(sys, 'stdin', io.StringIO(stdin_text))
    code = hook.main()
    return code, capsys.readouterr().out


def _context(**data):
    return hook.claude_hook_dsh_mode_context(data)


# ————— ход субагента: правило другое —————

def test_harness_agent_gets_the_do_it_yourself_rule():
    """Внутри агента DSH правила «отдавай субагентам» не к месту — оно вредно."""
    assert _context(session_id=CARD, prompt='привет') == DSH_MODE_RULE_INSIDE


def test_harness_agent_marked_by_environment_variable(home, monkeypatch):
    """Без `continuous-` id признак даёт окружение harness'а — правило то же."""
    monkeypatch.setenv(dsh_mode.DSH_MODE_INSIDE_ENV, 'acceptEdits')
    assert _context(session_id=SID, prompt='привет') == DSH_MODE_RULE_INSIDE


def test_switch_inside_harness_agent_changes_nothing(home):
    """Субагент не вправе переключать режим фермы: правило «сам» и ни одного файла."""
    assert _context(session_id=CARD, prompt='/dsh free') == DSH_MODE_RULE_INSIDE
    assert not (home / '.cache/dsh-mode').exists()


# ————— переключатель `/dsh <режим>` —————

def test_switch_writes_the_session_mode_and_reports_it(home):
    """`/dsh free` хук исполняет сам: файл записан, модели остаётся подтвердить."""
    context = _context(session_id=SID, prompt='/dsh free')
    assert 'FREE' in context and 'переключил' in context
    assert context.endswith(dsh_mode_rule('free'))
    assert dsh_mode_get(SID) == 'free'
    assert (home / '.cache/dsh-mode' / SID).read_text(encoding='utf-8').strip() == 'free'


@pytest.mark.parametrize('prompt, mode', [('/dsh high', 'high'), ('dsh off', 'off'),
                                          ('/DSH OFF', 'off'), ('  /dsh Free \n', 'free')])
def test_switch_forms_written_once(home, prompt, mode):
    """Слэш и регистр не важны: режим сменился ровно тот, что назван."""
    assert mode.upper() in _context(session_id=SID, prompt=prompt)
    assert dsh_mode_get(SID) == mode


def test_message_mentioning_the_command_does_not_switch(home):
    """`/dsh free now` — не переключатель: режим обязан остаться прежним."""
    dsh_mode_set('off', session=SID)
    assert 'OFF' in _context(session_id=SID, prompt='/dsh free now')
    assert dsh_mode_get(SID) == 'off'


def test_switch_without_a_session_id_writes_nothing(home):
    """Нет `session_id` — нечего писать; ход получает правило по умолчанию, а не чужой режим."""
    assert 'HIGH' in _context(prompt='/dsh off')
    assert dsh_mode_get('') == 'high'
    assert not (home / '.cache/dsh-mode').exists()


# ————— обычное сообщение: правило текущего режима —————

@pytest.mark.parametrize('mode', ['high', 'free', 'off'])
def test_plain_message_carries_the_session_rule(home, mode):
    dsh_mode_set(mode, session=SID)
    context = _context(session_id=SID, prompt='разбери логи')
    assert mode.upper() in context
    assert context == dsh_mode_rule(mode)


def test_session_mode_beats_the_default_file(home):
    dsh_mode_set('off', default=True)
    dsh_mode_set('free', session=SID)
    assert 'FREE' in _context(session_id=SID, prompt='привет')


def test_default_file_covers_sessions_without_their_own(home):
    dsh_mode_set('off', default=True)
    assert 'OFF' in _context(session_id='new-session-9', prompt='привет')


def test_garbage_in_mode_file_falls_back_to_default_rule(home):
    """Мусор в файле режима — не поломка: правило умолчания, а не исключение."""
    (home / '.cache/dsh-mode').mkdir(parents=True)
    (home / '.cache/dsh-mode' / SID).write_text('banana\n', encoding='utf-8')
    assert _context(session_id=SID, prompt='привет') == dsh_mode_rule('high')


def test_message_without_a_prompt_key_is_just_the_rule(home):
    assert _context(session_id=SID) == dsh_mode_rule('high')


# ————— main: конверт ответа хука —————

def test_main_wraps_the_rule_into_hook_output(home, monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, json.dumps({'session_id': SID, 'prompt': 'привет'}))
    payload = json.loads(out)
    assert code == 0
    assert payload['hookSpecificOutput']['hookEventName'] == 'UserPromptSubmit'
    assert 'HIGH' in payload['hookSpecificOutput']['additionalContext']


def test_main_switches_mode_through_stdin(home, monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, json.dumps({'session_id': SID, 'prompt': '/dsh off'}))
    assert code == 0 and dsh_mode_get(SID) == 'off'
    assert 'OFF' in json.loads(out)['hookSpecificOutput']['additionalContext']


def test_main_silent_on_unparsable_input(home, monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, 'не json')
    assert (code, out) == (0, '')


def test_main_never_holds_the_turn(home, monkeypatch, capsys):
    """⚠ Любая своя поломка — код 0 и пусто: хук режима не имеет права держать ход."""
    monkeypatch.setattr(hook, 'dsh_mode_rule', lambda mode: (_ for _ in ()).throw(RuntimeError('нет файла')))
    assert _run_main(monkeypatch, capsys, json.dumps({'session_id': SID, 'prompt': 'привет'})) == (0, '')
