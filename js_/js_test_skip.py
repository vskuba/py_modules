"""Пропуски тестов в JS-сюитах: кто скрыт, кем выключен условием и чем это обосновано.

    PYTHONPATH=py_modules python -m js_.js_test_skip specs/                # отчёт словами
    PYTHONPATH=py_modules python -m js_.js_test_skip . --json              # машиной
    PYTHONPATH=py_modules python -m js_.js_test_skip specs --tag '@note' --fail-on missing_note,only

Молча зелёный прогон значит ровно одно: сюита что-то проверяет. Тест с `.skip` не
проверяет ничего и при этом не краснеет — он выглядит как работа. Через полгода
`it.skip` в файле никто не отличит от сломанного сюитного gate, а `it.only`, забытый
после отладки, выключает весь прогон целиком. Отсюда три категории находок:

| Категория | Что это | По умолчанию |
|-----------|---------|--------------|
| `skip` | `it.skip`, `xit`, `this.skip()`, `pending()` — тест скрыт явно | нужен комментарий-обоснование |
| `conditional` | выключено условием: `(isItSaturday ? describe : describe.skip)`, `config.env === prod && this.skip()` | инфо |
| `only` | `.only`, `fit`, `fdescribe` — изолировано, остальное не пошло | ошибка |

Обоснование — комментарий рядом со строкой пропуска, обязанный нести настроенный тег
(`@note` по умолчанию): строкой выше или в хвосте той же строки. Просто комментарий
рядом не считается; тег настраивается, как и то, какие категории нарушают выход.

## ⚠⚠ Свой разбор: строки, комментарии и регулярки гасятся одним проходом

Искать `.skip` по голому тексту нельзя: он попадает в строки (текст теста, данные),
в регулярки и в комментарии, где его уже убрали. Гаситель — `js_mask_text`
(`js_/js_mask.py`): литералы, шаблонные строки, `//`, `/* */` и литералы регулярок
становятся пробелами, **длина и номера строк целы** — по ним находки и адресуются.

## ⚠ Вложенность считается по скобкам, не по AST

Ноду дёргать нечем: модуль статический и офлайновый, а `grep` по файлу не знает, внутрь
какого `describe` упал пропуск. Глубина ведётся по фигурным скобкам, и у каждой находки
есть путь `describe "…" › it "…"`, а у `this.skip()` в хуке — ещё и `before`. Обратная
сторона: тело, собранное не литералом-функцией (сюитная обёртка, цикл), в путь не
встанет; сам пропуск при этом найден.

## ⚠ Копии репозитория внутри самого репозитория не считаются

`file_walk` не заходит в служебное, но агентские копии дерева живут в
`.claude/worktrees` **внутри** проверяемого репозитория: с ними 34 файла с пропусками
становятся 82 и все числа удваиваются. В `JS_TEST_SKIP_SKIP_DIRS` они добавлены к
списку `file_walk`.

## ⚠ Условный пропуск бывает динамическим

`const skipOn = cond ? it : it.skip` с вызовами `skipOn('title', …)` статикой не
судится: находится место, где стоит маркер (само присваивание), а не каждый вызов через
переменную. Так же не виден пропуск, собранный циклом или из конфига.
"""
import argparse
import bisect
import json
import re
import sys

from dataclasses import asdict, dataclass
from pathlib import Path

from file_.file_walk import FILE_WALK_SKIP, file_walk
from js_.js_mask import js_mask_text

# Тег обоснования по умолчанию: комментарий рядом со строкой пропуска обязан его нести.
JS_TEST_SKIP_NOTE_TAGS = ('@note',)

# Явный маркер у вызова: `it.skip(`, `describe['skip'](`, `this.skip(`. Приёмник любой —
# `customSuite.skip` тест выключает так же; известное имя влияет на имя находки и на путь.
JS_TEST_SKIP_CALL = re.compile(
    r'(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?:\.\s*(skip|only)|\[\s*[\'"](skip|only)[\'"]\s*\])\s*$')
# Скобочная форма маркера: `describe['skip']` — в разобранном тексте слов нет, читаем исходник.
JS_TEST_SKIP_BRACKET = re.compile(r"""["']\s*(skip|only)\s*["']""")
JS_TEST_SKIP_ALIASES = {'xit': 'skip', 'xtest': 'skip', 'xspec': 'skip', 'xdescribe': 'skip',
                        'xcontext': 'skip', 'pending': 'skip', 'fit': 'only',
                        'fspec': 'only', 'fdescribe': 'only'}

