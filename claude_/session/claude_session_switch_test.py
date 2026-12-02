"""Подсказка колонки инструментов: списки по проектам — проект сверху, общий слой ниже."""
from claude_.session import claude_session_switch as switch


def test_tools_tip_lists_project_first_then_shared_layer():
    tools = {'runs': 4, 'finds': 1, 'failed': 0, 'tools': {'web_.web_shot': 3, 'db_.db_query': 1},
             'projects': {'cai': {'db_.db_query': 1}, 'py_modules': {'web_.web_shot': 3}}}
    text = switch._claude_session_switch_tools_block('Эта сессия', tools)
    assert text.index('Проект cai') < text.index('db_.db_query') < text.index('Универсальные — py_modules') \
        < text.index('web_.web_shot')


def test_tools_tip_without_projects_keeps_one_list():
    text = switch._claude_session_switch_tools_block('Эта сессия', {'runs': 1, 'tools': {'a_.a_x': 1}})
    assert '<br>1. a_.a_x — 1' in text and 'Проект' not in text
