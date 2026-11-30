"""Своя копия репозитория (`git worktree`) для субагента, который пишет код.

Субагент DeepSeek, правящий файлы прямо в рабочей копии оркестратора, затирал бы его
незакоммиченные правки и мешал бы соседним субагентам. Поэтому пишущему субагенту —
своя копия на своей ветке: он правит там, оркестратор смотрит diff (`dsh_worktree_diff`)
и сам решает, что сливать. Копии лежат в `<repo>/.claude/worktrees/` — там же, где
копии ролей конвейера, — и не попадают в `git status` основной копии.

```python
from dsh_.dsh_worktree import dsh_worktree_new, dsh_worktree_diff, dsh_worktree_drop

tree = dsh_worktree_new('~/PycharmProjects/BlogAi', 'фикс тестов')
# ... субагенту — карточку в tree['path'] (dsh-board new --worktree) ...
print(dsh_worktree_diff(tree['path']))
dsh_worktree_drop(tree['path'])          # ветка dsh/… остаётся, пока её не сольют
```
"""
import os
import re
import secrets
import subprocess
import time

# Где лежат копии внутри репозитория и как зовутся их ветки.
DSH_WORKTREE_DIR = os.path.join('.claude', 'worktrees')
DSH_WORKTREE_BRANCH_PREFIX = 'dsh/'
# Потолок одной команды git, с.
DSH_WORKTREE_GIT_TIMEOUT = 120


class DshWorktreeError(RuntimeError):
    """git отказал: не репозиторий, ветка занята, копия не снимается."""


def dsh_worktree_new(repo: str, name: str) -> dict:
    """Завести копию репозитория на новой ветке от текущего коммита.

    Args:
        repo: каталог внутри репозитория (корень найдётся сам).
        name: человеческое имя задачи — из него слаг ветки и каталога.

    Returns:
        `{"path", "branch", "root"}` — каталог копии, её ветка, корень репозитория.
    """
    root = _git(os.path.expanduser(repo), 'rev-parse', '--show-toplevel').strip()
    slug = _slug(name)
    branch = f'{DSH_WORKTREE_BRANCH_PREFIX}{slug}'
    path = os.path.join(root, DSH_WORKTREE_DIR, f'dsh-{slug}')
    _git(root, 'worktree', 'add', '-b', branch, path, 'HEAD')
    return {'path': path, 'branch': branch, 'root': root}


def dsh_worktree_diff(path: str, stat_only: bool = False) -> str:
    """Что поменяно в копии относительно её начала: коммиты субагента и незакоммиченное.

    Новые, ещё не добавленные файлы тоже попадают в ответ: их перечисляем отдельно —
    субагент не обязан их коммитить.
    """
    base = _git(path, 'merge-base', 'HEAD', _start_ref(path)).strip()
    args = ['diff', '--stat'] if stat_only else ['diff', '--stat', '--patch']
    diff = _git(path, *args, base)
    untracked = _git(path, 'ls-files', '--others', '--exclude-standard').strip()
    if untracked:
        diff += '\n# новые файлы, не добавленные в git:\n' + untracked + '\n'
    return diff or 'изменений нет'


def dsh_worktree_dirty(path: str) -> bool:
    """Есть ли в копии незакоммиченные правки (новые файлы — тоже); нет копии — False."""
    return bool(dsh_worktree_dirt(path))


def dsh_worktree_dirt(path: str) -> list:
    """Пофайловый список незакоммиченного в копии — пустой, если копия чистая или её нет.

    Подмодули проверяются сами: правка в них и сдвинутый ними указатель — правка, хотя в
    `git status` копии из-за этого лишь одна строка о подмодуле.
    """
    if not os.path.isdir(path):
        return []
    return _dirty_paths(path)


