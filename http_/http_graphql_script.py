"""
GraphQL-операции из JS-файла: собрать запросы из шаблонных строк, тегов и литералов.

В e2e-репозиториях запросы живут не в `.graphql`, а в JS: `export const q =
"заголовок query в шаблонной строке"`, `gql` с тегом, иногда обычная строка
`"query …"`. Этот модуль вытаскивает их тексты с привязкой к файлу и строке —
дальше текст идёт в `http_graphql_document` / `http_graphql_drift`.

Интерполяции `${…}` вырезаются в неразборчивые куски и заменяются токеном
`_interp_N_`: синтаксис запроса от этого не ломается, а проверка схемы считает
такое место непрозрачным и не поднимает ложных ошибок.

⚠ Шаблонные строки ищутся регуляркой: строка с обратным тиком внутри кавычек
или многострочная интерполяция `${ … }` могут сдвинуть строки внутри запроса —
для e2e-репозиториев это редкость, но нумерация строк тогда врёт.
"""
import re
from pathlib import Path

from http_.http_graphql_document import GraphQLOperation, GraphQLOperationError, \
    http_graphql_document_parse

HTTP_GRAPHQL_SCRIPT_TEMPLATE_RE = re.compile(r'`(?:[^`\\]|\\.)*`')
HTTP_GRAPHQL_SCRIPT_QUOTED_RE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)*\'')
HTTP_GRAPHQL_SCRIPT_START_RE = re.compile(
    r'^\s*(query|mutation|subscription|fragment)\b(?:\s+([A-Za-z_]\w*))?')
HTTP_GRAPHQL_SCRIPT_INTERP_RE = re.compile(r'\$\{')


def http_graphql_script_operations(js_text: str, file: str = '') -> list:
    """
    Вытащить GraphQL-операции (и fragments) из текста JS: тексты с файлом и строкой.

    Args:
        js_text: содержимое файла целиком.
        file: путь для отчёта; в текст не пишется.

    Returns:
        `GraphQLOperation` со `.text` = текст запроса (с отступом-прокладкой до
        строки файла) и `.parse_error`, если тело не разобралось.
    """
    found = []
    for regex, offset in ((HTTP_GRAPHQL_SCRIPT_TEMPLATE_RE, 1), (HTTP_GRAPHQL_SCRIPT_QUOTED_RE, 1)):
        for match in regex.finditer(js_text):
            body = match.group(0)[offset:-1]
            start = HTTP_GRAPHQL_SCRIPT_START_RE.match(body)
            if not start:
                continue
            found.extend(_operations_from_body(body, start.group(1), start.group(2) or '',
                                               js_text, match.start() + offset, file))
    return found


def http_graphql_script_operations_from_path(path: str) -> list:
    """To же для файла на диске; читает только содержимое, ничего не пишет."""
    return http_graphql_script_operations(Path(path).read_text(encoding='utf-8'), str(path))


# ------------------------------------------------------------------ детали

def _operations_from_body(body: str, keyword: str, name: str, js_text: str, body_at: int,
                          file: str) -> list:
    """Разобрать одно тело запроса; позиции переводим в строки файла прокладкой из \\n."""
    masked = _interpolations_mask(body)
    combined = '\n' * js_text.count('\n', 0, body_at) + masked
    try:
        operations, fragments = http_graphql_document_parse(combined)
    except GraphQLOperationError as exc:
        return [GraphQLOperation(kind=keyword, name=name, text=combined, pos=exc.pos, file=file,
                                 parse_error=str(exc))]
    for item in operations + fragments:
        item.file = file
    return operations + fragments


def _interpolations_mask(body: str) -> str:
    """`${ … }` → `_interp_N_` (с сохранением переводов строк внутри интерполяции)."""
    parts, count, pos = [], 0, 0
    while True:
        hit = HTTP_GRAPHQL_SCRIPT_INTERP_RE.search(body, pos)
        if not hit:
            parts.append(body[pos:])
            break
        end = _block_end(body, hit.end())
        count += 1
        chunk = body[hit.start():end]
        parts.append(body[pos:hit.start()] + '\n' * chunk.count('\n') + f'_interp_{count}_')
        pos = end
    return ''.join(parts)


def _block_end(body: str, start: int) -> int:
    """Позиция после закрывающей `}` интерполяции; `{` считаем вложенно."""
    level = 1
    for index in range(start, len(body)):
        level += (body[index] == '{') - (body[index] == '}')
        if not level:
            return index + 1
    return len(body)


if __name__ == '__main__':
    import argparse

    _P = argparse.ArgumentParser(description='собрать GraphQL-операции из JS')
    _P.add_argument('file', help='JS-файл')
    _C = _P.parse_args()
    for _op in http_graphql_script_operations_from_path(_C.file):
        _state = f" — не разобрался: {_op.parse_error}" if _op.parse_error else ''
        print(f'{_op.file}:{_op.line}  {_op.kind} {_op.name or "(без имени)"}{_state}')
