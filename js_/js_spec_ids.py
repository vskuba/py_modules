"""Карта id тест-кейсов в JS-спеках (mocha/wdio/playwright): заголовки, уровни, аномалии.

Сьюита пишет id кейса в заголовок `describe`/`it` (`describe('C1411 Check ...')`),
а живые репозитории болеют одним набором: id на уровне не того вложения, один id
в двух файлах, кириллическая `С` (U+0421) вместо латинской `C` перед цифрами —
глазом они идентичны, матчер их не находит. Модуль разбирает спеки статически и
отдаёт структурированную карту: кто несёт id, где дубль, где подмена буквы, где
id нет вовсе.

Ничего предметного здесь нет: шаблон id, какие вызовы считать уровнями, какой
уровень обязан нести id — параметры. Обёртка проекта (например, TestRail-слой)
импортирует функции и передаёт свои значения.

```python
from js_.js_spec_ids import js_spec_ids_map, js_spec_ids_compare

report = js_spec_ids_map('specs', expected_level='it')
report.duplicates            # {'C1411': [CaseEntry, CaseEntry]}
js_spec_ids_compare(report.ids(), js_spec_ids_expected_read('ids.json'))
```

## ⚠ Разбор свой, не `code_cyrillic`

`code_cyrillic` судит ИМЕНА python через `ast`; здесь предмет — строковые
литералы внутри JS, `ast` до них не доходит, а `grep` тонет в русских
комментариях соседних проектов. Поэтому сканер строит маску «код / не код»
сам (комментарии, строки, шаблоны, регулярки) и ищет вызовы только в коде.

## ⚠ Чего разбор НЕ делает

* заголовок из переменной (`describe(NAME, ...)`) не раскрывается — только
  литералы и шаблоны;
* регулярка внутри `${...}` в шаблоне может сбить маску — в заголовках такое
  не встречалось, в коде спек это редкость;
* файл без `describe`/`it` считается не спеком и в «без id» не попадает.
"""
import argparse
import json
import re
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

# ── публичный API модуля ──

JS_SPEC_IDS_PATTERN = r'\bC\d+\b'

# Какие вызовы считать уровнями: имя → уровень. Играет роль и в `--calls`.
JS_SPEC_IDS_CALLS = {
    'describe': 'describe', 'xdescribe': 'describe', 'context': 'describe',
    'it': 'it', 'xit': 'it', 'fit': 'it', 'test': 'it', 'specify': 'it',
}

# Суффиксы модификаторов после имени: `it.skip(...)`, `test.describe(...)`.
_JS_SUFFIXES = ('only', 'skip', 'serial', 'parallel', 'step', 'fixme', 'fail',
                'concise', 'describe')

# Кириллица, ставящаяся вместо латиницы в id перед цифрами. Правая колонка —
# тот смысл, который имелся в виду; сравнение «как написано / как видно»
# строится по этой паре.
JS_SPEC_IDS_LOOKALIKES = {
    '\u0421': 'C', '\u0441': 'c', '\u0410': 'A', '\u0430': 'a',
    '\u0412': 'B', '\u0415': 'E', '\u0435': 'e', '\u041e': 'O', '\u043e': 'o',
    '\u0420': 'P', '\u0440': 'p', '\u0422': 'T', '\u0442': 't',
    '\u041c': 'M', '\u041d': 'H', '\u043d': 'h', '\u0425': 'X', '\u0445': 'x',
    '\u041a': 'K', '\u043a': 'k',
}

# Файлы-спеки по умолчанию: имена, а не содержимое.
JS_SPEC_IDS_GLOBS = ('*.spec.js', '*.spec.ts', '*.spec.mjs', '*.spec.cjs',
                     '*.test.js', '*.test.ts')

_CALL_RE = re.compile(
    r'(?<![\w$.-])(' + '|'.join(sorted(JS_SPEC_IDS_CALLS, key=len, reverse=True)) +
    r')(?:\.(?:' + '|'.join(_JS_SUFFIXES) + r'))?\s*\(')


@dataclass
class CaseEntry:
    """Одно вхождение id: файл, строка заголовка, уровень и как id написан."""
    case_id: str
    raw_id: str
    file: str
    line: int
    level: str
    title: str
    chain: list
    cyrillic: bool = False
    cyrillic_chars: list = field(default_factory=list)


