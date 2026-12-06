"""Живой Chrome по CDP: найти вкладки, которые не отвечают, и закрыть их, пока они не повесили клиента.

Симптом, ради которого модуль: `playwright.connect_over_cdp` печатает «ws connected» и
**молча висит** — до своего таймаута или до убийства скрипта. Причина замерена опытом: при
подключении Playwright опрашивает **каждую** вкладку (`Runtime.enable` и дальше), и вкладка
с зациклившимся JS (форма Upwork с календарём, `while(true)` в обработчике) не отвечает —
клиент ждёт её вечно. Стоит быть живой одной вкладке из десяти, чтобы подключение не
вышло ни у кого. Диалоги `alert` и убитый клиент (SIGKILL) — **не** причина: опытом они
подключению не мешают.

Лечится тем, что зависшую вкладку закрывают снаружи: `/json/close/<id>` работает на
стороне браузера и от renderer не зависит. Проверка вкладки — один вопрос `Runtime.evaluate`
со своим таймаутом; ответ любого вида значит «жива», тишина — «висит».

⚠ **Закрытие теряет то, что в вкладке не сохранено**: введённую форму, черновик. Зато
зависшая вкладка и так недоступна, а без закрытия недоступен весь браузер. Поэтому
`browser_cdp_unresponsive` только ищет, а закрывает отдельный `browser_cdp_unstick`.

Профилактика на стороне скриптов: короткие таймауты действий
(`page.set_default_timeout(10000)`), внешний `timeout` с запасом больше суммы таймаутов и
`browser.close()` в `finally`. Скрипт, который висит и которого убивают, — тот самый
способ получить зависшую вкладку.
"""
import json
import socket
import urllib.request

from adb_.adb_ws import adb_ws_open, adb_ws_recv, adb_ws_send

BROWSER_CDP_UNSTICK_TIMEOUT = 3.0


def browser_cdp_unresponsive(cdp: str, timeout: float = BROWSER_CDP_UNSTICK_TIMEOUT) -> list:
    """
    Вкладки, которые не ответили на `Runtime.evaluate` за `timeout` секунд.

    Ищут словами: найти зависшие вкладки chrome; какие вкладки не отвечают;
    подключиться к chrome по cdp и проверить вкладки.

    Args:
        cdp: адрес порта отладки, `http://127.0.0.1:9223`.
        timeout: сколько ждать ответа каждой вкладки.

    Returns:
        list: `[{id, url}]` зависших вкладок; пусто — все живы. Служебные цели (воркеры,
        iframe, интерфейс браузера) не проверяются: клиента вешают именно страницы.

    Raises:
        OSError: порт отладки не отвечает — Chrome не запущен с ним.
    """
    stuck = []
    for target in _pages(cdp):
        if not _alive(target['webSocketDebuggerUrl'], timeout):
            stuck.append({'id': target['id'], 'url': target.get('url', '')})
    return stuck


def browser_cdp_unstick(cdp: str, timeout: float = BROWSER_CDP_UNSTICK_TIMEOUT) -> list:
    """
    Закрыть вкладки, которые не отвечают, — чтобы `connect_over_cdp` не повис.

    Ищут словами: закрыть зависшую вкладку браузера; закрыть вкладки которые не
    отвечают; подключиться к chrome по cdp и закрыть зависшие; подключение
    скрипта к chrome по отладочному порту.

    Returns:
        list: что закрыто, `[{id, url}]`. Несохранённое в этих вкладках потеряно.
    """
    stuck = browser_cdp_unresponsive(cdp, timeout)
    for target in stuck:
        urllib.request.urlopen(f"{cdp.rstrip('/')}/json/close/{target['id']}", timeout=5).read()
    return stuck


def _pages(cdp: str) -> list:
    with urllib.request.urlopen(f"{cdp.rstrip('/')}/json", timeout=5) as answer:
        targets = json.load(answer)
    return [t for t in targets if t.get('type') == 'page' and t.get('webSocketDebuggerUrl')]


def _alive(ws_url: str, timeout: float) -> bool:
    try:
        sock = adb_ws_open(ws_url, timeout=timeout)
    except OSError:
        return False
    try:
        adb_ws_send(sock, json.dumps({'id': 1, 'method': 'Runtime.evaluate',
                                      'params': {'expression': '1'}}))
        adb_ws_recv(sock)
        return True
    except (OSError, socket.timeout):
        return False
    finally:
        sock.close()
