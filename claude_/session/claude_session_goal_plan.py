"""План Goal сессии: дерево шагов, реестр «уже пробовали», ретроспективы, циклы.

Долгая Goal («заработать $5») без плана ходит по кругу: заметки кругов — лента, из
которой через двадцать кругов не вычитать, что уже пробовали, а контекст беседы сжимается.
Поэтому ход работы — структура в файле `<CLAUDE_SESSION_GOAL_NOTES>/<sessionId>.plan.json`:

* **Узлы** — направления и шаги деревом (`1`, `1.2`, `1.2.1`), состояние каждого:
  `todo` · `doing` · `done` · `dead` (тупик, с причиной) · `ask` (вопрос человеку).
  Вопрос держит **только свой узел**: работа идёт по другим ветвям.
* **Реестр `tried`** — что уже делали, коротким ключом («площадка:способ») с итогом:
  перед действием круг сверяется, повтор — только с пометкой, что изменилось.
* **Цикл**: план → шаги (`next` выбирает: сначала `doing`, потом `todo` по порядку) →
  открытых шагов нет — `RETRO`: ретроспектива (`retro`) архивирует план и начинает цикл
  N+1; новый план строится по ретроспективам и реестру — тупики прошлых циклов не
  повторяются. `next` → `WAIT` — все открытые шаги ждут ответа человека: тогда и только
  тогда Goal может стоять.
* **Буксующий шаг** — `STALE`: круг (`next --round`) выдаёт тот же узел, а его состояние
  не меняется уже `CLAUDE_SESSION_GOAL_PLAN_STALE` кругов. Шаг без конца («наблюдать»,
  «ждать новых задач») — это Loop внутри Goal: так цель «Заработать $5» сутки ходила по
  кругу с одним узлом «пассивное наблюдение» и ничего нового не искала. `STALE` требует
  закрыть узел и строить дальше активными шагами.
* **Критерий и прогресс** (`criterion`, `progress`) — чем мерить достижение («$ на
  счёте») и где сейчас («$0 / $5»): видно в подсказке над словом «Goal».

```bash
M="python3 -m claude_.session.claude_session_goal_plan"
$M show <sid>                              # план, реестр, прошлые ретроспективы
$M criterion <sid> "деньги на счёте, $5"   ·  $M progress <sid> "$0 / $5"
$M add <sid> <родитель|-> "шаг"            # печатает номер нового узла
$M set <sid> <узел> doing|done|dead|todo ["почему"]
$M ask <sid> <узел> "вопрос"               # узел ждёт ответа, остальные — в работу
$M next <sid> [--round]                    # NODE <узел> <шаг> | STALE <узел> <шаг> | WAIT | RETRO | EMPTY
$M tried <sid> "ключ" ["итог"]             # без итога — проверка: NEW или прошлый итог
$M retro <sid> "что сработало, тупики, выводы"   # цикл N+1 с пустым планом
```
"""
import json
import os
import sys
import time

from claude_.session.claude_session_goal import CLAUDE_SESSION_GOAL_NOTES, claude_session_goal_note

# Состояния узла; открытые — те, по которым ещё можно работать.
CLAUDE_SESSION_GOAL_PLAN_STATES = ('todo', 'doing', 'done', 'dead', 'ask')
CLAUDE_SESSION_GOAL_PLAN_OPEN = ('doing', 'todo')
# Значки состояний в показе плана.
CLAUDE_SESSION_GOAL_PLAN_MARK = {'todo': '○', 'doing': '▶', 'done': '✓', 'dead': '✗', 'ask': '?'}
# Сколько прошлых ретроспектив показывать целиком (остальные — строкой).
CLAUDE_SESSION_GOAL_PLAN_RETROS = 3
# Сколько кругов подряд узел может выдаваться без смены состояния, прежде чем стать `stale`.
CLAUDE_SESSION_GOAL_PLAN_STALE = 3


def claude_session_goal_plan_path(session_id: str) -> str:
    """Файл плана Goal сессии."""
    return os.path.join(os.path.expanduser(CLAUDE_SESSION_GOAL_NOTES), f'{session_id}.plan.json')


