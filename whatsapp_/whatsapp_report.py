"""
Отчёт клиенту одной командой: HTML → текст простым языком → PDF → черновик WhatsApp.

Склейка трёх готовых частей: `text_humanize` (канцелярит и вода убираются, числа и разметка
сверяются), `pdf_print_html` (HTML-отчёт в PDF — телефон надёжнее открывает PDF) и
`whatsapp_draft`. Команда **останавливается на черновике**: отправка клиенту — отдельным
шагом после явного «ок» человека (`whatsapp_approve` → `whatsapp_send`), потому что
переписанный моделью текст читают глазами прежде, чем он уйдёт под вашим именем.

Рядом с результатом (`--out-dir`) лежат все стадии: исходник не меняется, переписанный HTML,
страница «было / стало» (`text_humanize_diff`) для просмотра правок и сам PDF.

    python -m whatsapp_.whatsapp_report report.html 380501234567 --text "Добрый день! Отчёт во вложении."

⚠ Переписывание выбирает ИИ: перед «ок» откройте страницу «было / стало» — потерю смысла
счёт чисел и тегов не ловит. Без переписывания (отчёт уже вычитан) — `--no-humanize`.
⚠ Стили отчёта с внешними файлами (`<link href=…>`) должны лежать рядом с HTML, иначе в PDF
шрифты и вёрстка упадут на запасные.
"""
import argparse
import json
import shutil
import sys
from pathlib import Path

WHATSAPP_REPORT_FILE_STEM_MAX = 60


def whatsapp_report_prepare(src_html: str, to: str, text: str = '', caption: str = '', out_dir: str = '',
                            humanize: bool = True, lang: str = 'ru', workers: int = 4, call=None) -> dict:
    """Собрать отчёт клиенту и положить черновик; вернуть {'draft', 'pdf', 'html', 'diff', 'changed'}.

    Ничего не отправляет: человеку показывают `draft` (номер, текст, имя PDF) и `diff`, после «ок» —
    `whatsapp_approve(draft['id'])` и `whatsapp_send(draft['id'])`.
    `call` подменяет модель переписывания (тесты). Любой сбой стадии — исключение, молча
    несмягчённый отчёт (без переписывания) не уходит: для него есть явный `humanize=False`.
    """
    from pdf_.pdf_ import pdf_print_html
    from whatsapp_.whatsapp_ import whatsapp_draft
    src = Path(src_html).resolve()
    if not src.is_file() or src.stat().st_size == 0:
        raise ValueError(f'отчёт не найден или пуст: {src}')
    work = Path(out_dir).resolve() if out_dir else src.parent / f'{src.stem}_whatsapp'
    work.mkdir(parents=True, exist_ok=True)
    _copy_neighbours(src, work)
    page, diff, changed = work / src.name, None, 0
    shutil.copyfile(src, page)
    if humanize:
        from text_.text_humanize import text_humanize
        from text_.text_humanize_diff import text_humanize_diff_html
        got = text_humanize(src.read_text(encoding='utf-8'), lang=lang, fmt='html', workers=workers, call=call)
        page = work / f'{src.stem}.human.html'
        page.write_text(got['text'], encoding='utf-8')
        changed = got['changed']
        diff = work / f'{src.stem}.diff.html'
        diff.write_text(text_humanize_diff_html(src.read_text(encoding='utf-8'), got['text'])['html'],
                        encoding='utf-8')
    pdf = work / (_ascii_stem(src.stem) + '.pdf')
    pdf_print_html(str(page), str(pdf))
    if not pdf.is_file() or pdf.stat().st_size == 0:
        raise RuntimeError(f'PDF не получился: {pdf}')
    draft = whatsapp_draft(to, text=text, files=[str(pdf)], caption=caption)
    return {'draft': draft, 'pdf': str(pdf), 'html': str(page), 'diff': str(diff) if diff else '',
            'changed': changed}


# ── приватное ──


def _copy_neighbours(src: Path, work: Path) -> None:
    """Стили и картинки отчёта лежат рядом с HTML (`a_data/…`, `*_files/`): в рабочую папку — вместе с ним."""
    for item in src.parent.iterdir():
        if item.is_dir() and item != work and item.name in ('a_data', f'{src.stem}_files', 'assets', 'img'):
            shutil.copytree(item, work / item.name, dirs_exist_ok=True)


def _ascii_stem(stem: str) -> str:
    """Имя файла для WhatsApp: латиница, цифры, `_` и `-`; кириллица в имени вложения ломает показ на части клиентов."""
    from i18n_.i18n_ import i18n_translit
    clean = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in i18n_translit(stem))
    clean = ''.join(ch for ch in clean if ch.isascii()).strip('_') or 'report'
    return clean[:WHATSAPP_REPORT_FILE_STEM_MAX]


def _cli(argv=None):
    ap = argparse.ArgumentParser(prog='python -m whatsapp_.whatsapp_report',
                                 description='отчёт клиенту: humanizer → PDF → черновик WhatsApp (отправка отдельно)')
    ap.add_argument('src', help='HTML-отчёт')
    ap.add_argument('to', help='номер цифрами, 380501234567')
    ap.add_argument('--text', default='', help='сообщение к файлу')
    ap.add_argument('--caption', default='', help='подпись под файлом')
    ap.add_argument('--out-dir', default='')
    ap.add_argument('--no-humanize', action='store_true', help='слать отчёт как есть, без переписывания')
    ap.add_argument('--workers', type=int, default=4)
    ns = ap.parse_args(argv)
    try:
        got = whatsapp_report_prepare(ns.src, ns.to, ns.text, ns.caption, ns.out_dir,
                                      humanize=not ns.no_humanize, workers=ns.workers)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f'отказ: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(got, ensure_ascii=False, indent=1))
    print(f"\nЧерновик {got['draft']['id']} готов, НЕ отправлен. Просмотр правок: {got['diff'] or '—'}\n"
          f"Отправка после «ок»: python -m whatsapp_.whatsapp_ approve {got['draft']['id']} && "
          f"python -m whatsapp_.whatsapp_ send {got['draft']['id']}", file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(_cli())
