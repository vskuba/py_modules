"""Проверка входа на чужих сайтах в живом Chrome: срок cookie входа и «пускает ли страница».

Человек вошёл руками в обычный Chrome с отдельным профилем и портом отладки
(`google-chrome --user-data-dir=… --remote-debugging-port=9223`). Дальше нужно знать две
вещи, и обе здесь:

* **когда умрёт вход** — по cookie, которые его держат (`li_at`, `master_access_token`), а
  не по самой ранней из всех: `browser_cookie_expiry` берёт минимум по всему состоянию, и
  аналитическая cookie на сутки кричит «скоро выход» там, где вход живёт год;
* **жив ли он сейчас** — одна новая вкладка на закрытую страницу и взгляд на итоговый адрес:
  форма входа — вышли, капча или `checkpoint` — сайт заподозрил, иначе — пускает.

⚠ **Это проверка, а не удержание.** Срок cookie — только верхняя граница: сайт может
отозвать сессию раньше (смена пароля, вход с другого устройства, подозрение), и по
cookie этого не видно — видно только заходом. Скользящую сессию заход заодно продлевает,
отдельного «продления» нет и пинг по таймеру не нужен.

⚠ **Редко.** Upwork и LinkedIn следят за ровной регулярностью запросов и запрещают
автоматизацию условиями. Поэтому один заход на сайт, человеческая пауза между сайтами и
замок на частоту: чаще `BROWSER_LOGIN_CHECK_MIN_SEC` (час) не пускает без `force`.
Значения cookie наружу не выходят — только имена и сроки.

**Без браузера** — `browser_login_check_profile`: имена и сроки cookie лежат в файле
`Cookies` профиля открытым текстом (значения зашифрованы ключом связки ключей — и не
нужны). Срок так узнать можно, а «жив ли вход на сервере» — нет: для этого заход.
Сессионные cookie (Upwork) без срока; лежат ли они в файле после закрытия Chrome — не
гарантировано, пустой ответ тогда значит «в файле нет», а не «вышел».

⚠ **Сессионные cookie пережили перезапуск — замерено (Upwork, Chrome 155).** Обычный
запуск их выбрасывает, и вход слетает при каждом закрытии браузера. С флагом
`--restore-last-session` Chrome вернул их, но при трёх условиях: закрыт штатно (SIGTERM, не
`kill -9` и не падение), на момент закрытия открыта вкладка сайта, запуск — с тем же
`--user-data-dir`. Без вкладки или после убитого процесса вход придётся делать заново.

Сайты — словарь `BROWSER_LOGIN_CHECK_SITES`; свой сайт добавляют параметром `sites`.

```bash
PYTHONPATH=. python -m browser_.browser_login_check --profile ~/.freelanceai-chrome  # без браузера
PYTHONPATH=. python -m browser_.browser_login_check                 # все известные сайты
PYTHONPATH=. python -m browser_.browser_login_check upwork --force  # один, мимо замка
```
"""
import argparse
import json
import os
import random
import sqlite3
import sys
import time

from browser_.browser_cdp_unstick import browser_cdp_unstick
from browser_.browser_profile import browser_profile_cookies_db, browser_profile_copy_readonly
from config.config import config_get

BROWSER_LOGIN_CHECK_CDP = config_get('BROWSER_LOGIN_CHECK_CDP', 'http://127.0.0.1:9223')
BROWSER_LOGIN_CHECK_MIN_SEC = int(config_get('BROWSER_LOGIN_CHECK_MIN_SEC', '3600'))
BROWSER_LOGIN_CHECK_STATE = config_get(
    'BROWSER_LOGIN_CHECK_STATE', os.path.expanduser('~/.cache/browser_login_check.json'))

# Пауза между сайтами, секунды: не ровная, чтобы заходы не складывались в метроном.
BROWSER_LOGIN_CHECK_PAUSE = (4.0, 9.0)
BROWSER_LOGIN_CHECK_SOON_DAYS = 3

# cookies — те, что держат вход; goto — закрытая страница; logged_out / challenge — куски
# итогового адреса. Upwork держит вход сессионными cookie (срока нет), LinkedIn — `li_at`.
BROWSER_LOGIN_CHECK_SITES = {
    'upwork': {
        'cookies': ['master_access_token', 'master_refresh_token', 'auth_session'],
        'goto': 'https://www.upwork.com/nx/find-work/best-matches',
        'logged_out': ['/ab/account-security/login', '/login'],
        'challenge': ['/challenge', 'captcha', 'cloudflare'],
    },
    'linkedin': {
        'cookies': ['li_at', 'JSESSIONID'],
        'goto': 'https://www.linkedin.com/feed/',
        'logged_out': ['/login', '/authwall', '/uas/login'],
        'challenge': ['/checkpoint', 'captcha'],
    },
}


