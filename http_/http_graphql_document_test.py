from http_.http_graphql_document import (GraphQLField, GraphQLFragmentSpread,
                                         GraphQLInlineFragment, GraphQLOperationError,
                                         http_graphql_document_line, http_graphql_document_parse)

DOC = '''query Q($a: Int = 3, $b: [Foo!]!) {
  field: node(id: 5, o: {x: [1, "s", NULL]}) @dir(if: true) {
    ...frag
    ... on User { id }
    ... { z }
  }
  ok
}
fragment frag on Cat { mew friend { name } }
mutation { go }
{ anon }
'''


def test_parse_collects_operation_with_variables_and_defaults():
    operations, _ = http_graphql_document_parse(DOC)
    first = operations[0]
    assert (first.kind, first.name) == ('query', 'Q')
    assert [(v.name, v.type) for v in first.variables] == [('a', 'Int'), ('b', '[Foo!]!')]
    assert first.variables[0].default.value == 3 and first.variables[1].default is None


def test_parse_keeps_alias_args_object_values_and_directives():
    operations, _ = http_graphql_document_parse(DOC)
    node = operations[0].selections[0]
    assert isinstance(node, GraphQLField) and (node.alias, node.name) == ('field', 'node')
    assert [(a.name, a.value.kind) for a in node.args] == [('id', 'scalar'), ('o', 'object')]
    assert node.args[1].value.items[0].value.items[0].value == 1


def test_parse_separates_spreads_and_inline_fragments():
    operations, _ = http_graphql_document_parse(DOC)
    parts = operations[0].selections[0].selections
    assert [type(p).__name__ for p in parts] == ['GraphQLFragmentSpread',
                                                 'GraphQLInlineFragment', 'GraphQLInlineFragment']
    assert isinstance(parts[0], GraphQLFragmentSpread) and parts[0].name == 'frag'
    assert parts[1].type_name == 'User' and parts[2].type_name == ''


def test_parse_collects_named_fragment():
    _, fragments = http_graphql_document_parse(DOC)
    assert fragments[0].name == 'frag' and fragments[0].type_name == 'Cat'
    assert isinstance(fragments[0].selections[1].selections[0], GraphQLField)


def test_parse_kind_without_braces_is_anonymous_query():
    operations, _ = http_graphql_document_parse(DOC)
    assert [(o.kind, o.name) for o in operations] == [('query', 'Q'), ('mutation', ''),
                                                      ('query', '')]


def test_parse_reads_block_strings_and_comments():
    operations, _ = http_graphql_document_parse('query { # коммент\n f(t: """\n текст\n""") }')
    assert operations[0].selections[0].args[0].value.value == '\n текст\n'


def test_parse_error_carries_position():
    try:
        http_graphql_document_parse('query { a (')
    except GraphQLOperationError as exc:
        assert http_graphql_document_line('query { a (', exc.pos) == 1
    else:
        raise AssertionError('битый текст должен был поднять ошибку')


def test_line_counts_newlines_to_position():
    assert http_graphql_document_line('a\nbb\nccc', 4) == 2
