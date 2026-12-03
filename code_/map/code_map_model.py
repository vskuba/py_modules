"""
Модель схемы: сценарии от точек входа, шаги-действия над сущностями, передача данных ключами.

Функций в модели нет — они растворяются: вызов своей функции раскрывается на месте (с её
условиями), наружу выходят только **действия**:

| шаг | что это | откуда узнаём |
|-----|---------|---------------|
| `external` | вызов чужой системы | аргумент — адрес (`/api/...`, `http…`) или константа с ним; `fetch`, `requests` … |
| `db` | запись в хранилище | `flush`, `persist`, `commit`, `save` … (`CODE_MAP_MODEL_DB`) |
| `queue` | сообщение в очередь | `publish`, `dispatch` … (`CODE_MAP_MODEL_QUEUE`) |
| `key` | запись/чтение ключа данных `x['k']` | ключи, которые один сценарий пишет, а другой читает |
| `throw` | исключение | бросок; `caught` — перехвачено ли по пути до входа |
| `drop` | результат проверки выброшен | вызов своей функции, возвращающей `bool`, как оператор |

Точка входа — публичная функция, которую не зовёт никто из разобранного кода (её зовёт
каркас: контроллер, консьюмер, CLI). Сценарий без единого действия на схему не идёт — кроме
того, что только и делает, что читает входные данные: его находка (`code_map_check`) нужна.

⚠ Разрешение вызовов — по имени: `$this->x()` — свой класс, а в нём — ближний по файлу
(одинаковые имена классов в разных неймспейсах), потом цепочка предков (`extends` из
разобранного кода); `$this->api->x()` — класс, чьё имя есть в получателе (`api` ⊂ `ApiManager`);
единственная функция с таким именем — она, а не та, что объявлена внутри другой функции.
Неразрешённое — чужой код (каркас, библиотека): шагом становится, только если это действие.
"""
import re
from collections import defaultdict

from code_.map.code_map_check import CODE_MAP_CHECK_INPUT
from code_.map.code_map_parse import CODE_MAP_PARSE_HTTP, CODE_MAP_PARSE_URL

# Вызовы-записи в хранилище; получатель уточняет там, где имя слишком общее.
CODE_MAP_MODEL_DB = {'flush', 'persist', 'commit', 'save', 'saveAll', 'bulk_create', 'executeStatement',
                     'insert', 'upsert', 'executemany'}
CODE_MAP_MODEL_QUEUE = {'publish', 'basic_publish', 'dispatch', 'send_message', 'sendMessage', 'enqueue',
                        'produce'}
CODE_MAP_MODEL_HTTP = {'fetch', 'urlopen', 'curl_exec', 'request', 'get', 'post', 'put', 'patch', 'delete'}
CODE_MAP_MODEL_CHECK_NAME = re.compile(r'^(validate|verify|check|is|has|can)[A-Z_]')
CODE_MAP_MODEL_CTOR = ('__construct', '__init__', 'constructor')
# Глубина раскрытия вызовов: глубже — схема не читается, а циклы обрываются раньше.
CODE_MAP_MODEL_DEPTH = 8


