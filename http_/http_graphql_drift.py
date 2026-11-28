"""
Дрейф GraphQL-операций против схемы: сверить запросы из JS с SDL/интроспекцией офлайн.

Схема переименовывается (`apm` → `payment_providers`, `DepositAmountRuleInput` →
`PaymentProviderAmountRuleInput`), а e2e молча носит старые имена до первого
`Cannot query field` на прогоне. Этот модуль берёт запросы из JS-кода
(`http_graphql_script`), схему — из SDL-файла или заранее скачанного JSON
интроспекции (сеть не трогает) и отвечает списком расхождений: поля, аргументы,
типы, поля input-литералов, типы переменных — с `файл:строка`, путём от операции
к полю и ближайшим по написанию именем из схемы.

    python -m http_.http_graphql_drift test_data/graphql --schema schema.graphql
    python -m http_.http_graphql_drift tests/ --schema introspection.json --json

⚠ Схему приносит вызывающий: живой обход за ней — не сюда. Места `${…}` из JS
считаются непрозрачными и не проверяются; enum-значения и обязательность полей
input не сверяются (см. docs/http_graphql_drift.md).
"""
import argparse
import difflib
import json
import re
from dataclasses import dataclass, asdict
from pathlib import Path

from http_.http_graphql_document import (GraphQLField, GraphQLFragmentSpread,
                                         GraphQLInlineFragment, GraphQLOperationError,
                                         http_graphql_document_line, http_graphql_document_parse)
from http_.http_graphql_script import http_graphql_script_operations
from http_.http_graphql_schema import (http_graphql_schema_parse,
                                       http_graphql_schema_from_introspection)

HTTP_GRAPHQL_DRIFT_ROOTS = {'query': 'Query', 'mutation': 'Mutation',
                            'subscription': 'Subscription'}
HTTP_GRAPHQL_DRIFT_BUILTINS = {'Int', 'Float', 'String', 'Boolean', 'ID'}
HTTP_GRAPHQL_DRIFT_INTERP_PREFIX = '_interp_'
HTTP_GRAPHQL_DRIFT_JS_EXTS = {'.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx'}
HTTP_GRAPHQL_DRIFT_GRAPHQL_EXTS = {'.graphql', '.gql'}
HTTP_GRAPHQL_DRIFT_SKIP_DIRS = {'node_modules', '.git', 'dist', 'build', 'vendor'}


@dataclass
class GraphQLDriftProblem:
    """Одно расхождение: род (`поле|аргумент|тип|поле input|тип переменной|переменная|фрагмент|разбор`)."""
    kind: str
    file: str
    line: int
    operation: str
    path: str
    message: str
    suggestion: str = ''

    def to_dict(self) -> dict:
        return asdict(self)


def http_graphql_drift_schema_load(path: str) -> tuple[dict, dict]:
    """
    Прочитать схему офлайн: SDL `.graphql` или JSON интроспекции → (типы, корни).

    Returns:
        (`{имя: {kind, fields, values}}` из `http_graphql_schema_parse`,
        `{'query': 'Query', …}` — из блока `schema`, если он в файле есть).
    """
    text = Path(path).read_text(encoding='utf-8')
    stripped = text.lstrip()
    if stripped.startswith('{') and ('__schema' in text or '__type' in text or 'data' in text):
        sdl = http_graphql_schema_from_introspection(stripped)
    else:
        sdl = text
    roots = {}
    block = re.search(r'\bschema\s*\{([^}]*)\}', sdl)
    if block:
        roots = {key.lower(): name for key, name in
                 re.findall(r'(query|mutation|subscription)\s*:\s*(\w+)', block.group(1))}
    return http_graphql_schema_parse(sdl), roots


def http_graphql_drift_collect(paths: list) -> tuple[list, list]:
    """
    Собрать операции и fragments из файлов и каталогов (рекурсивно, только чтение).

    JS тянется через `http_graphql_script` (шаблонные строки, теги, литералы),
    `.graphql` разбирается как документ целиком.

    Returns:
        (`операции`, `fragments`) — с заполненными `.file` и позициями.
    """
    operations, fragments = [], []
    for path in paths:
        for file in _source_files(Path(path)):
            if file.suffix.lower() in HTTP_GRAPHQL_DRIFT_GRAPHQL_EXTS:
                try:
                    ops, frags = http_graphql_document_parse(file.read_text(encoding='utf-8'))
                except GraphQLOperationError:
                    continue
                for item in ops + frags:
                    item.file = str(file)
                operations += ops
                fragments += frags
            else:
                items = http_graphql_script_operations(file.read_text(encoding='utf-8'),
                                                      str(file))
                operations += [i for i in items if i.kind != 'fragment']
                fragments += [i for i in items if i.kind == 'fragment']
    return operations, fragments


