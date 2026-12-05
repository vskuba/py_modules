"""Тесты `html_scan`: сверка JS↔CSS и глобалей — офлайн, всё на tmp_path.

Обе функции читают файлы и сопоставляют их регулярками; живая система не нужна.
Файлы-подделки пишутся в tmp_path: шаблоны, скрипты, каталоги раздачи статики.
Дымовой CLI — один: `--help` не падает (`%%` в help), вывод и код возврата.
"""
import subprocess
import sys
from pathlib import Path

from html_.html_scan import html_scan_globals, html_scan_pairs

REPO = Path(__file__).resolve().parents[1]


# ————— html_scan_pairs: классы и id —————

def _write(path: Path, text: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return str(path)


def test_pairs_flags_js_class_without_css(tmp_path):
    """Класс из JS, не описанный ни в CSS, ни в разметке, — находка; знакомый — нет."""
    tpl = _write(tmp_path / 'page.html',
                 '<style>.card{color:red}</style><div class="row">hi</div>')
    js = _write(tmp_path / 'app.js',
                "el.classList.toggle('panel-open');"
                "el.classList.toggle('card'); el.classList.toggle('row');")
    assert html_scan_pairs([tpl], [js]) == {
        'js_unstyled': ['panel-open'],   # 'card' знает CSS, 'row' — разметка
        'css_unused': [], 'ids_missing': []}


def test_pairs_css_unused_lists_silent_selectors(tmp_path):
    """Селектор CSS, о котором не знают ни JS, ни разметка, — мёртвый груз."""
    tpl = _write(tmp_path / 'page.html',
                 '<style>.ghost,.old .stale{color:blue}.used{}</style>'
                 '<div class="used"></div>')
    res = html_scan_pairs([tpl])
    assert res['css_unused'] == ['ghost', 'old', 'stale'] and not res['js_unstyled']


def test_pairs_selectors_of_complex_rule_are_all_seen(tmp_path):
    """Перечислитель и потомки в одном селекторе — все классы засчитаны CSS'у."""
    tpl = _write(tmp_path / 'page.html',
                 '<style>.a, .b > .c { color:red }\n.d .e{}</style>'
                 '<div class="b c"></div><div class="d"><span class="e"></span></div>'
                 "<script>el.classList.toggle('a');</script>")
    res = html_scan_pairs([tpl])
    assert not res['css_unused'] and not res['js_unstyled']


def test_pairs_conditional_class_in_expression_not_extracted(tmp_path):
    """`${...}`-выражения вырезаются: условный класс не считается — честный недобор."""
    js = _write(tmp_path / 'app.js',
                "el.className = 'card ' + (x ? 'done' : '');"
                "el.classList.add(`row ${ok ? 'shown' : ''}`);")
    res = html_scan_pairs([], [js])
    assert res['js_unstyled'] == ['card']      # 'done'/'shown' — из выражений
    # «shown» не стало токеном и «`»-обрывки не считаются классами
    assert all('?' not in c and '$' not in c and '`' not in c
               for c in res['js_unstyled'])


def test_pairs_inline_script_counts_when_no_js_paths(tmp_path):
    """Без js_paths считаются инлайн-скрипты шаблона; теги — любой регистр."""
    tpl = _write(tmp_path / 'page.html',
                 '<STYLE>.x{}</STYLE><SCRIPT>el.classList.add("y");'
                 "el.className = 'x z';</SCRIPT>")
    res = html_scan_pairs([tpl])
    assert res['js_unstyled'] == ['y', 'z'] and not res['css_unused']


def test_pairs_several_files_union(tmp_path):
    """Несколько шаблонов и скриптов — множества складываются."""
    a = _write(tmp_path / 'a.html', '<style>.keep{}</style>')
    b = _write(tmp_path / 'b.html', '<div id="one"></div>')
    js1 = _write(tmp_path / 'one.js', "el.classList.add(['m', 'n']);")
    js2 = _write(tmp_path / 'two.js', "document.getElementById('two');"
                                      "document.querySelectorAll('#one');")
    res = html_scan_pairs([a, b], [js1, js2])
    assert res['js_unstyled'] == ['m', 'n'] and res['ids_missing'] == ['two']


def test_pairs_clean_page_is_empty_everywhere(tmp_path):
    """Страница, где JS, CSS и разметка согласованы, — три пустых списка."""
    tpl = _write(tmp_path / 'page.html',
                 '<style>.tab.on{}</style><div id="box" class="tab"></div>'
                 "<script>document.getElementById('box').classList.toggle('on');"
                 "</script>")
    assert html_scan_pairs([tpl]) == {'js_unstyled': [], 'css_unused': [],
                                      'ids_missing': []}


# ————— html_scan_globals: зовём то, что не подключили —————

def _static(root: Path, name: str, text: str) -> str:
    return _write(root / name, text)


def test_globals_flags_call_from_not_loaded_file(tmp_path):
    """Страница зовёт loadTz, а tz.js (её объявляет) не подключает — находка."""
    root = tmp_path / 'static'
    _static(root, 'tz.js', 'function loadTz() { return 1; }')
    page = _write(tmp_path / 'page.html',
                  '<script>loadTz();</script>')
    res = html_scan_globals([page], [root])
    assert res['unresolved'] == []
    assert [one['name'] for one in res['missing']] == ['loadTz']
    assert res['missing'][0]['gives'] == 'tz.js'


def test_globals_clean_when_provider_loaded(tmp_path):
    """Тот же файл подключён строкой src — находки нет."""
    root = tmp_path / 'static'
    _static(root, 'tz.js', 'window.loadTz = function () {};')
    page = _write(tmp_path / 'page.html',
                  '<script src="/static/tz.js"></script><script>loadTz();</script>')
    assert html_scan_globals([page], [root]) == {'missing': [], 'unresolved': []}


def test_globals_shadow_root_wins_for_supplier(tmp_path):
    """Одно имя объявляют файлы из двух каталогов — лечит файл первого каталога."""
    own, common = tmp_path / 'own', tmp_path / 'common'
    _static(own, 'tz.js', 'function loadTz() {}')          # свой, перекрывает
    _static(common, 'tz_extra.js', 'function loadTz() {}')
    page = _write(tmp_path / 'page.html', '<script>loadTz();</script>')
    res = html_scan_globals([page], [own, common])
    assert res['missing'][0]['gives'] == 'tz.js'


def test_globals_es_module_top_level_function_is_not_global(tmp_path):
    """У ES-модуля верхняя функция наружу не торчит — звать её глобалью нельзя."""
    root = tmp_path / 'static'
    _static(root, 'journal.js', 'function load() { return 1; }\nexport { load };')
    page = _write(tmp_path / 'page.html',
                  '<script>if (1) { function load() {} } load();</script>')
    assert html_scan_globals([page], [root])['missing'] == []


def test_globals_window_assignment_counts_even_in_module(tmp_path):
    """`window.X =` — глобаль и у модуля; её отсутствие в подключении — находка."""
    root = tmp_path / 'static'
    _static(root, 'lib.js', "import './other.js';\nwindow.helperA = () => {};")
    page = _write(tmp_path / 'page.html', '<script>helperA();</script>')
    res = html_scan_globals([page], [root])
    assert res['missing'][0]['gives'] == 'lib.js'


def test_globals_own_definition_is_not_a_find(tmp_path):
    """Глобаль, объявленная на самой странице (вложенно), — не «забытое подключение»."""
    root = tmp_path / 'static'
    _static(root, 'tz.js', 'function loadTz() {}')
    page = _write(tmp_path / 'page.html',
                  '<script>\nif (ready) {\n  async function loadTz() {}\n}\n'
                  'loadTz();</script>')
    assert html_scan_globals([page], [root])['missing'] == []


def test_globals_unknown_name_stays_quiet(tmp_path):
    """Имя, которого не даёт ни один файл, — браузерный API; шуметь нельзя."""
    page = _write(tmp_path / 'page.html', '<script>alert(1); setTimeout(f, 9);</script>')
    assert html_scan_globals([page], [tmp_path / 'nothing']) == \
        {'missing': [], 'unresolved': []}


def test_globals_missing_file_is_unresolved_cdn_is_quiet(tmp_path):
    """Свой src без файла — unresolved; чужой (CDN) — молчание."""
    root = tmp_path / 'static'
    page = _write(tmp_path / 'page.html',
                  '<script src="/static/js/gone.js?v=2"></script>'
                  '<script src="https://cdn.example/x.js"></script>'
                  '<script src="{{ base_url }}/app.js"></script>')
    res = html_scan_globals([page], [root])
    assert res['unresolved'] == ['/static/js/gone.js?v=2', '{{ base_url }}/app.js']
    assert res['missing'] == []


def test_globals_src_with_query_and_helper_resolves(tmp_path):
    """Версия `?v=` и шаблонные помощники `static_url`/`url_for` — путь находится."""
    root = tmp_path / 'static'
    _static(root, 'js/app.js', 'window.bootApp = function () {};')
    page = _write(tmp_path / 'page.html',
                  '<script src="/static/js/app.js?v=3"></script>'
                  "<script src=\"{{ url_for('static', filename='js/app.js') }}\">"
                  '</script><script src="{{ static_url(\'js/app.js\') }}"></script>'
                  '<script>bootApp();</script>')
    assert html_scan_globals([page], [root]) == {'missing': [], 'unresolved': []}


def test_globals_import_graph_is_followed(tmp_path):
    """Глобаль из модуля, подтянутого import'ом подключённого файла, — не находка;
    круг в графе импортов завершается."""
    root = tmp_path / 'static'
    _static(root, 'app.js', "import '/static/tz.js';\nimport '/static/cycle.js';")
    _static(root, 'tz.js', 'function loadTz() {}')
    _static(root, 'cycle.js', "import '/static/app.js';")   # круг
    page = _write(tmp_path / 'page.html',
                  '<script src="/static/app.js"></script><script>loadTz();</script>')
    assert html_scan_globals([page], [root])['missing'] == []


def test_globals_extends_parent_loads_provider(tmp_path):
    """Родитель по {% extends %} подключает файл — страница законно молчит;
    без каталогов шаблонов та же страница ошибочно кричит."""
    root = tmp_path / 'static'
    _static(root, 'tz.js', 'function loadTz() {}')
    tpls = tmp_path / 'templates'
    _write(tpls / 'base.html', '<script src="/static/tz.js"></script>')
    page = _write(tpls / 'page.html',
                  '{% extends "base.html" %}<script>loadTz();</script>')
    assert html_scan_globals([page], [root], templates=[tpls])['missing'] == []
    assert html_scan_globals([page], [root])['missing'][0]['gives'] == 'tz.js'


def test_globals_extends_cycle_terminates(tmp_path):
    """Взаимные extends — не бесконечная рекурсия."""
    tpls = tmp_path / 'templates'
    a = _write(tpls / 'a.html', '{% extends "b.html" %}')
    _write(tpls / 'b.html', '{% extends "a.html" %}')
    res = html_scan_globals([a], [tmp_path / 'nothing'], templates=[tpls])
    assert res == {'missing': [], 'unresolved': []}


def test_globals_several_pages_sorted(tmp_path):
    """Находки по нескольким страницам — отсортированы по странице и имени."""
    root = tmp_path / 'static'
    _static(root, 'z.js', 'function zed() {}\nwindow.alpha = () => {};')
    p1 = _write(tmp_path / 'z_page.html', '<script>alpha(); zed();</script>')
    p2 = _write(tmp_path / 'a_page.html', '<script>zed();</script>')
    res = html_scan_globals([p1, p2], [root])
    assert [(one['page'], one['name']) for one in res['missing']] == \
        [(str(p2), 'zed'), (str(p1), 'alpha'), (str(p1), 'zed')]


# ————— CLI —————

def _cli(*args):
    return subprocess.run([sys.executable, '-m', 'html_.html_scan', *args],
                          cwd=REPO, capture_output=True, text=True,
                          encoding='utf-8', timeout=30)


def test_cli_help_survives_percent_in_usage():
    """`%%` в help: argparse гоняет текст через %-форматирование, живой % ронял --help."""
    proc = _cli('--help')
    assert proc.returncode == 0 and '--globals' in proc.stdout


def test_cli_globals_exit_code_counts_finds(tmp_path):
    """--globals: каждая находка — строка, код возврата = их число."""
    root = tmp_path / 'static'
    _static(root, 'tz.js', 'function loadTz() {}')
    page = _write(tmp_path / 'page.html',
                  '<script src="/static/gone.js"></script><script>loadTz();</script>')
    proc = _cli(str(page), '--globals', str(root))
    assert proc.returncode == 2
    assert 'зовёт loadTz(), но не подключает tz.js' in proc.stdout
    assert '/static/gone.js' in proc.stdout


def test_cli_pairs_prints_three_lists(tmp_path):
    """Без --globals — три строки с числами: мёртвый CSS и класс JS — на месте."""
    tpl = _write(tmp_path / 'page.html',
                 '<style>.a{}</style><script>el.classList.add("b");</script>')
    proc = _cli(str(tpl))
    assert proc.returncode == 0
    assert 'js_unstyled (1): b' in proc.stdout
    assert 'css_unused (1): a' in proc.stdout and 'ids_missing (0): —' in proc.stdout
