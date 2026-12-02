"""
Суть функций простыми словами — для схем, которые читает человек, а не программист.

Разбор (`code_map_parse`) знает устройство кода, но не смысл: он видит `$requestData['checksum'] = …`,
а человеку нужно «собирает данные для запроса к провайдеру». Смысл даёт локальная модель (gx10,
бесплатно): на функцию — одна фраза сути, что получает, что отдаёт и до 7 шагов словами.

Модель держим на привязи, чтобы картинка не врала:
- каждый шаг ссылается на строки, и строки проверяются — они внутри функции; шаг без строк или со
  строками снаружи отбрасывается;
- вид шага — из закрытого списка (`CODE_MAP_DESCRIBE_KINDS`), иначе шаг отбрасывается;
- ответ не JSON или пустой — описания нет, схема строится по фактам разбора, как раньше.

Кеш — по хешу текста функции и версии задания (`~/.cache/code_map/describe.json`): код не менялся —
модель не зовётся, первый прогон Nuvei ~15 с на функцию, повторный мгновенный.
"""
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from text_.text_humanize import text_humanize_gx10

CODE_MAP_DESCRIBE_CACHE = Path(os.environ.get('CODE_MAP_DESCRIBE_CACHE')
                               or Path.home() / '.cache' / 'code_map' / 'describe.json')
# Виды шага: модель выбирает из них; от вида — форма вершины на схеме и пиктограмма.
CODE_MAP_DESCRIBE_KINDS = ('call', 'send', 'save', 'read', 'write', 'check', 'error', 'return')
# Версия задания: меняется задание — старый кеш не годится.
CODE_MAP_DESCRIBE_VERSION = '1'
CODE_MAP_DESCRIBE_STEPS = 7
CODE_MAP_DESCRIBE_FOLDER = (
    'Ты объясняешь устройство программы людям, которые не читают код. Дана папка: какие в ней файлы и '
    'вложенные папки, что делает каждый, и кто из них кого вызывает. Скажи одной-двумя короткими фразами '
    'простыми словами, ПОЧЕМУ эти части лежат вместе: по какому признаку они объединены (общая задача, '
    'один этап, один вид работы) и как связаны между собой. Не пересказывай каждую часть. Без технических '
    'имён. Ответ — только эти фразы, без кавычек и вступлений.')
CODE_MAP_DESCRIBE_GROUP = (
    'Ты объясняешь программу людям, которые не читают код. Дан кусок программы и что делает каждая его '
    'часть. Скажи одной-двумя короткими фразами простыми словами, ЗАЧЕМ этот кусок существует и что он '
    'делает в целом — его цель, а не перечень частей. Без технических имён (файлов, классов, функций, '
    'переменных, адресов). Ответ — только эти фразы, без кавычек и вступлений.')
CODE_MAP_DESCRIBE_WORKERS = 2
CODE_MAP_DESCRIBE_TOKENS = 900
CODE_MAP_DESCRIBE_SYSTEM = (
    'Ты объясняешь код людям, которые его не читают. Отвечай ТОЛЬКО JSON без пояснений. Формат: '
    '{"summary": "одна короткая фраза простыми словами: что делает функция и зачем", '
    '"input": "что получает, простыми словами, или ничего", '
    '"output": "что отдаёт, простыми словами, или ничего", '
    '"steps": [{"do": "шаг простыми словами, 2-6 слов", "kind": "call|send|save|read|write|check|error|return", '
    '"if": "условие простыми словами или пусто", "lines": [номера строк]}]}. '
    'Не больше 7 шагов. Никаких технических имён — ни переменных, ни ключей, ни классов, ни методов, '
    'ни адресов: только суть (например «получает токен сессии у провайдера», «если ответа нет — ошибка»). '
    'send — обращение к внешней системе, save — сохранение в базу, call — передача работы другой части '
    'программы, check — проверка, error — остановка с ошибкой. Номера строк бери из начала строк.')


def code_map_describe(funcs: list, call=None, cache_path=None, workers: int = CODE_MAP_DESCRIBE_WORKERS,
                      contexts: dict = None) -> dict:
    """
    Описать функции простыми словами (с кешем).

    ⚠ Суть не вычитать из одной функции: нужна её цель — зачем она написана. Поэтому модель получает
    и место функции в системе (`contexts`: файл, класс, кто её зовёт, кого зовёт она, сценарии).

    Args:
        funcs: функции из фактов (`code_map_parse`): нужны `id`, `file`, `line`, `end`.
        contexts: {id функции: текст контекста} — идёт перед кодом функции.
        call: (текст, системный промпт) -> ответ модели; по умолчанию gx10.
        cache_path: файл кеша; по умолчанию `CODE_MAP_DESCRIBE_CACHE`.

    Returns:
        {id функции: {'summary', 'input', 'output', 'steps': [{'do', 'kind', 'if', 'lines'}]}} — только
        функции с годным ответом.
    """
    call = call or _code_map_describe_gx10
    path = Path(cache_path or CODE_MAP_DESCRIBE_CACHE)
    cache = _code_map_describe_load(path)
    jobs, out = [], {}
    for func in funcs:
        source = code_map_describe_source(func)
        if not source:
            continue
        context = (contexts or {}).get(func['id'], '')
        source = f'Контекст:\n{context}\n\nКод функции:\n{source}' if context else source
        key = hashlib.sha1(f'{CODE_MAP_DESCRIBE_VERSION}\n{source}'.encode()).hexdigest()
        if key in cache:
            if cache[key]:
                out[func['id']] = cache[key]
            continue
        jobs.append((func, source, key))

    def run(job):
        func, source, key = job
        try:
            answer = call(source, CODE_MAP_DESCRIBE_SYSTEM)
        except RuntimeError:
            return key, func['id'], None, False          # модель недоступна — не кешируем, спросим потом
        return key, func['id'], code_map_describe_check(answer, func['line'], func['end']), True

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for key, fid, result, final in pool.map(run, jobs):
            if final:
                cache[key] = result or {}
            if result:
                out[fid] = result
    if jobs:
        _code_map_describe_save(path, cache)
    return out


