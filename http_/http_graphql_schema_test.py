import pytest

from http_.http_graphql_schema import (http_graphql_schema_find, http_graphql_schema_parse,
                                       http_graphql_schema_show)

SDL = '''
# комментарий
"""Описание типа"""
type Query {
  "описание поля"
  Clearers(filter: FilterInput): [Clearer!]!
}

type Mutation {
  deleteClearer(clearerUuid: ID!): Clearer
  createManualCascading(
    manualCascadingInput: ManualCascadingInput!
  ): ManualCascading
  setX(list: [String!] = [], mode: Mode = A): Boolean
}

type Clearer { uuid: ID! alias: String }
type ManualCascading { uuid: ID! }
input ManualCascadingInput {
  position: Int!
  items: [ItemInput!]!
}
input ItemInput { id: ID! }
input FilterInput { name: [String!] }
enum Mode { A B }
scalar Date
'''


def test_parse_collects_root_fields_with_args():
    types = http_graphql_schema_parse(SDL)
    mutation = types['Mutation']['fields']
    assert mutation['deleteClearer'] == {'args': {'clearerUuid': 'ID!'}, 'type': 'Clearer'}
    assert mutation['createManualCascading']['args'] == {
        'manualCascadingInput': 'ManualCascadingInput!'}
    assert mutation['setX']['args'] == {'list': '[String!]', 'mode': 'Mode'}


def test_parse_keeps_enum_values_and_drops_descriptions():
    types = http_graphql_schema_parse(SDL)
    assert types['Mode']['values'] == ['A', 'B']
    assert 'Описание' not in types and types['Query']['fields']['Clearers']['type'] == '[Clearer!]!'


def test_find_matches_root_fields_and_types_case_insensitive():
    found = http_graphql_schema_find(http_graphql_schema_parse(SDL), 'CASCAD')
    assert any(line.startswith('Mutation.createManualCascading(') for line in found)
    assert 'input ManualCascadingInput' in found


def test_show_expands_nested_input_types():
    text = http_graphql_schema_show(http_graphql_schema_parse(SDL), 'createManualCascading')
    assert 'position: Int!' in text and 'input ItemInput' in text


def test_show_unknown_name_raises():
    with pytest.raises(KeyError):
        http_graphql_schema_show(http_graphql_schema_parse(SDL), 'nope')
