"""Тесты оболочки страницы `web_drive_page`: вход, разметка, старт — офлайн.

`web_drive_eval` перехвачен на входе: смотрим, что за JS-скрипт и с какого
стартового URL собрался прогон. Учётка из `.env` подменена — настоящие файлы
окружения не читаются.
"""
import json

from web_ import web_drive_page


def _capture(monkeypatch, creds=None):
    """Ловит аргументы web_drive_eval; config_get отдаёт тестовую учётку."""
    calls = []
    monkeypatch.setattr(web_drive_page, 'web_drive_eval',
                        lambda src, script, **kw: calls.append((src, script, kw)))
    env = creds or {'ADMIN_USERNAME': 'admin', 'ADMIN_PASSWORD': 's3cret'}
    monkeypatch.setattr(web_drive_page, 'config_get',
                        lambda key, default='': env.get(key, default))
    return calls


def test_login_credentials_read_at_call_time(monkeypatch):
    """Пароль берётся из config в момент вызова и попадает в тело входа JSON."""
    calls = _capture(monkeypatch)
    web_drive_page.web_drive_page('https://panel.example.com/admin', 'return 1')
    src, script, kw = calls[0]
    assert '"username": "admin"' in script and '"password": "s3cret"' in script
    assert script.count('method: \'POST\'') == 1


def test_start_page_is_login_endpoint_under_account(monkeypatch):
    """Браузер сажают на ручку входа, а не на целевую: редирект без сессии — ловушка."""
    calls = _capture(monkeypatch)
    web_drive_page.web_drive_page('https://panel.example.com/admin/users?q=1', 'return 1')
    src, script, kw = calls[0]
    assert src == 'https://panel.example.com/auth/login'
    assert script.count(json.dumps('https://panel.example.com/admin/users?q=1',
                                   ensure_ascii=False)) == 1
    assert kw['size'] == (1080, 2400)


def test_login_false_skips_auth_and_starts_on_target(monkeypatch):
    """Страница без входа (login=False): никакого POST, стартовая — сама цель."""
    calls = _capture(monkeypatch)
    web_drive_page.web_drive_page('https://pub.example/page', 'return 1', login=False)
    src, script, kw = calls[0]
    assert src == 'https://pub.example/page'
    assert 'method: \'POST\'' not in script


def test_explicit_login_dict_overrides_env(monkeypatch):
    """Переданная учётка живёт своей: env не опрашивается, url входа — из словаря."""
    calls = _capture(monkeypatch, creds={})
    web_drive_page.web_drive_page(
        'https://panel.example.com/admin', 'return 1',
        login={'username': 'u2', 'password': 'p2', 'url': '/login'})
    src, script, kw = calls[0]
    assert '"username": "u2"' in script and '"url": "/login"' not in script
    assert "'/login'" in script or '"/login"' in script  # адрес входа в fetch
    assert src == 'https://panel.example.com/auth/login'  # старт — по login_url


def test_explicit_init_skips_autodetect_scan(monkeypatch):
    """init задан — модуль и аргумент прописаны, автопоиск по разметке отсутствует."""
    calls = _capture(monkeypatch)
    web_drive_page.web_drive_page(
        'https://panel.example/admin', 'return 1',
        init={'file': '/static/js/page.js', 'name': 'initPage', 'argument': 7})
    src, script, kw = calls[0]
    assert 'const src = "/static/js/page.js", nm = "initPage", ia = 7;' in script
    assert 'matchAll' not in script


def test_init_without_argument_is_undefined(monkeypatch):
    """Аргумент не передан — init вызывается с undefined, не с null и не с ''.  """
    calls = _capture(monkeypatch)
    web_drive_page.web_drive_page(
        'https://panel.example/admin', 'return 1',
        init={'file': '/a.js', 'name': 'boot'})
    assert 'ia = undefined;' in calls[0][1]


def test_autodetect_scan_used_when_init_absent(monkeypatch):
    """Без init в скрипте живёт запасной автопоиск (regex по import-ам страницы)."""
    calls = _capture(monkeypatch)
    web_drive_page.web_drive_page('https://panel.example/admin', 'return 1')
    assert 'import\\s*\\{([^}]+)' in calls[0][1]


def test_user_script_is_appended_after_boot(monkeypatch):
    """Тело скрипта едет дословно после оболочки: последний кусок — оно."""
    calls = _capture(monkeypatch)
    body = 'return document.title;'
    web_drive_page.web_drive_page('https://panel.example/admin', body)
    assert calls[0][1].endswith(body)
