"""
GraphQL-документ: разбрать текст запроса в структуру без graphql-core.

Проверить запрос против схемы можно, только когда из текста достали дерево: поля,
алиасы, аргументы, фрагменты и переменные — с позициями, чтобы в отчёте назвать
строку. `graphql-core` ради этого тянуть нечем (тяжёлая зависимость, а нужен только
разбор), поэтому здесь маленький токенайзер + рекурсивный descent: держит запросы,
fragments (именованные и inline), переменные с дефолтами, литералы (вложенные
объекты и списки), директивы пропускает, блок-строки из тройных кавычек читает.

Позиции в узлах — смещения в тексте документа; строку считает
`http_graphql_document_line(text, pos)`.

⚠ Разбор формально-синтаксический: семантику (`$v` без объявления, дубли алиасов)
модуль не проверяет — это работа `http_graphql_drift`.
"""
from dataclasses import dataclass, field as _dc_field
import re

HTTP_GRAPHQL_DOCUMENT_TOKEN_RE = re.compile(r'''
    (?P<ws>[\s,]+)
  | (?P<comment>\#[^\n]*)
  | (?P<spread>\.\.\.)
  | (?P<string>"""(?:[^"]|"(?!"""))*"""|"(?:[^"\\\n]|\\[^\n])*")
  | (?P<number>-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<var>\$[_A-Za-z\u00a0-\uffff][\w\u00a0-\uffff]*)
  | (?P<name>[_A-Za-z\u00a0-\uffff][\w\u00a0-\uffff]*)
  | (?P<punct>[{}()\[\]:!@=&|])
''', re.X)

HTTP_GRAPHQL_DOCUMENT_KEYWORDS = ('query', 'mutation', 'subscription', 'fragment')
HTTP_GRAPHQL_DOCUMENT_INTERP_RE = re.compile(r'_interp_\d+_')


class GraphQLOperationError(ValueError):
    """Текст не разбирается как GraphQL-документ; в `.pos` — место ошибки."""

    def __init__(self, message: str, pos: int = 0):
        super().__init__(message)
        self.pos = pos


# ------------------------------------------------------------- структура документа

@dataclass
class GraphQLValue:
    """Значение аргумента: kind ∈ scalar|enum|variable|list|object; items — содержимое."""
    kind: str
    value: object = None
    items: list = _dc_field(default_factory=list)
    pos: int = 0


@dataclass
class GraphQLArgument:
    name: str
    value: GraphQLValue
    pos: int = 0


@dataclass
class GraphQLField:
    name: str
    alias: str = ''
    args: list = _dc_field(default_factory=list)
    selections: list = _dc_field(default_factory=list)
    pos: int = 0

    @property
    def response_name(self) -> str:
        return self.alias or self.name


@dataclass
class GraphQLFragmentSpread:
    name: str
    pos: int = 0


@dataclass
class GraphQLInlineFragment:
    type_name: str = ''
    selections: list = _dc_field(default_factory=list)
    pos: int = 0


@dataclass
class GraphQLVariable:
    name: str
    type: str = ''
    default: GraphQLValue | None = None
    pos: int = 0


@dataclass
class GraphQLOperation:
    """Один документ: kind ∈ query|mutation|subscription|fragment."""
    kind: str
    name: str = ''
    type_name: str = ''                      # только для kind == 'fragment'
    variables: list = _dc_field(default_factory=list)
    selections: list = _dc_field(default_factory=list)
    pos: int = 0                             # смещение начала в .text
    text: str = ''
    file: str = ''
    parse_error: str = ''

    @property
    def line(self) -> int:
        """Номер строки начала операции в её .text (1-based)."""
        return self.text.count('\n', 0, self.pos) + 1


# ------------------------------------------------------------- публичный разбор

def http_graphql_document_parse(text: str) -> tuple[list, list]:
    """
    Разобрать текст документа в (операции, фрагменты) — узлы с позициями в тексте.

    Args:
        text: содержимое `query X { ... }` (несколько определений подряд можно).

    Raises:
        GraphQLOperationError: синтаксис не расходится; `.pos` — смещение в тексте.
    """
    tokens = _tokenize(text)
    parser = _Parser(tokens, text)
    return parser.document()


def http_graphql_document_line(text: str, pos: int) -> int:
    """Номер строки (1-based) для смещения pos в text."""
    return text.count('\n', 0, pos) + 1


# ------------------------------------------------------------------ детали

