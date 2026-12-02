"""
Факты кода для схемы: функции, их вызовы, ключи данных, исключения, развилки — на любом языке.

Разбор — tree-sitter (`tree_sitter_language_pack`, грамматики сотни языков); язык задаёт только
строка `CODE_MAP_PARSE_LANGS`: какие типы узлов дерева значат «функция», «вызов», «исключение»…
Всё остальное — модель, проверки, отрисовка (`code_map_model`, `code_map_check`,
`code_map_render`) — от языка не зависит и видит только эти факты.

Факт — словарь с `file` и `line`: схема рисует стрелку, только если за ней есть строка кода.

    PYTHONPATH=py_modules python -m code_.map.code_map_parse processors/Nuvei   # факты JSON
"""
import json
import re
import sys
from pathlib import Path

# Типы узлов tree-sitter по языкам. Ключи:
#   func — объявления функций/методов; cls — классы; call — вызовы; new — создание объекта;
#   throw — бросок; ret — возврат; branch — развилки; try — блок try; catch — его обработчик;
#   sub — обращение по ключу `x['k']`; assign — присваивание; stmt — оператор-выражение (результат
#   вызова в нём выброшен); const — объявление константы класса/модуля; fallback — «или так»
#   (`??`, `or`, `||`), читающее ключ без падения; guard — вызовы-проверки наличия ключа.
CODE_MAP_PARSE_LANGS = {
    'php': {
        'ext': ('.php',),
        'func': ('method_declaration', 'function_definition'),
        'cls': ('class_declaration', 'interface_declaration', 'trait_declaration'),
        'call': ('member_call_expression', 'scoped_call_expression', 'function_call_expression',
                 'nullsafe_member_call_expression'),
        'new': ('object_creation_expression',),
        'throw': ('throw_expression',),
        'ret': ('return_statement',),
        'branch': ('if_statement', 'switch_statement', 'match_expression', 'else_if_clause'),
        'try': ('try_statement',),
        'catch': ('catch_clause',),
        'sub': ('subscript_expression',),
        'assign': ('assignment_expression', 'augmented_assignment_expression'),
        'stmt': ('expression_statement',),
        'const': ('const_element',),
        'fallback': ('??',),
        'guard': ('isset', 'empty', 'array_key_exists', 'key_exists'),
    },
    'python': {
        'ext': ('.py',),
        'func': ('function_definition',),
        'cls': ('class_definition',),
        'call': ('call',),
        'new': (),
        'throw': ('raise_statement',),
        'ret': ('return_statement',),
        'branch': ('if_statement', 'elif_clause', 'match_statement'),
        'try': ('try_statement',),
        'catch': ('except_clause',),
        'sub': ('subscript',),
        'assign': ('assignment', 'augmented_assignment'),
        'stmt': ('expression_statement',),
        'const': ('assignment',),
        'fallback': ('or',),
        'guard': ('get', 'setdefault', 'pop'),
    },
    'javascript': {
        'ext': ('.js', '.mjs', '.cjs', '.jsx'),
        'func': ('function_declaration', 'method_definition', 'function_expression', 'arrow_function'),
        'cls': ('class_declaration',),
        'call': ('call_expression',),
        'new': ('new_expression',),
        'throw': ('throw_statement',),
        'ret': ('return_statement',),
        'branch': ('if_statement', 'switch_statement'),
        'try': ('try_statement',),
        'catch': ('catch_clause',),
        'sub': ('subscript_expression',),
        'assign': ('assignment_expression', 'augmented_assignment_expression'),
        'stmt': ('expression_statement',),
        'const': ('variable_declarator',),
        'fallback': ('??', '||'),
        'guard': ('hasOwnProperty', 'has', 'get'),
    },
}
CODE_MAP_PARSE_LANGS['typescript'] = dict(CODE_MAP_PARSE_LANGS['javascript'], ext=('.ts', '.tsx'))

# Каталоги, которые не разбираем: зависимости, сборка, тесты (схема — про рабочий код).
CODE_MAP_PARSE_SKIP = ('vendor', 'node_modules', '.git', '.venv', 'venv', '__pycache__', 'dist', 'build',
                       'var', 'tests', 'test', 'behat')