@dataclass
class CaseMap:
    """Итог прохода: все вхождения плюс готовые группировки аномалий."""
    entries: list
    files: list
    files_no_id: list
    duplicates: dict
    cyrillic: list
    level_mismatches: dict
    levels_by_id: dict
    expected_level: str
    pattern: str

    def ids(self) -> set:
        """Множество нормализованных id, найденных в спеках."""
        return {e.case_id for e in self.entries}

    def problems(self) -> bool:
        """Есть ли хоть одна аномалия — по этому CLI выходит кодом 1."""
        return bool(self.duplicates or self.cyrillic or self.level_mismatches
                    or self.files_no_id)

    def to_dict(self) -> dict:
        """Карта plain-dict-ом для `--json` и для обёртки проекта."""
        out = asdict(self)
        out['ids'] = sorted(self.ids())
        return out


def js_spec_ids_titles(text: str, file: str = '',
                       calls: dict = JS_SPEC_IDS_CALLS) -> list:
    """Разобрать текст JS-спеки: каждый describe/it с уровнем, вложением и строкой.

    Только литералы-заголовки; вложенность считается по перекрытию диапазонов
    вызовов, комментарии и строки с телом кода не матчатся.

    Returns:
        Список dict(file, line, level, fn, title, chain) по порядку файла.
    """
    mask = _code_mask(text)
    calls_found = []
    for m in _call_re(calls).finditer(text):
        if not mask[m.start()] or text[m.end() - 1] != '(':
            continue
        end, title, title_at = _call_body(text, m.end() - 1, mask)
        calls_found.append({'start': m.start(), 'end': end,
                            'level': _level_of(m.group(0).split('(')[0].strip(), calls),
                            'fn': re.split(r'\s*\(', m.group(0))[0],
                            'title': title,
                            'line': _line_of(text, title_at if title_at else m.start()),
                            '_at': m.start(), 'file': file})
    for c in calls_found:
        c['chain'] = [o['title'] for o in calls_found
                      if o is not c and o['start'] < c['_at'] < o['end']]
    for c in calls_found:
        c.pop('_at', None)
    return calls_found


def js_spec_ids_files(target, globs=JS_SPEC_IDS_GLOBS) -> list:
    """Найти файлы-спеки в каталоге (или один файл) по именам, без node_modules и .git."""
    root = Path(target)
    if root.is_file():
        return [str(root)]
    found = set()
    for g in globs:
        for p in root.rglob(g):
            if not any(part in ('node_modules', '.git') or part.startswith('.')
                       for part in p.relative_to(root).parts[:-1]):
                found.add(str(p))
    return sorted(found)


def js_spec_ids_map(target, pattern: str = JS_SPEC_IDS_PATTERN,
                    calls: dict = JS_SPEC_IDS_CALLS, globs=JS_SPEC_IDS_GLOBS,
                    expected_level: str = 'it',
                    lookalikes=JS_SPEC_IDS_LOOKALIKES) -> CaseMap:
    """Собрать карту id по спекам: вхождения, дубли, кириллица, уровни, пустые файлы.

    Args:
        target: каталог со спеками или один файл.
        pattern: регулярка id, применяется к нормализованному заголовку.
        calls: имя вызова → уровень ('describe'/'it'); по умолчанию — весь реестр.
        globs: имена файлов-спеков.
        expected_level: уровень, обязанный нести id; 'any' — не судить.
        lookalikes: кириллица → латиница, по которой id «виден» матчеру.

    Returns:
        CaseMap: entries + duplicates, cyrillic, level_mismatches, files_no_id.
    """
    rx = re.compile(pattern)
    entries, scanned, no_id = [], [], []
    for path in js_spec_ids_files(target, globs):
        text = Path(path).read_text(encoding='utf-8', errors='replace')
        found = js_spec_ids_titles(text, path, calls)
        scanned.append(path)
        mine = []
        for call in found:
            norm = _normalize(call['title'], lookalikes)
            for m in rx.finditer(norm):
                raw = call['title'][m.start():m.end()]
                cyr = raw != m.group(0)
                chars = sorted({ch for ch in raw if lookalikes.get(ch, ch) != ch}) if cyr else []
                mine.append(CaseEntry(
                    case_id=m.group(0), raw_id=raw, file=path,
                    line=call['line'] + call['title'][:m.start()].count('\n'),
                    level=call['level'], title=call['title'], chain=call['chain'],
                    cyrillic=cyr, cyrillic_chars=chars))
        entries.extend(mine)
        if found and not mine:  # спек с заголовками, но без единого id
            no_id.append(path)
    return _report_build(entries, scanned, no_id, pattern, expected_level)


def js_spec_ids_compare(found, expected) -> dict:
    """Сверить найденное с внешним списком id: чего нет на каждой из сторон."""
    found_ids = found.ids() if isinstance(found, CaseMap) else \
        {e.case_id for e in found} if found and isinstance(found[0], CaseEntry) else set(found)
    exp = {str(x) for x in expected}
    return {'only_expected': sorted(exp - found_ids), 'only_found': sorted(found_ids - exp)}