# Вызовы, задающие дерево сюит (они строят путь вложенности, даже будучи без маркера).
JS_TEST_SKIP_SUITES = ('describe', 'context', 'suite', 'feature', 'scenario')
JS_TEST_SKIP_TESTS = ('it', 'test', 'spec')
JS_TEST_SKIP_HOOKS = ('before', 'beforeEach', 'after', 'afterEach', 'beforeAll', 'afterAll')
JS_TEST_SKIP_TREE = JS_TEST_SKIP_SUITES + JS_TEST_SKIP_TESTS + JS_TEST_SKIP_HOOKS + ('this',)

# Что выглядит как условие-выключатель: календарь, окружение, конфиг, флаг, константа.
JS_TEST_SKIP_GATE = re.compile(
    r'new\s+Date\b|Date\s*\.\s*now\b|get(?:Day|Date|Month|Hours|Time)\s*\('
    r'|process\s*\.\s*env\b|\.env\b|\b[A-Z][A-Z0-9_]{2,}\b'
    r'|\w*(?:[Ss]atur|[Ss]unday|[Ww]eekend|[Ww]eekday|[Hh]oliday|[Dd]ay|[Dd]ate'
    r'|[Hh]our|[Mm]onth|[Nn]ight|[Zz]one|[Cc]onfig|[Ff]lag|[Ee]nv)\w*')
JS_TEST_SKIP_BY_DATE = re.compile(
    r'Date|day|satur|sunday|weekend|weekday|holiday|night|hour|month|zone|time|year', re.I)
JS_TEST_SKIP_BY_ENV = re.compile(r'env|config|flag|prod|stage|dev|qa', re.I)

JS_TEST_SKIP_SUFFIXES = ('.js', '.mjs', '.cjs', '.jsx', '.ts', '.tsx')
# Служебное `file_walk` плюс копии того же дерева: их два — и все числа вдвое больше.
JS_TEST_SKIP_SKIP_DIRS = tuple(FILE_WALK_SKIP) + ('.claude', 'coverage', 'allure-results')
JS_TEST_SKIP_CATEGORIES = ('skip', 'conditional', 'only')
# Правила, нарушающие выход: обоснование, забытая изоляция, любое условие, любой пропуск.
JS_TEST_SKIP_RULES = ('missing_note', 'only', 'conditional', 'skip')
JS_TEST_SKIP_FAIL_ON = ('missing_note', 'only')


@dataclass(frozen=True)
class JsTestSkip:
    """Один пропуск (или `.only`): где стоит, откуда по дереву сюит и чем обоснован."""

    file: str = ''
    line: int = 0
    col: int = 0
    kind: str = ''            # 'describe.skip', 'this.skip', 'xit', 'it.only'
    action: str = 'skip'      # 'skip' | 'only'
    category: str = 'skip'    # одна из JS_TEST_SKIP_CATEGORIES
    title: str = ''           # имя теста/сюиты у самого маркера
    scope: str = ''           # путь вложенности: 'describe "…" › before'
    gate: str = ''            # слова условия, если пропуск условный
    by: str = ''              # 'date' | 'env' | 'code' | ''
    noted: bool = False       # рядом есть комментарий с тегом обоснования
    note: str = ''            # текст обоснования (с тегом)
    comment: str = ''         # любой комментарий рядом, даже без тега
    code: str = ''            # строка исходника

    def to_dict(self) -> dict:
        """Находка словарём — для `--json` и для обёртки проекта."""
        return asdict(self)


# ── публичный API модуля ──

def js_test_skip_scan_text(text: str, *, path: str = '',
                           note_tags=JS_TEST_SKIP_NOTE_TAGS, require_tag: bool = True,
                           gate_re=JS_TEST_SKIP_GATE) -> list:
    """Найти пропуски тестов в одном JS-тексте; ничего не читается и не пишется.

    Args:
        text: содержимое spec-файла.
        path: как подписывать находки (в результат попадает как есть).
        note_tags: подстроки тега обоснования; комментарий обязан содержать любую.
        require_tag: False — обоснованием считается любой комментарий рядом.
        gate_re: чем искать слова условия-выключателя (дни, дата, окружение).

    Returns:
        list[JsTestSkip]: в порядке файловых строк; `category` — 'skip',
        'conditional' или 'only'.
    """
    masked, comments = js_mask_text(text)
    return _scan_masked(masked, text, comments, _line_starts(text), str(path),
                        tuple(note_tags), require_tag, gate_re)


