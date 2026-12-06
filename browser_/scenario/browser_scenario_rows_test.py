"""Тесты `browser_scenario_rows`: построчная сшивка списка — офлайн, браузера нет.

Локатор подставной: строки и поля заданы картой значений, и проверяется главное —
поле привязано к своей строке, а не сшивается по позиции. Реальный Playwright здесь
не нужен: вся логика сбора — в обходе строк, решении «запись или мусор» и чтении
текста/атрибута/вложенного списка.
"""
import asyncio

import browser_.scenario.browser_scenario_rows as rows_mod
from browser_.scenario.browser_scenario import BrowserScenarioField
from browser_.scenario.browser_scenario_rows import browser_scenario_rows_collect


class _Target:
    """Один узел внутри строки: читается как текст, атрибут или поле формы."""

    def __init__(self, text=None, attr=None, inp=None, fail=False, log=None, tag=''):
        self.text, self.attr, self.inp, self.fail = text, attr, inp, fail
        self.log, self.tag = log, tag

    async def inner_text(self, timeout=0):
        self._touch()
        return self.text or ''

    async def get_attribute(self, name, timeout=0):
        self._touch()
        return self.attr

    async def input_value(self, timeout=0):
        self._touch()
        return self.inp

    def _touch(self):
        if self.fail:
            raise RuntimeError('элемент отсоединён')
        if self.log is not None:
            self.log.append(self.tag)


class _Locator:
    """Локатор-подделка: `.first.wait_for`, счёт, `.nth`, `.locator` внутри строки.

    Элементы — либо карты строк `{селектор: спецификация}`, либо один `_Target`
    (локатор поля). `.locator(sel)` внутри строки отдаёт вложенный список, поле или
            пустой локатор — «в строке этого нет».
    """

    def __init__(self, items, wait_fail=False):
        self.items = items
        self.waits = []
        self._wait_fail = wait_fail
        self.first = _First(self)

    async def count(self):
        return len(self.items)

    def nth(self, index):
        return _Locator._Row(self.items[index])

    class _Row:
        def __init__(self, mapping):
            self.mapping = mapping

        def locator(self, selector):
            spec = self.mapping.get(selector)
            if spec is None:
                return _Locator([])
            if isinstance(spec, list):
                return _Locator(spec)
            return _Locator([spec])


class _First:
    """`.first` локатора: в Playwright это тоже локатор — читаемый, как любой."""

    def __init__(self, owner):
        self.owner = owner
        self.head = owner.items[0] if owner.items else None

    async def wait_for(self, timeout=0):
        self.owner.waits.append(timeout)
        if self.owner._wait_fail or not self.owner.items:
            raise TimeoutError('строки не появились')

    async def inner_text(self, **kw):
        return await self.head.inner_text(**kw)

    async def get_attribute(self, name, **kw):
        return await self.head.get_attribute(name, **kw)

    async def input_value(self, **kw):
        return await self.head.input_value(**kw)


def _rows(mapping_list, wait_fail=False):
    return _Locator(mapping_list, wait_fail=wait_fail)


def _field(name, selector, **kw):
    return BrowserScenarioField(name=name, selector=selector, **kw)


def _collect(locator, fields, timeout=99, depth=3):
    return asyncio.run(browser_scenario_rows_collect(locator, fields, timeout, depth))


# ————— пустота и ожидание —————

def test_absent_list_is_an_empty_answer_not_an_error():
    """Ни одной строки — пустой список: «записей нет» такой же ответ, как «их три»."""
    assert _collect(_rows([], wait_fail=True), [_field('t', '.title')]) == []
    assert _collect(_rows([]), [_field('t', '.title')]) == []


def test_first_row_is_waited_once_not_every_row():
    """Ждём появления списка один раз: ожидание на каждую строку растянуло бы шаг."""
    log = []
    locator = _rows([{'.title': _Target(text='раз', log=log, tag='1')},
                     {'.title': _Target(text='два', log=log, tag='2')}])
    _collect(locator, [_field('t', '.title')])
    assert len(locator.waits) == 1, 'wait_for обязан быть одним на весь список'
    assert log == ['1', '2']


# ————— сшивка: поле принадлежит своей строке —————

def test_fields_come_from_their_own_row_not_by_position():
    """Две строки, два поля: значения не разъезжаются — сшивка структурная."""
    locator = _rows([{'.name': _Target(text='первая'), '.city': _Target(text='Киев')},
                     {'.name': _Target(text='вторая'), '.city': _Target(text='Львов')}])
    got = _collect(locator, [_field('name', '.name'), _field('city', '.city')])
    assert got == [{'name': 'первая', 'city': 'Киев'}, {'name': 'вторая', 'city': 'Львов'}]


def test_text_is_read_stripped():
    """Текст поля снимается с обрезкой пробелов — разметка отступов в данные не едет."""
    got = _collect(_rows([{'.t': _Target(text='  заголовок\n  ')}]),
                   [_field('t', '.t')])
    assert got == [{'t': 'заголовок'}]


# ————— mandatory: запись или мусор —————

