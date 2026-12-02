"""
Сколько инструментов запустила сессия Claude Code — счёт журнала `tool_usage` по её номеру.

Номер сессии пишет сам `tool_usage_log`: Claude Code кладёт его в окружение команд
(`CLAUDE_CODE_SESSION_ID`), и запуск из сессии уносит его в журнал без участия вызывающего.
Записи без номера (до этой правки, запуск руками из терминала) не считаются ничьими.

    python -m tool_.tool_usage_session <sessionId>    # сводка одной сессии
"""
import json
import os
import sys
from collections import Counter
from pathlib import Path

from tool_.tool_usage import TOOL_USAGE_FILE

# Сколько байт хвоста журнала читать: таблица сессий зовёт счёт раз в ~2 с, журнал растёт
# без конца — старые записи живым сессиям не принадлежат.
TOOL_USAGE_SESSION_TAIL = 4 * 1024 * 1024


def tool_usage_session_counts(path: str = '') -> dict:
    """
    Инструменты по сессиям Claude Code: сколько запусков и поисков сделала каждая и чего именно.

    ⚠ Запуск попадает в журнал, только если его пишет обёртка проекта (`bin/cai`), а поиск —
    если идёт через `ToolFindProject.search` или `tool_find`; прямой `python -m пакет.модуль`
    журнал не видит. Ошибка чтения — пустой словарь, не исключение: счёт — подсказка.

    Returns:
        `{sessionId: {'runs': N, 'finds': N, 'failed': N, 'tools': {'pkg.mod': N}}}`.
    """
    target = Path(path or os.environ.get('TOOL_USAGE_FILE') or TOOL_USAGE_FILE)
    try:
        with open(target, 'rb') as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - TOOL_USAGE_SESSION_TAIL))
            raw = handle.read()
    except OSError:
        return {}
    lines = raw.decode('utf-8', errors='replace').splitlines()
    if size > TOOL_USAGE_SESSION_TAIL and lines:
        lines = lines[1:]  # первая строка хвоста — обрывок
    out = {}
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        session = event.get('session') if isinstance(event, dict) else None
        if not session:
            continue
        item = out.setdefault(session, {'runs': 0, 'finds': 0, 'failed': 0, 'tools': Counter()})
        if event.get('kind') == 'run':
            item['runs'] += 1
            item['failed'] += 1 if event.get('rc') else 0
            item['tools'][str(event.get('name') or '?')] += 1
        elif event.get('kind') == 'find':
            item['finds'] += 1
    for item in out.values():
        item['tools'] = dict(item['tools'].most_common())
    return out


if __name__ == '__main__':
    counts = tool_usage_session_counts()
    wanted = sys.argv[1:] or list(counts)
    print(json.dumps({sid: counts.get(sid, {}) for sid in wanted}, ensure_ascii=False, indent=1))