# Длина текста условия/аргументов в факте: на схеме длиннее не читается.
CODE_MAP_PARSE_TEXT = 90
# Длина текста условия развилки: хранится почти целиком — по нему ищут проверенные ключи.
CODE_MAP_PARSE_COND = 400


def code_map_parse(paths: list) -> dict:
    """
    Разобрать файлы и каталоги в факты для схемы.

    Args:
        paths: файлы или каталоги; язык — по расширению, неизвестные расширения пропускаются.

    Returns:
        {'funcs': [функция], 'consts': {'Класс::ИМЯ' | 'ИМЯ': значение}, 'files': N, 'paths': [файл],
         'langs': [..]}
        Функция: {'id', 'name', 'cls', 'file', 'line', 'public', 'returns', 'params', 'events'}.
        Событие: {'kind': call|new|key|throw|ret|catch, 'line', 'conds': [условие, …], …}.
    """
    from tree_sitter_language_pack import get_parser   # тяжёлый: только при разборе

    funcs, consts, langs, seen = [], {}, set(), []
    for path, lang in _code_map_parse_files(paths):
        source = path.read_bytes()
        tree = get_parser(lang).parse(source)
        walker = _Walker(source, str(path), lang)
        walker.visit(tree.root_node)
        funcs += walker.funcs
        consts.update(walker.consts)
        langs.add(lang)
        seen.append(str(path))
    return {'funcs': funcs, 'consts': consts, 'files': len(seen), 'paths': seen, 'langs': sorted(langs)}


def code_map_parse_lang(path) -> str:
    """Язык файла по расширению; пусто — язык не поддержан."""
    suffix = Path(path).suffix.lower()
    return next((lang for lang, spec in CODE_MAP_PARSE_LANGS.items() if suffix in spec['ext']), '')


