"""Тесты поиска пропусков в mocha/wdio: категории, вложенность, обоснования, условия."""
import json
import textwrap

from pathlib import Path

from js_.js_test_skip import js_test_skip_format, js_test_skip_lint, js_test_skip_scan_text


def test_explicit_skip_reported_with_nesting_and_title(tmp_path):
    """Явный `.skip` найден с адресом, именем теста и путём вложенности по дереву сюит."""
    found = _scan('''
        describe('Bin management', function () {
          describe('CRUD', function () {
            it.skip('Create a bin', async function () {
              expect(1).to.equal(1);
            });
          });
        });
    ''')

    assert [(one.line, one.kind, one.category) for one in found] == \
        [(3, 'it.skip', 'skip')]
    assert found[0].title == 'Create a bin'
    assert found[0].scope == 'describe "Bin management" › describe "CRUD"'


def test_skip_idioms_are_all_seen(tmp_path):
    """Все идиомы выключения теста: `.skip`, скобочная форма, `x`-алиасы, `this.skip`, `pending`."""
    found = _scan('''
        describe.skip('Suite one', function () {
            xit('legacy alias', function () {});
        });
        describe['skip']('Suite two', function () {});
        xdescribe('Legacy suite', function () {
            it('hooked', function () {
                this.skip();
                pending();
            });
        });
    ''')

    assert [one.kind for one in found] == \
        ['describe.skip', 'xit', "describe.skip", 'xdescribe', 'this.skip', 'pending']


def test_only_is_a_different_action(tmp_path):
    """Забытая изоляция — отдельная категория, а не пропуск: `.only`, `fit`, `fdescribe`."""
    found = _scan('''
        describe('A', function () {
            it.only('solo', function () {});
            fit('solo too', function () {});
        });
        fdescribe('solo suite', function () {});
    ''')

    assert [(one.kind, one.category, one.action) for one in found] == \
        [('it.only', 'only', 'only'), ('fit', 'only', 'only'), ('fdescribe', 'only', 'only')]


def test_note_tag_above_or_behind_counts(tmp_path):
    """Обоснование тегом — строкой выше или в хвосте той же строки; без тега — не обоснование."""
    found = _scan('''
        describe('A', function () {
            // @note API-123: эндпоинт лежит
            it.skip('above', function () {});
            it.skip('behind', function () {});   // @note см. API-123
            // просто комментарий, тега нет
            it.skip('untagged', function () {});
        });
    ''')

    assert [one.noted for one in found] == [True, True, False]
    assert found[2].comment != '' and found[2].note == ''


def test_note_tag_is_configurable(tmp_path):
    """Тег настраивается, а `require_tag=False` считает обоснованием любой комментарий рядом."""
    text = '''
        describe('A', function () {
            // @todo дождаться релиза
            it.skip('tagged other way', function () {});
            // обычная заметка
            it.skip('no tag', function () {});
        });
    '''

    assert [one.noted for one in _scan(text, note_tags=('@todo',))] == [True, False]
    assert [one.noted for one in _scan(text, note_tags=(), require_tag=False)] == [True, True]


def test_conditional_skips_are_their_own_category():
    """Выключено условием — категория `conditional`: тернарник по дню недели, `&&` с окружением, `if`-блок."""
    found = _scan('''
        const session = agent();
        (isItSaturday ? describe : describe.skip)('Check Bin management', function () {
            it('login', function () {});
        });
        describe('Env gated', function () {
            before(function () {
                config.env === constants.ENV.prod && this.skip();
            });
            it('date gated', function () {
                if (new Date().getDay() === 0) {
                    this.skip();
                }
            });
        });
    ''')

    assert [(one.kind, one.category) for one in found] == \
        [('describe.skip', 'conditional'), ('this.skip', 'conditional'),
         ('this.skip', 'conditional')]
    assert found[0].by == 'date' and 'isItSaturday' in found[0].gate
    assert found[1].by == 'env'
    assert found[2].by == 'date'
    assert found[0].title == 'Check Bin management'
    assert found[2].scope.startswith('describe "Env gated"')


def test_strings_and_comments_hide_nothing_but_do_hide_themselves():
    """`.skip` в строке, в комментарии и в регулярке находкой не становится; кавычки и `//` разобраны."""
    found = _scan('''
        describe('A', function () {
            const label = 'it.skip оставлен до фикса';
            const re = /it\\.skip/;
            // it.skip('мёртвый', function () {});
            /* it.skip('и этот', function () {}); */
            it('живой', function () { expect(label).to.match(re); });
        });
    ''')

    assert found == []