def http_graphql_drift_check_js(js_text: str, types: dict, roots: dict | None = None,
                                file: str = '') -> list:
    """
    Проверить JS-текст против схемы: собрать операции и сверить одним вызовом.

    Если ни одной шаблонной строки не нашлось, текст пробуется как голо GraphQL-документ.
    """
    items = http_graphql_script_operations(js_text, file)
    if not items:
        try:
            operations, fragments = http_graphql_document_parse(js_text)
        except GraphQLOperationError as exc:
            return [GraphQLDriftProblem('разбор', file,
                                        http_graphql_document_line(js_text, exc.pos), '', '',
                                        str(exc))]
        items = operations + fragments
    fragments = [op for op in items if op.kind == 'fragment']
    return http_graphql_drift_check([op for op in items if op.kind != 'fragment'],
                                    fragments, types, roots)


def http_graphql_drift_check(operations: list, fragments: list, types: dict,
                             roots: dict | None = None) -> list:
    """
    Сверить собранные операции с типами схемы; вернуть список `GraphQLDriftProblem`.

    Fragments проверяются по объявлению один раз, спреды — на наличие; циклы
    фрагментов так не бесконечатся.
    """
    ctx = _Ctx(types, {**HTTP_GRAPHQL_DRIFT_ROOTS, **(roots or {})},
               {f.name: f for f in fragments if f.name})
    problems = []
    for operation in operations:
        _operation_check(operation, ctx, problems)
    for fragment in fragments:
        _fragment_check(fragment, ctx, problems)
    problems.sort(key=lambda p: (p.file, p.line, p.kind))
    return problems


# ------------------------------------------------------------------ детали

class _Ctx:
    """Кэш проверки: типы схемы, корни и реестр фрагментов на весь прогон."""

    def __init__(self, types: dict, roots: dict, fragments: dict):
        self.types = types
        self.roots = roots
        self.fragments = fragments
        self.checked_fragments = set()


def _operation_check(operation, ctx: _Ctx, problems: list) -> None:
    if operation.parse_error:
        _add(problems, 'разбор', operation, operation.pos, operation.name or operation.kind,
             '', operation.parse_error)
        return
    root = ctx.roots.get(operation.kind)
    if root not in ctx.types:
        _add(problems, 'тип', operation, operation.line, operation.name or operation.kind, '',
             f'в схеме нет корневого типа {root!r} для {operation.kind}')
        return
    variables = {v.name: v for v in operation.variables}
    for variable in operation.variables:
        _type_known(variable.type, ctx, problems, operation, variable.pos,
                    f'тип переменной ${variable.name}', path=operation.name or operation.kind)
    _selections_walk(operation.selections, root, operation.name or operation.kind,
                     ctx, variables, operation, problems)


def _fragment_check(fragment, ctx: _Ctx, problems: list) -> None:
    if fragment.parse_error:
        _add(problems, 'разбор', fragment, fragment.pos, fragment.name or 'fragment', '',
             fragment.parse_error)
        return
    if not fragment.name or fragment.name in ctx.checked_fragments:
        return
    ctx.checked_fragments.add(fragment.name)
    if _opaque(fragment.type_name):
        return
    if _type_known(fragment.type_name, ctx, problems, fragment, fragment.pos,
                   f'тип фрагмента {fragment.name}', path=f'fragment {fragment.name}') is None:
        return
    _selections_walk(fragment.selections, fragment.type_name, f'fragment {fragment.name}',
                     ctx, {}, fragment, problems)


def _selections_walk(selections: list, type_name: str, path: str, ctx: _Ctx,
                     variables: dict, operation, problems: list) -> None:
    entry = ctx.types.get(type_name)
    if entry is None and type_name in HTTP_GRAPHQL_DRIFT_BUILTINS:
        entry = {'kind': 'scalar', 'fields': {}}     # скаляр: любое поле — ошибка
    if entry is None:
        return
    for selection in selections:
        if isinstance(selection, GraphQLField):
            _field_check(selection, entry, type_name, path, ctx, variables, operation, problems)
        elif isinstance(selection, GraphQLInlineFragment):
            condition = selection.type_name or type_name
            if _opaque(condition) or _type_known(condition, ctx, problems, operation,
                                                selection.pos, 'условие inline-фрагмента',
                                                path=path) is None:
                continue
            _selections_walk(selection.selections, condition, path, ctx, variables,
                             operation, problems)
        elif isinstance(selection, GraphQLFragmentSpread):
            if _opaque(selection.name) or selection.name in ctx.fragments:
                continue
            _add(problems, 'фрагмент', operation, selection.pos,
                 operation.name or operation.kind, path,
                 f'fragment {selection.name} нигде не объявлен')