def code_map_model(facts: dict) -> dict:
    """
    Собрать сценарии и передачу данных из фактов `code_map_parse`.

    Returns:
        {'scenarios': [{'id', 'label', 'file', 'line', 'steps': [шаг]}],
         'keys': {ключ: {'write': [ссылка], 'read': [ссылка], 'family', 'name'}},  — переданные между сценариями
         'endpoints': {адрес: [ссылка]}}
        Шаг: {'kind', 'label', 'file', 'line', 'conds', 'caught', 'via', …}; у шага ключа —
        'op', 'safe', 'family' и разметка 'input' (входные ли это данные) / 'shared' (ключ
        передан другому сценарию); ссылка: {'scenario', 'file', 'line'}.
    """
    funcs = facts['funcs']
    by_name = defaultdict(list)
    for func in funcs:
        by_name[func['name']].append(func)
    resolve = _Resolver(by_name, facts.get('consts') or {}, facts.get('classes') or {})
    called = {callee['id'] for func in funcs for event in func['events'] if event['kind'] == 'call'
              for callee in [resolve.callee(func, event)] if callee}
    scenarios = []
    for func in funcs:
        # Функция, объявленная внутри другой, — деталь её тела, а не вход: её зовёт та, в которой
        # она лежит, и наружу из неё никто не приходит.
        if not func['public'] or func['outer'] or func['name'] in CODE_MAP_MODEL_CTOR or func['id'] in called:
            continue
        steps = _code_map_model_steps(func, resolve, [], False, set(), 0)
        scenarios.append({'id': func['id'], 'label': _code_map_model_label(func), 'file': func['file'],
                          'line': func['line'], 'steps': steps})
    keys = _code_map_model_keys(scenarios)
    shared = {(refs['family'], refs['name']) for refs in keys.values()}
    for scenario in scenarios:
        for step in scenario['steps']:
            if step['kind'] == 'key':
                step['input'] = bool(CODE_MAP_CHECK_INPUT.search(step['family']))
                step['shared'] = (step['family'], step['label']) in shared
    # На схему — сценарии с действием: чужая система, хранилище, очередь, исключение, выброшенная
    # проверка или ключ, переданный другому сценарию. Билдер тела запроса (одни записи ключей
    # в свой массив) — не сценарий, а деталь чужого вызова. Чтение входных данных — действие:
    # не показать его — потерять находку про непроверенный ключ (`code_map_check`).
    scenarios = [scenario for scenario in scenarios if any(_code_map_model_action(step)
                                                           for step in scenario['steps'])]
    entries = {scenario['id'] for scenario in scenarios}
    return {'scenarios': scenarios, 'keys': keys, 'endpoints': _code_map_model_endpoints(scenarios),
            'funcs': [_code_map_model_digest(func, resolve, entries) for func in funcs]}


def _code_map_model_digest(func, resolve, entries) -> dict:
    """Логика одной функции без раскрытия: прямые действия и вызовы своих функций.

    Из этого строятся схемы файла и папки (`code_map_render_file` / `_dir`): там важно, что
    делает каждая функция сама и кого зовёт, а не сквозной путь от входа.
    """
    acts = []
    for event in func['events']:
        kind = event['kind']
        cond = event['conds'][-1] if event['conds'] else ''
        here = {'line': event['line'], 'cond': cond, 'conds': list(event['conds'])}
        if kind == 'call':
            callee = resolve.callee(func, event)
            if callee is not None:
                acts.append(dict(here, kind='call', target=callee['id'], label=callee['name']))
                if not event['used'] and (callee['returns'].lstrip('?') == 'bool'
                                          or CODE_MAP_MODEL_CHECK_NAME.match(callee['name'])):
                    acts.append(dict(here, kind='drop', label=callee['name']))
                continue
            effect = _code_map_model_effect(event, func, resolve)
            if effect:
                acts.append(dict(here, **effect))
        elif kind == 'key':
            key = event['key']
            if key.startswith('@'):
                key = _code_map_model_const(key, resolve, func['cls'])
            acts.append(dict(here, kind='key', label=key, op=event['op'],
                             family=_code_map_model_family(event.get('base_var', ''))))
        elif kind == 'throw':
            acts.append(dict(here, kind='throw', label=event['name'] or 'исключение'))
        elif kind == 'ret' and event.get('items'):
            acts.append(dict(here, kind='table', label=str(event['items'])))
    return {'id': func['id'], 'name': func['name'], 'cls': func['cls'], 'kw': func.get('kw') or 'class', 'file': func['file'], 'line': func['line'],
            'entry': func['id'] in entries, 'public': func['public'], 'acts': acts,
            'end': func.get('end') or func['line']}