def test_lint_counts_and_violations(tmp_path):
    """`lint` даёт числа по категориям и список нарушений с указанием правила."""
    _spec(tmp_path, 'a.spec.js', '''
        describe('A', function () {
            it.skip('no note', function () {});
            // @note ждём API
            it.skip('noted', function () {});
            it.only('forgotten', function () {});
        });
    ''')
    report = js_test_skip_lint(tmp_path)

    assert report['counts']['skip'] == 2 and report['counts']['noted'] == 1
    assert report['counts']['missing_note'] == 1 and report['counts']['only'] == 1
    assert report['counts']['files'] == 1
    assert [one['why'] for one in report['violations']] == ['missing_note', 'only']


def test_which_rules_fail_is_configurable(tmp_path):
    """Набор правил, нарушающих выход, настраивается: `conditional` молчит по умолчанию."""
    _spec(tmp_path, 'gated.spec.js', '''
        (isItSaturday ? describe : describe.skip)('Gated', function () {
            it('a', function () {});
        });
    ''')

    assert js_test_skip_lint(tmp_path)['violations'] == []
    assert [one['why'] for one in js_test_skip_lint(tmp_path, fail_on=('conditional',))
            ['violations']] == ['conditional']
    assert js_test_skip_lint(tmp_path, fail_on=('skip',))['violations'][0]['why'] == 'skip'


def test_service_and_copy_folders_are_not_scanned(tmp_path):
    """Копии дерева внутри репозитория и служебные каталоги не удваивают числа."""
    _spec(tmp_path / 'specs', 'a.spec.js', "describe.skip('A', function () {});")
    _spec(tmp_path / '.claude' / 'worktrees' / 'copy', 'a.spec.js',
          "describe.skip('A', function () {});")
    _spec(tmp_path / 'node_modules' / 'pkg', 'a.spec.js', "describe.skip('A', function () {});")

    assert len(js_test_skip_lint(tmp_path)['findings']) == 1


def test_single_file_and_json_shape(tmp_path):
    """Один файл на входе работает, а отчёт сериализуется в JSON без лишних рук."""
    spec = _spec(tmp_path, 'one.spec.js', "it(`C741217 ${'deposit'}`, function () {});\n"
                                          "it.skip('C741062 deposit', function () {});")

    report = js_test_skip_lint(spec)
    assert report['counts']['findings'] == 1
    assert report['findings'][0]['title'] == 'C741062 deposit'
    assert 'category' in json.loads(json.dumps(report))['findings'][0]


def test_format_digest_is_readable_and_names_what_is_missing(tmp_path):
    """Сводка: числа по категориям, адрес находки и чем она не покрыта."""
    _spec(tmp_path, 'a.spec.js', "describe('A', function () {\n"
                                "    it.skip('B', function () {});\n});")
    digest = js_test_skip_format(js_test_skip_lint(tmp_path))

    assert 'skip:         1' in digest and 'без 1' in digest
    assert 'нарушений:    1' in digest
    assert 'a.spec.js' in digest and '"B"' in digest and 'без обоснования' in digest


def test_clean_tree_reports_nothing(tmp_path):
    """Чистое дерево: находок нет, сводка это говорит прямо, нарушений нет."""
    _spec(tmp_path, 'ok.spec.js', "describe('A', function () {\n"
                                 "    it('B', function () { expect(1).to.equal(1); });\n});")
    report = js_test_skip_lint(tmp_path)

    assert report['findings'] == [] and report['violations'] == []
    assert 'Пропусков не нашлось.' in js_test_skip_format(report)


# ── детали реализации ──

def _scan(text, **kwargs):
    """Находки по тексту spec'а: текст приходит как есть, отступ снимается."""
    return js_test_skip_scan_text(textwrap.dedent(text).lstrip('\n'), path='a.spec.js',
                                  **kwargs)


def _spec(where, name, body):
    """Spec-файл на диске; каталоги создаются по пути."""
    (where).mkdir(parents=True, exist_ok=True)
    path = Path(where) / name
    path.write_text(textwrap.dedent(body), encoding='utf-8')
    return path