def js_spec_ids_expected_read(path) -> list:
    """Прочитать ожидаемый список id: JSON (массив, {'ids': …}, массив объектов) или построчно.

    В массиве объектов id ищется по ключам case_id/id/test_id.
    """
    raw = Path(path).read_text(encoding='utf-8')
    try:
        data = json.loads(raw)
    except ValueError:
        return sorted({t for t in (line.strip() for line in raw.splitlines())
                       if t and not t.startswith('#')})
    if isinstance(data, dict):
        data = data.get('ids', [])
    out = []
    for item in data:
        if isinstance(item, dict):
            for key in ('case_id', 'id', 'test_id'):
                if key in item:
                    out.append(str(item[key]))
                    break
        else:
            out.append(str(item))
    return sorted(set(out))


def main(argv=None) -> int:
    """CLI: python -m js_.js_spec_ids <каталог|файл> [--json] [--pattern …] [--expected-level …].

    Код возврата 1, если есть хоть одна аномалия (или разница с --against).
    """
    ap = argparse.ArgumentParser(prog='python -m js_.js_spec_ids')
    ap.add_argument('target', help='каталог со спеками или один .spec.js')
    ap.add_argument('--pattern', default=JS_SPEC_IDS_PATTERN, help='шаблон id')
    ap.add_argument('--globs', default=','.join(JS_SPEC_IDS_GLOBS))
    ap.add_argument('--expected-level', default='it', choices=('it', 'describe', 'any'),
                    help='какой уровень обязан нести id')
    ap.add_argument('--against', default='', help='файл списка id для сверки')
    ap.add_argument('--json', action='store_true', dest='as_json')
    ns = ap.parse_args(argv)
    report = js_spec_ids_map(ns.target, pattern=ns.pattern, globs=tuple(ns.globs.split(',')),
                             expected_level=ns.expected_level)
    diff = None
    if ns.against:
        diff = js_spec_ids_compare(report, js_spec_ids_expected_read(ns.against))
    if ns.as_json:
        out = report.to_dict()
        if diff is not None:
            out['against'] = diff
        print(json.dumps(out, ensure_ascii=False))
    else:
        print(js_spec_ids_digest(report, diff))
    bad = report.problems() or (diff and (diff['only_expected'] or diff['only_found']))
    return 1 if bad else 0


def js_spec_ids_digest(report: CaseMap, diff=None) -> str:
    """Короткий человекочитаемый итог прохода — несколько строк числами."""
    ids = report.ids()
    lines = [f"файлов: {len(report.files)}, заголовков с id: {len(report.entries)}, "
             f"id уникальных: {len(ids)}"]
    if report.duplicates:
        lines.append("дубликаты: " + ', '.join(
            f"{i} ({len(places)} мест)" for i, places in sorted(report.duplicates.items())))
    if report.cyrillic:
        chars = sorted({ch for e in report.cyrillic for ch in e.cyrillic_chars})
        lines.append(f"кириллица в id: {len(report.cyrillic)} "
                     f"(подмены: {' '.join(chars)})")
    if report.level_mismatches:
        lines.append(f"id вне уровня '{report.expected_level}': {len(report.level_mismatches)} "
                     f"({', '.join(sorted(report.level_mismatches)[:5])}"
                     f"{' …' if len(report.level_mismatches) > 5 else ''})")
    if report.files_no_id:
        lines.append(f"спеков без id: {len(report.files_no_id)}")
    if diff is not None:
        lines.append(f"нет в спеках: {len(diff['only_expected'])}, "
                     f"нет в списке: {len(diff['only_found'])}")
    return '\n'.join(lines)


# ── детали реализации ──

def _call_re(calls):
    names = sorted(calls or JS_SPEC_IDS_CALLS, key=len, reverse=True)
    return re.compile(r'(?<![\w$.-])(' + '|'.join(map(re.escape, names)) +
                      r')(?:\.(?:' + '|'.join(_JS_SUFFIXES) + r'))?\s*\(')


def _level_of(fn: str, calls: dict) -> str:
    parts = fn.split('.')
    if parts[0] == 'test' and len(parts) > 1 and parts[-1] == 'describe':
        return 'describe'
    base = parts[0]
    return (calls or JS_SPEC_IDS_CALLS).get(base, 'it')


def _normalize(title: str, lookalikes) -> str:
    return ''.join(lookalikes.get(ch, ch) for ch in title)


def _line_of(text: str, pos: int) -> int:
    return text.count('\n', 0, pos) + 1