class _Resolver:
    """Разрешение вызова в свою функцию и константы — в значение."""

    def __init__(self, by_name: dict, consts: dict, classes: dict):
        self.by_name, self.consts, self.classes = by_name, consts, classes

    def callee(self, caller: dict, event: dict):
        candidates = self.by_name.get(event['name']) or []
        if not candidates:
            return None
        recv = event.get('recv') or ''
        if recv in ('parent', 'super') or recv.startswith(('parent::', 'super')):
            return None                                # родительский класс — не свой метод
        if recv in ('$this', 'self', 'static', 'this') or recv.startswith(('self::', 'static::')):
            # Свой класс, а в нём — ближний по файлу: `ApiManager` в своём неймспейсе и `ApiManager`
            # по соседству — разные классы (02.12 брался первый встречный). Своего нет — предок
            # (`extends` из разобранного кода); нет и предка — пусть остаётся чужим: унаследованный
            # геттер билдера — не одноимённый метод соседа (02.12 так билдеры «ходили» в Nuvei).
            own = [func for func in candidates if func['cls'] == caller['cls']]
            return self._near(own or self._inherited(caller, candidates), caller)
        if not recv:                                   # голый вызов функции
            inner = [func for func in candidates if func['outer'] == caller['id']]
            if inner:
                return inner[0]                        # объявлена внутри этой же функции — она, не тёзка
            plain = [func for func in candidates if not func['cls'] and not func['outer']]
            return plain[0] if len(plain) == 1 else None
        # ⚠ Метод чужого объекта — только если имя получателя названо классом (`$this->apiManager`
        # → `ApiManager`): `$apiResponse->getPaymentStatus()` — не провайдер статуса с тем же именем.
        tail = re.split(r'->|\.|::', recv)[-1].lstrip('$_').replace('_', '').lower()
        hits = [func for func in candidates if func['cls'] and tail and tail in func['cls'].lower()]
        # Разные классы под одним получателем — не наш выбор; тёзки одного имени в разных файлах — да.
        return self._near(hits, caller) if len({func['cls'] for func in hits}) <= 1 else None

    def _near(self, funcs: list, caller: dict):
        """Из тёзок — свой: тот же файл, потом тот же неймспейс; не нашёл — первый."""
        if len(funcs) <= 1:
            return funcs[0] if funcs else None
        for group in ([func for func in funcs if func['file'] == caller['file']],
                      [func for func in funcs if func.get('ns') and func['ns'] == caller.get('ns')]):
            if group:
                return group[0]
        return funcs[0]

    def _inherited(self, caller: dict, candidates: list) -> list:
        """Методы предков по цепочке `extends`; глубже разобранного кода — пусто."""
        seen, queue = {caller['cls']}, list(self.classes.get(caller['cls'], ()))
        while queue:
            cls = queue.pop(0)
            if cls in seen:
                continue
            seen.add(cls)
            hits = [func for func in candidates if func['cls'] == cls]
            if hits:
                return hits
            queue += list(self.classes.get(cls, ()))
        return []

    def const(self, text: str, cls: str) -> str:
        """Значение константы по ссылке `self::K`, `self.K`, `Cls::K`, `Cls.K` или голому `K`."""
        text = text.lstrip('@')
        names = [text, text.replace('::', '.')]
        if cls:
            own = re.sub(r'^(?:self|static|this)(::|\.)', cls + r'\1', text)
            names += [own, own.replace('::', '.')]
        for name in names:
            if name in self.consts:
                return self.consts[name]
        short = re.split(r'::|\.', text)[-1]
        hits = [value for key, value in self.consts.items() if re.split(r'::|\.', key)[-1] == short]
        return hits[0] if len(hits) == 1 else ''


def _code_map_model_steps(func, resolve, conds, caught, stack, depth) -> list:
    steps, stack = [], stack | {func['id']}
    last_throw = None
    for event in func['events']:
        here = {'file': func['file'], 'line': event['line'], 'conds': conds + event['conds'],
                'caught': caught or event['caught'], 'via': func['id']}
        kind = event['kind']
        if kind == 'throw':
            last_throw = event['line']
            steps.append(dict(here, kind='throw', label=event['name'] or 'исключение'))
        elif kind == 'key':
            key = event['key']
            if key.startswith('@'):
                key = _code_map_model_const(key, resolve, func['cls'])
            steps.append(dict(here, kind='key', label=key, op=event['op'], safe=event['safe'],
                              family=_code_map_model_family(event.get('base_var', ''))))
        elif kind == 'call':
            callee = resolve.callee(func, event)
            if callee is not None and callee['id'] not in stack and depth < CODE_MAP_MODEL_DEPTH:
                if not event['used'] and (callee['returns'].lstrip('?') == 'bool'
                                          or CODE_MAP_MODEL_CHECK_NAME.match(callee['name'])):
                    steps.append(dict(here, kind='drop', label=callee['name'], target=callee['id'],
                                      target_file=callee['file'], target_line=callee['line']))
                steps += _code_map_model_steps(callee, resolve, here['conds'], here['caught'], stack, depth + 1)
                continue
            if callee is None:
                step = _code_map_model_effect(event, func, resolve)
                if step:
                    steps.append(dict(here, **step))
        elif kind == 'new' and event['line'] == last_throw:
            continue
    return steps


