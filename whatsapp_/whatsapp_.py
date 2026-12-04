"""
Написать клиенту в WhatsApp от имени владельца номера: текст, отчёты, файлы — через черновик.

Связка с личным номером по QR (как WhatsApp Web), Node-мост на Baileys лежит в
`whatsapp_/bridge/`. Прямой отправки «текст → адресату» здесь **нет намеренно**:
сообщение клиенту не отозвать, поэтому путь один — `whatsapp_draft` (готовим и
показываем человеку) → `whatsapp_approve` (только после его «ок») → `whatsapp_send`.
Черновик неизменяем: правка — новый черновик, одобрение привязано к содержимому.
Отправленный черновик второй раз не уходит — дубль клиенту хуже опоздания.

Порядок первого запуска: `npm install` в `whatsapp_/bridge/`, затем `login` (QR
показывается в терминале, сканировать в WhatsApp → Связанные устройства) —
интерактивно, из сессии Claude Code командой `! python -m whatsapp_.whatsapp_ login`.

CLI:

    python -m whatsapp_.whatsapp_ login
    python -m whatsapp_.whatsapp_ status
    python -m whatsapp_.whatsapp_ draft 380501234567 --text "Добрый день…" --file report.pdf
    python -m whatsapp_.whatsapp_ show ID
    python -m whatsapp_.whatsapp_ approve ID      # ⚠ только после «ок» человека
    python -m whatsapp_.whatsapp_ send ID
    python -m whatsapp_.whatsapp_ listen start|stop   # без слушателя входящие не читаются
    python -m whatsapp_.whatsapp_ inbox [НОМЕР] [--limit N]

⚠⚠ Неофициальный канал: WhatsApp запрещает его условиями, номер могут заблокировать,
а библиотека (Baileys) ломается от обновлений протокола. Не слать рассылки и холодные
сообщения незнакомым — блокируют именно за это. Ключи сессии (`WHATSAPP_SESSION_DIR`,
по умолчанию `~/.local/share/py_modules/whatsapp_session`) равны доступу к номеру.
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from tool_.tool_cli import ToolArgumentParser

WHATSAPP_BRIDGE = Path(__file__).parent / 'bridge' / 'bridge.mjs'
WHATSAPP_DATA = Path(os.environ.get('WHATSAPP_DATA_DIR',
                                    os.path.expanduser('~/.local/share/py_modules/whatsapp_drafts')))
WHATSAPP_TIMEOUT = 240
WHATSAPP_MAX_FILE = 64 * 1024 * 1024   # у WhatsApp потолок документа ~100 МБ; с запасом и на память моста


def whatsapp_status() -> dict:
    """Жива ли связка с WhatsApp: {'ok', 'me'} или {'ok': False, 'error'}; сообщений не шлёт."""
    return _bridge(['status'])


def whatsapp_login() -> int:
    """Привязать номер по QR (интерактивно): QR идёт в терминал, код возврата — моста."""
    return subprocess.run(['node', str(WHATSAPP_BRIDGE), 'login'], cwd=WHATSAPP_BRIDGE.parent).returncode


def whatsapp_draft(to: str, text: str = '', files=(), caption: str = '') -> dict:
    """Подготовить сообщение клиенту, ничего не отправляя; вернуть черновик с `id` для показа человеку.

    `to` — номер цифрами в международном формате (`380501234567`, плюс и пробелы допустимы).
    Файлы проверяются сразу: нет, пустой или тяжелее `WHATSAPP_MAX_FILE` — ValueError.
    Картинки уходят фото, всё прочее (pdf, html, xlsx…) — документом; `caption` — подпись к файлам.
    ⚠ Показать человеку номер, текст и имена файлов целиком и ждать «ок»: черновик не отправка.
    """
    digits = re.sub(r'\D', '', to or '')
    if len(digits) < 8:
        raise ValueError('номер — международный формат цифрами, например 380501234567')
    paths = [str(Path(one).expanduser().resolve()) for one in files]
    if not text.strip() and not paths:
        raise ValueError('пустое сообщение: нужен текст или файл')
    for path in paths:
        if not os.path.isfile(path) or os.path.getsize(path) == 0:
            raise ValueError(f'файл не найден или пуст: {path}')
        if os.path.getsize(path) > WHATSAPP_MAX_FILE:
            raise ValueError(f'файл тяжелее {WHATSAPP_MAX_FILE // 2**20} МБ: {path}')
    body = {'to': digits, 'text': text, 'files': paths, 'caption': caption}
    ident = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:10]
    draft = {**body, 'id': ident, 'created': int(time.time()), 'approved': False, 'sent': None}
    _save(draft)
    return draft


def whatsapp_show(draft_id: str) -> dict:
    """Прочитать черновик по `id` (получатель, текст, файлы, одобрен ли, отправлен ли)."""
    return _load(draft_id)


def whatsapp_approve(draft_id: str) -> dict:
    """Одобрить черновик к отправке.

    ⚠ Вызывать только после явного «ок» человека на именно этот текст, получателя и файлы.
    Сам по себе вызов ничего не шлёт; отправляет `whatsapp_send`.
    """
    draft = _load(draft_id)
    draft['approved'] = True
    _save(draft)
    return draft


def whatsapp_send(draft_id: str) -> dict:
    """Отправить одобренный черновик; вернуть {'ok', 'to', 'ids'} или {'ok': False, 'error'}.

    Неодобренный или уже отправленный черновик — отказ без обращения к WhatsApp.
    Успех помечает черновик отправленным, поэтому повтор того же `id` дубля не даст.
    """
    draft = _load(draft_id)
    if draft['sent']:
        return {'ok': False, 'error': 'черновик уже отправлен — повтор не делаем'}
    if not draft['approved']:
        return {'ok': False, 'error': 'черновик не одобрен: покажите его человеку и дождитесь «ок»'}
    argv = ['send', '--to', draft['to']]
    if draft['text']:
        argv += ['--text', draft['text']]
    if draft['caption']:
        argv += ['--caption', draft['caption']]
    for path in draft['files']:
        argv += ['--file', path]
    got = _bridge(argv)
    if got.get('ok'):
        draft['sent'] = {'at': int(time.time()), 'ids': got.get('ids', [])}
        _save(draft)
    return got


# ── приватное ──


def _bridge(argv: list) -> dict:
    try:
        proc = subprocess.run(['node', str(WHATSAPP_BRIDGE), *argv], cwd=WHATSAPP_BRIDGE.parent,
                              capture_output=True, text=True, timeout=WHATSAPP_TIMEOUT)
    except FileNotFoundError:
        return {'ok': False, 'error': 'нет node — поставьте Node 20+'}
    except subprocess.TimeoutExpired:
        return {'ok': False, 'error': f'мост молчит дольше {WHATSAPP_TIMEOUT} с'}
    lines = [one for one in proc.stdout.splitlines() if one.startswith('{')]
    if not lines:
        tail = (proc.stderr or '').strip()[-300:]
        hint = ' (в whatsapp_/bridge выполнить `npm install`)' if 'Cannot find' in tail else ''
        return {'ok': False, 'error': f'мост не ответил: {tail}{hint}'}
    return json.loads(lines[-1])


def _path(draft_id: str) -> Path:
    if not re.fullmatch(r'[0-9a-f]{10}', draft_id or ''):
        raise ValueError(f'неверный id черновика: {draft_id!r}')
    return WHATSAPP_DATA / f'{draft_id}.json'


def _save(draft: dict) -> None:
    WHATSAPP_DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = _path(draft['id'])
    path.write_text(json.dumps(draft, ensure_ascii=False, indent=1), encoding='utf-8')
    path.chmod(0o600)


def _load(draft_id: str) -> dict:
    path = _path(draft_id)
    if not path.exists():
        raise ValueError(f'нет черновика {draft_id}')
    return json.loads(path.read_text(encoding='utf-8'))


def _cli(argv=None):
    ap = ToolArgumentParser(prog='python -m whatsapp_.whatsapp_',
                                 description='WhatsApp клиентам от вашего имени: черновик → «ок» → отправка')
    sub = ap.add_subparsers(dest='cmd', required=True)
    sub.add_parser('login')
    sub.add_parser('status')
    dr = sub.add_parser('draft')
    dr.add_argument('to')
    dr.add_argument('--text', default='')
    dr.add_argument('--file', action='append', default=[])
    dr.add_argument('--caption', default='')
    sub.add_parser('listen').add_argument('action', choices=['start', 'stop'])
    ib = sub.add_parser('inbox')
    ib.add_argument('chat', nargs='?', default='')
    ib.add_argument('--limit', type=int, default=20)
    for name in ('show', 'approve', 'send'):
        sub.add_parser(name).add_argument('id')
    ns = ap.parse_args(argv)
    try:
        if ns.cmd == 'login':
            return whatsapp_login()
        if ns.cmd == 'listen':
            from whatsapp_.whatsapp_listen import whatsapp_listen_start, whatsapp_listen_stop
            got = (whatsapp_listen_start if ns.action == 'start' else whatsapp_listen_stop)()
            print(json.dumps(got, ensure_ascii=False))
            return 0 if got['ok'] else 1
        if ns.cmd == 'inbox':
            from whatsapp_.whatsapp_inbox import whatsapp_inbox_read
            for one in whatsapp_inbox_read(ns.chat, ns.limit):
                print(f"{one['when']} {one['dir']} {one['chat']} {one['name']}: {one['text']}"
                      + (f" [{one['media']['type']}]" if one['media'] else ''))
            return 0
        got = {'status': lambda: whatsapp_status(),
               'draft': lambda: whatsapp_draft(ns.to, ns.text, ns.file, ns.caption),
               'show': lambda: whatsapp_show(ns.id), 'approve': lambda: whatsapp_approve(ns.id),
               'send': lambda: whatsapp_send(ns.id)}[ns.cmd]()
    except ValueError as exc:
        print(f'отказ: {exc}', file=sys.stderr)
        return 1
    print(json.dumps(got, ensure_ascii=False, indent=1))
    return 0 if got.get('ok', True) else 1


if __name__ == '__main__':
    sys.exit(_cli())