class _Parser:
    """Рекурсивный descent по списку токенов; позиция узла — pos его первого токена."""

    def __init__(self, tokens: list, text: str):
        self._tokens = tokens
        self._text = text
        self._at = 0

    # -- поток токенов

    def _peek(self) -> tuple | None:
        return self._tokens[self._at] if self._at < len(self._tokens) else None

    def _next(self) -> tuple:
        token = self._peek()
        if token is None:
            raise GraphQLOperationError('документа не хватило', len(self._text))
        self._at += 1
        return token

    def _keyword(self, word: str) -> bool:
        token = self._peek()
        if token and token[0] == 'name' and token[1] == word:
            self._at += 1
            return True
        return False

    def _interp(self) -> bool:
        """Пропустить токен, которым `http_graphql_script` заменил `${…}`."""
        token = self._peek()
        if token and token[0] == 'name' and HTTP_GRAPHQL_DOCUMENT_INTERP_RE.match(token[1]):
            self._at += 1
            return True
        return False

    def _punct(self, char: str) -> bool:
        token = self._peek()
        if token and token[0] == 'punct' and token[1] == char:
            self._at += 1
            return True
        return False

    def _expect_punct(self, char: str) -> None:
        if not self._punct(char):
            token = self._peek()
            raise GraphQLOperationError(f'ожидался {char!r}', token[2] if token else len(self._text))

    def _name(self) -> str:
        token = self._peek()
        if not token or token[0] != 'name':
            raise GraphQLOperationError('ожидалось имя', token[2] if token else len(self._text))
        self._at += 1
        return token[1]

    # -- документ

    def document(self) -> tuple[list, list]:
        operations, fragments = [], []
        while True:
            token = self._peek()
            if token is None:
                break
            if token[0] == 'punct' and token[1] == '{':
                operations.append(self.operation('query', token[2]))
                continue
            if token[0] == 'string':      # описание перед определением — не часть запроса
                self._at += 1
                continue
            if token[0] != 'name':
                raise GraphQLOperationError('ожидалось определение операции', token[2])
            keyword = token[1]
            if keyword not in HTTP_GRAPHQL_DOCUMENT_KEYWORDS:
                raise GraphQLOperationError(f'не определение операции: {keyword!r}', token[2])
            self._at += 1
            if keyword == 'fragment':
                fragments.append(self.fragment(token[2]))
            else:
                operations.append(self.operation(keyword, token[2]))
        return operations, fragments

    def operation(self, kind: str, pos: int) -> GraphQLOperation:
        operation = GraphQLOperation(kind=kind, pos=pos, text=self._text)
        token = self._peek()
        if token and token[0] == 'name' and token[1] not in ('on',):
            operation.name = self._name()
        while self._interp():                       # `query X ${дописано} {` — имя уже съедено
            pass
        if self._punct('('):
            while not self._punct(')'):
                token = self._next()
                if token[0] != 'var':
                    raise GraphQLOperationError('ожидалась переменная', token[2])
                self._expect_punct(':')
                type_name = self.type()
                default = self.value() if self._punct('=') else None
                operation.variables.append(GraphQLVariable(name=token[1][1:], type=type_name,
                                                          default=default, pos=token[2]))
                if not self._peek():
                    raise GraphQLOperationError('незакрытый список переменных', len(self._text))
        self._directives()
        operation.selections = self.selections()
        return operation

    def fragment(self, pos: int) -> GraphQLOperation:
        operation = GraphQLOperation(kind='fragment', pos=pos, text=self._text)
        operation.name = self._name()
        if not self._keyword('on'):
            raise GraphQLOperationError('в фрагменте пропущен on', pos)
        operation.type_name = self._name()
        self._directives()
        operation.selections = self.selections()
        return operation

    # -- тело

    def selections(self) -> list:
        self._expect_punct('{')
        items = []
        while not self._punct('}'):
            token = self._peek()
            if token is None:
                raise GraphQLOperationError('незакрытая выборка', len(self._text))
            if token[0] == 'string':      # описание-строка перед полем — не выборка
                self._at += 1
                continue
            if token[0] == 'spread':
                self._at += 1
                items.append(self._fragment_part(token[2]))
                continue
            if token[0] != 'name':
                raise GraphQLOperationError(f'в выборке лишний {token[1]!r}', token[2])
            items.append(self._field())
        return items

    def _fragment_part(self, pos: int):
        token = self._peek()
        if token is None or (token[0] == 'punct' and token[1] == '{'):
            return GraphQLInlineFragment(type_name='', selections=self.selections(), pos=pos)
        if token[0] == 'name' and token[1] == 'on':
            self._at += 1
            return GraphQLInlineFragment(type_name=self._name(),
                                         selections=self.selections(), pos=pos)
        self._directives()
        return GraphQLFragmentSpread(name=self._name(), pos=pos)

    def _field(self) -> GraphQLField:
        token = self._next()
        field = GraphQLField(name=token[1], pos=token[2])
        if self._punct(':'):
            field.alias = field.name
            field.name = self._name()
        if self._punct('('):
            while not self._punct(')'):
                arg_pos = self._peek()[2] if self._peek() else len(self._text)
                name = self._name()
                self._expect_punct(':')
                field.args.append(GraphQLArgument(name=name, value=self.value(), pos=arg_pos))
                if not self._peek():
                    raise GraphQLOperationError('незакрытые аргументы', len(self._text))
        self._directives()
        if self._punct('{'):
            field.selections = self.selections_rest()
        return field

    def selections_rest(self) -> list:
        """Выборка, `{` которой уже снят."""
        self._at -= 1
        return self.selections()

    def value(self) -> GraphQLValue:
        token = self._peek()
        if token is None:
            raise GraphQLOperationError('значение не найдено', len(self._text))
        kind, raw, pos = token
        if kind == 'var':
            self._at += 1
            return GraphQLValue(kind='variable', value=raw[1:], pos=pos)
        if kind == 'punct' and raw == '[':
            self._at += 1
            items = []
            while not self._punct(']'):
                items.append(self.value())
            return GraphQLValue(kind='list', items=items, pos=pos)
        if kind == 'punct' and raw == '{':
            self._at += 1
            items = []
            while not self._punct('}'):
                key_pos = self._peek()[2] if self._peek() else len(self._text)
                name = self._name()
                self._expect_punct(':')
                items.append(GraphQLArgument(name=name, value=self.value(), pos=key_pos))
            return GraphQLValue(kind='object', items=items, pos=pos)
        self._at += 1
        if kind == 'string':
            return GraphQLValue(kind='scalar', value=_unquote(raw), pos=pos)
        if kind == 'number':
            return GraphQLValue(kind='scalar', value=float(raw) if '.' in raw or 'e' in raw.lower()
                                else int(raw), pos=pos)
        if kind == 'name':
            if raw in ('true', 'false', 'null'):
                scalar = {'true': True, 'false': False, 'null': None}[raw]
                return GraphQLValue(kind='scalar', value=scalar, pos=pos)
            return GraphQLValue(kind='enum', value=raw, pos=pos)
        raise GraphQLOperationError(f'значение не распознано: {raw!r}', pos)

    def type(self) -> str:
        """`[Foo!]!` → строка вида `[Foo!]!`."""
        if self._punct('['):
            inner = self.type()
            self._expect_punct(']')
            base = f'[{inner}]'
        else:
            base = self._name()
        return base + ('!' if self._punct('!') else '')

    def _directives(self) -> None:
        while self._punct('@'):
            self._name()
            if self._punct('('):
                depth = 1
                while depth:
                    token = self._next()
                    if token[0] == 'punct':
                        depth += token[1] == '('
                        depth -= token[1] == ')'


