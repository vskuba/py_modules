"""Тесты `circleci_release_tag` — офлайн: `git` подменён, реального репозитория нет.

Ценность правки — порядок: `fetch` до разбора sha (иначе `git tag -a <tag> <sha>`
на clone без свежих объектов падает `fatal: bad object type`), и понятная ошибка,
когда sha так и не нашлась.
"""
import pytest

import circleci_.circleci_release as release

_SHA = 'a' * 40


def _fake_run(calls, refs):
    """`_run` как origin из одного ответа: ls-remote отдаёт `refs`, прочее — пусто."""
    def run(argv):
        calls.append(argv)
        if 'ls-remote' in argv:
            return ''.join(f'{sha}\t{ref}\n' for ref, sha in refs.items())
        return ''
    return run


def test_release_tag_fetches_before_resolving_sha(monkeypatch):
    """Первая команда — `git fetch origin --tags`; метка идёт на sha из свежего ls-remote."""
    calls = []
    monkeypatch.setattr(release, '_run',
                        _fake_run(calls, {'refs/heads/master': _SHA, 'refs/tags/v3.7.41': 'b' * 40}))

    got = release.circleci_release_tag('/repo', tag='v3.7.42')

    assert calls[0] == ['git', '-C', '/repo', 'fetch', 'origin', '--tags', '--quiet']
    assert ['git', '-C', '/repo', 'tag', '-a', 'v3.7.42', _SHA, '-m', 'v3.7.42'] in calls
    assert ['git', '-C', '/repo', 'push', 'origin', 'v3.7.42'] in calls
    assert got == {'tag': 'v3.7.42', 'sha': _SHA}


def test_release_tag_unknown_sha_raises_after_fetch(monkeypatch):
    """Рефа нет даже после fetch — RuntimeError прямо говорит про неизвестный sha."""
    calls = []
    monkeypatch.setattr(release, '_run', _fake_run(calls, {'refs/heads/main': _SHA}))

    with pytest.raises(RuntimeError, match='sha рефа .* неизвестна'):
        release.circleci_release_tag('/repo', tag='v3.7.42', ref='refs/heads/release')

    assert 'fetch' in calls[0]
    assert not any('tag' == argv[3] for argv in calls)  # метку не ставили


def test_release_tag_existing_tag_raises_without_tagging(monkeypatch):
    """Тег уже на origin — ошибка до fetch-лишних действий с меткой."""
    calls = []
    monkeypatch.setattr(release, '_run',
                        _fake_run(calls, {'refs/heads/master': _SHA, 'refs/tags/v3.7.42': 'b' * 40}))

    with pytest.raises(RuntimeError, match='уже на origin'):
        release.circleci_release_tag('/repo', tag='v3.7.42')

    assert not any('tag' == argv[3] for argv in calls)
