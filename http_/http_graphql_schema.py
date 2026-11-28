"""
Схема GraphQL из SDL-файла: что умеют мутации и запросы, без интроспекции.

Интроспекцию серверы закрывают (`introspection disabled`), а гадать имена мутаций
перебором — вечер. Если рядом лежит исходник клиента или сервера с `schema.graphql`,
то вся схема уже есть на диске: этот модуль разбирает её (без `graphql-core`, одной
регуляркой по блокам) и отвечает на вопросы «какие мутации есть», «что у `deleteX`
в аргументах», «из чего состоит `FooInput`».

    python -m http_.http_graphql_schema schema.graphql                       # мутации и запросы
    python -m http_.http_graphql_schema schema.graphql --find cascad         # поиск по подстроке
    python -m http_.http_graphql_schema schema.graphql --show createClearer  # сигнатура + input-типы

⚠ Файл схемы может отставать от сервера: сверяй дату коммита файла и пробным запросом
(`Cannot query field` — поля на сервере нет).
"""
import argparse
import json
import re
from pathlib import Path

HTTP_GRAPHQL_SCHEMA_BLOCK_RE = re.compile(
    r'^\s*(extend\s+)?(type|input|interface|enum|union|scalar)\s+(\w+)([^{\n]*)(?:\{|$)', re.M)
HTTP_GRAPHQL_SCHEMA_FIELD_RE = re.compile(
    r'(\w+)\s*(?:\(([^)]*)\))?\s*:\s*([^\s@=][^\n@]*)')
HTTP_GRAPHQL_SCHEMA_ROOTS = ('Query', 'Mutation', 'Subscription')
HTTP_GRAPHQL_SCHEMA_INTROSPECTION_BUILTINS = {'Int', 'Float', 'String', 'Boolean', 'ID'}


def http_graphql_schema_parse(sdl: str) -> dict:
    """
    Разобрать текст SDL в словарь типов.

    Args:
        sdl: содержимое `schema.graphql`.

    Returns:
        `{имя: {'kind': 'type'|'input'|'enum'|..., 'fields': {поле: {'args': {имя: тип},
        'type': тип}}, 'values': [значения enum]}}`. Описания и комментарии отброшены.
    """
    text = re.sub(r'"""(?:.|\n)*?"""', '', sdl)
    text = re.sub(r'^\s*"(?:[^"\\\n]|\\.)*"\s*$', '', text, flags=re.M)
    text = re.sub(r'#[^\n]*', '', text)
    types = {}
    for match in HTTP_GRAPHQL_SCHEMA_BLOCK_RE.finditer(text):
        _extend, kind, name, _rest = match.groups()
        entry = types.setdefault(name, {'kind': kind, 'fields': {}, 'values': []})
        if not match.group(0).rstrip().endswith('{'):
            continue
        body = _http_graphql_schema_body(text, match.end())
        if kind == 'enum':
            entry['values'] += re.findall(r'\w+', body)
            continue
        for field in HTTP_GRAPHQL_SCHEMA_FIELD_RE.finditer(body):
            fname, args, ftype = field.groups()
            entry['fields'][fname] = {'args': _http_graphql_schema_args(args or ''),
                                      'type': ftype.strip().rstrip(',')}
    return types


def http_graphql_schema_find(types: dict, text: str, roots: tuple = HTTP_GRAPHQL_SCHEMA_ROOTS) -> list:
    """
    Поиск по подстроке (без регистра): поля корневых типов и сами типы.

    Returns:
        Строки `Mutation.deleteClearer(clearerUuid: ID!): Clearer` и `input ManualCascadingInput`.
    """
    needle = text.lower()
    found = []
    for root in roots:
        for fname, field in types.get(root, {}).get('fields', {}).items():
            if needle in fname.lower():
                found.append(f'{root}.{_http_graphql_schema_signature(fname, field)}')
    for name, entry in types.items():
        if name not in roots and needle in name.lower():
            found.append(f'{entry["kind"]} {name}')
    return found