def _tokenize(text: str) -> list:
    tokens, pos = [], 0
    while pos < len(text):
        match = HTTP_GRAPHQL_DOCUMENT_TOKEN_RE.match(text, pos)
        if not match:
            raise GraphQLOperationError(
                f'символ не разобран: {text[pos:pos + 12]!r}', pos)
        pos = match.end()
        if match.lastgroup not in ('ws', 'comment'):
            tokens.append((match.lastgroup, match.group(), match.start()))
    return tokens


def _unquote(raw: str) -> str:
    if raw.startswith('"""'):
        return raw[3:-3].replace('\\"""', '"""')
    return re.sub(r'\\(.)', lambda m: {'n': '\n', 't': '\t', 'r': '\r', 'b': '\b',
                                       'f': '\f', '"': '"', '/': '/', '\\': '\\'
                                       }.get(m.group(1), m.group(1))
                  if m.group(1) != 'u' else chr(int(m.group(0)[2:], 16)), raw[1:-1])


if __name__ == '__main__':
    import argparse
    import sys

    _P = argparse.ArgumentParser(description='разобрать GraphQL-документ по структуре')
    _P.add_argument('file', nargs='?', help='файл .graphql; без него — stdin')
    _C = _P.parse_args()
    _text = sys.stdin.read() if not _C.file else open(_C.file, encoding='utf-8').read()
    try:
        _ops, _frags = http_graphql_document_parse(_text)
    except GraphQLOperationError as exc:
        raise SystemExit(f'ошибка в строке {http_graphql_document_line(_text, exc.pos)}: {exc}')
    for _op in _ops + _frags:
        print(f'{_op.kind} {_op.name} (строка {_op.line}, '
              f'полей {len(_op.selections)}, переменных {len(_op.variables)})')