def _report_build(entries, scanned, no_id, pattern, expected_level):
    by_id = {}
    for e in entries:
        by_id.setdefault(e.case_id, []).append(e)
    duplicates = {i: p for i, p in by_id.items() if len(p) > 1}
    levels = {i: sorted({p.level for p in pl}) for i, pl in by_id.items()}
    mismatches = {}
    if expected_level != 'any':
        mismatches = {i: lv for i, lv in levels.items() if expected_level not in lv}
    return CaseMap(entries=entries, files=scanned, files_no_id=list(no_id),
                   duplicates=duplicates, cyrillic=[e for e in entries if e.cyrillic],
                   level_mismatches=mismatches, levels_by_id=levels,
                   expected_level=expected_level, pattern=pattern)


def _string_end(text: str, i: int, quote: str) -> int:
    n = len(text)
    j = i + 1
    while j < n:
        c = text[j]
        if c == '\\':
            j += 2
            continue
        if c == quote or (c == '\n' and quote != '`'):
            return j + 1
        j += 1
    return n


def _code_mask(text: str) -> list:
    """True — символ в коде; False — в комментарии, строке, шаблоне или регулярке."""
    n = len(text)
    mask = [True] * n
    i, prev = 0, ''
    tpl = []  # глубина скобок внутри ${…} текущего шаблона
    while i < n:
        c = text[i]
        if tpl and tpl[-1] < 0:  # внутри кода ${…} — не трогаем
            if c == '{':
                tpl[-1] -= 1
            elif c == '}':
                tpl[-1] += 1
                if tpl[-1] == 0:
                    tpl.pop()
            i += 1
            continue
        if c == '/' and text[i + 1:i + 2] == '/':
            j = text.find('\n', i)
            j = n if j < 0 else j
            mask[i:j] = [False] * (j - i)
            i = j
            continue
        if c == '/' and text[i + 1:i + 2] == '*':
            j = text.find('*/', i + 2)
            j = n if j < 0 else j + 2
            mask[i:j] = [False] * (j - i)
            i = j
            continue
        if c in ('"', "'"):
            j = _string_end(text, i, c)
            mask[i + 1:j] = [False] * (j - i - 1)
            prev, i = c, j
            continue
        if c == '`':
            j = _template_mask(text, i, mask)
            prev, i = '`', j
            continue
        if c == '/' and _regex_allowed(prev):
            j = _regex_end(text, i)
            if j > i:
                mask[i + 1:j] = [False] * (j - i - 1)
                prev, i = '/', j
                continue
        if not c.isspace():
            prev = c
        i += 1
    return mask


def _template_mask(text: str, i: int, mask: list) -> int:
    """Текст шаблона — не код; содержимое `${…}` снова код (без рекурсии в строки)."""
    n = len(text)
    j, depth = i + 1, 0
    while j < n:
        c = text[j]
        if depth:
            if c == '{':
                depth += 1
            elif c == '}':
                depth -= 1
            j += 1
            continue
        if c == '\\':
            mask[j] = mask[j + 1] = False
            j += 2
            continue
        if c == '`':
            return j + 1
        if c == '$' and text[j + 1:j + 2] == '{':
            mask[j + 1:j + 2] = [True]
            depth = 1
            j += 2
            continue
        mask[j] = False
        j += 1
    return n


def _regex_allowed(prev: str) -> bool:
    return prev == '' or prev in '=(,:[!&|?{};+-*%<>~^\n'


def _regex_end(text: str, i: int) -> int:
    n = len(text)
    j, cls = i + 1, False
    while j < n:
        c = text[j]
        if c == '\\':
            j += 2
            continue
        if c == '\n':
            return i
        if c == '[':
            cls = True
        elif c == ']':
            cls = False
        elif c == '/' and not cls:
            return j + 1
        j += 1
    return i


def _call_body(text: str, open_idx: int, mask: list):
    """Где заканчивается вызов и где его первый строковый аргумент (заголовок)."""
    n = len(text)
    depth = 0
    j = open_idx
    title_at, title = None, ''
    while j < n:
        c = text[j]
        if mask[j] and c in '"\'`':  # opening quote stays "code" in the mask
            end = _string_end(text, j, c)
            if title_at is None:
                title_at = j + 1
                if c == '`':
                    title = ''.join(ch for k, ch in enumerate(text[j + 1:end - 1], j + 1)
                                    if not mask[k])
                else:
                    title = text[j + 1:end - 1]
            j = end
            continue
        if mask[j]:
            if c in '([{':
                depth += 1
            elif c in ')]}':
                depth -= 1
                if (c == ')' and depth <= 0) or depth < 0:
                    return j, title, title_at
        j += 1
    return n, title, title_at


if __name__ == '__main__':
    sys.exit(main())
