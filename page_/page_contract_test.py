"""Тесты `page_contract`: сверка литералов ключей роутера и JS — офлайн, на tmp-файлах.

Ни сети, ни проекта: роутер и страница — файлы, которые тест сам пишет в
`tmp_path`; проверяются регулярки ключей, позиции `файл:строка` и коды выхода CLI.
"""
import subprocess
import sys
from pathlib import Path

from page_.page_contract import page_contract

REPO = Path(__file__).resolve().parents[1]


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text, encoding='utf-8')
    return path


# ————— сверка ключей —————


def test_matching_keys_are_neither_nor_but_counted(tmp_path):
    """Ключ отдан и читается — в расхождение не попадает, но учтён в `both`."""
    router = _write(tmp_path, 'router.py',
                    "async def h(r):\n    return {'rows': rows, 'total': total}\n")
    js = _write(tmp_path, 'page.js',
                "const got = await api();\ntable(got['rows'], got['total']);\n")
    r = page_contract(router, js)
    assert r['both'] == 2 and r['only_server'] == {} and r['only_js'] == {}


def test_dead_server_key_listed_with_location(tmp_path):
    """Ключ отдаётся и никем не читается — мёртвый контракт с позицией `файл:строка`."""
    router = _write(tmp_path, 'router.py',
                    "async def h(r):\n    result = {'rows': rows}\n"
                    "    result['draft'] = d\n    return result\n")
    js = _write(tmp_path, 'page.js', "const got = await api();\ntable(got['rows']);\n")
    r = page_contract(router, js)
    assert r['only_server'] == {'draft': ['router.py:3']}
    assert r['only_js'] == {} and r['both'] == 1


def test_js_key_never_emitted_listed_with_location(tmp_path):
    """JS читает ключ, которого в ответе нет, — это `undefined` в разметке."""
    router = _write(tmp_path, 'router.py', "return {'rows': rows}\n")
    js = _write(tmp_path, 'page.js', "draw(got['rows'], got['items']);\n")
    r = page_contract(router, js)
    assert r['only_js'] == {'items': ['page.js:1']}
    assert r['only_server'] == {} and r['both'] == 1


def test_assignment_style_counts_as_emitted(tmp_path):
    """`result['rows'] = ...` кладёт ключ в ответ так же, как литерал словаря."""
    router = _write(tmp_path, 'router.py', "result = {}\nresult['rows'] = rows\n")
    js = _write(tmp_path, 'page.js', "table(got['rows']);\n")
    assert page_contract(router, js)['both'] == 1


def test_router_internal_read_is_not_a_response_key(tmp_path):
    """Чтение `row['from_db']` в роутере — не ключ ответа: мёртвым полем не станет."""
    router = _write(tmp_path, 'router.py', "name = row['from_db']\nreturn {}\n")
    js = _write(tmp_path, 'page.js', "const got = await api();\n")
    r = page_contract(router, js)
    assert r['only_server'] == {} and r['only_js'] == {} and r['both'] == 0


def test_double_quotes_and_cyrillic_keys_match(tmp_path):
    """Кавычки любые, ключи по-русски — литералы узнаются с обеих сторон."""
    router = _write(tmp_path, 'router.py', 'return {"ключ": 1, \'ok\': 0}\n')
    js = _write(tmp_path, 'page.js', 'if (got["ключ"] && got[\'ok\']) draw();\n')
    r = page_contract(router, js)
    assert r['both'] == 2 and r['only_server'] == {} and r['only_js'] == {}


def test_several_files_merge_and_keep_their_names(tmp_path):
    """Список файлов: ключи сводятся, позиция называет файл каждого ключа."""
    first = _write(tmp_path, 'a_router.py', "return {'alpha': 1}\n")
    second = _write(tmp_path, 'b_router.py', "return {'beta': 2}\n")
    js = _write(tmp_path, 'page.js', "use(got['alpha']);\n")
    r = page_contract([first, second], js)
    assert r['only_server'] == {'beta': ['b_router.py:1']}
    assert r['both'] == 1


# ————— CLI —————


def test_cli_exit_code_counts_the_gap(tmp_path):
    """CLI: чистый контракт — 0; одно расхождение — код возврата 1, счёт в выводе."""
    good_js = _write(tmp_path, 'good.js', "use(got['rows']);\n")
    router = _write(tmp_path, 'router.py', "return {'rows': rows}\n")
    ok = subprocess.run([sys.executable, '-m', 'page_.page_contract',
                         '--router', str(router), '--js', str(good_js)],
                        cwd=REPO, capture_output=True, text=True, timeout=30)
    assert ok.returncode == 0 and 'совпало ключей: 1' in ok.stdout

    dead_router = _write(tmp_path, 'dead.py', "return {'ghost': 1}\n")
    quiet_js = _write(tmp_path, 'quiet.js', "const got = await api();\n")
    bad = subprocess.run([sys.executable, '-m', 'page_.page_contract',
                          '--router', str(dead_router), '--js', str(quiet_js)],
                         cwd=REPO, capture_output=True, text=True, timeout=30)
    assert bad.returncode == 1 and 'расшлось: 1' in bad.stdout
