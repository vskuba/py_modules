"""
Проверки модели схемы — находки, которые видно на картинке и которые подсвечивает отрисовка.

Проверки смотрят только на модель (`code_map_model`), поэтому одни на все языки:

| вид | уровень | что |
|-----|---------|-----|
| `drop` | crit | результат проверки (`bool`, `validate*`/`verify*`/`is*`) выброшен — проверка ничего не решает |
| `unsafe` | minor | ключ **входных** данных (запрос, ответ, уведомление, тело, JSON) читается без проверки наличия |
| `escape` | minor | исключения бросаются и не ловятся до входа — исход решает вызывающий (одна строка на сценарий) |

⚠ `unsafe` — только для входа: свои словари программа читает по ключу законно, и на
`py_modules` проверка без этого фильтра дала 71 шум из 71 (02.12). Вход узнаётся по имени
переменной (`CODE_MAP_CHECK_INPUT`), разметку ставит модель (`step['input']`); ключ, уже
проверенный в этом сценарии (защищённое чтение, условие с ним), дальше читается спокойно.
⚠ Ключ — пара (семейство, имя), как в модели: `threeD` запроса не проверяется условием на
`threeD` ответа. Ключ, переданный другому сценарию (`step['shared']`), — уже не вход.
⚠ `escape` — мелочь, а не риск: у библиотеки бросок — договор с вызывающим. Важен он там,
где вызывающий каркас превращает любое исключение в исход (платёж FAILED) — это видно на ленте.

Находка: {'kind', 'level', 'scenario', 'text', 'file', 'line'}. Уровни — `crit`, `warn`, `minor`.
"""
import re

CODE_MAP_CHECK_LEVELS = ('crit', 'warn', 'minor')
CODE_MAP_CHECK_INPUT = re.compile(
    r'(request|response|notification|payload|body|query|params|json|decode|input|event|message|'
    r'headers|form|post|webhook|callback)', re.I)


def code_map_check(model: dict) -> list:
    """
    Находки по модели — от тяжёлых к мелким, без повторов по (вид, файл, строка).

    Returns:
        [{'kind', 'level', 'scenario', 'text', 'file', 'line'}]
    """
    found, seen = [], set()

    def add(kind, level, scenario, text, file, line):
        # `escape` — строка на сценарий: общий бросок (`ApiManager:255`) у двух входов — две находки.
        key = (kind, file, line, scenario if kind == 'escape' else '')
        if key not in seen:
            seen.add(key)
            found.append({'kind': kind, 'level': level, 'scenario': scenario, 'text': text,
                          'file': file, 'line': line})

    for scenario in model['scenarios']:
        label = scenario['label']
        checked, escapes = set(), []
        for step in scenario['steps']:
            if step['kind'] == 'drop':
                add('drop', 'crit', label, f"результат {step['label']}() выброшен — проверка ни на что не влияет",
                    step['file'], step['line'])
            elif step['kind'] == 'throw' and not step['caught']:
                escapes.append(step)
            elif step['kind'] == 'key' and step['op'] == 'read' and not step['shared']:
                # Ключ — пара (семейство, имя): `threeD` запроса и `threeD` ответа проверкой
                # одного не проверяются, и «передан другому сценарию» по одному имени не узнать.
                pair = (step['family'], step['label'])
                if step['safe'] or any(f"'{step['label']}'" in cond for cond in step['conds']):
                    checked.add(pair)
                elif pair not in checked and step['input']:
                    add('unsafe', 'minor', label, f"ключ «{step['label']}» входных данных читается без проверки наличия",
                        step['file'], step['line'])
        if escapes:
            names = sorted({step['label'] for step in escapes})
            add('escape', 'minor', label, f"наружу уходят: {', '.join(names)} (мест: {len(escapes)}) — исход "
                                          f"решает вызывающий", escapes[0]['file'], escapes[0]['line'])
    return sorted(found, key=lambda item: CODE_MAP_CHECK_LEVELS.index(item['level']))