def js_test_skip_scan(paths, *, suffixes=JS_TEST_SKIP_SUFFIXES,
                      skip=JS_TEST_SKIP_SKIP_DIRS, note_tags=JS_TEST_SKIP_NOTE_TAGS,
                      require_tag: bool = True, gate_re=JS_TEST_SKIP_GATE) -> list:
    """Найти пропуски тестов в дереве (или в отдельных файлах); только чтение.

    Args:
        paths: файл, каталог или список того и другого.
        suffixes: какие расширения считать spec-кодом.
        skip: имена каталогов, в которые не заходить (на любом уровне).
        note_tags, require_tag, gate_re: см. `js_test_skip_scan_text`.

    Returns:
        list[JsTestSkip]: находки всех файлов, по файлам и строкам; путь в `file` —
        такой, каким файл найден обходом, со слэшами.
    """
    found = []
    for one in _files(paths, suffixes, skip):
        try:
            text = Path(one).read_text(encoding='utf-8', errors='replace')
        except OSError:
            continue
        found += js_test_skip_scan_text(text, path=_slash(one), note_tags=note_tags,
                                        require_tag=require_tag, gate_re=gate_re)
    return sorted(found, key=lambda one: (one.file, one.line, one.col))


def js_test_skip_lint(roots, *, suffixes=JS_TEST_SKIP_SUFFIXES,
                      skip=JS_TEST_SKIP_SKIP_DIRS, note_tags=JS_TEST_SKIP_NOTE_TAGS,
                      require_tag: bool = True, gate_re=JS_TEST_SKIP_GATE,
                      fail_on=JS_TEST_SKIP_FAIL_ON) -> dict:
    """Прогнать правила по дереву и отдать вердикт: числа по категориям и что нарушено.

    Args:
        roots: файлы и каталоги к проверке.
        suffixes, skip, note_tags, require_tag, gate_re: см. `js_test_skip_scan`.
        fail_on: что считать нарушением — 'missing_note' (пропуск без тега),
            'only' (забытая изоляция), 'conditional' (любое условие-выключатель),
            'skip' (любой пропуск вообще).

    Returns:
        dict: {'roots', 'files', 'findings', 'violations', 'counts', 'fail_on'}.
        `counts` — числа по категориям плюс 'noted'/'missing_note'/'findings'/
        'violations'/'files'; `violations` — находки с полем `why` (какое правило
        не выдержано).
    """
    found = js_test_skip_scan(roots, suffixes=suffixes, skip=skip, note_tags=note_tags,
                              require_tag=require_tag, gate_re=gate_re)
    fail_on = tuple(fail_on)
    violations = []
    for one in found:
        why = _violates(one, fail_on)
        if why:
            violations.append(dict(asdict(one), why=why))

    counts = {name: sum(1 for one in found if one.category == name)
              for name in JS_TEST_SKIP_CATEGORIES}
    plain = [one for one in found if one.category == 'skip']
    counts['noted'] = sum(1 for one in plain if one.noted)
    counts['missing_note'] = sum(1 for one in plain if not one.noted)
    counts['findings'] = len(found)
    counts['violations'] = len(violations)
    counts['files'] = len({one.file for one in found})

    return {'roots': [_slash(one) for one in _as_list(roots)], 'files': counts['files'],
            'findings': [one.to_dict() for one in found], 'violations': violations,
            'counts': counts, 'fail_on': list(fail_on)}


def js_test_skip_format(report: dict, *, limit: int = 0) -> str:
    """Отчёт словами: числа по категориям и список находок по файлам. Пусто — «не нашлось»."""
    counts = report['counts']
    out = [f"Файлов с находками: {counts['files']}.",
           f"  skip:         {counts['skip']} "
           f"(с обоснованием {counts['noted']}, без {counts['missing_note']})",
           f"  conditional:  {counts['conditional']}",
           f"  only:         {counts['only']}",
           f"  нарушений:    {counts['violations']} "
           f"(правила: {', '.join(report['fail_on']) or 'нет'})", '']

    if not report['findings']:
        out.append('Пропусков не нашлось.')
        return '\n'.join(out)

    shown = report['findings'][:limit] if limit else report['findings']
    file_now = ''
    for one in shown:
        if one['file'] != file_now:
            file_now = one['file']
            out.append(f'── {file_now}')
        tail = (f"  ⚠ {one['why']}" if one.get('why') else f"  ← {one['note']}" if one['note']
                else '  ⚠ без обоснования' if one['category'] == 'skip'
                else '  · без обоснования' if one['category'] == 'conditional' else '')
        scope = f"  [{one['scope']}]" if one['scope'] else ''
        gate = f"  gate={one['gate']}" if one['gate'] else ''
        title = f' "{one["title"]}"' if one['title'] else ''
        out.append(f"   {one['line']:>5}:{one['col']:<4}{one['category']:12}"
                   f"{one['kind']:15}{title}{scope}{gate}{tail}")
    if limit and len(report['findings']) > limit:
        out.append(f'   … ещё {len(report["findings"]) - limit} (--limit 0 — все)')
    return '\n'.join(out)


