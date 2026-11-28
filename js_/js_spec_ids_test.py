"""Тесты карты id: уровни, кириллица, дубли, пустые спеки, сверка, переносимость параметров."""
import json

from js_.js_spec_ids import (CaseMap, js_spec_ids_compare, js_spec_ids_expected_read,
                             js_spec_ids_files, js_spec_ids_map, js_spec_ids_titles)

CYR = '\u0421'  # кириллическая С, U+0421


def test_titles_levels_and_chain(tmp_path):
    _spec(tmp_path, 'a.spec.js', """
describe('C1000 Suite', function () {
  context('inner', function () {
    it('C1001 does the thing', async function () {
      const x = 1; // it('fake') stays a comment
      const s = "describe('C9999'";
    });
  });
});
""")
    titles = js_spec_ids_titles((tmp_path / 'specs' / 'a.spec.js').read_text(encoding='utf-8'))
    by_title = {t['title']: t for t in titles}
    assert by_title['C1000 Suite']['level'] == 'describe'
    assert by_title['inner']['level'] == 'describe'
    assert by_title['C1001 does the thing']['level'] == 'it'
    assert by_title['C1001 does the thing']['chain'] == ['C1000 Suite', 'inner']
    # id из комментария и из строки-тела в карту не попадает
    m = js_spec_ids_map(tmp_path / 'specs')
    assert {e.case_id for e in m.entries} == {'C1000', 'C1001'}


def test_cyrillic_lookalike_detected_and_normalized(tmp_path):
    _spec(tmp_path, 'a.spec.js', f"describe('{CYR}1411 Check', function () {{ }});\n")
    m = js_spec_ids_map(tmp_path / 'specs')
    e = m.entries[0]
    assert e.case_id == 'C1411' and e.cyrillic and e.raw_id == f'{CYR}1411'
    assert m.cyrillic == [e]
    mixed = f"C1880, {CYR}4994 Change"
    _spec(tmp_path, 'b.spec.js', f"describe('{mixed}', function () {{ }});\n")
    m2 = js_spec_ids_map(tmp_path / 'specs')
    b = [e for e in m2.entries if e.file.endswith('b.spec.js')]
    assert [e.case_id for e in b] == ['C1880', 'C4994']
    assert [e.cyrillic for e in b] == [False, True]


def test_duplicate_ids_across_files(tmp_path):
    _spec(tmp_path, 'admin.spec.js', f"describe('{CYR}1411 Admin', function () {{ }});\n")
    _spec(tmp_path, 'viewer.spec.js', f"describe('{CYR}1411 Viewer', function () {{ }});\n")
    m = js_spec_ids_map(tmp_path / 'specs', expected_level='any')
    assert set(m.duplicates) == {'C1411'}
    assert len(m.duplicates['C1411']) == 2


def test_level_policy_reports_describe_only_ids(tmp_path):
    _spec(tmp_path, 'a.spec.js', """
describe('C2000 Suite', function () {
  it('plain title', async function () { });
});
""")
    m = js_spec_ids_map(tmp_path / 'specs', expected_level='it')
    assert m.level_mismatches == {'C2000': ['describe']}
    assert js_spec_ids_map(tmp_path / 'specs', expected_level='describe').level_mismatches == {}
    assert js_spec_ids_map(tmp_path / 'specs', expected_level='any').level_mismatches == {}


def test_specs_without_any_id(tmp_path):
    _spec(tmp_path, 'a.spec.js', "describe('no id here', function () { it('x', f); });\n")
    _spec(tmp_path, 'b.spec.js', "it('C1 x', f);\n")
    m = js_spec_ids_map(tmp_path / 'specs')
    assert [f.split('/')[-1] for f in m.files_no_id] == ['a.spec.js']
    assert m.problems()


def test_pattern_and_template_title_are_parameters(tmp_path):
    _spec(tmp_path, 'a.spec.js', "it(`T-77 ${dynamic} thing`, f);\n")
    m = js_spec_ids_map(tmp_path / 'specs', pattern=r'\bT-\d+\b')
    assert [e.case_id for e in m.entries] == ['T-77']
    assert not js_spec_ids_map(tmp_path / 'specs').entries  # дефолт C\d+ молчит


def test_playwright_style_and_skipped(tmp_path):
    _spec(tmp_path, 'a.spec.ts', """
test.describe('C3000 Group', () => {
  test.skip('C3001 skipped', async () => { });
  test('runs latest(' + x, async () => { });
});
""")
    m = js_spec_ids_map(tmp_path / 'specs', expected_level='any')
    assert m.levels_by_id == {'C3000': ['describe'], 'C3001': ['it']}
    assert m.duplicates == {}


def test_regex_body_not_parsed_as_call(tmp_path):
    _spec(tmp_path, 'a.spec.js', "const re = /it\\('C9/; it('C41 ok', f);\n")
    m = js_spec_ids_map(tmp_path / 'specs')
    assert [e.case_id for e in m.entries] == ['C41']


def test_compare_with_expected_file(tmp_path):
    _spec(tmp_path, 'a.spec.js', f"it('{CYR}1000 a', f); it('C1001 b', f);\n")
    exp = tmp_path / 'ids.json'
    exp.write_text(json.dumps([{'case_id': 'C1000'}, {'case_id': 'C1002'}]), encoding='utf-8')
    m = js_spec_ids_map(tmp_path / 'specs')
    d = js_spec_ids_compare(m, js_spec_ids_expected_read(exp))
    assert d == {'only_expected': ['C1002'], 'only_found': ['C1001']}
    txt = tmp_path / 'ids.txt'
    txt.write_text('C1000\nC1001\n# comment\n', encoding='utf-8')
    assert js_spec_ids_compare(m, js_spec_ids_expected_read(txt))['only_expected'] == []


def test_files_discovery_skips_hidden_and_modules(tmp_path):
    _spec(tmp_path, 'a.spec.js', "it('C1 x', f);\n")
    _spec(tmp_path, 'node_modules/pkg/b.spec.js', "it('C2 x', f);\n")
    (tmp_path / '.claude').mkdir(exist_ok=True)
    _spec(tmp_path / '.claude' / 'wt', 'c.spec.js', "it('C3 x', f);\n")
    found = js_spec_ids_files(tmp_path / 'specs')
    assert [f.split('/')[-1] for f in found] == ['a.spec.js']


def test_json_shape_roundtrip(tmp_path):
    _spec(tmp_path, 'a.spec.js', f"describe('{CYR}1411 x', function () {{ }});\n")
    m = js_spec_ids_map(tmp_path / 'specs')
    assert isinstance(m, CaseMap)
    d = json.loads(json.dumps(m.to_dict(), ensure_ascii=False))
    assert d['duplicates'] == {} and d['entries'][0]['case_id'] == 'C1411'
    assert d['ids'] == ['C1411']


# ── детали ──

def _spec(tmp_path, name, body):
    p = tmp_path / 'specs' / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(body, encoding='utf-8')
    return p