def browser_login_check_verdict(final_url: str, logged_out: list, challenge: list) -> str:
    """
    Что сказала страница по итоговому адресу.

    Returns:
        str: `challenge` — сайт просит доказать, что человек (проверяется первым: страница
        капчи нередко лежит под адресом входа); `logged_out` — отправил на форму входа;
        `alive` — пустил.
    """
    url = (final_url or '').lower()
    if any(mark in url for mark in challenge):
        return 'challenge'
    if any(mark in url for mark in logged_out):
        return 'logged_out'
    return 'alive'


def browser_login_check_cookies(cookies: list, names: list, now: float = None) -> list:
    """
    Срок жизни cookie входа по именам — без значений.

    Args:
        cookies: список cookie как отдаёт Playwright (`name`, `expires`, `domain`).
        names: имена, которые держат вход.
        now: «сейчас» для тестов.

    Returns:
        list: на каждое найденное имя `{name, session_only, in_days}` (`in_days` — None у
        сессионной: срока у неё нет, она живёт, пока открыт браузер и не отозвал сервер).
        Имя, которого в профиле нет, в ответ не попадает — об этом скажет пустой список.
    """
    now = time.time() if now is None else now
    found = {}
    for cookie in cookies:
        name = cookie.get('name')
        if name not in names:
            continue
        expires = float(cookie.get('expires') or -1)
        row = {'name': name, 'session_only': expires <= 0,
               'in_days': None if expires <= 0 else round((expires - now) / 86400, 1)}
        # Одно имя на двух доменах: берём то, что умрёт раньше, — вход рвёт оно.
        old = found.get(name)
        if old is None or (row['in_days'] is not None
                           and (old['in_days'] is None or row['in_days'] < old['in_days'])):
            found[name] = row
    return list(found.values())


def browser_login_check(names: list = None, *, force: bool = False, sites: dict = None,
                        cdp: str = BROWSER_LOGIN_CHECK_CDP) -> list:
    """
    Проверить вход на сайтах: срок cookie и итог захода на закрытую страницу.

    Ищут словами: подключиться к chrome по cdp; подключение скрипта к chrome по
    отладочному порту; подключению скрипта — проверить вход на linkedin и upwork;
    не вылетел ли логин на сайтах; проверить страницы входа.

    Args:
        names: каких сайтов из словаря; пусто — всех.
        force: идти мимо замка частоты.
        sites: свой словарь сайтов вместо `BROWSER_LOGIN_CHECK_SITES`.
        cdp: адрес порта отладки живого Chrome.

    Returns:
        list: на сайт `{site, status, url, cookies, soon, note}`; `status` — `alive`,
        `logged_out`, `challenge` или `skipped` (замок частоты). `soon` — самая ранняя
        cookie входа умрёт в пределах `BROWSER_LOGIN_CHECK_SOON_DAYS`.

    Raises:
        RuntimeError: к порту отладки не подключиться — Chrome не запущен с ним.
    """
    from playwright.sync_api import sync_playwright

    table = sites or BROWSER_LOGIN_CHECK_SITES
    wanted = names or list(table)
    state = _state_load()
    report = []

    with sync_playwright() as playwright:
        # Вкладка с зависшим JS вешает connect_over_cdp целиком (browser_cdp_unstick.py).
        for dead in browser_cdp_unstick(cdp):
            print(f"browser_login_check: закрыта зависшая вкладка {dead['url'][:80]}", file=sys.stderr)
        try:
            browser = playwright.chromium.connect_over_cdp(cdp)
        except Exception as exc:
            raise RuntimeError(f'нет Chrome на {cdp}: запустить с --remote-debugging-port') from exc
        context = browser.contexts[0]

        for index, name in enumerate(wanted):
            site = table[name]
            waited = time.time() - float(state.get(name) or 0)
            if not force and waited < BROWSER_LOGIN_CHECK_MIN_SEC:
                report.append({'site': name, 'status': 'skipped', 'url': '', 'cookies': [],
                               'soon': False,
                               'note': f'заходили {round(waited / 60)} мин назад, замок '
                                       f'{BROWSER_LOGIN_CHECK_MIN_SEC // 60} мин (force — мимо)'})
                continue
            if index:
                time.sleep(random.uniform(*BROWSER_LOGIN_CHECK_PAUSE))
            report.append(_check_site(context, name, site))
            state[name] = time.time()

    _state_save(state)
    return report


