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
каркас: контроллер, консьюмер, CLI). Сценарий без единого действия на схему не идёт.

⚠ Разрешение вызовов — по имени: `$this->x()` — свой класс; `$this->api->x()` — класс, чьё
имя есть в получателе (`api` ⊂ `ApiManager`); единственная функция с таким именем — она.
Неразрешённое — чужой код (каркас, библиотека): шагом становится, только если это действие.
"""
import re
from collections import defaultdict

# Вызовы-записи в хранилище; получатель уточняет там, где имя слишком общее.
CODE_MAP_MODEL_DB = {'flush', 'persist', 'commit', 'save', 'saveAll', 'bulk_create', 'executeStatement',
                     'insert', 'upsert', 'executemany'}
CODE_MAP_MODEL_QUEUE = {'publish', 'basic_publish', 'dispatch', 'send_message', 'sendMessage', 'enqueue',
                        'produce'}
CODE_MAP_MODEL_HTTP = {'fetch', 'urlopen', 'curl_exec', 'request', 'get', 'post', 'put', 'patch', 'delete'}
CODE_MAP_MODEL_HTTP_RECV = re.compile(r'(requests|httpx|axios|http|client|session)', re.I)
CODE_MAP_MODEL_CHECK_NAME = re.compile(r'^(validate|verify|check|is|has|can)[A-Z_]')
CODE_MAP_MODEL_URL = re.compile(r'^(https?://|/[\w.-]+/)')
CODE_MAP_MODEL_CTOR = ('__construct', '__init__', 'constructor')
# Глубина раскрытия вызовов: глубже — схема не читается, а циклы обрываются раньше.
CODE_MAP_MODEL_DEPTH = 8


def code_map_model(facts: dict) -> dict:
    """
    Собрать сценарии и передачу данных из фактов `code_map_parse`.

    Returns:
        {'scenarios': [{'id', 'label', 'file', 'line', 'steps': [шаг]}],
         'keys': {ключ: {'write': [ссылка], 'read': [ссылка]}},  — только переданные между сценариями
         'endpoints': {адрес: [ссылка]}}
        Шаг: {'kind', 'label', 'file', 'line', 'conds', 'caught', 'via', …}; ссылка: {'scenario', 'file', 'line'}.
    """
    funcs = facts['funcs']
    by_name = defaultdict(list)
    for func in funcs:
        by_name[func['name']].append(func)
    resolve = _Resolver(by_name, facts.get('consts') or {})
    called = {callee['id'] for func in funcs for event in func['events'] if event['kind'] == 'call'
              for callee in [resolve.callee(func, event)] if callee}
    scenarios = []
    for func in funcs:
        if not func['public'] or func['name'] in CODE_MAP_MODEL_CTOR or func['id'] in called:
            continue
        steps = _code_map_model_steps(func, resolve, [], False, set(), 0)
        scenarios.append({'id': func['id'], 'label': _code_map_model_label(func), 'file': func['file'],
                          'line': func['line'], 'steps': steps})
    keys = _code_map_model_keys(scenarios)
    # На схему — сценарии с действием: чужая система, хранилище, очередь, исключение, выброшенная
    # проверка или ключ, переданный другому сценарию. Билдер тела запроса (одни записи ключей
    # в свой массив) — не сценарий, а деталь чужого вызова.
    scenarios = [scenario for scenario in scenarios
                 if any(step['kind'] != 'key' or step['label'] in keys for step in scenario['steps'])]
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
                key = resolve.const(key, func['cls']) or key[1:].split('::')[-1]
            acts.append(dict(here, kind='key', label=key, op=event['op'],
                             family=_code_map_model_family(event.get('base_var', ''))))
        elif kind == 'throw':
            acts.append(dict(here, kind='throw', label=event['name'] or 'исключение'))
        elif kind == 'ret' and event.get('items'):
            acts.append(dict(here, kind='table', label=str(event['items'])))
    return {'id': func['id'], 'name': func['name'], 'cls': func['cls'], 'file': func['file'], 'line': func['line'],
            'entry': func['id'] in entries, 'public': func['public'], 'acts': acts}


class _Resolver:
    """Разрешение вызова в свою функцию и константы — в значение."""

    def __init__(self, by_name: dict, consts: dict):
        self.by_name, self.consts = by_name, consts

    def callee(self, caller: dict, event: dict):
        candidates = self.by_name.get(event['name']) or []
        if not candidates:
            return None
        recv = event.get('recv') or ''
        # ⚠ Свой метод — только свой класс: `$this->getSessionToken()` у билдера — его
        # унаследованный геттер, а не одноимённый метод соседа (02.12 так билдеры «ходили» в Nuvei).
        if recv in ('parent', 'super') or recv.startswith(('parent::', 'super')):
            return None                                # родительский класс — не свой метод
        if recv in ('$this', 'self', 'static', 'this') or recv.startswith(('self::', 'static::')):
            same = [func for func in candidates if func['cls'] == caller['cls']]
            return same[0] if same else None
        if not recv:                                   # голый вызов функции
            plain = [func for func in candidates if not func['cls']]
            return plain[0] if len(plain) == 1 else None
        # ⚠ Метод чужого объекта — только если имя получателя названо классом (`$this->apiManager`
        # → `ApiManager`): `$apiResponse->getPaymentStatus()` — не провайдер статуса с тем же именем.
        tail = re.split(r'->|\.|::', recv)[-1].lstrip('$_').replace('_', '').lower()
        hits = [func for func in candidates if func['cls'] and tail and tail in func['cls'].lower()]
        return hits[0] if len(hits) == 1 else None

    def const(self, text: str, cls: str) -> str:
        text = text.lstrip('@')
        for name in (text, text.replace('self::', f'{cls}::').replace('static::', f'{cls}::')):
            if name in self.consts:
                return self.consts[name]
        short = text.split('::')[-1]
        hits = [value for key, value in self.consts.items() if key.split('::')[-1] == short]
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
                key = resolve.const(key, func['cls']) or key[1:].split('::')[-1]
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
        if value and CODE_MAP_MODEL_URL.match(value):
            return {'kind': 'external', 'label': value.rstrip('/').split('/')[-1] or value, 'url': value}
    if name in CODE_MAP_MODEL_DB:
        return {'kind': 'db', 'label': name, 'recv': recv}
    if name in CODE_MAP_MODEL_QUEUE:
        return {'kind': 'queue', 'label': name, 'recv': recv}
    if name in CODE_MAP_MODEL_HTTP and (name in ('fetch', 'urlopen', 'curl_exec') or CODE_MAP_MODEL_HTTP_RECV.search(recv)):
        return {'kind': 'external', 'label': f'{recv}.{name}' if recv else name, 'url': ''}
    return {}


def _code_map_model_keys(scenarios) -> dict:
    """Ключи, которые один сценарий пишет, а другой читает, — данные, переданные между ними.

    ⚠ Ключ — пара (семейство переменной, имя): `threeD` в теле запроса (`$data[…]`) и в ответе
    (`$response[…]`) — разные данные с одним именем, связи между ними нет.
    """
    found = defaultdict(lambda: {'write': [], 'read': []})
    for scenario in scenarios:
        for step in scenario['steps']:
            if step['kind'] == 'key':
                found[(step['family'], step['label'])][step['op']].append(
                    {'scenario': scenario['id'], 'file': step['file'], 'line': step['line'], 'safe': step['safe']})
    shared = {}
    for (family, key), refs in found.items():
        writers = {ref['scenario'] for ref in refs['write']}
        readers = {ref['scenario'] for ref in refs['read']}
        if writers and readers - writers:
            shared[key] = dict(refs, family=family)
    return shared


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
