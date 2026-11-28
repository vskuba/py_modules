from http_.http_graphql_script import http_graphql_script_operations, \
    http_graphql_script_operations_from_path

JS = '''const x = require('x');
export const q = gql`
  query A {
    id
  }
`;
export const plain = `
mutation B($uuid: String!) {
  do(uuid: $uuid) { ok ${extra} }
}
`;
const one = "query C { id }";
const memo = `не запрос, хотя buildQuery тут`;
const broken = `query D { bad (;`;
'''


def test_extract_finds_tagged_and_untagged_templates_and_strings():
    operations = http_graphql_script_operations(JS, 'file.js')
    assert [(o.kind, o.name) for o in operations] == [('query', 'A'), ('mutation', 'B'),
                                                      ('query', 'D'), ('query', 'C')]


def test_extract_points_at_line_of_operation_in_file():
    operations = http_graphql_script_operations(JS, 'file.js')
    lines = {o.name: o.line for o in operations}
    assert lines['A'] == 3 and lines['B'] == 8 and lines['C'] == 12


def test_extract_keeps_template_interpolations_opaque():
    operations = http_graphql_script_operations(JS, 'file.js')
    body = next(o for o in operations if o.name == 'B')
    assert '_interp_' in body.text and not body.parse_error


def test_extract_marks_unparsable_bodies_without_raising():
    broken = next(o for o in http_graphql_script_operations(JS, 'file.js') if o.name == 'D')
    assert broken.parse_error


def test_extract_collects_fragments_separately():
    operations = http_graphql_script_operations('const f = `\nfragment perm on Group {\n id\n}\n`;',
                                                'file.js')
    assert [(o.kind, o.name, o.type_name, o.line) for o in operations] == \
        [('fragment', 'perm', 'Group', 2)]


def test_extract_from_path_reads_file(tmp_path):
    file = tmp_path / 'q.js'
    file.write_text('export const q = `query Ping { id }`;', encoding='utf-8')
    operations = http_graphql_script_operations_from_path(str(file))
    assert operations[0].name == 'Ping' and operations[0].file.endswith('q.js')