def main() -> int:
    """CLI: python -m js_.js_test_skip <файл|каталог> … [--json] [--tag @note] [--fail-on …]."""
    ap = argparse.ArgumentParser(
        description='Пропуски тестов в mocha/wdio: где, в каком вложении и с каким обоснованием.')
    ap.add_argument('roots', nargs='+', help='деревья spec-файлов или отдельные файлы')
    ap.add_argument('--json', action='store_true', help='отчёт машиной')
    ap.add_argument('--tag', action='append', default=None,
                    help='тег обоснования, повторяется (по умолчанию @note)')
    ap.add_argument('--any-comment', action='store_true',
                    help='обоснованием считать любой комментарий рядом, не только с тегом')
    ap.add_argument('--fail-on', default=','.join(JS_TEST_SKIP_FAIL_ON),
                    help=f'что нарушает выходом 1: {", ".join(JS_TEST_SKIP_RULES)}')
    ap.add_argument('--limit', type=int, default=25, help='строк списка в отчёте, 0 — все')
    ns = ap.parse_args()

    report = js_test_skip_lint(ns.roots, note_tags=tuple(ns.tag or JS_TEST_SKIP_NOTE_TAGS),
                               require_tag=not ns.any_comment,
                               fail_on=tuple(x for x in ns.fail_on.split(',') if x))
    print(json.dumps(report, ensure_ascii=False) if ns.json else
          js_test_skip_format(report, limit=ns.limit))

    return 1 if report['violations'] else 0


# ── детали реализации ──

def _scan_masked(masked, raw, comments, starts, path, note_tags, require_tag, gate_re):
    """Обход погашенного текста: скобки дают вложенность и условия, маркеры — находки."""
    found = []
    stack, scopes, guards = [], [], []
    last_if = None

    for i, ch in enumerate(masked):
        if ch == '(':
            call = _call_of(masked, raw, i)
            stack.append({'ch': '(', 'call': call, 'cond': i
                          if _word_before(masked, i) in ('if', 'while') else None})
            if call and call['finding']:
                found.append(_finding(call, masked, raw, comments, starts, path, i, scopes,
                                      guards, last_if, note_tags, require_tag, gate_re))
            last_if = None
            continue

        if ch == ')':
            top = stack.pop() if stack else None
            if top and top.get('cond') is not None:
                gate = masked[top['cond'] + 1:i]
                stop = masked.find('\n', i)
                stop = len(masked) if stop < 0 else stop
                last_if = {'at': i, 'gate': gate, 'inline': masked.find('{', i, stop) < 0}
            continue

        if ch in '{[}':
            if ch in '{[':
                entry = {'ch': ch, 'scope': False, 'guard': False, 'plain': True}
                if ch == '{' and last_if and last_if['at'] == _prev_code(masked, i) \
                        and not last_if['inline']:
                    entry['guard'], entry['plain'] = True, False
                    guards.append(last_if['gate'])
                elif ch == '{':
                    body = _body_of(masked, i, stack)
                    if body:
                        entry['scope'], entry['plain'] = True, False
                        scopes.append((body['base'], _title_of(raw, body['at'] + 1)))
                stack.append(entry)
            elif stack:
                entry = stack.pop()
                if entry.get('guard'):
                    guards.pop()
                if entry.get('scope'):
                    scopes.pop()
            last_if = None
            continue

        if ch == ';':
            last_if = None

    return found