def browser_login_check_profile(profile_dir: str, names: list = None, *,
                                sites: dict = None) -> list:
    """
    Срок cookie входа из файла профиля на диске — браузер не нужен, сайт не трогаем.

    Ищут словами: когда истекут cookie входа; срок cookie из профиля chrome без
    запуска браузера.

    Читается **копия** `Cookies` (оригинал держит Chrome), значения не расшифровываются и
    наружу не выходят.

    Args:
        profile_dir: каталог `--user-data-dir` Chrome.
        names: каких сайтов; пусто — всех.
        sites: свой словарь сайтов.

    Returns:
        list: на сайт `{site, cookies, soon, note}`, как у `browser_login_check`, но без
        `status`: жив ли вход на сервере, файл не знает.

    Raises:
        RuntimeError: файл `Cookies` не найден или не копируется.
    """
    table = sites or BROWSER_LOGIN_CHECK_SITES
    path = browser_profile_cookies_db(profile_dir)
    copy, error = browser_profile_copy_readonly(path) if path else (None, 'нет файла Cookies')
    if error:
        raise RuntimeError(f'профиль {profile_dir}: {error}')

    connection = sqlite3.connect(copy)
    try:
        rows = connection.execute(
            'select host_key, name, expires_utc, is_persistent from cookies').fetchall()
    finally:
        connection.close()

    report = []
    for name in names or list(table):
        site = table[name]
        host = site['goto'].split('/')[2].split('.', 1)[-1]  # www.x.com -> x.com
        cookies = [_chrome_cookie(row) for row in rows if row[0].lstrip('.').endswith(host)]
        found = browser_login_check_cookies(cookies, site['cookies'])
        dated = [row['in_days'] for row in found if row['in_days'] is not None]
        report.append({'site': name, 'cookies': found,
                       'soon': bool(dated) and min(dated) <= BROWSER_LOGIN_CHECK_SOON_DAYS,
                       'note': '' if found else 'cookie входа в файле профиля не найдены'})
    return report


def _chrome_cookie(row: tuple) -> dict:
    """Строка таблицы Chrome → формат Playwright (`expires` в секундах Unix, -1 — сессионная)."""
    _, name, expires_utc, persistent = row
    # Chrome считает микросекунды от 1601-01-01; сессионная — is_persistent=0 или срок 0.
    expires = (expires_utc / 1e6) - 11644473600 if persistent and expires_utc else -1
    return {'name': name, 'expires': expires}


def _check_site(context, name: str, site: dict) -> dict:
    cookies = browser_login_check_cookies(context.cookies(), site['cookies'])
    page = context.new_page()
    try:
        page.goto(site['goto'], wait_until='domcontentloaded', timeout=45000)
        time.sleep(random.uniform(2.0, 4.0))  # дать редиректу сработать
        url = page.url
    finally:
        page.close()

    status = browser_login_check_verdict(url, site.get('logged_out', []), site.get('challenge', []))
    dated = [row['in_days'] for row in cookies if row['in_days'] is not None]
    soon = bool(dated) and min(dated) <= BROWSER_LOGIN_CHECK_SOON_DAYS
    note = '' if cookies else 'cookie входа в профиле не найдены'
    return {'site': name, 'status': status, 'url': url.split('?')[0], 'cookies': cookies,
            'soon': soon, 'note': note}


def _state_load() -> dict:
    try:
        with open(BROWSER_LOGIN_CHECK_STATE, encoding='utf-8') as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def _state_save(state: dict) -> None:
    os.makedirs(os.path.dirname(BROWSER_LOGIN_CHECK_STATE), exist_ok=True)
    with open(BROWSER_LOGIN_CHECK_STATE, 'w', encoding='utf-8') as handle:
        json.dump(state, handle)


def _main() -> int:
    parser = argparse.ArgumentParser(description='Проверка входа на сайтах в живом Chrome')
    parser.add_argument('sites', nargs='*', help='имена сайтов; пусто — все')
    parser.add_argument('--force', action='store_true', help='мимо замка частоты')
    parser.add_argument('--cdp', default=BROWSER_LOGIN_CHECK_CDP)
    parser.add_argument('--profile', help='каталог профиля Chrome: только сроки, без браузера')
    args = parser.parse_args()

    if args.profile:
        for row in browser_login_check_profile(os.path.expanduser(args.profile), args.sites or None):
            print(f"{row['site']:10} (по файлу профиля, жив ли вход — не знаем)")
            for cookie in row['cookies']:
                life = 'сессионная' if cookie['session_only'] else f"{cookie['in_days']} дн."
                print(f"           {cookie['name']:24} {life}")
            print('           ⚠ вход истекает в ближайшие дни' if row['soon'] else '', end='')
            print(f"           {row['note']}" if row['note'] else '')
        return 0

    bad = 0
    for row in browser_login_check(args.sites or None, force=args.force, cdp=args.cdp):
        mark = {'alive': 'ЖИВ', 'logged_out': 'ВЫШЕЛ', 'challenge': 'ПРОВЕРКА', 'skipped': '—'}
        print(f"{row['site']:10} {mark[row['status']]:9} {row['url']}")
        for cookie in row['cookies']:
            life = 'сессионная' if cookie['session_only'] else f"{cookie['in_days']} дн."
            print(f"           {cookie['name']:24} {life}")
        if row['soon']:
            print('           ⚠ вход истекает в ближайшие дни')
        if row['note']:
            print(f"           {row['note']}")
        bad += row['status'] in ('logged_out', 'challenge')
    return 1 if bad else 0


if __name__ == '__main__':
    raise SystemExit(_main())
