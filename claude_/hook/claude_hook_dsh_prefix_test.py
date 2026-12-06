"""Тесты хука префикса `d ` на `UserPromptSubmit`: узнавание задачи субагенту и текст инструкции.

Хук ничего не запускает и не блокирует — он решает только «подставлять ли в контекст
указание отдать задачу ферме». Проверяются две вещи: какие сообщения считаются префиксом
(и какие — нет, чтобы обычное сообщение не уезжало субагенту) и что в тексте инструкции
доходит до модели без потерь: папка текущей сессии и сам текст задачи.
"""
import io
import json
import sys

import pytest

from claude_.hook import claude_hook_dsh_prefix as hook

TASK = 'посмотри новости за 24 часа'


def _run_main(monkeypatch, capsys, stdin_text):
    monkeypatch.setattr(sys, 'stdin', io.StringIO(stdin_text))
    code = hook.main()
    return code, capsys.readouterr().out


# ————— что считается задачей субагенту —————

@pytest.mark.parametrize('prompt', ['d ' + TASK, 'd: ' + TASK, '  d  ' + TASK, 'D ' + TASK,
                                    'd\t' + TASK, 'd:  ' + TASK, 'd\n' + TASK])
def test_prefix_forms_are_recognized(prompt):
    assert hook.claude_hook_dsh_prefix_context(prompt, '/proj') != '', prompt


@pytest.mark.parametrize('prompt', [
    '', None, 'd', 'd ', 'd:', 'd.. ' + TASK,                    # после буквы нужен разделитель и текст
    'download the file', 'double check', 'dd ' + TASK, 'debug',  # `d` как начало слова — не префикс
    'дедлайн', 'подскажи ' + TASK, 'сначала x, потом d ' + TASK,  # не в начале сообщения
])
def test_ordinary_messages_are_not_tasks_for_a_subagent(prompt):
    """Обычное сообщение не должно уехать субагенту: инструкция — только за префиксом."""
    assert hook.claude_hook_dsh_prefix_context(prompt, '/proj') == '', prompt


def test_task_text_reaches_the_model_unchanged():
    context = hook.claude_hook_dsh_prefix_context(f'd   {TASK}   ', '/proj')
    assert context.endswith(f'Текст задачи без префикса: {TASK}')


def test_multiline_task_survives_whole():
    """Задача в несколько строк — одна задача, а не три сообщения: второй круг строк не теряется."""
    context = hook.claude_hook_dsh_prefix_context('d разбор логов\nи сводка в файл', '/proj')
    assert 'разбор логов\nи сводка в файл' in context


# ————— текст инструкции —————

def test_instruction_says_do_not_do_it_yourself():
    context = hook.claude_hook_dsh_prefix_context('d ' + TASK, '/proj')
    assert 'Не выполняй её сам' in context


def test_folder_of_the_current_session_goes_into_the_command():
    """Рабочая папка карточки — папка сессии: она подставляется в `dsh-board new`."""
    context = hook.claude_hook_dsh_prefix_context('d ' + TASK, '/my project')
    assert 'dsh-board new "/my project"' in context


def test_instruction_keeps_the_follow_up_channel():
    """Карточку не архивировать: в ней можно продолжить разговор — хук об этом говорит."""
    context = hook.claude_hook_dsh_prefix_context('d ' + TASK, '/proj')
    assert 'dsh-board new' in context and 'dsh-board ask' in context


# ————— main: конверт ответа хука —————

def test_main_wraps_the_instruction_into_hook_output(monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, json.dumps({'prompt': 'd ' + TASK, 'cwd': '/proj'}))
    payload = json.loads(out)
    assert code == 0
    assert payload['hookSpecificOutput']['hookEventName'] == 'UserPromptSubmit'
    assert TASK in payload['hookSpecificOutput']['additionalContext']
    assert '/proj' in payload['hookSpecificOutput']['additionalContext']


def test_main_without_prefix_prints_nothing(monkeypatch, capsys):
    """Без префикса никакого `additionalContext` модели: пустой вывод — обычный ход."""
    assert _run_main(monkeypatch, capsys, json.dumps({'prompt': TASK, 'cwd': '/proj'})) == (0, '')


def test_main_without_cwd_points_at_the_current_folder(monkeypatch, capsys):
    """`cwd` может не прийти — карточка заводится в текущей папке, а не в пустом пути."""
    code, out = _run_main(monkeypatch, capsys, json.dumps({'prompt': 'd ' + TASK}))
    assert code == 0
    assert 'dsh-board new "."' in json.loads(out)['hookSpecificOutput']['additionalContext']


def test_main_silent_on_unparsable_input(monkeypatch, capsys):
    assert _run_main(monkeypatch, capsys, '{"prompt": ') == (0, '')


def test_main_silent_when_prompt_key_missing(monkeypatch, capsys):
    assert _run_main(monkeypatch, capsys, json.dumps({'cwd': '/proj'})) == (0, '')
