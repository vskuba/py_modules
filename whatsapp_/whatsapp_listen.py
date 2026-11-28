"""
Включить и выключить слушатель WhatsApp: без него входящие не читаются.

WhatsApp не отдаёт переписку по запросу — сообщения приходят событиями, пока номер
подключён. Слушатель (`bridge/listen.mjs`) висит фоном, пишет входящие в журнал
(`whatsapp_inbox`) и держит номер один: пока он жив, `status` и `send` моста идут через
его сокет. Второе подключение с теми же ключами выбило бы первое.

⚠ Что пришло, пока слушателя не было, потеряно — истории задним числом нет.
⚠ Слушатель живёт до перезагрузки машины; после неё его включают заново.
"""
import os
import signal
import subprocess
import time
from pathlib import Path

WHATSAPP_LISTEN_HOME = Path(os.environ.get('WHATSAPP_HOME', os.path.expanduser('~/.local/share/py_modules')))
WHATSAPP_LISTEN_BRIDGE = Path(__file__).parent / 'bridge'
WHATSAPP_LISTEN_WAIT = 25   # секунд ждать, пока слушатель подключится и откроет сокет


def whatsapp_listen_start() -> dict:
    """Запустить слушатель фоном; вернуть {'ok', 'pid'} или {'ok': False, 'error'}. Уже жив — не дублирует."""
    pid = _pid()
    if pid:
        return {'ok': True, 'pid': pid, 'already': True}
    WHATSAPP_LISTEN_HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    log = open(WHATSAPP_LISTEN_HOME / 'whatsapp_listener.log', 'ab')
    proc = subprocess.Popen(['node', 'listen.mjs'], cwd=WHATSAPP_LISTEN_BRIDGE, stdout=log, stderr=log,
                            start_new_session=True)
    sock = WHATSAPP_LISTEN_HOME / 'whatsapp.sock'
    deadline = time.time() + WHATSAPP_LISTEN_WAIT
    while time.time() < deadline:
        if proc.poll() is not None:
            return {'ok': False, 'error': f'слушатель вышел (код {proc.returncode}): см. whatsapp_listener.log'}
        if sock.exists():
            return {'ok': True, 'pid': proc.pid}
        time.sleep(0.5)
    return {'ok': False, 'error': f'слушатель не открыл сокет за {WHATSAPP_LISTEN_WAIT} с'}


def whatsapp_listen_stop() -> dict:
    """Остановить слушатель; вернуть {'ok', 'stopped': pid|None}. Не запущен — ok без ошибки."""
    pid = _pid()
    if pid:
        os.kill(pid, signal.SIGTERM)
    return {'ok': True, 'stopped': pid}


def whatsapp_listen_alive() -> bool:
    """Жив ли слушатель сейчас."""
    return _pid() is not None


# ── приватное ──


def _pid():
    try:
        pid = int((WHATSAPP_LISTEN_HOME / 'whatsapp_listener.pid').read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None