def _finding(call, masked, raw, comments, starts, path, i, scopes, guards, last_if,
             note_tags, require_tag, gate_re):
    """Находка маркера: категория, путь по дереву сюит, условие и обоснование рядом."""
    line = bisect.bisect_right(starts, i)
    line_start = starts[line - 1]
    line_end = raw.find('\n', line_start)
    line_end = len(raw) if line_end < 0 else line_end

    gate_words = _gate_words(' '.join(guards) + ' ' + masked[line_start:i], gate_re)
    if last_if and last_if['inline']:
        gate_words += [one for one in _gate_words(last_if['gate'], gate_re)
                       if one not in gate_words]

    comment, note = _note_of(comments, starts, raw, line, i, note_tags, require_tag)
    action = call['action']
    category = 'only' if action == 'only' else ('conditional' if gate_words else 'skip')

    return JsTestSkip(
        file=path, line=line, col=i - line_start + 1, kind=call['kind'], action=action,
        category=category, title=_title_of(raw, i + 1),
        scope=' › '.join(f'{kind} "{title}"' if title else kind for kind, title in scopes),
        gate=' '.join(gate_words), by=_by(' '.join(gate_words)), noted=bool(note),
        note=note, comment=comment, code=raw[line_start:line_end].strip()[:160])


def _call_of(masked, raw, i):
    """Что за вызов начинается с `(`: имя, режим (`skip`/`only`), находка ли это."""
    base, mode, gate = _target_of(masked, raw, i)
    if not base:
        return None
    low = base.lower()

    if mode:
        kind = 'this.skip' if low == 'this' and mode == 'skip' else f'{low}.{mode}'
        return {'base': low, 'action': mode, 'kind': kind, 'finding': True, 'gate': gate,
                'at': i}
    if low in JS_TEST_SKIP_ALIASES:
        return {'base': low, 'action': JS_TEST_SKIP_ALIASES[low], 'kind': low,
                'finding': True, 'gate': gate, 'at': i}
    if low in JS_TEST_SKIP_TREE:
        return {'base': low, 'action': '', 'kind': low, 'finding': False, 'gate': '', 'at': i}
    return None


def _target_of(masked, raw, i):
    """Имя приёмника перед `(`: явный маркер, маркер-имя или селектор из тернарника.

    Литералы в разобранном тексте выключены, поэтому скобочную форму `describe['skip']`
    видно только по исходнику: там тот же диапазон, но со словами.
    """
    j = _prev_code(masked, i)
    if j < 0:
        return '', '', ''

    if masked[j] == ']':
        open_at = _match_bracket(masked, j)
        gate = raw[open_at + 1:j] if open_at >= 0 else ''
        hit = JS_TEST_SKIP_BRACKET.search(gate)
        if not hit:
            return '', '', ''
        back = re.search(r'([A-Za-z_$][\w$]*)\s*$', masked[max(0, open_at - 40):open_at])
        return (back.group(1) if back else ''), hit.group(1), ''

    if masked[j] == ')':
        open_at = _match_open(masked, j)
        inner = masked[open_at + 1:j] if open_at >= 0 else ''
        if '?' not in inner:
            return '', '', ''
        hit = JS_TEST_SKIP_CALL.search(inner)
        base = hit.group(1) if hit else ''
        mode = (hit.group(2) or hit.group(3)) if hit else ''
        if not base:
            hit = re.search(r'(?<![\w$.])([A-Za-z_$][\w$]*)\s*(?:\)|$)', inner)
            base = hit.group(1) if hit else ''
            mode = JS_TEST_SKIP_ALIASES.get(base.lower(), '')
        return base, mode or 'skip', inner.split('?')[0]

    hit = JS_TEST_SKIP_CALL.search(masked[max(0, j - 90):j + 1])
    if hit:
        return hit.group(1), hit.group(2) or hit.group(3), ''

    # Голый вызов: `describe(`, `it(`, `before(`, `xit(` — имя несёт смысл в `JS_TEST_SKIP_*`.
    return _word_before(masked, i), '', ''


def _body_of(masked, i, stack):
    """Открылось тело сюиты/теста/хука — вернуть запись его вызова, иначе None.

    Телом считается `{` после `=>` или после `)` анонимной функции; блок `if`/`for`,
    литерал объекта и просто блок кода телом не бывают.
    """
    prev = _prev_code(masked, i)
    if prev < 0:
        return None
    if masked[prev] == ')':
        open_at = _match_open(masked, prev)
        if open_at >= 0 and _word_before(masked, open_at) in ('if', 'for', 'while', 'switch',
                                                              'catch', 'do'):
            return None
    elif not (masked[prev] == '>' and masked[prev - 1:prev] == '='):
        return None

    for entry in reversed(stack):
        if entry['ch'] in '{[':
            return None
        if entry['ch'] == '(' and entry.get('call') and entry['call']['base'] != 'this':
            return entry['call']
    return None