def dsh_worktree_land(path: str, message: str) -> dict:
    """Принять работу субагента: закоммитить её в его ветке и слить в основную копию.

    Незакоммиченное в копии коммитится одним коммитом `message`; ветка сливается в
    текущую ветку основной копии `merge --no-ff --autostash` (в истории видно, что это работа
    субагента; `--autostash` бережёт незакоммиченные правки владельца основной копии — без них
    git отказывается вообще начинать слияние). Копия снимается, её ветка удаляется.

    Не слилось — `merge --abort`; он возвращает в дерево и отложенные правки владельца. Копия
    и ветка остаются: разбирать конфликт — человеку или оркестратору. Файлы, которые git не
    свёл, и то, что он сказал, — в тексте ошибки (git пишет причину по очереди то в stdout,
    то в stderr, поэтому показываем оба).

    Returns:
        `{"branch", "merged"}` — ветка субагента и коммит слияния в основной копии.

    Raises:
        DshWorktreeError: в копии нечего сливать или слияние не прошло (уже откачено).
    """
    if not path or not os.path.isdir(path):
        raise DshWorktreeError(f'копии {path!r} нет — сливать нечего')
    branch = _git(path, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
    # Сторож: `add -A` + commit ниже допустимы только в копии субагента. Пустой или чужой
    # каталог (основная копия на master) — отказ до любого git, меняющего дерево.
    if not branch.startswith(DSH_WORKTREE_BRANCH_PREFIX):
        raise DshWorktreeError(f'{path} на ветке {branch}, а не {DSH_WORKTREE_BRANCH_PREFIX}… — '
                               'это не копия субагента')
    if dsh_worktree_dirty(path):
        _git(path, 'add', '-A')
        # ⚠ Ссылки наружу (`.venv`, `.env` — их ставит прогон тестов в копии) — не работа
        # субагента: `add -A` их брал, и `.venv` дважды уехал в основную ветку.
        for link in _outward_links(path):
            _git(path, 'reset', '-q', '--', link)
        if _git(path, 'diff', '--cached', '--name-only').strip():
            _git(path, 'commit', '-q', '-m', message)
    root = os.path.dirname(_git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip())
    if not _git(root, 'log', '--oneline', f'HEAD..{branch}').strip():
        raise DshWorktreeError(f'в ветке {branch} нет новых коммитов — сливать нечего')
    stashes, head = _stash_shas(root), _git(root, 'rev-parse', 'HEAD').strip()
    # `--autostash`: основная копия почти всегда грязная чужими правками, и без него git
    # отказывается начинать слияние («Your local changes … would be overwritten by merge»).
    merged = subprocess.run(['git', '-C', root, '-c', 'core.quotePath=false',
                             'merge', '--no-ff', '--no-edit', '--autostash', branch],
                            capture_output=True, text=True, timeout=DSH_WORKTREE_GIT_TIMEOUT)
    if merged.returncode != 0:
        conflicts = _conflicts(root)   # имена файлов конфликта — пока их `merge --abort` не стёр
        _git(root, 'merge', '--abort', check=False)   # вместе со слиянием git снимает и автостэш
        _stashes_back(root, stashes)                   # на случай, если возвращать его не стал
        what = f' (файлы: {_names(conflicts)})' if conflicts else ''
        raise DshWorktreeError(f'слияние {branch} не прошло{what}, откачено: {_git_said(merged)}')
    # Слияние прошло, но правки владельца поверх него легли с конфликтом: не бросаем их
    # посреди рабочего дерева — откатываем слияние и возвращаем чужое дерево как было.
    stuck = _conflicts(root)
    if stuck:
        _undo_merge(root, head)
        left = _stashes_back(root, stashes)
        raise DshWorktreeError(f'слияние {branch} откачено: незакоммиченные правки основной копии '
                               f'в {_names(stuck)} не легли на слитые файлы'
                               + (f', лежат в stash ({left[0][:7]})' if left else '')
                               + f': {_git_said(merged)}')
    # `--force`: работа уже слита, а копию с подмодулем git без него не снимает
    # («working trees containing submodules cannot be moved or removed»).
    dsh_worktree_drop(path, force=True)
    _git(root, 'branch', '-d', branch, check=False)
    return {'branch': branch, 'merged': _git(root, 'rev-parse', '--short', 'HEAD').strip()}


def dsh_worktree_drop(path: str, force: bool = False) -> None:
    """Убрать копию. Ветка остаётся — её сливают или удаляют руками.

    `--force` ставится всегда: копию с подмодулем git иначе не отдаёт вовсе («working trees
    containing submodules cannot be moved or removed»), даже пустую. Поэтому чистоту копии
    сторожим сами — см. `dsh_worktree_dirt`.

    Args:
        force: убрать и с незакоммиченными правками (они пропадут).

    Raises:
        DshWorktreeError: в копии незакоммиченные правки, а `force` не выставлен.
    """
    if not force:
        dirt = dsh_worktree_dirt(path)
        if dirt:
            raise DshWorktreeError(f'в копии {path} незакоммиченные правки: {_names(dirt)} — '
                                   'сними их в коммит либо зови с force, иначе они пропадут')
    _git(path, 'worktree', 'remove', '--force', path)


def dsh_worktree_merged(path: str) -> bool:
    """Работа копии принята: её коммиты целиком вошли в ветку основной копии, правок вне коммитов нет.

    Слитая ветка — значит копия и карточка больше не нужны (`dsh_board_gc` убирает сразу).
    Копия без единого своего коммита слитой не считается: работа ещё не сделана.
    """
    if dsh_worktree_dirty(path):
        return False
    head = _git(path, 'rev-parse', 'HEAD').strip()
    if head == _born(path):
        return False
    inside = subprocess.run(['git', '-C', path, 'merge-base', '--is-ancestor', head, _start_ref(path)],
                            capture_output=True, timeout=DSH_WORKTREE_GIT_TIMEOUT)
    return inside.returncode == 0


# ── детали реализации ──

def _undo_merge(root: str, head: str) -> None:
    """Вернуть основную копию к коммиту `head`, если её HEAD — наш коммит слияния.

    Сторож: чужой коммит, вставший за время слияния, не сносится.
    """
    now = _git(root, 'rev-parse', 'HEAD', check=False).strip()
    parents = _git(root, 'rev-list', '--parents', '-n', '1', now, check=False).split()
    if len(parents) > 1 and head in parents[1:]:
        _git(root, 'reset', '--hard', head, check=False)


def _stash_shas(root: str) -> list:
    """Коммиты, лежащие в `git stash` основной копии, от свежей записи к старой."""
    return [sha for _, sha in _stashes(root)]


def _stashes(root: str) -> list:
    """Записи `git stash` парами `(селектор, коммит)`: по коммиту запись не снять."""
    entries = []
    for line in _git(root, 'stash', 'list', '--format=%gd %H', check=False).splitlines():
        selector, _, sha = line.rpartition(' ')
        if sha:
            entries.append((selector, sha))
    return entries


def _stashes_back(root: str, before: list) -> list:
    """Забрать из `git stash` записи, появившиеся за время слияния, — это правки владельца.

    При конфликте слияния их возвращает в дерево сам `git merge --abort`, и здесь ничего не
    остаётся; запись висит, только если git сам её не снял (конфликт наложения автостэша).
    Чужие засолки — те, что были до слияния, — не трогаем; снимаем от старых к свежим, чтобы
    не сдвигать селекторы ещё не снятых записей.
    """
    known = set(before)
    for selector, sha in reversed(_stashes(root)):
        if sha not in known:
            _git(root, 'stash', 'pop', selector, check=False)
    return [sha for _, sha in _stashes(root) if sha not in known]


def _conflicts(root: str) -> list:
    """Файлы, оставшиеся неразведёнными: конфликт слияния или неснятый автостэш."""
    return _git(root, 'diff', '--name-only', '--diff-filter=U', check=False).splitlines()


def _git_said(result) -> str:
    """Что git сказал о команде: сначала stderr — там причина, затем stdout; хвост, чтобы не пачкать вывод."""
    said = ' / '.join(part.strip() for part in (result.stderr, result.stdout) if part and part.strip())
    return said[-600:]


def _names(paths: list) -> str:
    """Список файлов в текст ошибки: поимённо, но без бесконечных простыней."""
    listed = ', '.join(str(name) for name in paths[:10])
    return listed + (f' … и ещё {len(paths) - 10}' if len(paths) > 10 else '')


def _dirty_paths(path: str) -> list:
    """Что в копии незакоммичено, пофайлово; пустой каталог подмодуля правкой не считается.

    Всю правку, касающуюся подмодуля, git сводит к одной строке ` M subm`, и по ней не
    понять, терять ли работу: в самом подмодуле, в родителе или ничего не было. Поэтому по
    каждой строке о подмодуле заглядываем в него самого — см. `_submodule_dirt`.
    """
    subs = _submodule_heads(path)
    found = []
    for line in _git(path, 'status', '--porcelain', check=False).splitlines():
        name = line[3:].split(' -> ')[-1]
        if name:
            found += _submodule_dirt(path, name, subs[name]) if name in subs else [name]
    return found


def _submodule_heads(path: str) -> dict:
    """Подмодули копии: путь → коммит, записанный о них в индексе (записи режима 160000)."""
    heads = {}
    for line in _git(path, 'ls-files', '--stage', check=False).splitlines():
        meta, _, name = line.partition('\t')
        fields = meta.split()
        if len(fields) == 3 and fields[0] == '160000':
            heads[name] = fields[1]
    return heads


def _submodule_dirt(path: str, sub: str, sha: str) -> list:
    """Правка, касающаяся подмодуля: своё незакоммиченное плюс сдвинутый указатель.

    Сдвинутый указатель — работа, а не шум: её коммитит родитель, и потерять её нельзя.
    Свежая копия после `submodule update --init` указатель не двигает (HEAD совпадает с
    индексом), поэтому и остаётся чистой. Незаведённый подмодуль — пустой каталог без `.git`:
    команда git ушла бы искать репозиторий наверх и вернула бы состояние родительской копии,
    поэтому пустой считаем чистым; в непустом без `.git` внутрь не заглянуть — верим строке
    родителя.
    """
    inner = os.path.join(path, sub)
    if not os.path.exists(os.path.join(inner, '.git')):
        return [sub] if os.path.isdir(inner) and os.listdir(inner) else []
    found = [f'{sub}/{line[3:]}' for line in _git(inner, 'status', '--porcelain', check=False).splitlines()
             if line]
    if sha and sha != _git(inner, 'rev-parse', 'HEAD', check=False).strip():
        found.append(sub)
    return found


def _outward_links(path: str) -> list:
    """Новые в индексе ссылки копии, ведущие за её пределы: хостовые пути, не правка."""
    root = os.path.realpath(path)
    links = []
    for name in _git(path, 'diff', '--cached', '--name-only', '--diff-filter=A').splitlines():
        full = os.path.join(path, name)
        if os.path.islink(full):
            target = os.path.realpath(full)
            if target != root and not target.startswith(root + os.sep):
                links.append(name)
    return links


def _born(path: str) -> str:
    """Коммит, с которого ветка копии родилась: самая старая запись её reflog."""
    branch = _git(path, 'rev-parse', '--abbrev-ref', 'HEAD').strip()
    entries = _git(path, 'reflog', 'show', '--format=%H', branch, check=False).split()
    return entries[-1] if entries else ''


def _start_ref(path: str) -> str:
    """Откуда копия ответвилась: ветка основной копии, на которой она была заведена."""
    common = _git(path, 'rev-parse', '--path-format=absolute', '--git-common-dir').strip()
    head = _git(os.path.dirname(common), 'symbolic-ref', '--quiet', '--short', 'HEAD', check=False).strip()
    return head or 'HEAD@{upstream}'


def _slug(name: str) -> str:
    """Латинский слаг имени с меткой времени и случайным хвостом: ветки и каталоги не сталкиваются.

    ⚠ Одной метки времени мало: `fanout` заводит копии в одну секунду, а кириллическое имя
    целиком сводится к `task` — три задачи получали одну ветку, и две падали на старте.
    """
    base = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:30] or 'task'
    return f'{base}-{time.strftime("%m%d-%H%M%S")}-{secrets.token_hex(2)}'


def _git(cwd: str, *args, check: bool = True) -> str:
    # `core.quotePath=false`: иначе имена не-латиницы git отдаёт как `"\321\200…"` — такие
    # пути нельзя ни сравнить с индексом, ни показать человеку.
    result = subprocess.run(['git', '-C', cwd, '-c', 'core.quotePath=false', *args],
                            capture_output=True, text=True, timeout=DSH_WORKTREE_GIT_TIMEOUT)
    if check and result.returncode != 0:
        raise DshWorktreeError(f'git {" ".join(args[:2])}: {result.stderr.strip()[:300]}')
    return result.stdout
