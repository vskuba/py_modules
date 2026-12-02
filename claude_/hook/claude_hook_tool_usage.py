"""
Хук `PostToolUse` на Bash: запуски инструментов из команды агента — в журнал статистики.

Без него журнал `tool_usage` видел только `bin/cai` и поиск: модуль общего слоя через
`python -m`, импорт в скрипте и консольный скрипт (`dsh-board`) в статистику не попадали.
Разбор команды и запись — `tool_/tool_usage_bash.py`; хук ход не держит никогда: сбой
записи молчит, статистика — подсказка, а не застава.

    echo '{"session_id":"s","cwd":".","tool_name":"Bash","tool_input":{"command":"python -m code_.code_import a.py"}}' \\
        | python3 claude_/hook/claude_hook_tool_usage.py
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from claude_.hook.claude_hook import claude_hook_run  # noqa: E402
from tool_.tool_usage_bash import tool_usage_bash_log  # noqa: E402


def claude_hook_tool_usage_check(data: dict) -> str:
    """Записать запуски из команды; замечаний нет никогда — пустая строка пропускает вызов."""
    tool_usage_bash_log(data)
    return ''


if __name__ == '__main__':
    sys.exit(claude_hook_run(('Bash', 'bash'), claude_hook_tool_usage_check))