def claude_session_goal_plan_get(session_id: str) -> dict:
    """План: `{cycle, criterion, progress, nodes: {номер: {...}}, tried: {ключ: {...}}, retros: [...]}`."""
    try:
        with open(claude_session_goal_plan_path(session_id), encoding='utf-8') as handle:
            plan = json.load(handle)
        if isinstance(plan, dict):
            return _claude_session_goal_plan_norm(plan)
    except (OSError, ValueError):
        pass
    return _claude_session_goal_plan_norm({})


def claude_session_goal_plan_add(session_id: str, parent: str, title: str) -> str:
    """Добавить шаг под `parent` (`-` или пусто — направление верхнего уровня); вернуть его номер."""
    plan = claude_session_goal_plan_get(session_id)
    parent = '' if parent in ('', '-') else parent
    if parent and parent not in plan['nodes']:
        raise ValueError(f'узла {parent} нет')
    siblings = [key for key, node in plan['nodes'].items() if node['parent'] == parent]
    number = f"{parent}.{len(siblings) + 1}" if parent else str(len(siblings) + 1)
    plan['nodes'][number] = {'parent': parent, 'title': title, 'state': 'todo', 'why': '', 'at': time.time()}
    _claude_session_goal_plan_write(session_id, plan)
    return number


def claude_session_goal_plan_set(session_id: str, number: str, state: str, why: str = '') -> None:
    """Состояние узла; `dead` — с причиной (по ней новый план не повторит тупик)."""
    if state not in CLAUDE_SESSION_GOAL_PLAN_STATES:
        raise ValueError(f'состояние {state}: одно из {", ".join(CLAUDE_SESSION_GOAL_PLAN_STATES)}')
    plan = claude_session_goal_plan_get(session_id)
    if number not in plan['nodes']:
        raise ValueError(f'узла {number} нет')
    node = plan['nodes'][number]
    if node.get('state') != state:
        # Сменилось состояние — шаг двигается: счёт кругов на нём сначала.
        node.pop('rounds', None)
    node.update({'state': state, 'at': time.time()})
    if why:
        node['why'] = why
    if state != 'ask':
        node.pop('ask', None)
    _claude_session_goal_plan_write(session_id, plan)


def claude_session_goal_plan_ask(session_id: str, number: str, question: str) -> None:
    """Вопрос человеку на узле: держит только этот узел, остальные ветви — в работу.

    Вопрос заодно — тревога цели (`note --alert`): слово в таблице мигает, пока человек не
    напишет в сессию. ⚠ Вопрос только в плане человек не видел: модель записала его и не
    задала, а жёлтое слово без мигания легко пропустить. Сам вопрос — только инструментом
    `AskUserQuestion`: текст в чате вопросом не считается, сессия выглядит праздной.
    """
    plan = claude_session_goal_plan_get(session_id)
    if number not in plan['nodes']:
        raise ValueError(f'узла {number} нет')
    plan['nodes'][number].update({'state': 'ask', 'ask': question, 'at': time.time()})
    _claude_session_goal_plan_write(session_id, plan)
    claude_session_goal_note(session_id, f'Вопрос к шагу {number}: {question}', alert=True)


def claude_session_goal_plan_next(session_id: str, count: bool = False) -> dict:
    """Следующий шаг: `{state: node|stale|wait|retro|empty, node, title, asks}`.

    `node` — сначала `doing`, потом `todo` по порядку номеров; у шага с подшагами берётся
    подшаг (лист). Узел под закрытым предком (`done`/`dead`/`ask`) не берётся. `wait` —
    открытых нет, но есть вопросы. `retro` — плана исчерпан: пора ретроспективы.
    `empty` — плана нет (первый круг цикла): составить. `count` — это круг: выданному узлу
    прибавляется круг; больше `CLAUDE_SESSION_GOAL_PLAN_STALE` без смены состояния — `stale`.
    ⚠ Считает только круг (`next --round`); хук Stop и подсказка зовут без `count`.
    """
    plan = claude_session_goal_plan_get(session_id)
    nodes = plan['nodes']
    if not nodes:
        return {'state': 'empty', 'node': '', 'title': '', 'asks': []}
    asks = [f"{key}: {node.get('ask', '')}" for key, node in _claude_session_goal_plan_sorted(nodes)
            if node['state'] == 'ask']
    for wanted in CLAUDE_SESSION_GOAL_PLAN_OPEN:
        for key, node in _claude_session_goal_plan_sorted(nodes):
            if (node['state'] == wanted and _claude_session_goal_plan_reachable(nodes, key)
                    and not _claude_session_goal_plan_open_children(nodes, key)):
                state = 'node'
                if count:
                    node['rounds'] = node.get('rounds', 0) + 1
                    _claude_session_goal_plan_write(session_id, plan)
                    if node['rounds'] > CLAUDE_SESSION_GOAL_PLAN_STALE:
                        state = 'stale'
                return {'state': state, 'node': key, 'title': node['title'], 'asks': asks,
                        'rounds': node.get('rounds', 0)}
    if asks:
        return {'state': 'wait', 'node': '', 'title': '', 'asks': asks}
    return {'state': 'retro', 'node': '', 'title': '', 'asks': []}