def _field_check(field: GraphQLField, entry: dict, type_name: str, path: str, ctx: _Ctx,
                 variables: dict, operation, problems: list) -> None:
    if field.name == '__typename' or _opaque(field.name):
        return
    if entry['kind'] in ('union', 'enum', 'scalar'):
        _add(problems, 'поле', operation, field.pos, operation.name or operation.kind,
             f'{path}.{field.response_name}',
             f'из {entry["kind"]} {type_name} поле {field.name!r} не выбирается')
        return
    fields = entry['fields']
    if field.name not in fields:
        _add(problems, 'поле', operation, field.pos, operation.name or operation.kind,
             f'{path}.{field.response_name}',
             f'в {type_name} нет поля {field.name!r}', _suggest(field.name, fields))
        return
    definition = fields[field.name]
    for argument in field.args:
        if argument.name in definition['args']:
            _value_check(argument.value, definition['args'][argument.name],
                         f'{path}.{field.response_name}({argument.name})', ctx, variables,
                         operation, argument.pos, problems)
        else:
            _add(problems, 'аргумент', operation, argument.pos, operation.name or operation.kind,
                 f'{path}.{field.response_name}({argument.name})',
                 f'у {type_name}.{field.name} нет аргумента {argument.name!r}',
                 _suggest(argument.name, definition['args']))
    returned = _base(definition['type'])
    if _opaque(returned) or not field.selections:
        return
    if _type_known(returned, ctx, problems, operation, field.pos,
                   f'тип возврата поля {field.name}', path=path) is None:
        return
    _selections_walk(field.selections, returned, f'{path}.{field.response_name}', ctx,
                     variables, operation, problems)


def _value_check(value, expected: str, path: str, ctx: _Ctx, variables: dict,
                 operation, pos: int, problems: list) -> None:
    if _opaque(expected) or not expected:
        return
    if value.kind == 'variable':
        variable = variables.get(value.value)
        if variable is None:
            _add(problems, 'переменная', operation, value.pos, operation.name or operation.kind,
                 path, f'переменная ${value.value} не объявлена')
            return
        if _opaque(_base(variable.type)):
            return
        reason = _variable_compatible(variable, expected)
        if reason:
            _add(problems, 'тип переменной', operation, value.pos,
                 operation.name or operation.kind, path,
                 f'${variable.name}: {variable.type} против {expected} — {reason}',
                 _suggest(_base(variable.type), ctx.types))
        return
    if _opaque(_base(expected)):
        return
    entry = ctx.types.get(_base(expected))
    if value.kind == 'list':
        item_type = expected[1:-1] if expected.startswith('[') else expected
        for item in value.items:
            _value_check(item, item_type, path, ctx, variables, operation, item.pos, problems)
        return
    if value.kind == 'object':
        if entry is None:
            return
        if entry['kind'] != 'input':
            _add(problems, 'тип', operation, pos, operation.name or operation.kind, path,
                 f'литерал {path} приложен не к input-типу ({entry["kind"]} {_base(expected)})')
            return
        for item in value.items:
            if _opaque(item.name):
                continue
            if item.name not in entry['fields']:
                _add(problems, 'поле input', operation, item.pos,
                     operation.name or operation.kind, f'{path}.{item.name}',
                     f'в {entry["kind"]} {_base(expected)} нет поля {item.name!r}',
                     _suggest(item.name, entry['fields']))
            else:
                _value_check(item.value, entry['fields'][item.name]['type'],
                             f'{path}.{item.name}', ctx, variables, operation, item.pos,
                             problems)


def _variable_compatible(variable, expected: str) -> str:
    """Почему тип переменной не проходит в аргумент `expected`; '' — совместимы."""
    def walk(var_t: str, arg_t: str) -> str:
        if arg_t.endswith('!'):
            if var_t.endswith('!'):
                return walk(var_t[:-1], arg_t[:-1])
            if variable.default is not None:
                return walk(var_t, arg_t[:-1])
            return 'аргумент требует ненулевой тип, переменная допускает null'
        if var_t.endswith('!'):
            return walk(var_t[:-1], arg_t)
        if arg_t.startswith('['):
            if not var_t.startswith('['):
                return 'аргумент — список, переменная нет'
            return walk(var_t[1:-1], arg_t[1:-1])
        if var_t.startswith('['):
            return 'переменная — список, аргумент нет'
        return '' if var_t == arg_t else 'разные базовые типы'

    return walk(variable.type, expected)