def http_graphql_schema_show(types: dict, name: str, depth: int = 2) -> str:
    """
    Описание поля корня (`createClearer`) или типа (`ClearerInput`) с раскрытыми input-типами.

    Args:
        name: имя поля Query/Mutation или тип.
        depth: на сколько уровней раскрывать вложенные input/enum.

    Raises:
        KeyError: такого поля или типа в схеме нет.
    """
    for root in HTTP_GRAPHQL_SCHEMA_ROOTS:
        field = types.get(root, {}).get('fields', {}).get(name)
        if field:
            lines = [f'{root}.{_http_graphql_schema_signature(name, field)}']
            seen = set()
            for tname in [*field['args'].values(), field['type']]:
                lines += _http_graphql_schema_expand(types, _http_graphql_schema_base(tname),
                                                     depth, seen)
            return '\n'.join(lines)
    if name in types:
        return '\n'.join(_http_graphql_schema_expand(types, name, depth, set()))
    raise KeyError(f'в схеме нет ни поля {name!r}, ни типа {name!r}')


def http_graphql_schema_from_introspection(introspection: dict | str) -> str:
    """
    Из результата интроспекции (ответ `{__schema{…}}` или файл JSON) собрать SDL-текст.

    Нужен, когда сервер с открытой интроспекцией отдаёт схему только JSON-ом, а
    дальше по конвейеру живут SDL (`http_graphql_schema_parse`, `http_graphql_drift`);
    офлайн, сеть не трогает — конвертируется уже скачанный файл.

    Args:
        introspection: dict или строка JSON: весь ответ, `data` или сам `__schema`.

    Returns:
        Текст SDL: блок `schema {…}` с корнями, затем типы (служебные `__*` и
        скаляры-встроенные опущены).

    Raises:
        ValueError: в JSON нет `__schema` — это не результат интроспекции.
    """
    raw = json.loads(introspection) if isinstance(introspection, str) else introspection
    schema = _introspection_schema(raw)
    lines = []
    roots = {}
    for key, attribute in (('query', 'queryType'), ('mutation', 'mutationType'),
                           ('subscription', 'subscriptionType')):
        if schema.get(attribute):
            roots[key] = schema[attribute]['name']
    if roots:
        lines.append('schema {' + ''.join(f' {key}: {name}' for key, name in roots.items())
                     + ' }')
    for entry in schema.get('types') or []:
        lines += _introspection_type_block(entry)
    return '\n'.join(lines) + '\n'


# ------------------------------------------------------------------- приватные функции

def _introspection_schema(raw: dict) -> dict:
    """Достать `__schema` из ответа: целиком, из `data` или сам `__schema`."""
    candidates = (raw, raw.get('data'), (raw.get('data') if isinstance(raw.get('data'), dict)
                                         else raw).get('__schema'), raw.get('__schema'))
    for node in candidates:
        if isinstance(node, dict) and '__schema' in node:
            return node['__schema']
    raise ValueError('в переданном JSON нет __schema — это не результат интроспекции')


def _introspection_type_ref(ref: dict) -> str:
    """`{'kind': 'NON_NULL', 'ofType': …}` → `Foo!`; рекурсивно по ofType."""
    if not ref:
        return ''
    kind, inner = ref.get('kind'), ref.get('ofType')
    if kind == 'NON_NULL':
        return _introspection_type_ref(inner) + '!'
    if kind == 'LIST':
        return f'[{_introspection_type_ref(inner)}]'
    return ref.get('name') or ''


def _introspection_field_line(field: dict, input_style: bool = False) -> str:
    """Строка SDL для поля: `name(args): Type`, для input — без аргументов."""
    args = ''
    if not input_style and field.get('args'):
        rendered = []
        for arg in field['args']:
            piece = f"{arg['name']}: {_introspection_type_ref(arg['type'])}"
            if arg.get('defaultValue') is not None:
                piece += f" = {arg['defaultValue']}"
            rendered.append(piece)
        args = f"({', '.join(rendered)})"
    return f"{field['name']}{args}: {_introspection_type_ref(field['type'])}"