def test_row_without_mandatory_field_is_not_a_record():
    """Шапка/разделитель подошли под селектор строки, но обязательного поля нет — не запись."""
    locator = _rows([{'.title': _Target(text='Товар'), '.price': _Target(text='10')},
                     {'.title': _Target(text=''), '.price': _Target(text='цена')},   # шапка
                     {'.title': _Target(text='Другой'), '.price': _Target(text='20')}])
    got = _collect(locator, [_field('title', '.title', mandatory=True),
                             _field('price', '.price')])
    assert got == [{'title': 'Товар', 'price': '10'}, {'title': 'Другой', 'price': '20'}]


def test_mandatory_absent_field_stops_reading_the_row():
    """Обязательного поля в строке нет — поля после него не читаются: строка отвергнута."""
    log = []
    locator = _rows([{'.a': _Target(text='x', log=log, tag='a1'),
                      '.b': _Target(text='', log=log, tag='b1')},
                     {'.a': _Target(text='y', log=log, tag='a2'),
                      '.b': _Target(text='есть', log=log, tag='b2')}])
    got = _collect(locator, [_field('a', '.a'), _field('b', '.b', mandatory=True),
                             _field('c', '.c')])
    assert got == [{'a': 'y', 'b': 'есть', 'c': ''}]
    assert log == ['a1', 'b1', 'a2', 'b2'], 'после отказа c в первой строке читать нечего'


def test_optional_absent_field_is_an_empty_value():
    """Нет optional-поля в строке — пустая строка в записи, а не отказ и не выброс строки."""
    got = _collect(_rows([{'.t': _Target(text='товар')}]),
                   [_field('t', '.t'), _field('note', '.note')])
    assert got == [{'t': 'товар', 'note': ''}]


# ————— атрибуты и поля формы —————

def test_attribute_field_reads_the_attribute():
    got = _collect(_rows([{'.a': _Target(attr='https://x/img.png  ')}]),
                   [_field('a', '.a', attribute='href')])
    assert got == [{'a': 'https://x/img.png'}]


def test_value_attribute_reads_the_form_field():
    """`attribute == 'value'` — значение поля формы, читается input_value, а не атрибутом."""
    got = _collect(_rows([{'.i': _Target(inp=' ivan@example.com ')}]),
                   [_field('e', '.i', attribute='value')])
    assert got == [{'e': 'ivan@example.com'}]


def test_absent_attribute_becomes_empty_string():
    """Атрибута нет — пустая строка, а не None: журнал и сверки читают строки."""
    got = _collect(_rows([{'.a': _Target(attr=None)}]),
                   [_field('a', '.a', attribute='href')])
    assert got == [{'a': ''}]


def test_broken_field_gives_empty_not_crash():
    """Чтение поля упало (узел отсоединился) — пустое значение, сбор продолжается."""
    got = _collect(_rows([{'.t': _Target(text='ок'), '.bad': _Target(fail=True)},
                          {'.t': _Target(text='ещё'), '.bad': _Target(text='норм')}]),
                   [_field('t', '.t'), _field('bad', '.bad')])
    assert got == [{'t': 'ок', 'bad': ''}, {'t': 'ещё', 'bad': 'норм'}]


# ————— вложенные списки —————

def test_nested_fields_stay_inside_their_row():
    """Поле-список: вложенные записи принадлежат своей строке, а не соседу."""
    locator = _rows([
        {'.n': _Target(text='дом'),
         '.g': [{'.s': _Target(text='фото1')}, {'.s': _Target(text='фото2')}]},
        {'.n': _Target(text='дача'), '.g': [{'.s': _Target(text='фото3')}]},
    ])
    photo = _field('s', '.s')
    got = _collect(locator, [_field('n', '.n'), _field('g', '.g', fields=[photo])])
    assert got == [{'n': 'дом', 'g': [{'s': 'фото1'}, {'s': 'фото2'}]},
                   {'n': 'дача', 'g': [{'s': 'фото3'}]}]


def test_empty_nested_list_is_not_mandatory_failure():
    """Пустой вложенный список — для mandatory это пусто: строка не запись."""
    locator = _rows([{'.n': _Target(text='нет галереи'), '.g': []},
                     {'.n': _Target(text='есть'), '.g': [{'.s': _Target(text='f')}]}])
    got = _collect(locator, [_field('n', '.n'),
                             _field('g', '.g', mandatory=True, fields=[_field('s', '.s')])])
    assert got == [{'n': 'есть', 'g': [{'s': 'f'}]}]


def test_depth_zero_does_not_recurse():
    """Нулевая глубина — вниз не идём: вложенное поле читается как обычное и даёт пусто."""
    locator = _rows([{'.n': _Target(text='дом'), '.g': [{'.s': _Target(text='фото')}]},
                     ])
    got = _collect(locator, [_field('n', '.n'),
                             _field('g', '.g', fields=[_field('s', '.s')])], depth=0)
    assert got == [{'n': 'дом', 'g': ''}]


# ————— предел количества строк —————

def test_rows_are_capped_at_the_limit(monkeypatch):
    """Лента с подгрузкой не утащится целиком: строк берётся не больше предела."""
    monkeypatch.setattr(rows_mod, 'BROWSER_SCENARIO_ROWS_LIMIT', 3)
    locator = _rows([{'.t': _Target(text=str(i))} for i in range(6)])
    got = _collect(locator, [_field('t', '.t')])
    assert len(got) == 3 and [r['t'] for r in got] == ['0', '1', '2']