def _type_known(type_str: str, ctx: _Ctx, problems: list, operation, pos: int,
                what: str, path: str) -> str | None:
    """Проверить, что базовый тип строки существует в схеме; вернуть его имя или None."""
    base = _base(type_str)
    if _opaque(base) or base in HTTP_GRAPHQL_DRIFT_BUILTINS or base in ctx.types:
        return base
    _add(problems, 'тип', operation, pos, operation.name or operation.kind, path,
         f'{what}: тип {base!r} неизвестен схеме', _suggest(base, ctx.types))
    return None


def _add(problems: list, kind: str, operation, pos: int, operation_name: str, path: str,
         message: str, suggestion: str = '') -> None:
    problems.append(GraphQLDriftProblem(
        kind=kind, file=operation.file, line=_operation_line(operation, pos),
        operation=operation_name, path=path, message=message, suggestion=suggestion))


def _operation_line(operation, pos: int) -> int:
    return operation.text.count('\n', 0, min(pos, len(operation.text))) + 1


def _suggest(name: str, candidates) -> str:
    """Ближайшее по написанию имя из схемы; пустая строка — если похожего нет."""
    names = list(candidates)
    for needle, pool in ((name, names),
                         (name.lower(), {c.lower(): c for c in names}),
                         (name.replace('_', '').lower(),
                          {c.replace('_', '').lower(): c for c in names})):
        keys = list(pool) if isinstance(pool, dict) else pool
        found = difflib.get_close_matches(needle, keys, n=5, cutoff=0.6)
        # чистое укорочение имени — почти всегда другой тип; при переименовании
        # полезнее кандидат, который не содержится в исходном имени
        better = [c for c in found if c.casefold() not in needle.casefold()
                  and needle.casefold() not in c.casefold()]
        if better:
            return pool[better[0]] if isinstance(pool, dict) else better[0]
        if found:
            return pool[found[0]] if isinstance(pool, dict) else found[0]
    return ''


def _opaque(name: str) -> bool:
    return bool(name) and name.startswith(HTTP_GRAPHQL_DRIFT_INTERP_PREFIX)


def _base(type_str: str) -> str:
    return re.sub(r'[\[\]!\s]', '', type_str)


def _source_files(path: Path) -> list:
    if path.is_file():
        return [path]
    found = []
    for candidate in sorted(path.rglob('*')):
        if any(part in HTTP_GRAPHQL_DRIFT_SKIP_DIRS for part in candidate.parts):
            continue
        if candidate.is_file() and candidate.suffix.lower() in (
                HTTP_GRAPHQL_DRIFT_JS_EXTS | HTTP_GRAPHQL_DRIFT_GRAPHQL_EXTS) \
                and not candidate.name.endswith('.min.js'):
            found.append(candidate)
    return found


def _digest(problems: list, operations: list, limit: int) -> str:
    files = len({p.file for p in problems})
    lines = [f'проверено операций: {len(operations)}, проблем: {len(problems)}'
             + (f' в {files} файлах' if problems else '')]
    lines += [f'{p.file}:{p.line}  {p.kind}  {p.path or p.operation}  {p.message}'
              + (f' (подсказка: {p.suggestion})' if p.suggestion else '')
              for p in problems[:limit]]
    if len(problems) > limit:
        lines.append(f'… ещё {len(problems) - limit}')
    return '\n'.join(lines)


def main() -> None:
    """CLI: python -m http_.http_graphql_drift ИСТОЧНИК… --schema ФАЙЛ [--json] [--limit N]"""
    parser = argparse.ArgumentParser(description='дрейф GraphQL-операций против схемы')
    parser.add_argument('sources', nargs='+', help='JS-файлы, .graphql или каталоги')
    parser.add_argument('--schema', required=True,
                        help='schema.graphql или JSON результата интроспекции')
    parser.add_argument('--json', action='store_true', help='проблемы списком JSON')
    parser.add_argument('--limit', type=int, default=10, help='строк в человекочитаемом выводе')
    arguments = parser.parse_args()
    types, roots = http_graphql_drift_schema_load(arguments.schema)
    operations, fragments = http_graphql_drift_collect(arguments.sources)
    problems = http_graphql_drift_check(operations, fragments, types, roots)
    if arguments.json:
        print(json.dumps([problem.to_dict() for problem in problems], ensure_ascii=False,
                         indent=1))
    else:
        print(_digest(problems, operations, arguments.limit))
    raise SystemExit(1 if problems else 0)


if __name__ == '__main__':
    main()