def claude_session_goal_plan_tried(session_id: str, key: str, outcome: str = '') -> str:
    """Реестр «уже пробовали»: с итогом — записать; без — проверить (`NEW` или прошлый итог)."""
    plan = claude_session_goal_plan_get(session_id)
    key = ' '.join(key.lower().split())
    if not outcome:
        seen = plan['tried'].get(key)
        return f"цикл {seen['cycle']}: {seen['outcome']}" if seen else 'NEW'
    plan['tried'][key] = {'outcome': outcome, 'cycle': plan['cycle'], 'at': time.time()}
    _claude_session_goal_plan_write(session_id, plan)
    return outcome


def claude_session_goal_plan_retro(session_id: str, text: str) -> int:
    """Ретроспектива цикла: план уходит в архив, начинается цикл N+1 с пустым планом. Вернуть N+1."""
    plan = claude_session_goal_plan_get(session_id)
    counts = _claude_session_goal_plan_counts(plan['nodes'])
    plan['retros'].append({'cycle': plan['cycle'], 'text': text, 'at': time.time(), 'counts': counts,
                           'dead': [f"{node['title']} — {node.get('why', '')}"
                                    for _, node in _claude_session_goal_plan_sorted(plan['nodes'])
                                    if node['state'] == 'dead']})
    plan.update({'cycle': plan['cycle'] + 1, 'nodes': {}})
    _claude_session_goal_plan_write(session_id, plan)
    return plan['cycle']


def claude_session_goal_plan_field(session_id: str, field: str, text: str) -> None:
    """Критерий достижения (`criterion`) или прогресс по нему (`progress`)."""
    if field not in ('criterion', 'progress'):
        raise ValueError(f'поле {field}: criterion или progress')
    plan = claude_session_goal_plan_get(session_id)
    plan[field] = text
    _claude_session_goal_plan_write(session_id, plan)


def claude_session_goal_plan_summary(session_id: str) -> dict:
    """Сводка для подсказки: `{cycle, criterion, progress, doing, counts, asks}`; плана нет — `{}`."""
    plan = claude_session_goal_plan_get(session_id)
    if not plan['nodes'] and not plan['retros'] and not plan['criterion']:
        return {}
    doing = [f"{key} {node['title']}" for key, node in _claude_session_goal_plan_sorted(plan['nodes'])
             if node['state'] == 'doing']
    asks = [f"{key}: {node.get('ask', '')}" for key, node in _claude_session_goal_plan_sorted(plan['nodes'])
            if node['state'] == 'ask']
    return {'cycle': plan['cycle'], 'criterion': plan['criterion'], 'progress': plan['progress'],
            'doing': doing, 'counts': _claude_session_goal_plan_counts(plan['nodes']), 'asks': asks}


def claude_session_goal_plan_show(session_id: str) -> str:
    """План текстом: критерий, дерево, реестр, ретроспективы прошлых циклов."""
    plan = claude_session_goal_plan_get(session_id)
    lines = [f"Цикл {plan['cycle']} · критерий: {plan['criterion'] or '—'} · прогресс: {plan['progress'] or '—'}"]
    for key, node in _claude_session_goal_plan_sorted(plan['nodes']):
        depth = key.count('.')
        tail = f" — {node['why']}" if node.get('why') else ''
        tail += f" — вопрос: {node['ask']}" if node['state'] == 'ask' else ''
        lines.append(f"{'  ' * depth}{CLAUDE_SESSION_GOAL_PLAN_MARK[node['state']]} {key} {node['title']}{tail}")
    if not plan['nodes']:
        lines.append('(плана нет — составить)')
    if plan['tried']:
        lines.append('Уже пробовали:')
        lines += [f"  {key} — цикл {item['cycle']}: {item['outcome']}" for key, item in plan['tried'].items()]
    retros = plan['retros']
    if retros:
        lines.append('Прошлые циклы:')
        for retro in retros[:-CLAUDE_SESSION_GOAL_PLAN_RETROS]:
            lines.append(f"  цикл {retro['cycle']}: {retro['text'][:120]}")
        for retro in retros[-CLAUDE_SESSION_GOAL_PLAN_RETROS:]:
            lines.append(f"  цикл {retro['cycle']}: {retro['text']}")
            lines += [f"    ✗ {dead}" for dead in retro.get('dead') or []]
    return '\n'.join(lines)


