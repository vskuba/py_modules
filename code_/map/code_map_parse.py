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

# Слова вида «класса» в разборе: объявление трейта или интерфейса так и называется на схеме.
CODE_MAP_PARSE_CLASS_WORDS = ('class', 'interface', 'trait', 'enum', 'struct', 'protocol')
# Типы узлов tree-sitter по языкам. Ключи:
#   func — объявления функций/методов; cls — классы; namespace — неймспейс файла; heritage — чем
#   класс наследуется (то, что стоит за `extends` или в скобках класса); call — вызовы; new — создание
#   объекта; throw — бросок; ret — возврат; branch — развилки; alt — ветки «иначе» (`else`, `elif`);
#   try — блок try; catch — его обработчик; sub — обращение по ключу `x['k']`; assign — присваивание;
#   stmt — оператор-выражение (результат вызова в нём выброшен); const — объявление константы
#   класса/модуля; fallback — «или так» (`??`, `or`, `||`), читающее ключ без падения;
#   guard — вызовы-проверки наличия ключа.
CODE_MAP_PARSE_LANGS = {
    'php': {
        'ext': ('.php',),
        'func': ('method_declaration', 'function_definition'),
        'cls': ('class_declaration', 'interface_declaration', 'trait_declaration'),
        'namespace': ('namespace_definition',),
        'heritage': ('base_clause',),
        'call': ('member_call_expression', 'scoped_call_expression', 'function_call_expression',
                 'nullsafe_member_call_expression'),
        'new': ('object_creation_expression',),
        'throw': ('throw_expression',),
        'ret': ('return_statement',),
        'branch': ('if_statement', 'switch_statement', 'match_expression'),
        'alt': ('else_clause', 'else_if_clause'),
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
        'namespace': (),
        'heritage': ('argument_list',),
        'call': ('call',),
        'new': (),
        'throw': ('raise_statement',),
        'ret': ('return_statement',),
        'branch': ('if_statement', 'match_statement', 'case_clause'),
        'alt': ('else_clause', 'elif_clause'),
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
        'namespace': (),
        'heritage': ('class_heritage',),
        'call': ('call_expression',),
        'new': ('new_expression',),
        'throw': ('throw_statement',),
        'ret': ('return_statement',),
        'branch': ('if_statement', 'switch_statement'),
        'alt': ('else_clause',),
        'try': ('try_statement',),
        'catch': ('catch_clause',),
        'sub': ('subscript_expression',),
        'assign': ('assignment_expression', 'augmented_assignment_expression'),
        'stmt': ('expression_statement',),
        'const': ('variable_declarator', 'field_definition'),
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
# Безымянные объявления функции: имя носит присваивание, а не сама функция (`const f = () => …`).
CODE_MAP_PARSE_ANON = ('arrow_function', 'function_expression')
# Вставки в строку (`{$x}`, `{x}`, `${x}`): в тексте ключа их занимает заглушка `{…}` — иначе
# `'nuvei_' . $suffix` и `'nuvei_relation'` выглядели бы одним и тем же ключом.
CODE_MAP_PARSE_INTERP = ('interpolation', 'template_substitution', 'variable_name', 'expansion',
                         'shell_expansion', 'escape_braces')
# Получатель похож на HTTP-клиент, а строка — на адрес чужой системы: `client.get('https://…')`
# — запрос наружу (`external`), а не чтение ключа данных (`key`).
CODE_MAP_PARSE_HTTP = re.compile(r'(requests|httpx|axios|http|client|session)', re.I)
CODE_MAP_PARSE_URL = re.compile(r'^(https?://|/[\w.-]+/)', re.I)


def code_map_parse(paths: list) -> dict:
    """
    Разобрать файлы и каталоги в факты для схемы.

    Args:
        paths: файлы или каталоги; язык — по расширению, неизвестные расширения пропускаются.

    Returns:
        {'funcs': [функция], 'consts': {'Класс::ИМЯ' | 'Класс.ИМЯ' | 'ИМЯ': значение},
         'classes': {'Класс': [родитель, …]}, 'files': N, 'paths': [файл], 'langs': [..]}
        Функция: {'id', 'name', 'cls', 'ns', 'outer', 'file', 'line', 'public', 'returns', 'params',
        'events'}. Функция, объявленная в другой (`outer` — не пусто), принадлежит её телу.
        Событие: {'kind': call|new|key|throw|ret|catch, 'line', 'conds': [условие, …], …}.
    """
    from tree_sitter_language_pack import get_parser   # тяжёлый: только при разборе

    funcs, consts, classes, langs, seen = [], {}, {}, set(), []
    for path, lang in _code_map_parse_files(paths):
        source = path.read_bytes()
        tree = get_parser(lang).parse(source)
        walker = _Walker(source, str(path), lang)
        walker.visit(tree.root_node)
        funcs += walker.funcs
        consts.update(walker.consts)
        for cls, parents in walker.bases.items():
            merged = classes.setdefault(cls, [])
            merged += [name for name in parents if name not in merged]
        langs.add(lang)
        seen.append(str(path))
    return {'funcs': funcs, 'consts': consts, 'classes': classes, 'files': len(seen), 'paths': seen,
            'langs': sorted(langs)}


def code_map_parse_lang(path) -> str:
    """Язык файла по расширению; пусто — язык не поддержан."""
    suffix = Path(path).suffix.lower()
    return next((lang for lang, spec in CODE_MAP_PARSE_LANGS.items() if suffix in spec['ext']), '')


class _Walker:
    """Обход одного дерева: собирает функции и события внутри них."""

    def __init__(self, source: bytes, file: str, lang: str):
        self.src, self.file, self.spec = source, file, CODE_MAP_PARSE_LANGS[lang]
        self.lang = lang
        self.funcs, self.consts, self.bases = [], {}, {}
        self.cls, self.ns, self.cls_kw = '', '', ''

    def visit(self, node, func=None, conds=(), tries=0):
        spec, kind = self.spec, node.type
        if kind in spec['namespace']:
            outer, self.ns = self.ns, self._text(node.child_by_field_name('name'))
            for child in node.children:
                self.visit(child, func, conds, tries)
            # Форма `namespace X { … }` действует в своих скобках; форма `namespace X;` — до конца
            # файла, объявления дальше идут соседями, поэтому её не снимаем.
            if any(child.type == 'declaration_list' for child in node.children):
                self.ns = outer
            return
        if kind in spec['cls']:
            outer, self.cls = self.cls, self._name(node)
            # Слово вида — из типа узла: `trait_declaration` → trait, `interface_declaration` → interface.
            outer_kw, self.cls_kw = self.cls_kw, kind.split('_')[0] if kind.split('_')[0] in CODE_MAP_PARSE_CLASS_WORDS else 'class'
            if self.cls:
                # Имена предков: `$this->x()` может быть унаследовано, а не объявлено здесь.
                self.bases[self.cls] = self._bases(node)
            for child in node.children:
                self.visit(child, func, conds, tries)
            self.cls, self.cls_kw = outer, outer_kw
            return
        if kind in spec['func'] and self._name(node):
            func = self._func(node, func)
            self.funcs.append(func)
            body = node.child_by_field_name('body')
            # Тело — не только блок: у `() => fetch(…)` телом является само выражение, и его тоже
            # надо разобрать, иначе у стрелки в чужом теле не остаётся ни одного вызова.
            for child in ([body] if body is not None else node.children):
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
        under = node.parent.type if node.parent is not None else ''
        if kind in spec['branch'] or kind in spec['alt']:
            if under in spec['try']:
                # `else` блока try: его обработчики уже отработали, сюда исключение не долетает.
                return conds, 0
            if kind in spec['alt'] or under in spec['alt']:
                return self._alt(node, conds), tries
            return conds + (self._branch(node),), tries
        if kind in spec['try']:
            return conds, tries + 1
        if kind in spec['catch']:
            func['events'].append(dict(base, kind='catch', type=self._catch_type(node)))
            return conds, max(tries - 1, 0)
        if kind in spec['call']:
            name, recv = self._callee(node)
            args = self._args(node)
            # `x.get('k')` (Python dict, JS Map) — защищённое чтение ключа, а не просто вызов.
            # У HTTP-клиента (`requests.get('https://…')`) то же `.get()` — запрос наружу, а не
            # чтение ключа: адресом схему по ключам не разводят.
            if (name in ('get', 'setdefault', 'pop') and recv and args and args[0][:1] in '\'"'
                    and not CODE_MAP_PARSE_HTTP.search(recv)
                    and not CODE_MAP_PARSE_URL.match(args[0].strip('\'"'))):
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
                                           op='write' if self._is_writer(node) else 'read',
                                           safe=self._safe(node)))
        return conds, tries

    def _branch(self, node) -> str:
        """Подпись развилки: её условие, `subject` у `match` или образец ветки `case`."""
        for field, head in (('condition', ''), ('value', ''), ('subject', 'match ')):
            cond = node.child_by_field_name(field)
            if cond is not None:
                # Условие — целиком: по нему проверка узнаёт ключ, проверенный в конце длинного
                # выражения; обрезает подпись уже отрисовка.
                return head + self._text(cond, CODE_MAP_PARSE_COND)
        pattern = next((child for child in node.children if 'pattern' in child.type), None)
        return 'case ' + self._text(pattern, CODE_MAP_PARSE_COND) if pattern is not None else node.type

    def _alt(self, node, conds: tuple) -> tuple:
        """Ветка «иначе»: у неё своя подпись, а не унаследованное условие родительского `if`."""
        cond = node.child_by_field_name('condition') or node.child_by_field_name('value')
        if cond is None:
            label = 'else'
        else:
            # `else { if … }` и `else if …` — одна ветка: условие своей ветки, а не родительского `if`.
            label = ('else if ' if node.type in ('if_statement', 'switch_statement') else 'elif ') + \
                self._text(cond, CODE_MAP_PARSE_COND)
        return conds[:-1] + ((f'{label} of {conds[-1]}' if conds else label),)

    # --- функции и константы ---

    def _func(self, node, outer=None) -> dict:
        """Факт функции; объявленная внутри другой — её внутренняя (`run::helper`), а не сосед."""
        name = self._name(node)
        params = node.child_by_field_name('parameters')
        ret = node.child_by_field_name('return_type')
        text = self._text(node, 400)
        public = not name.startswith('_') and not re.search(r'\b(private|protected)\b', text.split('(')[0])
        cls = self.cls if outer is None else outer['cls']
        if outer is None:
            ident = f'{cls}::{name}' if cls else f'{Path(self.file).stem}:{name}'
        else:
            # Имя той, что её объявила: по нему вызов внутри неё и находится, а не у соседа по имени.
            head = outer['id'] if outer['cls'] or outer['outer'] else outer['name']
            ident = f'{head}::{name}'
        kw = (self.cls_kw if outer is None else outer.get('kw', '')) if cls else ''
        return {'id': ident, 'name': name, 'cls': cls, 'kw': kw or ('class' if cls else ''), 'ns': self.ns,
                'outer': outer['id'] if outer else '', 'file': self.file, 'line': node.start_point[0] + 1,
                'end': node.end_point[0] + 1,
                'public': public, 'returns': self._text(ret).lstrip(':').strip() if ret else '',
                'params': self._text(params) if params else '', 'events': []}

    def _bases(self, node) -> list:
        """Имена классов-предков: то, что стоит за `extends` или в скобках объявления класса."""
        names = []
        for heritage in node.children:
            if heritage.type not in self.spec['heritage']:
                continue
            for child in heritage.children:
                if self._text(child).startswith(('implements', 'with')):
                    break                                     # интерфейс — не предок
                if child.type in _BASES:
                    names.append(self._text(child).split('\\')[-1].split('.')[-1])
        return [name for name in names if name and name != self.cls]

    def _const(self, node):
        if self.lang == 'php':
            name, value = node.named_children[0] if node.named_children else None, node.named_children[-1]
            if name is not None and value is not None and value.type in ('string', 'encapsed_string'):
                self.consts[f'{self.cls}::{self._text(name)}'] = self._string(value)
            return
        if node.type == 'field_definition' and not any(child.type == 'static' for child in node.children):
            return                                            # из полей класса берём только `static`
        left, right = node.child_by_field_name('left') or node.child_by_field_name('name') or \
            node.child_by_field_name('property'), node.child_by_field_name('right') or \
            node.child_by_field_name('value')
        if left is None or right is None or right.type not in ('string', 'template_string', 'encapsed_string'):
            return
        name = self._text(left)
        if name.isupper() or name.replace('_', '').isupper():
            # Ключ — с именем класса: два `BAR` в разных классах — разные значения.
            self.consts[f'{self.cls}.{name}' if self.cls else name] = self._string(right)

    # --- разбор частей ---

    def _name(self, node) -> str:
        name = node.child_by_field_name('name')
        if name is None and node.type in CODE_MAP_PARSE_ANON and node.parent is not None:
            name = node.parent.child_by_field_name('name')       # const f = () => …, const f = function () {}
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
            return '@' + self._qual(text)
        return ''

    def _qual(self, text: str) -> str:
        """`self::K`, `self.K`, `this.K` — с именем своего класса: так модель находит значение."""
        for head, sep in (('self::', '::'), ('static::', '::'), ('self.', '.'), ('this.', '.')):
            if text.startswith(head):
                return f'{self.cls}{sep}{text[len(head):]}' if self.cls else text
        return text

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

    def _is_writer(self, node) -> bool:
        """Ключ пишется: `$x['a']['b'] = …` пишет всю цепочку, а не читает её промежуточные имена."""
        top = node
        while top.parent is not None and top.parent.type in self.spec['sub']:
            top = top.parent
        return self._is_target(top)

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
        """Текст строки; вставка (`{$x}`, `{x}`, `${x}`) — заглушка, а не пустое место.

        Без заглушки `'nuvei_' . $suffix` и `'nuvei_session_token'` дали бы один ключ `nuvei_`,
        и модель связала бы несвязанное.
        """
        parts = []
        for child in node.named_children:
            if child.type in ('string_start', 'string_end'):
                continue                                       # кавычки в значение не входят
            if child.type in CODE_MAP_PARSE_INTERP:
                parts.append('{…}')
            elif 'content' in child.type or child.type in ('string_fragment', 'escape_sequence'):
                parts.append(self._text(child))
        return ''.join(parts) if parts else self._text(node).strip('\'"`')

    def _text(self, node, limit: int = CODE_MAP_PARSE_TEXT) -> str:
        if node is None:
            return ''
        text = ' '.join(self.src[node.start_byte:node.end_byte].decode('utf-8', 'replace').split())
        return text if len(text) <= limit else text[:limit - 1] + '…'


_TABLES = ('array_creation_expression', 'dictionary', 'list', 'object', 'array', 'set', 'tuple')
# Узлы, в которых записано имя предка: `extends Base`, `class C(Base)`, `Mod.Base`.
_BASES = ('name', 'qualified_name', 'identifier', 'attribute', 'member_expression', 'type_identifier')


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