def _code_map_model_effect(event, func, resolve) -> dict:
    """Шаг из вызова чужого кода, если это действие над сущностью; иначе пусто."""
    name, recv = event['name'], event.get('recv') or ''
    for arg in event.get('args') or []:
        value = arg.strip('\'"') if arg[:1] in '\'"' else resolve.const(arg, func['cls'])
        if value and CODE_MAP_PARSE_URL.match(value):
            return {'kind': 'external', 'label': value.rstrip('/').split('/')[-1] or value, 'url': value}
    if name in CODE_MAP_MODEL_DB:
        return {'kind': 'db', 'label': name, 'recv': recv}
    if name in CODE_MAP_MODEL_QUEUE:
        return {'kind': 'queue', 'label': name, 'recv': recv}
    if name in CODE_MAP_MODEL_HTTP and (name in ('fetch', 'urlopen', 'curl_exec')
                                        or CODE_MAP_PARSE_HTTP.search(recv)):
        return {'kind': 'external', 'label': f'{recv}.{name}' if recv else name, 'url': ''}
    return {}


def _code_map_model_action(step) -> bool:
    """Ради такого шага сценарий идёт на схему: любое действие, ключ другому сценарию, чтение входа."""
    return (step['kind'] != 'key' or step['shared']
            or step['op'] == 'read' and CODE_MAP_CHECK_INPUT.search(step['family']) is not None)


def _code_map_model_keys(scenarios) -> dict:
    """Ключи, которые один сценарий пишет, а другой читает, — данные, переданные между ними.

    ⚠ Ключ — пара (семейство переменной, имя): `threeD` в теле запроса (`$data[…]`) и в ответе
    (`$response[…]`) — разные данные с одним именем, связи между ними нет. Поэтому в словарях
    и проверках ключ живёт парой; на схеме имя остаётся коротким, а то же имя в двух
    семействах показывается с префиксом семейства — иначе их не отличить.
    """
    found = defaultdict(lambda: {'write': [], 'read': []})
    for scenario in scenarios:
        for step in scenario['steps']:
            if step['kind'] == 'key':
                found[(step['family'], step['label'])][step['op']].append(
                    {'scenario': scenario['id'], 'file': step['file'], 'line': step['line'], 'safe': step['safe']})
    pairs = {}
    for (family, key), refs in found.items():
        writers = {ref['scenario'] for ref in refs['write']}
        readers = {ref['scenario'] for ref in refs['read']}
        if writers and readers - writers:
            pairs[(family, key)] = dict(refs, family=family, name=key)
    names = defaultdict(set)
    for (family, key) in pairs:
        names[key].add(family)
    return {(key if len(names[key]) == 1 else f'{family}:{key}'): refs for (family, key), refs in pairs.items()}


def _code_map_model_const(key: str, resolve, cls: str) -> str:
    """Ключ-константа `@Cls::NAME` / `@Cls.NAME` → её значение; не раскрылась — короткое имя."""
    return resolve.const(key, cls) or re.split(r'::|\.', key[1:])[-1]


def _code_map_model_family(base: str) -> str:
    """Семейство переменной ключа: `$extra`, `$payment->getExtra()`, `self.extra` → `extra`."""
    head = re.sub(r'\[.*$', '', base)
    words = re.findall(r'[A-Za-z_]\w*', head)
    word = words[-1] if words else head
    return re.sub(r'^get(?=[A-Z_])', '', word).lstrip('_').lower()


def _code_map_model_endpoints(scenarios) -> dict:
    found = defaultdict(list)
    for scenario in scenarios:
        for step in scenario['steps']:
            if step['kind'] == 'external':
                found[step.get('url') or step['label']].append(
                    {'scenario': scenario['id'], 'file': step['file'], 'line': step['line']})
    return dict(found)


def _code_map_model_label(func) -> str:
    return f"{func['cls']}.{func['name']}" if func['cls'] else func['name']
