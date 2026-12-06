"""Тесты `page_wire_check`: три места страницы (точка, шаблон, навигация) на tmp-проекте.

Настоящего проекта тест не трогает: роутеры, шаблоны и навигация — файлы,
которые тест сам пишет в `tmp_path`; проверяется разбор декораторов и поиск дыр.
"""
import subprocess
import sys
from pathlib import Path

import pytest

from page_.page_wire import page_wire_check

REPO = Path(__file__).resolve().parents[1]


def _project(tmp_path, routers_text, templates, nav_text, routers_name='main.py'):
    """Мини-проект: один файл роутеров, каталог шаблонов, файл навигации."""
    routers = tmp_path / 'routers'
    routers.mkdir()
    (routers / routers_name).write_text(routers_text, encoding='utf-8')
    templates_dir = tmp_path / 'templates'
    for name in templates:
        target = templates_dir / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text('<html></html>', encoding='utf-8')
    nav = tmp_path / 'nav.html'
    nav.write_text(nav_text, encoding='utf-8')
    return routers, templates_dir, nav


ROUTER = """
from fastapi import APIRouter
router = APIRouter()

@router.get('/users')
async def users(request):
    return _page(request, 'admin/users.html')

@router.post('/orders/export')
async def export(request):
    return _page(request, 'admin/export.html')

@router.get('/health')
async def health():
    return {'ok': True}
"""


def test_all_three_places_present_is_a_clean_page(tmp_path):
    """Точка, шаблон и подсветка в навигации — страница помечена целой."""
    routers, tpl, nav = _project(
        tmp_path, ROUTER, ['admin/users.html', 'admin/export.html'],
        "<a href='/users'>users</a><a href='/orders/export'>export</a>")
    rows = {r['url']: r for r in page_wire_check(routers, tpl, nav)}
    assert rows['/users'] == {'url': '/users', 'template': 'admin/users.html',
                              'file': True, 'nav': True}


def test_missing_template_file_is_a_hole(tmp_path):
    """Роутер ссылается на шаблона, которого нет на диске, — `file` ложь."""
    routers, tpl, nav = _project(
        tmp_path, ROUTER, ['admin/users.html'],
        "<a href='/users'>u</a><a href='/orders/export'>e</a>")
    rows = {r['url']: r for r in page_wire_check(routers, tpl, nav)}
    assert rows['/orders/export']['file'] is False
    assert rows['/users']['file'] is True


def test_url_absent_from_navigation_is_a_hole(tmp_path):
    """Страница едет, но в навигации её нет — раздел не подсвечивается."""
    routers, tpl, nav = _project(
        tmp_path, ROUTER, ['admin/users.html', 'admin/export.html'],
        "<a href='/users'>users</a>")
    rows = {r['url']: r for r in page_wire_check(routers, tpl, nav)}
    assert rows['/orders/export']['nav'] is False
    assert rows['/users']['nav'] is True


def test_navigation_double_quotes_recognised(tmp_path):
    """Навигация в двойных кавычках читается так же, как в одинарных."""
    routers, tpl, nav = _project(
        tmp_path, ROUTER, ['admin/users.html', 'admin/export.html'],
        '<a href="/users">u</a><a href="/orders/export">e</a>')
    assert all(r['nav'] for r in page_wire_check(routers, tpl, nav))


def test_route_without_template_literal_gets_no_row(tmp_path):
    """`/health` отдаёт JSON, литерала шаблона нет — строки о нём в ответе нет."""
    routers, tpl, nav = _project(tmp_path, ROUTER, [], '')
    urls = {r['url'] for r in page_wire_check(routers, tpl, nav)}
    assert '/health' not in urls
    assert urls == {'/users', '/orders/export'}


def test_long_docstring_route_still_matched(tmp_path):
    """Регресс на окно в 600 знаков: точка с подробным докстрингом не выпадает."""
    text = ("@router.get('/wide')\nasync def wide(request):\n"
            "    \"\"\"Решение. " + 'x' * 3000 + "\"\"\"\n"
            "    return _page(request, 'wide.html')\n")
    routers, tpl, nav = _project(tmp_path, text, ['wide.html'], "'/wide'")
    [row] = page_wire_check(routers, tpl, nav)
    assert row == {'url': '/wide', 'template': 'wide.html', 'file': True, 'nav': True}


def test_template_is_not_leaked_across_decorators(tmp_path):
    """Граница совпадения — следующий декоратор: литерал ниже не берётся из чужой точки."""
    text = ("@router.get('/no-template')\nasync def a(r):\n    return ok()\n"
            "@router.get('/b')\nasync def b(r):\n    return page('b.html')\n")
    routers, tpl, nav = _project(tmp_path, text, ['b.html'], '')
    rows = page_wire_check(routers, tpl, nav)
    assert [r['url'] for r in rows] == ['/b']


def test_routers_accept_dir_file_or_list(tmp_path):
    """Роутеры задаются каталогом, файлом или списком — набор точек один."""
    text_b = "@router.get('/b')\nasync def b(r):\n    return page('b.html')\n"
    routers, tpl, nav = _project(tmp_path, ROUTER, ['admin/users.html',
                                                    'admin/export.html'], '')
    (routers / 'other.py').write_text(text_b, encoding='utf-8')
    from_dir = {r['url'] for r in page_wire_check(routers, tpl, nav)}
    from_list = {r['url'] for r in page_wire_check([routers / 'main.py',
                                                    routers / 'other.py'], tpl, nav)}
    from_file = {r['url'] for r in page_wire_check(routers / 'other.py', tpl, nav)}
    assert from_dir == from_list == {'/users', '/orders/export', '/b'}
    assert from_file == {'/b'}


@pytest.mark.xfail(strict=True, reason='BUG: после последнего декоратора _ROUTE сканирует '
                                       'до конца файла и берёт модульный литерал '
                                       '"FALLBACK = \'...html\'" шаблоном последней точки')
def test_module_level_literal_after_last_route_is_not_paired(tmp_path):
    """Модульный литерал `.html` после последнего декоратора — не шаблон его точки."""
    text = ("@router.get('/page')\nasync def page(r):\n    return _render(r)\n\n"
            "FALLBACK = 'admin/fallback.html'\n")
    routers, tpl, nav = _project(tmp_path, text, ['admin/fallback.html'], '')
    rows = page_wire_check(routers, tpl, nav)
    assert rows == [], f'литерал вне тела точки не должен рождать страницу: {rows}'


def test_cli_marks_holes(tmp_path):
    """CLI проекта: целая страница с ✓, без шаблона — ✗ и «НЕТ» в строке."""
    routers, tpl, nav = _project(
        tmp_path, ROUTER, ['admin/users.html'],
        "<a href='/users'>u</a><a href='/orders/export'>e</a>")
    proc = subprocess.run([sys.executable, '-m', 'page_.page_wire',
                           str(routers), '--templates', str(tpl), '--nav', str(nav)],
                          cwd=REPO, capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0
    users_line = [ln for ln in proc.stdout.splitlines() if '/users' in ln][0]
    export_line = [ln for ln in proc.stdout.splitlines() if '/orders/export' in ln][0]
    assert users_line.startswith('✓') and export_line.startswith('✗')
    assert 'шаблон=НЕТ' in export_line