def code_map_describe_group(parts: dict, what: str, call=None, cache_path=None, system: str = '',
                            extra: str = '') -> str:
    """
    Суть файла, папки или всего кода — одной-двумя фразами из сутей его частей (с кешем).

    Args:
        parts: {имя части: её суть} — функции файла, файлы папки, папки корня.
        what: что описываем («файл ApiManager.php», «папка Api», «весь код Nuvei»).
        system: своё задание модели (папке — `CODE_MAP_DESCRIBE_FOLDER`: почему части вместе).
        extra: добавка к материалу (папке — кто из частей кого зовёт).

    Returns:
        Суть простыми словами; пусто — частей нет или модель не ответила.
    """
    parts = {name: text for name, text in parts.items() if text}
    if not parts:
        return ''
    call = call or _code_map_describe_gx10_group
    path = Path(cache_path or CODE_MAP_DESCRIBE_CACHE)
    material = f'{what}. Из чего состоит (часть — что делает):\n' + '\n'.join(f'- {name}: {text}' for name, text in parts.items())
    material += f'\n{extra}' if extra else ''
    system = system or CODE_MAP_DESCRIBE_GROUP
    key = 'group:' + hashlib.sha1(f'{CODE_MAP_DESCRIBE_VERSION}\n{system}\n{material}'.encode()).hexdigest()
    cache = _code_map_describe_load(path)
    if key in cache:
        return cache[key]
    try:
        answer = _code_map_describe_text(call(material, system), 300)
    except RuntimeError:
        return ''
    cache[key] = answer
    _code_map_describe_save(path, cache)
    return answer


def code_map_describe_source(func: dict) -> str:
    """Текст функции с номерами строк (`12: …`) — модель ссылается на них, проверка их сверяет."""
    try:
        lines = Path(func['file']).read_text(encoding='utf-8', errors='replace').splitlines()
    except OSError:
        return ''
    start, end = func['line'], func.get('end') or func['line']
    return '\n'.join(f'{number}: {lines[number - 1]}' for number in range(start, min(end, len(lines)) + 1))


def code_map_describe_check(answer: str, start: int, end: int) -> dict:
    """
    Разобрать и проверить ответ модели: шаги — только со строками внутри функции и известного вида.

    Returns:
        Описание или пустой словарь, если ответ негоден (не JSON, нет сути, нет ни одного шага).
    """
    match = re.search(r'\{.*\}', answer or '', re.S)
    try:
        data = json.loads(match.group(0)) if match else {}
    except ValueError:
        return {}
    if not isinstance(data, dict) or not str(data.get('summary') or '').strip():
        return {}
    steps = []
    for step in data.get('steps') or []:
        if not isinstance(step, dict):
            continue
        lines = sorted({int(line) for line in step.get('lines') or [] if str(line).isdigit() and start <= int(line) <= end})
        kind = str(step.get('kind') or '')
        text = _code_map_describe_text(step.get('do'))
        if lines and text and kind in CODE_MAP_DESCRIBE_KINDS:
            steps.append({'do': text, 'kind': kind, 'if': _code_map_describe_text(step.get('if')), 'lines': lines})
    if not steps:
        return {}
    return {'summary': _code_map_describe_text(data.get('summary'), 200),
            'input': _code_map_describe_text(data.get('input'), 160) or 'ничего',
            'output': _code_map_describe_text(data.get('output'), 160) or 'ничего',
            'steps': steps[:CODE_MAP_DESCRIBE_STEPS]}


def _code_map_describe_gx10_group(material: str, system: str) -> str:
    return text_humanize_gx10(material, system, instruction='Скажи суть:', tokens=300)


def _code_map_describe_gx10(source: str, system: str) -> str:
    return text_humanize_gx10(source, system, instruction='Объясни функцию:', tokens=CODE_MAP_DESCRIBE_TOKENS)


def _code_map_describe_text(value, limit: int = 90) -> str:
    text = ' '.join(str(value or '').split()).strip(' .')
    return text[:limit]


def _code_map_describe_load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return {}


def _code_map_describe_save(path: Path, cache: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix('.tmp')
        tmp.write_text(json.dumps(cache, ensure_ascii=False), encoding='utf-8')
        tmp.replace(path)
    except OSError:
        pass                                              # кеш — ускорение, не условие