def _match_bracket(masked, close):
    """Индекс `[`, парной `]` слева, или -1."""
    depth = 0
    for i in range(close, -1, -1):
        if masked[i] == ']':
            depth += 1
        elif masked[i] == '[':
            depth -= 1
            if depth == 0:
                return i
    return -1


def _title_of(raw, i):
    """Имя теста/сюиты из первого аргумента: строковый литерал или выражение."""
    i = _next_code(raw, i)
    hit = re.match(r"""["'`]([^"'`\n]{0,80})""", raw[i:i + 90])
    if hit:
        return hit.group(1).strip()
    hit = re.match(r'[^,)]{0,40}', raw[i:i + 40])
    expr = hit.group(0).strip() if hit else ''
    # Тело-функция и прочее служебное именем теста не бывает — путь по нему пустой.
    return '' if re.match(r'(function|async|\(|$)', expr) else expr


def _note_of(comments, starts, raw, line, i, note_tags, require_tag):
    """Комментарии рядом с пропуском: в хвосте его строки и строками выше, без разрыва кодом."""
    lines = raw.splitlines()
    near = [one['text'] for one in comments
            if one['at'] > i and bisect.bisect_right(starts, one['at']) == line and one['text']]

    above, walk, blanks = [], line - 2, 0
    while 0 <= walk < len(lines) and blanks < 2:
        text = lines[walk].strip()
        if not text:
            blanks += 1
            walk -= 1
            continue
        if not text.lstrip('/* ').startswith(('/', '*')) and not text.startswith('//'):
            break
        above.append(text.lstrip('/').lstrip('*').strip())
        walk -= 1

    near += list(reversed(above))
    comment = ' | '.join(one for one in near if one)
    note = next((one for one in near
                 if any(tag.lower() in one.lower() for tag in note_tags)), '') if comment else ''
    if comment and not note and not require_tag:
        note = comment
    return comment, note


def _violates(finding, fail_on):
    """Какое правило находка не выдержала; пусто — нарушений нет.

    Обоснование требуется явно выключенному тесту; условный пропуск — своя категория и
    своё правило (`conditional`), иначе дежурный weekend-gate красит прогон ежедневно.
    """
    if finding.action == 'only' and 'only' in fail_on:
        return 'only'
    if finding.action != 'skip':
        return ''
    if 'skip' in fail_on:
        return 'skip'
    if finding.category == 'conditional':
        return 'conditional' if 'conditional' in fail_on else ''
    if 'missing_note' in fail_on and finding.action == 'skip' and not finding.noted:
        return 'missing_note'
    return ''


def _gate_words(text, gate_re):
    """Слова условия-выключателя из куска кода, без повторов, не больше трёх."""
    words = []
    for hit in gate_re.finditer(text):
        word = ' '.join(hit.group(0).split())
        if word not in words:
            words.append(word)
    return words[:3]


def _by(gate):
    """Чем выключено: календарём, окружением или просто кодом."""
    if not gate:
        return ''
    if JS_TEST_SKIP_BY_DATE.search(gate):
        return 'date'
    return 'env' if JS_TEST_SKIP_BY_ENV.search(gate) else 'code'


def _word_before(text, i):
    stop = j = _prev_code(text, i)
    if j < 0 or not (text[j].isalnum() or text[j] in '_$'):
        return ''
    while stop >= 0 and (text[stop].isalnum() or text[stop] in '_$'):
        stop -= 1
    return text[stop + 1:j + 1]


def _prev_code(text, i):
    while i > 0 and text[i - 1].isspace():
        i -= 1
    return i - 1


def _next_code(text, i):
    while i < len(text) and text[i].isspace():
        i += 1
    return min(i, len(text))


def _match_open(masked, close):
    """Индекс `(`, парной `)` слева, или -1."""
    depth = 0
    for i in range(close, -1, -1):
        if masked[i] == ')':
            depth += 1
        elif masked[i] == '(':
            depth -= 1
            if depth == 0:
                return i
    return -1


def _line_starts(text):
    starts, start = [0], 0
    while True:
        start = text.find('\n', start)
        if start < 0:
            return starts
        starts.append(start + 1)
        start += 1


def _files(paths, suffixes, skip):
    out = []
    for one in _as_list(paths):
        out += file_walk(one, suffixes=suffixes, skip=skip)
    return out


def _as_list(paths):
    return [paths] if isinstance(paths, (str, Path)) else list(paths)


def _slash(path):
    return str(path).replace('\\', '/')


if __name__ == '__main__':
    sys.exit(main())
