import pytest

from http_.http_graphql_schema import (http_graphql_schema_find, http_graphql_schema_parse,
                                        http_graphql_schema_from_introspection,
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


INTROSPECTION = {'data': {'__schema': {
    'queryType': {'name': 'Query'}, 'mutationType': {'name': 'Mutation'},
    'types': [
        {'kind': 'SCALAR', 'name': 'Int'},
        {'kind': 'SCALAR', 'name': 'Date'},
        {'kind': 'OBJECT', 'name': 'Query', 'fields': [
            {'name': 'me', 'args': [], 'type': {'kind': 'OBJECT', 'name': 'User'}}]},
        {'kind': 'OBJECT', 'name': 'User', 'interfaces': [], 'fields': [
            {'name': 'id', 'args': [],
             'type': {'kind': 'NON_NULL', 'ofType': {'kind': 'SCALAR', 'name': 'ID'}}},
            {'name': 'since', 'args': [], 'type': {'kind': 'SCALAR', 'name': 'Date'}}]},
        {'kind': 'INPUT_OBJECT', 'name': 'UserInput', 'inputFields': [
            {'name': 'id', 'type': {'kind': 'SCALAR', 'name': 'ID'}, 'defaultValue': None},
            {'name': 'roles',
             'type': {'kind': 'LIST', 'ofType': {'kind': 'NON_NULL', 'ofType': {
                 'kind': 'ENUM', 'name': 'Role'}}}}]},
        {'kind': 'ENUM', 'name': 'Role', 'enumValues': [{'name': 'ADMIN'}]},
        {'kind': 'UNION', 'name': 'Thing', 'possibleTypes': [{'name': 'User'}]},
        {'kind': 'OBJECT', 'name': '__Schema', 'fields': []},
        {'kind': 'OBJECT', 'name': 'Mutation', 'fields': [
            {'name': 'save', 'args': [{'name': 'input', 'defaultValue': None,
                                       'type': {'kind': 'NON_NULL', 'ofType': {
                                           'kind': 'INPUT_OBJECT', 'name': 'UserInput'}}}],
             'type': {'kind': 'OBJECT', 'name': 'User'}}]}]}}}


def test_from_introspection_builds_parsable_sdl():
    types = http_graphql_schema_parse(http_graphql_schema_from_introspection(INTROSPECTION))
    assert types['Mutation']['fields']['save']['args'] == {'input': 'UserInput!'}
    assert types['User']['fields']['id']['type'] == 'ID!'
    assert types['UserInput']['fields']['roles']['type'] == '[Role!]'
    assert types['Role']['values'] == ['ADMIN']


def test_from_introspection_keeps_roots_and_drops_technical_types():
    sdl = http_graphql_schema_from_introspection(INTROSPECTION)
    assert 'schema { query: Query mutation: Mutation }' in sdl
    assert '__Schema' not in sdl and 'scalar Int' not in sdl and 'scalar Date' in sdl
    assert 'union Thing = User' in sdl


def test_from_introspection_string_and_bad_input():
    import json
    assert 'type Query' in http_graphql_schema_from_introspection(json.dumps(INTROSPECTION))
    with pytest.raises(ValueError):
        http_graphql_schema_from_introspection({'nope': 1})
