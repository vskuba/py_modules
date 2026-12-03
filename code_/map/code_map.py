"""
Код → схема: сущности, связи и логика действий картинкой — на любом языке (tree-sitter).

Против «вайб-кода»: разработчик не читает код, а смотрит, что код **делает** — какие чужие
системы зовёт, какие данные пишет и кто их потом читает, где бросает и где выбрасывает
результат проверки. Функций на схеме нет: свои вызовы раскрыты, наружу выходят действия.

    PYTHONPATH=py_modules python -m code_.map.code_map processors/Nuvei --out /tmp/nuvei_map
    # → index.html (Mermaid + находки), artifact.html (для артефакта claude.ai), model.json, *.mmd;
    #   --png — кадр страницы через web_shot

Конвейер: `code_map_parse` (факты по языку) → `code_map_model` (сценарии, данные) →
`code_map_check` (находки) → `code_map_render` (Mermaid, страница). Устройство и грабли —
`docs/code_map.md`.
"""
import argparse
import json
import os
import sys
from pathlib import Path

from code_.map.code_map_check import code_map_check
from code_.map.code_map_describe import CODE_MAP_DESCRIBE_FOLDER, code_map_describe, code_map_describe_group
from code_.map.code_map_model import code_map_model
from code_.map.code_map_parse import code_map_parse
from code_.map.code_map_render import (code_map_render_data, code_map_render_overview,
                                       code_map_render_page)


# Куда кладётся страница, если каталог не задан: `~/code-maps/<имя папки>/index.html`.
CODE_MAP_HOME = Path(os.environ.get('CODE_MAP_HOME') or Path.home() / 'code-maps')


def code_map(paths: list, out: str = '', title: str = '', png: bool = False, describe: bool = False) -> dict:
    """
    Построить по папке с кодом HTML-страницу, где логика кода видна схемами для человека, который
    код не читает: дерево файлов, что делает каждая функция простыми словами, шаги со стрелками
    и ветками «да/нет», проблемы прямо на шагах. Команда — `code-map <папка>` (терминал) или
    `/code-map <папка>` (Claude Code, с публикацией страницы).

    Ищут словами: визуализация кода; визуализировать логику; блок-схема кода; блок-схема по коду;
    схема логики кода; схема кода; карта кода; карта проекта; нарисовать код; нарисовать логику;
    код в картинку; конвертировать код в изображение; код в диаграмму; диаграмма по коду;
    показать логику кода; покажи логику кода; логика кода в изображениях; логика кода картинкой;
    что делает код; что делает эта папка; как работает код; объяснить код; объясни код простыми
    словами; разобраться в чужом коде; понять код без программирования; код для непрограммиста;
    обзор кода папки; где в коде проблема; проверить логику кода; найти ошибки в логике; против
    вайбкодинга; проверить код от нейросети; code map; code flowchart; code to diagram; visualize
    code logic; explain code; logic diagram.

    Args:
        paths: файлы или каталоги с кодом.
        out: каталог результата (создаётся); пусто — `CODE_MAP_HOME/<имя первого пути>`.
        title: заголовок страницы; пусто — имя первого пути.
        png: снять кадр страницы (`web_shot`, Mermaid с CDN) в `index.png`.
        describe: суть функций, файлов и папок простыми словами локальной моделью (`code_map_describe`,
            с кешем); без неё схемы строятся по фактам разбора.

    Returns:
        {'page', 'model', 'scenarios', 'findings': [...], 'png'?}
    """
    facts = code_map_parse(paths)
    model = code_map_model(facts)
    findings = code_map_check(model)
    root = os.path.commonpath([str(Path(path).resolve()) for path in paths])
    if describe:
        model['plain'] = code_map_plain(model, facts, root)
    name = title or Path(paths[0]).resolve().name
    target = Path(out) if out else CODE_MAP_HOME / name
    target.mkdir(parents=True, exist_ok=True)
    page = target / 'index.html'
    page.write_text(code_map_render_page(model, findings, f'Схема кода: {name}', root, facts=facts),
                    encoding='utf-8')
    (target / 'artifact.html').write_text(code_map_render_page(model, findings, f'Схема кода: {name}', root,
                                                               fragment=True, facts=facts), encoding='utf-8')
    (target / 'model.json').write_text(json.dumps({'model': model, 'findings': findings}, ensure_ascii=False,
                                                  indent=1), encoding='utf-8')
    (target / 'data.mmd').write_text(code_map_render_data(model), encoding='utf-8')
    (target / 'overview.mmd').write_text(code_map_render_overview(model, findings), encoding='utf-8')
    result = {'page': str(page), 'model': str(target / 'model.json'), 'scenarios': len(model['scenarios']),
              'files': facts['files'], 'langs': facts['langs'], 'findings': findings}
    if png:
        from web_.web_shot import web_shot_capture     # браузер нужен только для кадра
        shot = web_shot_capture(str(page), str(target / 'index.png'), size=(1400, 9000), virtual_time_ms=8000)
        result['png'] = shot['file']
    return result