class _Walker:
    """Обход одного дерева: собирает функции и события внутри них."""

    def __init__(self, source: bytes, file: str, lang: str):
        self.src, self.file, self.spec = source, file, CODE_MAP_PARSE_LANGS[lang]
        self.lang = lang
        self.funcs, self.consts = [], {}
        self.cls = ''

    def visit(self, node, func=None, conds=(), tries=0):
        spec, kind = self.spec, node.type
        if kind in spec['cls']:
            outer, self.cls = self.cls, self._name(node)
            for child in node.children:
                self.visit(child, func, conds, tries)
            self.cls = outer
            return
        if kind in spec['func'] and self._name(node):
            func = self._func(node)
            self.funcs.append(func)
            body = node.child_by_field_name('body')
            for child in (body.children if body else node.children):
                self.visit(child, func, (), 0)
            return
        if kind in spec['const'] and func is None:
            self._const(node)
        late = len(func['events']) if func is not None else 0
        if func is not None:
            conds, tries = self._event(node, func, conds, tries)
        # Вызов, возврат и бросок случаются ПОСЛЕ своих аргументов: событие узла переносим в
        # конец — иначе лента покажет `payment.do` раньше чтения ключей, которые в него идут.
        own = func['events'][late:] if func is not None and kind in (spec['call'] + spec['ret'] + spec['throw']) else []
        if own:
            del func['events'][late:]
        for child in node.children:
            self.visit(child, func, conds, tries)
        if own:
            func['events'] += own

    def _event(self, node, func, conds, tries):
        """Событие узла внутри функции; возвращает условия и глубину try для детей."""
        spec, kind, line = self.spec, node.type, node.start_point[0] + 1
        base = {'line': line, 'conds': list(conds), 'caught': tries > 0}
        if kind in spec['branch']:
            cond = node.child_by_field_name('condition') or node.child_by_field_name('value')
            # Условие — целиком: по нему проверка узнаёт ключ, проверенный в конце длинного
            # выражения; обрезает подпись уже отрисовка.
            text = self._text(cond, CODE_MAP_PARSE_COND) if cond else kind
            return conds + (text,), tries
        if kind in spec['try']:
            return conds, tries + 1
        if kind in spec['catch']:
            func['events'].append(dict(base, kind='catch', type=self._catch_type(node)))
            return conds, max(tries - 1, 0)
        if kind in spec['call']:
            name, recv = self._callee(node)
            args = self._args(node)
            # `x.get('k')` (Python dict, JS Map) — защищённое чтение ключа, а не просто вызов.
            if name in ('get', 'setdefault', 'pop') and recv and args and args[0][:1] in '\'"':
                func['events'].append(dict(base, kind='key', key=args[0].strip('\'"'), base_var=recv,
                                           op='read', safe=True))
            if name:
                func['events'].append(dict(base, kind='call', name=name, recv=recv,
                                           used=not self._dropped(node), args=args))
        elif kind in spec['new']:
            func['events'].append(dict(base, kind='new', name=self._new_type(node)))
        elif kind in spec['throw']:
            func['events'].append(dict(base, kind='throw', name=self._new_type(node) or self._text(node)))
        elif kind in spec['ret']:
            func['events'].append(dict(base, kind='ret', text=self._text(node), items=self._table(node)))
        elif kind in spec['sub']:
            key = self._key(node)
            if key:
                func['events'].append(dict(base, kind='key', key=key, base_var=self._sub_base(node),
                                           op='write' if self._is_target(node) else 'read',
                                           safe=self._safe(node)))
        return conds, tries

    # --- функции и константы ---

    def _func(self, node) -> dict:
        name = self._name(node)
        params = node.child_by_field_name('parameters')
        ret = node.child_by_field_name('return_type')
        text = self._text(node, 400)
        public = not name.startswith('_') and not re.search(r'\b(private|protected)\b', text.split('(')[0])
        return {'id': f'{self.cls}::{name}' if self.cls else f'{Path(self.file).stem}:{name}',
                'name': name, 'cls': self.cls, 'file': self.file, 'line': node.start_point[0] + 1,
                'end': node.end_point[0] + 1,
                'public': public, 'returns': self._text(ret).lstrip(':').strip() if ret else '',
                'params': self._text(params) if params else '', 'events': []}

    def _const(self, node):
        if self.lang == 'php':
            name, value = node.named_children[0] if node.named_children else None, node.named_children[-1]
            if name is not None and value is not None and value.type in ('string', 'encapsed_string'):
                self.consts[f'{self.cls}::{self._text(name)}'] = self._string(value)
            return
        left, right = node.child_by_field_name('left') or node.child_by_field_name('name'), \
            node.child_by_field_name('right') or node.child_by_field_name('value')
        if left is not None and right is not None and right.type in ('string', 'template_string'):
            name = self._text(left)
            if name.isupper() or name.replace('_', '').isupper():
                self.consts[name] = self._string(right)

    # --- разбор частей ---

    def _name(self, node) -> str:
        name = node.child_by_field_name('name')
        if name is None and node.type == 'arrow_function' and node.parent is not None:
            name = node.parent.child_by_field_name('name')       # const f = () => …
        return self._text(name) if name is not None else ''

    def _callee(self, node):
        """(имя вызываемого, получатель): `$this->api->send()` → ('send', '$this->api')."""
        name = node.child_by_field_name('name')
        if name is not None:                                     # php member/scoped call
            recv = node.child_by_field_name('object') or node.child_by_field_name('scope')
            return self._text(name), self._text(recv) if recv is not None else ''
        target = node.child_by_field_name('function')
        if target is None:
            return '', ''
        if target.type in ('attribute', 'member_expression'):    # python a.b(), js a.b()
            attr = target.child_by_field_name('attribute') or target.child_by_field_name('property')
            obj = target.child_by_field_name('object')
            return self._text(attr), self._text(obj) if obj is not None else ''
        return self._text(target).split('\\')[-1], ''

    def _args(self, node) -> list:
        args = node.child_by_field_name('arguments')
        return [self._text(arg, 60) for arg in (args.named_children if args else [])][:6]

    def _dropped(self, node) -> bool:
        """Результат вызова выброшен: вызов — весь оператор-выражение."""
        parent = node.parent
        return parent is not None and parent.type in self.spec['stmt'] and len(parent.named_children) == 1

    def _new_type(self, node) -> str:
        for child in node.named_children:
            if child.type in ('object_creation_expression', 'new_expression', 'call'):
                return self._new_type(child)
            if child.type in ('name', 'qualified_name', 'identifier', 'attribute', 'member_expression'):
                return self._text(child).split('\\')[-1].split('.')[-1]
        return ''

    def _catch_type(self, node) -> str:
        for child in node.named_children:
            if child.type in ('type_list', 'named_type', 'qualified_name', 'name', 'identifier', 'as_pattern'):
                return self._text(child).split('\\')[-1]
        return ''

    def _key(self, node) -> str:
        """Ключ обращения `x['k']` / `x[self::K]` — строка или константа (раскроет модель)."""
        index = node.child_by_field_name('index') or node.child_by_field_name('subscript')
        if index is None:
            named = [child for child in node.named_children]
            index = named[1] if len(named) > 1 else None
        if index is None:
            return ''
        if index.type in ('string', 'encapsed_string'):
            return self._string(index)
        if index.type in ('class_constant_access_expression', 'identifier', 'attribute', 'member_expression'):
            text = self._text(index)
            # Индекс-переменная (`x[i]`, `rows[index]`) — не ключ данных; ключ — константа.
            if index.type != 'class_constant_access_expression' and not text.split('.')[-1].isupper():
                return ''
            return '@' + text.replace('self::', f'{self.cls}::').replace('static::', f'{self.cls}::')
        return ''

    def _table(self, node) -> int:
        """Возврат таблицы-литерала (`return [ … ]`, `{…}`): сколько в ней записей; 0 — не таблица.

        Логика файла-словаря (маппинг ошибок, метаданные) — это его таблица: схема файла
        показывает её размером, а не «нет действий».
        """
        value = node.named_children[0] if node.named_children else None
        if value is None or value.type not in _TABLES:
            return 0
        return sum(1 for child in value.named_children if child.type not in ('comment',))

    def _sub_base(self, node) -> str:
        first = node.named_children[0] if node.named_children else None
        return self._text(first) if first is not None else ''

    def _is_target(self, node) -> bool:
        parent = node.parent
        if parent is None or parent.type not in self.spec['assign']:
            return False
        left = parent.child_by_field_name('left') or parent.named_children[0]
        return left is not None and left.start_byte == node.start_byte and left.end_byte == node.end_byte

    def _safe(self, node) -> bool:
        """Чтение ключа не падает при его отсутствии: `?? x`, `or`, `isset(…)`, `.get`."""
        # Цепочка `$r['a']['b']['c'] ?? null` защищена целиком: поднимаемся до её вершины.
        while node.parent is not None and node.parent.type in self.spec['sub']:
            node = node.parent
        parent = node.parent
        for _ in range(3):
            if parent is None:
                return False
            if any(child.type in self.spec['fallback'] for child in parent.children):
                return True
            head = self._text(parent, 40)
            if any(re.match(rf'!?\s*{guard}\s*\(', head) for guard in self.spec['guard']):
                return True
            parent = parent.parent
        return False

    def _string(self, node) -> str:
        parts = [child for child in node.named_children if 'content' in child.type or child.type == 'string_fragment']
        if parts:
            return ''.join(self._text(part) for part in parts)
        return self._text(node).strip('\'"`')

    def _text(self, node, limit: int = CODE_MAP_PARSE_TEXT) -> str:
        if node is None:
            return ''
        text = ' '.join(self.src[node.start_byte:node.end_byte].decode('utf-8', 'replace').split())
        return text if len(text) <= limit else text[:limit - 1] + '…'


_TABLES = ('array_creation_expression', 'dictionary', 'list', 'object', 'array', 'set', 'tuple')


def _code_map_parse_files(paths: list):
    for raw in paths:
        path = Path(raw)
        items = [path] if path.is_file() else sorted(path.rglob('*'))
        for item in items:
            # Пропуски — по пути внутри корня: `/var/www/…` не должен выкинуть всё из-за `var`.
            inner = item.relative_to(path).parts if path.is_dir() else ()
            if not item.is_file() or any(part in CODE_MAP_PARSE_SKIP for part in inner):
                continue
            if item.name.endswith(('_test.py', 'Test.php', '.test.js', '.spec.js', '.test.ts', '.spec.ts')):
                continue
            lang = code_map_parse_lang(item)
            if lang:
                yield item, lang


if __name__ == '__main__':
    print(json.dumps(code_map_parse(sys.argv[1:] or ['.']), ensure_ascii=False, indent=1))