def _introspection_type_block(entry: dict) -> list:
    """SDL-блок одного интроспектированного типа; пусто — если печатать нечего."""
    kind, name = entry.get('kind'), entry.get('name')
    if not name or name.startswith('__') or name in HTTP_GRAPHQL_SCHEMA_INTROSPECTION_BUILTINS:
        return []
    head, body = [], []
    if entry.get('description'):
        head.append(f'"""{entry["description"]}"""')
    if kind == 'SCALAR':
        return [*head, f'scalar {name}']
    if kind == 'ENUM':
        return [*head, f'enum {name} {{',
                *[f"  {value['name']}" for value in entry.get('enumValues') or []], '}']
    if kind == 'UNION':
        members = ' | '.join(m['name'] for m in entry.get('possibleTypes') or [])
        return [*head, f'union {name} = {members}'] if members else []
    interfaces = entry.get('interfaces') or []
    tail = ' implements ' + ' & '.join(i['name'] for i in interfaces) if interfaces else ''
    prefix = {'INPUT_OBJECT': 'input', 'OBJECT': 'type'}.get(kind, kind.lower())
    for field in entry.get('fields') or entry.get('inputFields') or []:
        body.append(f"  {_introspection_field_line(field, kind == 'INPUT_OBJECT')}")
    return [*head, f'{prefix} {name}{tail} {{', *body, '}']


def _http_graphql_schema_body(text: str, start: int) -> str:
    """Тело блока от позиции после `{` до парной `}`."""
    level = 1
    for index in range(start, len(text)):
        level += (text[index] == '{') - (text[index] == '}')
        if not level:
            return text[start:index]
    return text[start:]


def _http_graphql_schema_args(raw: str) -> dict:
    """`a: ID!, b: [String!] = []` → `{'a': 'ID!', 'b': '[String!]'}`."""
    args = {}
    for part in re.split(r',(?![^\[]*\])', raw.replace('\n', ' ')):
        if '{' in part or '}' in part:      # литерал-объект в дефолте — не два аргумента
            continue
        if ':' in part:
            key, value = part.split(':', 1)
            args[key.strip()] = value.split('=')[0].strip()
    return args


def _http_graphql_schema_signature(name: str, field: dict) -> str:
    args = ', '.join(f'{key}: {value}' for key, value in field['args'].items())
    return f'{name}({args}): {field["type"]}' if args else f'{name}: {field["type"]}'


def _http_graphql_schema_base(type_name: str) -> str:
    """`[Foo!]!` → `Foo`."""
    return re.sub(r'[\[\]!]', '', type_name)


def _http_graphql_schema_expand(types: dict, name: str, depth: int, seen: set,
                                indent: str = '  ') -> list:
    """Строки с полями input/type или значениями enum; уже показанное не повторяется."""
    entry = types.get(name)
    if not entry or name in seen or entry['kind'] == 'scalar':
        return []
    seen.add(name)
    if entry['kind'] == 'enum':
        return [f'{indent}enum {name}: {" | ".join(entry["values"])}']
    lines = [f'{indent}{entry["kind"]} {name}']
    for fname, field in entry['fields'].items():
        lines.append(f'{indent}  {_http_graphql_schema_signature(fname, field)}')
    if depth > 0 and entry['kind'] == 'input':
        for field in entry['fields'].values():
            lines += _http_graphql_schema_expand(types, _http_graphql_schema_base(field['type']),
                                                 depth - 1, seen, indent + '  ')
    return lines


if __name__ == '__main__':
    _P = argparse.ArgumentParser(description='схема GraphQL из SDL-файла')
    _P.add_argument('file', help='путь к schema.graphql')
    _P.add_argument('--find', default='', help='подстрока в имени поля Query/Mutation или типа')
    _P.add_argument('--show', default='', help='поле или тип: сигнатура и input-типы')
    _P.add_argument('--depth', type=int, default=2, help='глубина раскрытия input-типов')
    _C = _P.parse_args()
    _types = http_graphql_schema_parse(Path(_C.file).read_text(encoding='utf-8'))
    if _C.show:
        try:
            print(http_graphql_schema_show(_types, _C.show, _C.depth))
        except KeyError as exc:
            raise SystemExit(f'ошибка: {exc.args[0]}')
    elif _C.find:
        print('\n'.join(http_graphql_schema_find(_types, _C.find)) or 'ничего не найдено')
    else:
        for _root in HTTP_GRAPHQL_SCHEMA_ROOTS:
            _names = sorted(_types.get(_root, {}).get('fields', {}))
            if _names:
                print(f'{_root} ({len(_names)}): {" ".join(_names)}')