def code_map_plain(model: dict, facts: dict, root: str) -> dict:
    """Суть простыми словами: функции (с их местом в системе), затем файлы, папки и весь код.

    Returns:
        {'funcs': {id: описание}, 'files': {путь: суть}, 'dirs': {папка: суть}} — пути относительно `root`.
    """
    funcs = model.get('funcs') or []
    contexts = code_map_plain_contexts(model, root)
    busy = [func for func in facts['funcs'] if func['id'] in contexts]
    plain = code_map_describe(busy, contexts=contexts)
    by_id = {func['id']: func for func in funcs}
    for fid, item in plain.items():
        code_map_plain_align(item, by_id[fid])
    files = {}
    for func in funcs:
        if func['id'] in plain:
            files.setdefault(_rel(func['file'], root), {})[f"{func['name']}()"] = plain[func['id']]['summary']
    file_sums = {path: code_map_describe_group(parts, f'файл {Path(path).name}') for path, parts in files.items()}
    dir_sums = {}
    name = Path(root).name
    # Папка — от самых глубоких к корню: её части — свои файлы и уже описанные подпапки; суть —
    # почему они вместе (признак объединения и связи), а не пересказ частей.
    prefixes = sorted({'/'.join(Path(path).parts[:depth]) for path in file_sums
                       for depth in range(len(Path(path).parts))}, key=lambda p: -len(Path(p).parts) if p else 0)
    for prefix in prefixes:
        parts, members = {}, {}
        for path, text in file_sums.items():
            child = code_map_plain_child(path, prefix)
            if child:
                members[path] = child
                parts.setdefault(child, text if '/' not in child else dir_sums.get(_join(prefix, child.rstrip('/')), ''))
        links = code_map_plain_links(model, root, members)
        extra = ('Связи (кто кого вызывает): ' + '; '.join(links)) if links else 'Связей между частями нет.'
        dir_sums[prefix] = code_map_describe_group(parts, f'папка {prefix or name} (часть программы {name})',
                                                   system=CODE_MAP_DESCRIBE_FOLDER, extra=extra)
    return {'funcs': plain, 'files': file_sums, 'dirs': dir_sums}


def code_map_plain_align(plain: dict, func: dict) -> dict:
    """Сверить виды шагов модели с фактами разбора на тех же строках — модель путает вид.

    «Сохраняет в базу» без записи в хранилище на этих строках — это запись данных; «обращается к
    внешней системе» без похода наружу — передача работы (02.12: «собирает поля запроса» помечен
    моделью как сохранение). Факты главнее: вид правится, текст шага — нет.
    """
    for step in plain.get('steps') or []:
        kinds = {act['kind'] for act in func['acts'] if act['line'] in step['lines']}
        if step['kind'] == 'save' and not kinds & {'db', 'queue'}:
            step['kind'] = 'write'
        elif step['kind'] == 'send' and 'external' not in kinds:
            step['kind'] = 'call'
        elif step['kind'] in ('call', 'write', 'read') and 'external' in kinds:
            step['kind'] = 'send'
        elif step['kind'] != 'save' and 'db' in kinds and 'external' not in kinds:
            step['kind'] = 'save'
    return plain