def _claude_session_goal_plan_norm(plan: dict) -> dict:
    plan.setdefault('cycle', 1)
    for field, empty in (('criterion', ''), ('progress', ''), ('nodes', {}), ('tried', {}), ('retros', [])):
        if not isinstance(plan.get(field), type(empty)):
            plan[field] = empty
    return plan


def _claude_session_goal_plan_sorted(nodes: dict) -> list:
    # По номеру как по числам: 1.10 после 1.9.
    return sorted(nodes.items(), key=lambda item: [int(part) for part in item[0].split('.') if part.isdigit()])


def _claude_session_goal_plan_reachable(nodes: dict, key: str) -> bool:
    # Все предки открыты: под сделанным, тупиковым или ждущим ответа узлом не работаем.
    parent = nodes[key]['parent']
    while parent:
        if nodes.get(parent, {}).get('state') not in CLAUDE_SESSION_GOAL_PLAN_OPEN:
            return False
        parent = nodes[parent]['parent']
    return True


def _claude_session_goal_plan_open_children(nodes: dict, key: str) -> bool:
    return any(node['parent'] == key and node['state'] in CLAUDE_SESSION_GOAL_PLAN_OPEN + ('ask',)
               for node in nodes.values())


def _claude_session_goal_plan_counts(nodes: dict) -> dict:
    counts = {state: 0 for state in CLAUDE_SESSION_GOAL_PLAN_STATES}
    for node in nodes.values():
        counts[node['state']] = counts.get(node['state'], 0) + 1
    return counts


def _claude_session_goal_plan_write(session_id: str, plan: dict) -> None:
    path = claude_session_goal_plan_path(session_id)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f'{path}.{os.getpid()}.tmp'
    with open(tmp, 'w', encoding='utf-8') as handle:
        json.dump(plan, handle, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


if __name__ == '__main__':
    args = sys.argv[1:]
    command, session = (args + ['', ''])[:2]
    rest = args[2:]
    try:
        if command == 'show':
            print(claude_session_goal_plan_show(session))
        elif command == 'add' and len(rest) >= 2:
            print(claude_session_goal_plan_add(session, rest[0], ' '.join(rest[1:])))
        elif command == 'set' and len(rest) >= 2:
            claude_session_goal_plan_set(session, rest[0], rest[1], ' '.join(rest[2:]))
        elif command == 'ask' and len(rest) >= 2:
            claude_session_goal_plan_ask(session, rest[0], ' '.join(rest[1:]))
            print('записано; ТЕПЕРЬ задай вопрос инструментом AskUserQuestion (не текстом в чате) — иначе человек его не увидит')
        elif command == 'next':
            step = claude_session_goal_plan_next(session, count='--round' in rest)
            print({'node': f"NODE {step['node']} {step['title']}",
                   'stale': f"STALE {step['node']} {step['title']} — {step.get('rounds')} кругов без результата",
                   'wait': 'WAIT ' + ' | '.join(step['asks']),
                   'retro': 'RETRO', 'empty': 'EMPTY'}[step['state']])
        elif command == 'tried' and rest:
            print(claude_session_goal_plan_tried(session, rest[0], ' '.join(rest[1:])))
        elif command == 'retro' and rest:
            print(f"цикл {claude_session_goal_plan_retro(session, ' '.join(rest))}")
        elif command in ('criterion', 'progress') and rest:
            claude_session_goal_plan_field(session, command, ' '.join(rest))
        else:
            print(__doc__)
            sys.exit(2)
    except ValueError as error:
        print(f'ошибка: {error}', file=sys.stderr)
        sys.exit(1)
