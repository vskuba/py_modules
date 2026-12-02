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
from code_.map.code_map_model import code_map_model
from code_.map.code_map_parse import code_map_parse
from code_.map.code_map_render import (code_map_render_data, code_map_render_overview,
                                       code_map_render_page)


def code_map(paths: list, out: str, title: str = '', png: bool = False) -> dict:
    """
    Построить схему кода и положить её в каталог.

    Args:
        paths: файлы или каталоги с кодом.
        out: каталог результата (создаётся).
        title: заголовок страницы; пусто — имя первого пути.
        png: снять кадр страницы (`web_shot`, Mermaid с CDN) в `index.png`.

    Returns:
        {'page', 'model', 'scenarios', 'findings': [...], 'png'?}
    """
    facts = code_map_parse(paths)
    model = code_map_model(facts)
    findings = code_map_check(model)
    root = os.path.commonpath([str(Path(path).resolve()) for path in paths])
    target = Path(out)
    target.mkdir(parents=True, exist_ok=True)
    name = title or Path(paths[0]).resolve().name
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


def _main() -> int:
    parser = argparse.ArgumentParser(description='код → схема сущностей и действий (Mermaid + находки)')
    parser.add_argument('paths', nargs='+', help='файлы или каталоги с кодом')
    parser.add_argument('--out', required=True, help='каталог результата')
    parser.add_argument('--title', default='')
    parser.add_argument('--png', action='store_true', help='снять кадр страницы в index.png')
    args = parser.parse_args()
    missing = [path for path in args.paths if not Path(path).exists()]
    if missing:
        print(f'ошибка: нет такого пути: {", ".join(missing)}', file=sys.stderr)
        return 2
    result = code_map(args.paths, args.out, args.title, args.png)
    print(f"файлов {result['files']} ({', '.join(result['langs']) or '—'}), сценариев {result['scenarios']}, "
          f"находок {len(result['findings'])}")
    for item in result['findings'][:15]:
        print(f"  [{item['level']}] {item['text']} — {item['file']}:{item['line']}")
    print(result['page'])
    return 0


if __name__ == '__main__':
    sys.exit(_main())