def code_map_plain_child(path: str, prefix: str) -> str:
    """Непосредственная часть папки `prefix`, в которой лежит файл: `ApiManager.php` или `Request/`."""
    inner = path[len(prefix) + 1:] if prefix else path
    if prefix and not path.startswith(prefix + '/'):
        return ''
    head = inner.split('/')[0]
    return head + '/' if '/' in inner else head


def code_map_plain_links(model: dict, root: str, members: dict) -> list:
    """Связи между частями папки: «A зовёт B» по вызовам функций (members: файл → часть)."""
    by_id = {func['id']: func for func in model.get('funcs') or []}
    seen = []
    for func in model.get('funcs') or []:
        source = members.get(_rel(func['file'], root))
        for act in func['acts']:
            target = by_id.get(act.get('target') or '') if act['kind'] == 'call' else None
            other = members.get(_rel(target['file'], root)) if target else None
            if source and other and other != source and f'{source} зовёт {other}' not in seen:
                seen.append(f'{source} зовёт {other}')
    return seen


def _join(prefix: str, name: str) -> str:
    return f'{prefix}/{name}' if prefix else name


def code_map_plain_contexts(model: dict, root: str) -> dict:
    """Место каждой функции с действиями в системе — для модели: без цели суть не понять."""
    funcs = model.get('funcs') or []
    by_id = {func['id']: func for func in funcs}
    callers = {}
    for func in funcs:
        for act in func['acts']:
            if act['kind'] == 'call' and act.get('target') in by_id:
                callers.setdefault(act['target'], set()).add(_who(func))
    scenarios = {}
    for scenario in model['scenarios']:
        for fid in {step['via'] for step in scenario['steps']} | {scenario['id']}:
            scenarios.setdefault(fid, []).append(scenario['label'])
    out = {}
    for func in funcs:
        if not func['acts']:
            continue
        rel = _rel(func['file'], root)
        calls = sorted({_who(by_id[act['target']]) for act in func['acts']
                        if act['kind'] == 'call' and act.get('target') in by_id})
        rows = [f'Программа: {Path(root).name}. Файл: {rel}.' + (f' Класс: {func["cls"]}.' if func['cls'] else ''),
                'Её вызывает: ' + (', '.join(sorted(callers.get(func['id'], ())))
                                   or ('внешний каркас (это точка входа)' if func['entry'] else 'неизвестно')),
                'Она вызывает: ' + (', '.join(calls) or 'ничего из этой программы')]
        if scenarios.get(func['id']):
            rows.append('Участвует в сценариях: ' + ', '.join(sorted(set(scenarios[func['id']]))))
        out[func['id']] = '\n'.join(rows)
    return out


def _who(func: dict) -> str:
    return f"{func['cls']}.{func['name']}()" if func['cls'] else f"{func['name']}()"


def _rel(path: str, root: str) -> str:
    try:
        return str(Path(path).resolve().relative_to(Path(root).resolve()))
    except ValueError:
        return path


def _main() -> int:
    parser = argparse.ArgumentParser(description='код → схема сущностей и действий (Mermaid + находки)')
    parser.add_argument('paths', nargs='+', help='файлы или каталоги с кодом')
    parser.add_argument('--out', default='', help='каталог результата; по умолчанию ~/code-maps/<имя папки>')
    parser.add_argument('--title', default='', help='заголовок; по умолчанию имя папки')
    parser.add_argument('--png', action='store_true', help='снять кадр страницы в index.png')
    parser.add_argument('--no-describe', action='store_true', help='без сути простыми словами (локальная модель)')
    args = parser.parse_args()
    missing = [path for path in args.paths if not Path(path).exists()]
    if missing:
        print(f'ошибка: нет такого пути: {", ".join(missing)}', file=sys.stderr)
        return 2
    result = code_map(args.paths, args.out, args.title, args.png, not args.no_describe)
    print(f"файлов {result['files']} ({', '.join(result['langs']) or '—'}), сценариев {result['scenarios']}, "
          f"находок {len(result['findings'])}")
    for item in result['findings'][:15]:
        print(f"  [{item['level']}] {item['text']} — {item['file']}:{item['line']}")
    print(result['page'])
    return 0


if __name__ == '__main__':
    sys.exit(_main())
