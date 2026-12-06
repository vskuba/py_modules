"""Тесты слоя `dsh_board`: worktree-workspace карточки и раздачу задач через бокс доски.

Карточка `--worktree` не плодит на панели новый проект: хост не принимает cwd отдельно
от workspace (см. DSH_BOARD_WORKTREE_WORKSPACE), и копия доносится карточке метаданными
и шапкой промпта. Задачи с ожиданием идут через бокс доски: `continuous_add` от имени
карточки, ответ — круг цели, цель снята после ответа. Сеть не трогается:
`dsh_api_post`/`dsh_api_get`/`dsh_api_call` и git подменены; `DSH_HOME` — в `tmp_path`,
чтобы не писать в `~/.dsh`.
"""
import base64
import json
import os

import pytest

from dsh_ import dsh_board, dsh_board_cli, dsh_session
from dsh_.dsh_board_cli import dsh_board_cli_main

COPY = '/repo/.claude/worktrees/dsh-pravka'      # копия репо: с приметой MARK
COPY_OLD = '/repo/.claude/worktrees/dsh-staraya' # копия старой карточки — только в cwd


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """Хост, git и файлы слоя — подставные; `DSH_HOME` — в tmp, `~/.dsh` не трогаем."""
    home = tmp_path / 'dsh-home'
    monkeypatch.setenv('DSH_HOME', str(home))
    # Область revive и метки ждуна читают заводилу из окружения: в терминале агента
    # оно бывает названо — убираем, тесты, которым он нужен, ставят его сами.
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)
    posts, calls = [], []

    def post(route, body, **_kw):
        posts.append((route, body))
        return {'session': 'card-1'}

    def get(route, **_kw):
        return {'workspaces': box.state['workspaces'], 'robots': box.state['robots'],
                'archived': box.state['archived']}

    def call(route, body, **_kw):
        calls.append((route, body))
        return {}

    monkeypatch.setattr(dsh_board, 'dsh_api_post', post)
    monkeypatch.setattr(dsh_board, 'dsh_api_get', get)
    monkeypatch.setattr(dsh_board, 'dsh_api_call', call)
    monkeypatch.setattr(dsh_board, 'dsh_saving_owner_mark', lambda session: None)
    box = _Sandbox()
    box.tmp, box.home = tmp_path, home
    box.technical = home / 'dsh-worktrees'
    box.meta = home / 'dsh-board.worktrees.json'
    box.state = {'workspaces': [], 'robots': [], 'archived': []}
    box.posts, box.calls = posts, calls
    return box


class _Sandbox:
    """Набор подмен фикстуры (Path не даёт вешать на себя атрибуты)."""


def _land_guard_off(monkeypatch):
    """Сторож `land` выключен: карточка не на моторе и с ответом — тесты про другое."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_working', lambda **kw: [])
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_answer_last', lambda session, **kw: 'готово')


# ── заведение карточки ──

def test_new_worktree_card_lives_in_technical_workspace(sandbox):
    """Карточка копии встаёт в общий технический workspace, а копия — в метаданные."""
    session = dsh_board.dsh_board_session_new(COPY, 'правка', worktree=_tree())
    assert session == 'card-1'
    route, body = sandbox.posts[0]
    assert route == 'continuous-agent.session'
    assert body['workspace'] == str(sandbox.technical)      # не путь копии
    assert os.path.isfile(sandbox.technical / 'README.md')  # папка создана, это не репозиторий
    assert os.listdir(sandbox.technical) == ['README.md']
    assert json.loads(sandbox.meta.read_text())['card-1']['path'] == COPY
    assert json.loads(sandbox.meta.read_text())['card-1']['branch'] == 'dsh/pravka'


def test_session_new_without_worktree_keeps_cwd(sandbox):
    """Обычная карточка — как раньше: workspace = её каталог, метаданных нет."""
    dsh_board.dsh_board_session_new('/some/project', 'обычная')
    assert sandbox.posts[0][1]['workspace'] == '/some/project'
    assert not sandbox.meta.exists()


def test_cli_new_worktree_prompt_head_and_metadata(sandbox, monkeypatch, capsys):
    """CLI `new --worktree --ask`: шапка с путём копии — в начале промпта, копия — в метаданных."""
    asked = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_new', lambda repo, name: _tree())
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask',
                        lambda session, text, *a, **kw: asked.append(text) or 'ok')
    dsh_board_cli_main(['new', '/repo', 'правка', '--worktree', '--ask', 'починь баг', '--json'])
    capsys.readouterr()
    assert asked and asked[0].startswith('Your repository copy: ' + COPY)
    assert 'cd ' + COPY in asked[0] and 'do not touch the main repository /repo' in asked[0]
    assert json.loads(sandbox.meta.read_text())['card-1']['path'] == COPY


# ── поиск копии карточкой ──

def test_worktree_row_reads_metadata_by_generation_key(sandbox):
    """Метаданные — по ключу карточки: поколение `-gN` не ломает поиск."""
    dsh_board.dsh_board_session_new(COPY, 'правка', worktree=_tree())
    assert dsh_board.dsh_board_worktree_row('card-1-g3')['path'] == COPY
    assert dsh_board.dsh_board_worktree_row('чужая') == {}


def test_cli_land_finds_copy_by_metadata(sandbox, monkeypatch, capsys):
    """`land` новой карточки берёт копию из метаданных, а не из cwd (там технический workspace)."""
    landed = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find',
                        lambda session, **kw: {'cwd': str(sandbox.technical)})
    _land_guard_off(monkeypatch)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_archive', lambda session, **kw: {})
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_land',
                        lambda path, message: landed.append(path) or {'branch': 'dsh/pravka', 'merged': True})
    dsh_board.dsh_board_session_new(COPY, 'правка', worktree=_tree())
    sandbox.state['workspaces'] = [{'id': 'w-tech', 'path': str(sandbox.technical)}]
    dsh_board_cli_main(['land', 'card-1', '--json'])
    capsys.readouterr()
    assert landed == [COPY]
    # технический workspace не снимается, и метаданные стёрты; копии-проекта на панели нет.
    assert sandbox.calls == []
    assert dsh_board.dsh_board_worktree_row('card-1') == {}


def test_cli_land_old_card_falls_back_to_cwd(sandbox, monkeypatch, capsys):
    """Старая карточка (метаданных нет) — копия по-прежнему в её cwd, проект снимается."""
    landed = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find', lambda session, **kw: {'cwd': COPY_OLD})
    _land_guard_off(monkeypatch)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_archive', lambda session, **kw: {})
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_land',
                        lambda path, message: landed.append(path) or {'branch': 'dsh/staraya', 'merged': True})
    sandbox.state['workspaces'] = [{'id': 'w-old', 'path': COPY_OLD}]
    dsh_board_cli_main(['land', 'card-1', '--json'])
    capsys.readouterr()
    assert landed == [COPY_OLD]
    assert sandbox.calls == [('workspace/delete', {'request': {'workspaceId': 'w-old'}})]


def _land_env(monkeypatch, working=(), answer='готово'):
    """Карточка с копией и сторож `land` подменён: источник истины `working` — в аргументах."""
    landed = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_find', lambda session, **kw: {'sessionId': 'card-1'})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_row', lambda session: {'path': COPY})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_working', lambda **kw: [{'session': s} for s in working])
    monkeypatch.setattr(dsh_board_cli, 'dsh_session_answer_last', lambda session, **kw: answer)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_archive', lambda session, **kw: {})
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_workspace_drop', lambda path, **kw: None)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_worktree_forget', lambda session: None)
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_land',
                        lambda path, message: landed.append(path) or {'branch': 'dsh/pravka', 'merged': True})
    return landed


def test_cli_land_refuses_working_card(sandbox, monkeypatch, capsys):
    """06.12: `land` по карточке на занятом моторе — отказ, код 1, копия и карточка целы."""
    landed = _land_env(monkeypatch, working=['card-1'])
    assert dsh_board_cli_main(['land', 'card-1']) == 1
    err = capsys.readouterr().err
    assert 'card-1' in err and 'ещё работает' in err and '--force' in err
    assert landed == []


def test_cli_land_refuses_card_without_answer(sandbox, monkeypatch, capsys):
    """Карточка свободна, но ответа нет — принимать нечего, `land` отказывает."""
    landed = _land_env(monkeypatch, answer='')
    assert dsh_board_cli_main(['land', 'card-1']) == 1
    err = capsys.readouterr().err
    assert 'card-1' in err and 'нет ответа' in err
    assert landed == []


def test_cli_land_force_overrides_guard(sandbox, monkeypatch, capsys):
    """`--force` — сторож молчит: принимает и по живому кругу, на свой риск."""
    landed = _land_env(monkeypatch, working=['card-1'], answer='')
    assert dsh_board_cli_main(['land', 'card-1', '--force']) == 0
    assert landed == [COPY]


# ── уборка ──

def test_gc_keeps_technical_workspace_and_sweeps_old_copies(sandbox, monkeypatch):
    """gc: технический workspace не трогает, старые копии и их проекты — убирает как раньше."""
    archived, dropped = [], []
    # технического workspace на панели и каталога его нет вовсе — всё равно не снимается.
    sandbox.state['workspaces'] = [{'id': 'w-tech', 'path': str(sandbox.technical)}]
    new_copy = sandbox.tmp / 'gone-copy'      # копия новой карточки — каталога нет
    old_copy = sandbox.tmp / 'repo' / '.claude' / 'worktrees' / 'dsh-staraya'
    old_copy.mkdir(parents=True)              # старая копия — по cwd карточки
    sandbox.state['workspaces'].append({'id': 'w-old', 'path': str(old_copy)})
    monkeypatch.setattr(dsh_board, 'dsh_session_list', lambda **kw: [
        {'sessionId': 'card-new', 'cwd': str(sandbox.technical), 'updatedAt': 0},
        {'sessionId': 'card-old', 'cwd': str(old_copy), 'updatedAt': 0},
    ])
    monkeypatch.setattr(dsh_board, 'dsh_session_archive', lambda session, **kw: archived.append(session))
    monkeypatch.setattr(dsh_board, 'dsh_worktree_drop', lambda path, **kw: dropped.append(path))
    monkeypatch.setattr(dsh_board, 'dsh_worktree_dirty', lambda path: False)
    monkeypatch.setattr(dsh_board, 'dsh_worktree_merged', lambda path: True)
    _dsh_json(sandbox.meta, {'card-new': {'path': str(new_copy), 'branch': 'dsh/gone', 'root': '/repo'}})
    sandbox.state['robots'] = ['card-new', 'card-old']
    rows = dsh_board.dsh_board_gc(base='x:1')
    assert {r['session'] for r in rows} == {'card-new', 'card-old'}
    assert set(archived) == {'card-new', 'card-old'}
    assert dropped == [str(old_copy)]                # старую копию снять, новой уже нет
    assert sandbox.calls == [('workspace/delete', {'request': {'workspaceId': 'w-old'}})]
    assert dsh_board.dsh_board_worktree_row('card-new') == {}   # метаданные мёртвой карточки стёрты


def test_gc_drops_emptied_workspace_keeps_human(sandbox, monkeypatch):
    """gc: проект, где все карточки агентские и в архиве, снимается; с карточкой человека — нет."""
    sandbox.state['workspaces'] = [{'id': 'w-bot', 'path': '/proj/bot'},
                                   {'id': 'w-mix', 'path': '/proj/mix'},
                                   {'id': 'w-new', 'path': '/proj/new'}]
    monkeypatch.setattr(dsh_board, 'dsh_session_list', lambda **kw: [
        {'sessionId': 'bot-old', 'cwd': '/proj/bot', 'updatedAt': 0},
        {'sessionId': 'bot-done', 'cwd': '/proj/bot', 'updatedAt': 0},
        {'sessionId': 'bot-mix', 'cwd': '/proj/mix', 'updatedAt': 0},
        {'sessionId': 'human', 'cwd': '/proj/mix', 'updatedAt': 0},
    ])
    monkeypatch.setattr(dsh_board, 'dsh_session_archive', lambda session, **kw: None)
    sandbox.state['robots'] = ['bot-old', 'bot-done', 'bot-mix']
    sandbox.state['archived'] = ['bot-done']
    dsh_board.dsh_board_gc(base='x:1')
    assert sandbox.calls == [('workspace/delete', {'request': {'workspaceId': 'w-bot'}})]


def test_workspace_drop_refuses_technical(sandbox):
    """Снять технический workspace руками — отказ, его файлы и карточки общие."""
    sandbox.state['workspaces'] = [{'id': 'w-tech', 'path': str(sandbox.technical)}]
    assert dsh_board.dsh_board_workspace_drop(str(sandbox.technical), base='x:1') is False
    assert sandbox.calls == []


# ── промпт проверяющего ──

def test_verify_of_worktree_card_gets_head(sandbox, monkeypatch):
    """Карточка-проверяющий копии — тоже в техническом workspace, с шапкой о пути копии."""
    monkeypatch.setattr(dsh_board, 'dsh_session_find',
                        lambda session, **kw: {'cwd': str(sandbox.technical), 'projections': {}})
    asked = []

    monkeypatch.setattr(dsh_board, 'dsh_session_round_pair',
                        lambda session, **kw: {'task': 'задача', 'answer': 'ответ', 'via': 'user'})
    monkeypatch.setattr(dsh_board, 'dsh_session_title', lambda item: 'правка')
    monkeypatch.setattr(dsh_board, 'dsh_board_ask',
                        lambda session, text, *a, **kw: asked.append(text) or 'вердикт')
    _dsh_json(sandbox.meta, {'card-1': {'path': COPY, 'branch': 'dsh/pravka', 'root': '/repo'}})
    dsh_board.dsh_board_verify('card-1', base='x:1')
    assert asked[0].startswith('Your repository copy: ' + COPY)
    assert sandbox.posts[0][1]['workspace'] == str(sandbox.technical)


# ── задача через бокс доски ──

MODEL = {'provider': 'deepseek', 'model': 'dsh-test'}


def test_ask_via_box_adds_in_card_name_and_drops_after_answer(sandbox, monkeypatch):
    """`ask --wait` идёт через бокс: засечка до клада, `continuous_add` именем карточки,
    цель снята после ответа."""
    events = _box(monkeypatch, sandbox, {'починь баг': 'готово'})
    answer = dsh_board.dsh_board_ask('card-1', 'починь баг', wait=True, timeout=5)
    assert answer == 'готово'
    adds = [e for e in events if e[0] == 'tool' and e[2] == 'continuous_add']
    assert len(adds) == 1
    _, session, _, args = adds[0]
    assert session == 'card-1'                                   # в собственном имени карточки
    assert args['text'] == 'починь баг' and args['model'] == MODEL
    assert args['everyMinutes'] == 0 and args['quotaRounds'] == 1
    # Засечка журнала — до клада: круг стартует через секунду после добавления, а ответ
    # ищется от засечки, а не от клада.
    assert min(i for i, e in enumerate(events) if e[0] == 'cursor') < next(
        i for i, e in enumerate(events) if e[0] == 'tool' and e[2] == 'continuous_add')
    drops = [e for e in events if e[0] == 'tool' and e[2] == 'continuous_drop']
    assert drops and drops[0][1] == 'card-1' and drops[0][3] == {'goal': 'goal-1'}


def test_ask_via_box_keeps_goal_when_answer_not_awaited(sandbox, monkeypatch):
    """Не дождались ответа — цель на доске остаётся: живой круг добивает человек, не мы."""
    events = _box(monkeypatch, sandbox, {})                     # круг не кончится вовсе
    with pytest.raises(dsh_board.DshBoardPending, match='не ошибка'):
        dsh_board.dsh_board_ask('card-1', 'долгая работа', wait=True, timeout=0.05)
    assert [e for e in events if e[0] == 'tool' and e[2] == 'continuous_add']
    assert not [e for e in events if e[0] == 'tool' and e[2] == 'continuous_drop']


def test_ask_without_wait_goes_to_box_not_direct_prompt(sandbox, monkeypatch):
    """`ask` без `--wait` — тоже клад в бокс: прямой промпт встал бы мотором «руками»
    сверх числа моторов (24.11 — пятый мотор при четырёх)."""
    events = _box(monkeypatch, sandbox, {})
    assert dsh_board.dsh_board_ask('card-1', 'разведка', wait=False, timeout=5) == ''
    adds = [e for e in events if e[0] == 'tool' and e[2] == 'continuous_add']
    assert len(adds) == 1 and adds[0][3]['text'] == 'разведка'
    assert not sandbox.calls                                    # прямого промпта нет
    assert not [e for e in events if e[0] == 'wait']            # ответа не ждём


def test_box_clear_drops_only_done_goals_of_card(sandbox, monkeypatch):
    """Уборка после `dsh-board wait`: снимаются закрытые цели этой карточки, и только они."""
    goals = [{'id': 'g1', 'session': 'card-1', 'status': 'done'},
             {'id': 'g2', 'session': 'card-1-g2', 'status': 'done'},
             {'id': 'g3', 'session': 'card-1', 'status': 'active'},
             {'id': 'g4', 'session': 'card-2', 'status': 'done'}]
    monkeypatch.setattr(dsh_board, 'dsh_api_get', lambda route, **_kw: {'goals': goals})
    assert dsh_board.dsh_board_box_clear('card-1') == ['g1', 'g2']
    drops = [body['args'] for route, body in sandbox.posts if route == 'continuous-agent.tool']
    assert drops == [{'goal': 'g1'}, {'goal': 'g2'}]


def test_ask_box_resumes_interrupted_round_with_direct_prompt(sandbox, monkeypatch):
    """Оборванный круг продолжается прямым промптом — как раньше; цель — снята после ответа."""
    events = _box(monkeypatch, sandbox, {})
    probes = {'n': 0}

    def turn_reply(session, mark, asked, timeout, **_kw):
        events.append(('wait', session, asked, mark))
        probes['n'] += 1
        if probes['n'] == 1:
            return {'text': 'искал…', 'reason': 'interrupted', 'seq': 20}
        return {'text': 'готово', 'reason': 'completed', 'seq': 30}

    monkeypatch.setattr(dsh_board, 'dsh_session_turn_reply', turn_reply)
    answer = dsh_board.dsh_board_ask('card-1', 'задача', wait=True, timeout=5)
    assert answer == 'готово'
    prompts = [c for c in sandbox.calls if c[0] == 'session/prompt']   # продолжение — прямое
    assert prompts and prompts[0][1]['request']['content'][0]['text'] == dsh_board.DSH_BOARD_RESUME_TEXT
    assert [e for e in events if e[0] == 'tool' and e[2] == 'continuous_drop']


def test_ask_via_box_carries_images_as_base64(sandbox, monkeypatch, tmp_path):
    """Картинки едут целью: `{mediaType, data: base64, name}` — круг положит их в промпт."""
    shot = tmp_path / 'shot.png'
    shot.write_bytes(b'\x89PNG fake')
    events = _box(monkeypatch, sandbox, {'глянь скриншот': 'вот оно'})
    dsh_board.dsh_board_ask('card-1', 'глянь скриншот', wait=True, timeout=5, images=[str(shot)])
    args = next(e[3] for e in events if e[0] == 'tool' and e[2] == 'continuous_add')
    image = args['images'][0]
    assert image['mediaType'] == 'image/png' and image['name'] == 'shot.png'
    assert base64.b64decode(image['data']) == shot.read_bytes()


def test_fanout_places_in_box_order_and_waits_afterward(sandbox, monkeypatch):
    """`fanout`: клады по порядку задач, ждут — уже после них; цели сняты после ответов."""
    events = _box(monkeypatch, sandbox, {'первая': 'ответ-1', 'вторая': 'ответ-2'})
    rows = dsh_board.dsh_board_fanout([{'cwd': '/p/1', 'text': 'первая'},
                                       {'cwd': '/p/2', 'text': 'вторая'}], timeout=5)
    assert [r['answer'] for r in rows] == ['ответ-1', 'ответ-2']
    assert not any(r['error'] for r in rows)
    order = [e[3]['text'] for e in events if e[0] == 'tool' and e[2] == 'continuous_add']
    # текст клада — задача плюс постоянные правила в хвосте; порядок — по первой строке
    assert [line.split('\n', 1)[0] for line in order] == ['первая', 'вторая']   # порядок бокса — порядок задач
    last_add = max(i for i, e in enumerate(events) if e[0] == 'tool' and e[2] == 'continuous_add')
    first_wait = min(i for i, e in enumerate(events) if e[0] == 'wait')
    assert first_wait > last_add                               # нити ждут, а не заводят
    drops = sorted(e[3]['goal'] for e in events if e[0] == 'tool' and e[2] == 'continuous_drop')
    assert drops == ['goal-1', 'goal-2']


def test_fanout_error_task_keeps_goal_and_others_answer(sandbox, monkeypatch):
    """Сорвавшаяся задача — своей целью не рискует, других не роняет: ответ у каждой свой."""
    events = _box(monkeypatch, sandbox, {'первая': 'есть'})  # у «второй» круг не кончится
    rows = dsh_board.dsh_board_fanout([{'cwd': '/p/1', 'text': 'первая'},
                                       {'cwd': '/p/2', 'text': 'вторая'}], timeout=0.2)
    assert rows[0]['answer'] == 'есть' and not rows[0]['error']
    # Круг, не кончившийся в срок, — не сбой: error пуст, задача помечена «ещё идёт».
    assert rows[1]['error'] == '' and rows[1]['pending'] and rows[1]['session'] == 'card-2'
    drops = [e[3]['goal'] for e in events if e[0] == 'tool' and e[2] == 'continuous_drop']
    assert drops == ['goal-1']


def test_fanout_archive_task_archives_card_without_thread_crash(sandbox, monkeypatch):
    """`fanout` с `archive: true`: карточка убрана после ответа, нить ожидания не падает.

    Строка `archived.add` в нити пришла из `dsh_board_gc`, где множество заведено; в
    `fanout` его не было — после ответа тред крался с `NameError` (12.05), и ответ,
    уже собранный, тонул в трейсбэке.
    """
    import threading
    archived, thread_errors = [], []
    monkeypatch.setattr(dsh_board, 'dsh_session_archive', lambda session, **kw: archived.append(session))
    monkeypatch.setattr(threading, 'excepthook', lambda args: thread_errors.append(args.exc_value))
    _box(monkeypatch, sandbox, {'первая': 'готово'})
    rows = dsh_board.dsh_board_fanout([{'cwd': '/p/1', 'text': 'первая', 'archive': True}], timeout=5)
    assert rows[0]['answer'] == 'готово' and not rows[0]['error']
    assert archived == ['card-1']                            # заводили здесь — сюда и в архив
    assert thread_errors == []


# ── постоянные правила и надзор за проектом (ретроспектива 12.05) ──

_SNAP = {'path': '/repo', 'head': 'a3f9c21', 'dirty': ''}


def test_repo_guard_spots_head_shift_and_dirt(sandbox, monkeypatch):
    """Надзор: снимок сдвинулся — ⚠-строка с деталями; не сдвинулся — пусто."""
    monkeypatch.setattr(dsh_board, 'dsh_worktree_snapshot', lambda path: _SNAP)
    assert dsh_board.dsh_board_repo_guard({}) == ''                     # сравнивать не с чем
    assert dsh_board.dsh_board_repo_guard(_SNAP) == ''                  # проект не тронут
    monkeypatch.setattr(dsh_board, 'dsh_worktree_snapshot', lambda path: dict(_SNAP, head='b7d1e44'))
    line = dsh_board.dsh_board_repo_guard(_SNAP)
    assert line.startswith('⚠') and 'a3f9c21 → b7d1e44' in line and 'коммит' in line
    monkeypatch.setattr(dsh_board, 'dsh_worktree_snapshot',
                        lambda path: dict(_SNAP, dirty=' M a.py\n?? b.py'))
    line = dsh_board.dsh_board_repo_guard(_SNAP)
    assert line.startswith('⚠') and 'a.py' in line and 'b.py' in line
    # грязь человека была до круга и не менялась во время него — на карточку не пишут
    monkeypatch.setattr(dsh_board, 'dsh_worktree_snapshot', lambda path: dict(_SNAP, dirty=' M a.py'))
    assert dsh_board.dsh_board_repo_guard(dict(_SNAP, dirty=' M a.py')) == ''


def test_fanout_tasks_carry_standing_rules(sandbox, monkeypatch):
    """В промпте каждой задачи: про креды — всем; про «только читать» — тем, у кого нет копии."""
    monkeypatch.setattr(dsh_board, 'dsh_worktree_new', lambda cwd, title: _tree())
    events = _box(monkeypatch, sandbox, {'первая': 'раз', 'вторая': 'два'})
    rows = dsh_board.dsh_board_fanout([{'cwd': '/p/1', 'text': 'первая'},
                                       {'cwd': '/repo', 'text': 'вторая', 'worktree': True}], timeout=5)
    assert not any(r['error'] for r in rows)
    texts = [e[3]['text'] for e in events if e[0] == 'tool' and e[2] == 'continuous_add']
    assert 'THIS SESSION HAS NO REPOSITORY COPY' in texts[0] and 'NEVER guess' in texts[0]
    # у задачи с копией свой рабочий каталог: читаемость выкладки держит шапка, креды — при ней
    assert 'THIS SESSION HAS NO REPOSITORY COPY' not in texts[1] and 'NEVER guess' in texts[1]


def test_fanout_row_warns_about_edits_in_live_checkout(sandbox, monkeypatch):
    """Карточка без копии правила живую выкладку во время круга — ⚠ в строке и в тексте раздачи."""
    monkeypatch.setattr(dsh_board, 'dsh_worktree_snapshot',
                        lambda path: dict(_SNAP, dirty=' M a.py') if path == '/repo' else _SNAP)
    _box(monkeypatch, sandbox, {'первая': 'готово'})
    rows = dsh_board.dsh_board_fanout([{'cwd': '/p/1', 'text': 'первая'}], timeout=5)
    assert rows[0]['touched'].startswith('⚠') and 'a.py' in rows[0]['touched']
    assert '⚠ карточка без копии изменила проект' in dsh_board_cli._fanout_text(rows)


def test_cli_new_prompt_carries_rules_both_ways(sandbox, monkeypatch, capsys):
    """CLI `new --ask`: без `--worktree` — правило «проект только читать», с копией — только креды."""
    asked = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', lambda session, text, *a, **kw: asked.append(text) or 'ok')
    dsh_board_cli_main(['new', '/repo', 'debug', '--ask', 'найди причину', '--json'])
    assert 'THIS SESSION HAS NO REPOSITORY COPY' in asked[0] and 'NEVER guess' in asked[0]
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_new', lambda repo, name: _tree())
    dsh_board_cli_main(['new', '/repo', 'правка', '--worktree', '--ask', 'починь', '--json'])
    assert 'THIS SESSION HAS NO REPOSITORY COPY' not in asked[1] and 'NEVER guess' in asked[1]


def test_cli_ask_prompt_carries_rules_by_metadata(sandbox, monkeypatch, capsys):
    """Правила доходят и в продолжение: есть ли у карточки копия — берут из метаданных."""
    asked = []
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', lambda session, text, *a, **kw: asked.append(text) or 'ok')
    dsh_board_cli_main(['ask', 'card-1', 'ещё раз', '--json'])
    assert 'THIS SESSION HAS NO REPOSITORY COPY' in asked[0] and 'NEVER guess' in asked[0]
    _dsh_json(sandbox.meta, {'card-1': _tree()})        # карточка копийная: cwd копии — не выкладка
    dsh_board_cli_main(['ask', 'card-1', 'допиши тесты', '--json'])
    assert 'THIS SESSION HAS NO REPOSITORY COPY' not in asked[1] and 'NEVER guess' in asked[1]


def _box(monkeypatch, sandbox, answers):
    """Хост-эмулятор бокса: карточки, засечки, клады и снятия — в `events`, ответы — из `answers`.

    `answers` — {текст задачи: текст ответа}; задачи там, где её нет, ответа не дождутся.
    `events` — лента: ('session', body) завод карточек, ('cursor', карточка),
    ('tool', карточка, инструмент, аргументы), ('wait', карточка, текст, засечка).
    """
    events, goals, cards = [], [], {'n': 0}
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)

    def post(route, body, **_kw):
        if route == 'continuous-agent.session':
            cards['n'] += 1
            events.append(('session', body))
            return {'session': f"card-{cards['n']}"}
        if route == 'continuous-agent.tool':
            events.append(('tool', body['session'], body['name'], body['args']))
            if body['name'] == 'continuous_add':
                goals.append({'id': f"goal-{len(goals) + 1}", 'session': body['session'],
                              'text': body['args']['text']})
            return {'value': {'goals': list(goals)}}
        return {}

    def get(route, **_kw):
        return {'workspaces': [], 'robots': [], 'archived': [],
                'models': [MODEL], 'sessionModel': MODEL}

    def turn_reply(session, mark, asked, timeout, **_kw):
        events.append(('wait', session, asked, mark))
        # ключ — текст задачи; в промпте к задаче могут быть добавлены шапка копии и
        # постоянные правила — ищем ключ внутри собранного промпта, а не равенством
        wanted = ' '.join(str(asked).split())
        answer = next((v for k, v in answers.items() if k and ' '.join(k.split()) in wanted), None)
        if answer is None:
            return None                                    # круг ещё идёт — не дождались
        return {'text': answer, 'reason': 'completed', 'seq': mark + 1}

    monkeypatch.setattr(dsh_board, 'dsh_api_post', post)
    monkeypatch.setattr(dsh_board, 'dsh_api_get', get)
    monkeypatch.setattr(dsh_session, 'dsh_api_call',
                        lambda route, body, **_kw: sandbox.calls.append((route, body)) or {})
    monkeypatch.setattr(dsh_board, 'dsh_session_cursor',
                        lambda session, **_kw: events.append(('cursor', session)) or 11)
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_reply', turn_reply)
    return events


def _tree(path=COPY):
    return {'path': path, 'branch': 'dsh/pravka', 'root': '/repo'}


def _dsh_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding='utf-8')


# ── срок круга: чем мерить --timeout ──

def test_eta_measures_running_round_and_suggests_ceiling(sandbox, monkeypatch):
    """`eta`: круг идёт 10 мин, готовые круги этой карточки — 20 и 13 мин → потолок 15 мин."""
    import time
    now = time.time()
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_log', lambda session, rounds=0, **kw: [
        {'turn': 1, 'start': now - 2400, 'end': now - 1200},
        {'turn': 2, 'start': now - 1100, 'end': now - 300},
        {'turn': 3, 'start': now - 600, 'end': None}])

    eta = dsh_board.dsh_board_eta('card-1')

    assert eta['running'] and 590 <= eta['elapsed'] <= 610
    assert eta['rounds'] == [800, 1200] and eta['typical'] == 1000
    assert eta['suggest'] == 1500                      # медиана с запасом `DSH_BOARD_ETA_MARGIN`


def test_eta_without_finished_rounds_keeps_common_ceiling(sandbox, monkeypatch):
    """Карточка без готовых кругов: срок не выдумывается, остаётся общий потолок."""
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_log', lambda session, rounds=0, **kw: [])

    assert dsh_board.dsh_board_eta('card-1') == {'running': False, 'elapsed': 0, 'rounds': [],
                                                 'typical': 0, 'suggest': dsh_board.DSH_BOARD_WAIT_TIMEOUT}


def test_eta_young_running_round_is_measured_by_common_ceiling(sandbox, monkeypatch):
    """Первый круг свежей карточки идёт 10 мин: предлагают общий потолок, а не `elapsed × запас`."""
    import time
    now = time.time()
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_log', lambda session, rounds=0, **kw: [
        {'turn': 1, 'start': now - 600, 'end': None}])

    eta = dsh_board.dsh_board_eta('card-1')

    assert eta['running'] and eta['typical'] == 0
    assert eta['suggest'] == int(dsh_board.DSH_BOARD_WAIT_TIMEOUT * dsh_board.DSH_BOARD_ETA_MARGIN)


def test_eta_shows_latest_rounds_not_the_longest(sandbox, monkeypatch):
    """Показаны последние круги, а не самые долгие: длинный старый круг не вытесняет свежие."""
    import time
    now = time.time()
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_log', lambda session, rounds=0, **kw: [
        {'turn': 1, 'start': now - 5000, 'end': now - 3800},     # 1200 с — самый долгий
        {'turn': 2, 'start': now - 3000, 'end': now - 2900},
        {'turn': 3, 'start': now - 2000, 'end': now - 900},
        {'turn': 4, 'start': now - 800, 'end': now - 710}])

    eta = dsh_board.dsh_board_eta('card-1')

    assert eta['rounds'] == [90, 100, 1100] and eta['typical'] == 100
    assert eta['suggest'] == 150                       # 100 × запас, без оглядки на круг в 20 мин


# ── пара «задача — ответ» для проверки ──

def _verify_setup(sandbox, monkeypatch, pair, asked):
    """Проверяемая карточка — обычная (не копия): проверяющий встаёт в её каталог."""
    monkeypatch.setattr(dsh_board, 'dsh_session_find', lambda session, **kw: {'cwd': '/some/project'})
    monkeypatch.setattr(dsh_board, 'dsh_session_round_pair', lambda session, **kw: pair)
    monkeypatch.setattr(dsh_board, 'dsh_session_title', lambda item: 'правка')
    monkeypatch.setattr(dsh_board, 'dsh_board_ask', lambda session, text, *a, **kw: asked.append(text) or 'вердикт')
    monkeypatch.setattr(dsh_board, 'dsh_board_worktree_row', lambda session: {})


def test_verify_takes_task_from_journal_not_from_tail(sandbox, monkeypatch):
    """Задача далеко в журнале — вердикт всё равно ставится: пара берётся по всему журналу."""
    asked = []
    _verify_setup(sandbox, monkeypatch, {'task': 'собери статистику', 'answer': 'готово', 'via': 'user'}, asked)
    dsh_board.dsh_board_verify('card-1', base='x:1')
    assert 'собери статистику' in asked[0] and 'готово' in asked[0]
    assert 'NEVER guess' in asked[0]                              # постоянные правила — и проверяющему


def test_verify_without_task_in_journal_asks_for_it_by_words(sandbox, monkeypatch):
    """Ответ есть, задачи в журнале нет — ошибка говорит, что задачу можно назвать словами."""
    asked = []
    _verify_setup(sandbox, monkeypatch, {'task': '', 'answer': 'готово', 'via': ''}, asked)
    with pytest.raises(dsh_board.DshBoardError, match='--task'):
        dsh_board.dsh_board_verify('card-1', base='x:1')
    assert asked == []

    dsh_board.dsh_board_verify('card-1', task='сверь цифры отчёта', base='x:1')
    assert 'сверь цифры отчёта' in asked[0]


def test_working_line_gains_eta_only_when_asked():
    """Без `--eta` строка `working` не меняется; с ним — срок круга и потолок для `--timeout`."""
    row = {'motor': 2, 'session': 'card-1', 'title': 'ревью', 'goal': 'сверяй логи'}
    assert dsh_board_cli._working_text([row]) == 'мотор 2  ревью  — сверяй логи'
    line = dsh_board_cli._working_text([dict(row, running=True, elapsed=1200, typical=0, suggest=1800)])
    assert 'круг идёт 20 мин, готовых кругов ещё не было, --timeout 1800' in line


def test_working_line_shows_queue_after_busy_motors():
    from dsh_.dsh_board_cli import _working_line
    rows = [{'motor': i, 'session': f's{i}', 'goal': 'g', 'title': ''} for i in (1, 2, 3, 4)]
    assert _working_line({'working': rows, 'capacity': 4, 'queued': 2}).startswith('DSH 4/4 +2: ')
    assert _working_line({'working': rows, 'capacity': 4, 'queued': 0}).startswith('DSH 4/4: ')
    assert _working_line({'working': [], 'capacity': 4}) == 'DSH 0/4'


# ── отмена карточки: круг и очередь ──

def _cancel_host(sandbox, monkeypatch, *, next_step=(), next_turn=(), running=False, cold=False):
    """Хост с очередью карточки: `session/projections` отдаёт `inbox`, `updateQueue` снимает.

    `cold` — агент не прикреплён, `session/cancel` отвечает `session/not-found` (так бывает
    у карточки, чей промпт просто лежит в очереди); `running` — список хоста показывает круг.
    """
    state = {'next-turn': [dict(m) for m in next_turn], 'next-step': [dict(m) for m in next_step]}

    def call(route, body, **_kw):
        sandbox.calls.append((route, body))
        if route == 'session/projections':
            return {'asOfSeq': 14, 'values': {'inbox': {k: list(v) for k, v in state.items()}}}
        if route == 'session/updateQueue':
            gone = body['request']['itemId']
            for target in state.values():
                target[:] = [m for m in target if m.get('id') != gone]
            return {'accepted': True}
        return {}

    def cancel(session, **_kw):
        sandbox.calls.append(('session/cancel', {'sessionId': session}))
        if cold:
            raise dsh_board.DshApiError('session/not-found: карточка не прикреплена')
        return {}

    monkeypatch.setattr(dsh_board, 'dsh_api_call', call)
    monkeypatch.setattr(dsh_board, 'dsh_session_find',
                        lambda session, **kw: {'sessionId': session, 'running': running})
    monkeypatch.setattr(dsh_board, 'dsh_session_cancel', cancel)
    monkeypatch.setattr(dsh_board, 'dsh_board_box_drop', lambda session, **kw: [])
    monkeypatch.setattr(dsh_board, 'dsh_session_archive',
                        lambda session, **kw: sandbox.calls.append(('workspace/archiveSession',
                                                                    {'sessionId': session})) or [])
    return state


def test_cancel_queued_card_removes_parked_prompt(sandbox, monkeypatch):
    """`session/cancel` очередь бережёт (`keepInbox`) — снятый с глаз промпт всё равно пошёл бы.

    Отмена обязана снять его из `inbox` карточки (`session/updateQueue`, действие `remove`),
    иначе «отменённая» карточка дождётся свободного мотора и начнёт круг.
    """
    state = _cancel_host(sandbox, monkeypatch, next_step=[{'id': 'parked-1'}], cold=True)
    result = dsh_board.dsh_board_cancel('continuous-card')
    assert result == {'stopped': False, 'removed': ['parked-1'], 'dropped': []}
    removals = [c for c in sandbox.calls if c[0] == 'session/updateQueue']
    assert len(removals) == 1                          # второй заход очереди пуст — дублей нет
    assert removals[0][1]['request'] == {'sessionId': 'continuous-card', 'itemId': 'parked-1',
                                         'action': {'kind': 'remove'}}
    assert state['next-step'] == []


def test_cancel_running_card_interrupts_round(sandbox, monkeypatch):
    """Идущий круг прерван `session/cancel`, а ждущий после него промпт снят с очереди."""
    _cancel_host(sandbox, monkeypatch, next_turn=[{'id': 'wait-1'}], running=True)
    result = dsh_board.dsh_board_cancel('continuous-card')
    assert result == {'stopped': True, 'removed': ['wait-1'], 'dropped': []}
    assert ('session/cancel', {'sessionId': 'continuous-card'}) in sandbox.calls


def test_cancel_without_round_and_queue_is_empty(sandbox, monkeypatch):
    """Ни круга, ни очереди — отмена молчалива и безопасна: `{'stopped': False, 'removed': [], 'dropped': []}`."""
    _cancel_host(sandbox, monkeypatch, cold=True)
    assert dsh_board.dsh_board_cancel('continuous-card') == {'stopped': False, 'removed': [], 'dropped': []}


def test_cancel_unknown_card_raises(sandbox, monkeypatch):
    """Опечатка в id — ошибка хоста, а не «нечего отменять»: молча съеденная опечатка дороже."""
    def call(route, body, **_kw):
        sandbox.calls.append((route, body))
        return None                                    # проекции нет — карточки на хосте нет

    def cancel(session, **_kw):
        raise dsh_board.DshApiError('session/not-found: карточки нет')

    monkeypatch.setattr(dsh_board, 'dsh_api_call', call)
    monkeypatch.setattr(dsh_board, 'dsh_session_find', lambda session, **kw: {})
    monkeypatch.setattr(dsh_board, 'dsh_session_cancel', cancel)
    with pytest.raises(dsh_board.DshApiError, match='not-found'):
        dsh_board.dsh_board_cancel('continuous-нет-такой')


def test_archive_cancels_queued_before_archiving(sandbox, monkeypatch):
    """Архив промпт из очереди не снимает — archive сначала отменяет, потом убирает в архив."""
    _cancel_host(sandbox, monkeypatch, next_step=[{'id': 'parked-1'}], cold=True)
    sandbox.home.mkdir(exist_ok=True)                 # DSH_HOME в tmp создаётся лениво, как в бою
    dsh_wait_mark = sandbox.home / 'dsh-board.expected.json'
    dsh_wait_mark.write_text('{"continuous-card": {"owner": "orch-1", "at": 1}}')

    result = dsh_board.dsh_board_archive('continuous-card')

    assert result['removed'] == ['parked-1']
    routes = [c[0] for c in sandbox.calls]
    assert routes.index('session/updateQueue') < routes.index('workspace/archiveSession')
    assert json.loads(dsh_wait_mark.read_text()) == {}    # метка снята — в архиве ждать нечего


def test_cli_cancel_reports_what_it_stopped(sandbox, monkeypatch, capsys):
    """CLI `cancel` словами говорит, что сделал: круг, очередь — или что отменять было нечего."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_cancel',
                        lambda session, **kw: {'stopped': True, 'removed': ['a', 'b'], 'dropped': []})
    assert dsh_board_cli_main(['cancel', 'continuous-card']) == 0
    assert capsys.readouterr().out.strip() == 'прерван идущий круг; снято из очереди: 2'

    monkeypatch.setattr(dsh_board_cli, 'dsh_board_cancel',
                        lambda session, **kw: {'stopped': False, 'removed': [], 'dropped': []})
    assert dsh_board_cli_main(['cancel', 'continuous-card']) == 0
    assert capsys.readouterr().out.strip() == 'нечего отменять'


def test_fit_motors_numbers_in_a_row_and_queues_the_excess():
    from dsh_.dsh_board import _fit_motors
    rows = [{'session': f's{i}', 'motor': min(i, 4), 'model': 'a', 'goal': '', 'title': f't{i}'} for i in range(1, 9)]
    fit = _fit_motors({'capacity': 6, 'queued': 0, 'waiting': [], 'working': rows})
    assert [row['motor'] for row in fit['working']] == [1, 2, 3, 4, 5, 6]
    assert fit['queued'] == 2 and [row['session'] for row in fit['waiting']] == ['s7', 's8']


def test_fit_motors_uses_host_slots():
    from dsh_.dsh_board import _fit_motors
    rows = [{'session': 'a', 'motor': 1, 'slot': 5, 'goal': '', 'title': 'a'},
            {'session': 'b', 'motor': 1, 'slot': 1, 'goal': '', 'title': 'b'},
            {'session': 'c', 'motor': 4, 'slot': 0, 'goal': '', 'title': 'c'}]
    fit = _fit_motors({'capacity': 6, 'queued': 0, 'waiting': [], 'working': rows})
    assert [row['motor'] for row in fit['working']] == [1, 5]
    assert fit['queued'] == 1 and fit['waiting'][0]['session'] == 'c'


# ── мёртвый круг: обрыв, который не поднял revive ──

def _cut_board(sandbox, monkeypatch, card='card-1', seq=42, cut_ago=300):
    """Робот-карточка с оборванным хвостом журнала — набор замеров для `revive`/мёртвости."""
    import time
    monkeypatch.setattr(dsh_session, 'dsh_api_call',
                        lambda route, body, **_kw: sandbox.calls.append((route, body)) or {})
    monkeypatch.setattr(dsh_board, 'dsh_api_get', lambda route, **kw: {
        'workspaces': [], 'robots': [card], 'archived': [],
        'models': [MODEL], 'sessionModel': MODEL})
    monkeypatch.setattr(dsh_board, 'dsh_session_list', lambda **kw: [
        {'sessionId': card, 'running': False, 'updatedAt': (time.time() - cut_ago) * 1000}])
    monkeypatch.setattr(dsh_board, 'dsh_session_history', lambda s, span=2, **kw: [
        {'type': 'turn/end', 'seq': seq, 'time': (time.time() - cut_ago) * 1000,
         'data': {'reason': {'kind': 'interrupted'}}}])


def test_ask_wait_names_dead_round_instead_of_pending(sandbox, monkeypatch):
    """02.12: хост перезапустился посреди круга, промпт продолжения не дошёл — вместо
    «ещё работает» до бесконечности `ask --wait` обязан назвать круг мёртвым."""
    events = _box(monkeypatch, sandbox, {})
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_reply', lambda *a, **kw: None)
    monkeypatch.setattr(dsh_board, 'dsh_wait_dead_rounds',
                        lambda sessions, marked_at=None, **kw: [{'session': 'card-1', 'title': 'card-1'}])

    with pytest.raises(dsh_board.DshBoardDead) as got:
        dsh_board.dsh_board_ask('card-1', 'мёртвая задача', wait=True, timeout=5)

    assert got.value.session == 'card-1' and 'dsh-board revive' in str(got.value)
    # Круг не поднят — цель оставляем на доске, как при pending: решать человеку.
    assert [e for e in events if e[0] == 'tool' and e[2] == 'continuous_add']
    assert not [e for e in events if e[0] == 'tool' and e[2] == 'continuous_drop']


def test_ask_wait_still_pending_when_round_is_alive(sandbox, monkeypatch):
    """Круг жив (мёртвости нет) — прежний исход: pending, это не ошибка."""
    events = _box(monkeypatch, sandbox, {})
    monkeypatch.setattr(dsh_board, 'dsh_wait_dead_rounds', lambda *a, **kw: [])

    with pytest.raises(dsh_board.DshBoardPending, match='не ошибка'):
        dsh_board.dsh_board_ask('card-1', 'долгая работа', wait=True, timeout=0.05)

    assert [e for e in events if e[0] == 'tool' and e[2] == 'continuous_add']


def test_resume_rearms_wait_marks_of_revived_round(sandbox, monkeypatch):
    """02.12: после revive ждун сессии сказал «ждать было нечего» — возобновлённый круг
    обязан вернуть карточку заводиле: перевзвод метки при продолжении."""
    from dsh_ import dsh_saving, dsh_wait
    _cut_board(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('card-1', owner='orch-7')

    rows = dsh_board.dsh_board_resume(base='http://h')

    assert [row['session'] for row in rows] == ['card-1']
    assert dsh_wait.dsh_wait_pending('orch-7') == ['card-1']
    prompts = [c for c in sandbox.calls if c[0] == 'session/prompt']
    assert prompts and prompts[0][1]['request']['content'][0]['text'] == dsh_board.DSH_BOARD_RESUME_TEXT


def test_resume_keeps_owner_of_still_waited_card(sandbox, monkeypatch):
    """Метка ещё на месте — хозяина не переписываем: ждун тот же, что и был."""
    from dsh_ import dsh_saving, dsh_wait
    _cut_board(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('card-1', owner='orch-7')
    dsh_wait.dsh_wait_expect('card-1', owner='orch-8')

    dsh_board.dsh_board_resume(base='http://h')

    assert dsh_wait.dsh_wait_pending('orch-8') == ['card-1']
    assert dsh_wait.dsh_wait_pending('orch-7') == []


def test_resume_dry_touches_nothing(sandbox, monkeypatch):
    """`--dry` — только посмотреть: ни промпта, ни меток."""
    from dsh_ import dsh_saving, dsh_wait
    _cut_board(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('card-1', owner='orch-7')

    rows = dsh_board.dsh_board_resume(dry=True, base='http://h')

    assert [row['session'] for row in rows] == ['card-1']
    assert not sandbox.calls
    assert dsh_wait.dsh_wait_pending('orch-7') == []


def test_cli_wait_reports_dead_card_with_exit_4(sandbox, monkeypatch, capsys):
    """CLI `wait`: мёртвая карточка — строка 💀 с путем копии и выход 4; ответы — как были."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run', lambda *a, **kw: [
        {'session': 'card-8', 'title': 'обзор', 'out': '', 'brief': '', 'dead': True}])
    _dsh_json(sandbox.meta, {'card-8': _tree()})
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_dirt', lambda path: ['x.py'])

    rc = dsh_board_cli_main(['wait', '--out-dir', str(sandbox.tmp / 'out'), '--session', 'o1'])

    assert rc == 4
    out = capsys.readouterr().out
    assert '💀 обзор — card-8' in out and 'dsh-board revive' in out
    assert '/repo/.claude/worktrees/dsh-pravka' in out       # состояние копии — приговором вслед


def test_cli_ask_dead_round_exits_4(sandbox, monkeypatch, capsys):
    """`ask --wait` на мёртвом круге: 💀 в stdout (оркестратор читает stdout), код 4."""
    _box(monkeypatch, sandbox, {})
    monkeypatch.setattr(dsh_board, 'dsh_session_turn_reply', lambda *a, **kw: None)
    monkeypatch.setattr(dsh_board, 'dsh_wait_dead_rounds',
                        lambda *a, **kw: [{'session': 'card-1', 'title': 'card-1'}])

    rc = dsh_board_cli_main(['ask', 'card-1', 'задача', '--wait', '--timeout', '5'])

    assert rc == 4
    out = capsys.readouterr().out
    assert '💀' in out and 'dsh-board revive' in out


# ── ответ без SUMMARY: ход, оборванный на полумысли (грабель 02.12) ──

def test_brief_rule_is_recognized_by_the_same_constant():
    """Требование формата узнано по той же `DSH_BOARD_BRIEF_ASK`, которой его дописывают."""
    assert dsh_board.dsh_board_brief_demanded('сделай задачу' + dsh_board.DSH_BOARD_BRIEF_ASK)
    assert not dsh_board.dsh_board_brief_demanded('сделай задачу')
    assert not dsh_board.dsh_board_brief_demanded('')


def test_summary_line_is_recognized_by_the_brief_parser():
    """Строка итога — тем же разбором, что выжимает `dsh_board_brief`: и «SUMMARY:», и старый «ИТОГ»."""
    assert not dsh_board.dsh_board_brief_missing('SUMMARY: tests are green\n\nran the full suite')
    assert not dsh_board.dsh_board_brief_missing('**SUMMARY**: сделал\n\nдетали')
    assert not dsh_board.dsh_board_brief_missing('ИТОГ: сделано\n\nдетали')
    assert dsh_board.dsh_board_brief_missing('Let me re-read `dsh_session_turn_reply` precisely:')
    assert dsh_board.dsh_board_brief_missing('')


def test_ask_puts_the_format_demand_on_the_wait_mark(sandbox, monkeypatch):
    """`ask` без ожидания передаёт требование формата ждуну: на метке флаг `fmt`."""
    from dsh_ import dsh_wait
    _box(monkeypatch, sandbox, {})
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-11')

    dsh_board.dsh_board_ask('card-1', 'проверь тесты' + dsh_board.DSH_BOARD_BRIEF_ASK, timeout=5)
    dsh_board.dsh_board_ask('card-2', 'просто реплика', timeout=5)

    marks = json.loads((sandbox.home / dsh_wait.DSH_WAIT_FILE).read_text(encoding='utf-8'))
    assert marks['card-1'].get('fmt') == 1
    assert 'fmt' not in marks['card-2']


def test_cli_wait_flags_half_answer_with_exit_5(sandbox, monkeypatch, capsys):
    """CLI `wait`: ответ без требуемого итога — ⚠ с подсказкой допросить карточку, выход 5."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run', lambda *a, **kw: [
        {'session': 'card-9', 'title': 'обзор', 'out': str(sandbox.tmp / 'out' / 'card-9.md'),
         'brief': 'Let me re-read `x` precisely:', 'incomplete': True}])

    rc = dsh_board_cli_main(['wait', '--out-dir', str(sandbox.tmp / 'out'), '--session', 'o1'])

    assert rc == 5
    out = capsys.readouterr().out
    assert '⚠ обзор — ответ без SUMMARY' in out
    assert 'dsh-board ask card-9 "continue the task to completion"' in out
    assert 'Let me re-read `x` precisely:' in out        # и выжимка того, что пришло вместо ответа


def test_cli_wait_keeps_exit_4_when_a_round_is_also_dead(sandbox, monkeypatch):
    """Мёртвый круг серьёзнее полумысли: ответа по нему не будет вовсе — решает код 4."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run', lambda *a, **kw: [
        {'session': 'card-9', 'title': 'обзор', 'out': '/tmp/card-9.md',
         'brief': 'half', 'incomplete': True},
        {'session': 'card-8', 'title': 'сборка', 'out': '', 'brief': '', 'dead': True}])

    assert dsh_board_cli_main(['wait', '--out-dir', str(sandbox.tmp / 'out'), '--session', 'o1']) == 4


def test_cli_ask_wait_half_answer_exits_5(sandbox, monkeypatch, capsys):
    """`ask --wait --out` (промпт с правилом формата): полумысль — ⚠, файл на месте, выход 5."""
    _box(monkeypatch, sandbox, {'прогони тесты' + dsh_board.DSH_BOARD_BRIEF_ASK:
                                'Let me re-read `pytest` first:'})
    out_file = sandbox.tmp / 'a.md'

    rc = dsh_board_cli_main(['ask', 'card-1', 'прогони тесты', '--wait', '--out', str(out_file)])

    assert rc == 5
    assert out_file.read_text(encoding='utf-8') == 'Let me re-read `pytest` first:'
    out = capsys.readouterr().out
    assert '⚠ card-1 — ответ без SUMMARY' in out
    assert 'dsh-board ask card-1 "continue the task to completion"' in out


def test_cli_ask_without_format_rule_exits_0(sandbox, monkeypatch, capsys):
    """Прямой промпт (без `--out`) итога не просил: ответ без SUMMARY нормален — код 0, ни ⚠."""
    _box(monkeypatch, sandbox, {'расскажи про логи': 'Ничего не нашёл.'})

    rc = dsh_board_cli_main(['ask', 'card-1', 'расскажи про логи', '--wait'])

    assert rc == 0
    assert '⚠' not in capsys.readouterr().out


def test_model_freest_picks_model_with_free_motors():
    """Две модели, у gx10-2 все 4 мотора заняты — задача идёт на gx10-1, а не в очередь."""
    from dsh_.dsh_board import dsh_board_model_freest
    a, b = {'provider': 'gx10-2', 'model': 'Q'}, {'provider': 'gx10-1', 'model': 'Q'}
    state = {'models': [a, b], 'motors': [{'provider': 'gx10-1', 'model': 'Q', 'motors': 2}],
             'chain': [{'model': a}] * 4}
    assert dsh_board_model_freest(state) == b
    state['chain'] = [{'model': a}] * 4 + [{'model': b}] * 2      # обе заняты: у gx10-2 0, у gx10-1 0
    assert dsh_board_model_freest(state) == a                       # поровну — первая
    state['chain'] = []
    assert dsh_board_model_freest(state) == a                       # пусто: 4 свободных против 2


def test_model_of_with_two_models_is_not_none(monkeypatch):
    from dsh_ import dsh_board
    a, b = {'provider': 'gx10-2', 'model': 'Q'}, {'provider': 'gx10-1', 'model': 'Q'}
    monkeypatch.setattr(dsh_board, 'dsh_board_state', lambda *a_, **k: {
        'models': [a, b], 'motors': [], 'chain': [{'model': a}] * 4})
    assert dsh_board.dsh_board_model_of('s') == b


# ── оборванный ответ: правило одно на всех, продолжение — через доску (грабель 03.12) ──

def test_answer_rule_names_the_break():
    """Правило отвечает одной причиной: пусто/без итога — 'нет SUMMARY', хвост на «:» — точнее."""
    ask = dsh_board.DSH_BOARD_BRIEF_ASK
    assert dsh_board.dsh_board_answer_incomplete('Fixing a typo in a comment', ask) == 'нет SUMMARY'
    assert dsh_board.dsh_board_answer_incomplete('Final diff review, then commit:', ask) == 'нет SUMMARY'
    assert dsh_board.dsh_board_answer_incomplete('', ask) == 'нет SUMMARY'
    assert dsh_board.dsh_board_answer_incomplete('SUMMARY: обзор готов\n\nCommit:', ask) == 'обрван на ":"'
    assert dsh_board.dsh_board_answer_incomplete('SUMMARY: обзор**:\n', ask) == 'обрван на ":"'
    assert not dsh_board.dsh_board_answer_incomplete('SUMMARY: готово\n\nдетали', ask)
    assert not dsh_board.dsh_board_answer_incomplete('Ничего не нашёл:', '')    # формат не требовали
    assert not dsh_board.dsh_board_answer_incomplete('', '')                    # ответа и не ждали


def _half_answer_board(sandbox, monkeypatch, card='card-1', seq=42, ago=300, kind='error',
                       answer='Final diff review, then commit:', goals=(), tail=(), events=None,
                       pairs=None):
    """Робот-карточка, круг которой кончился причиной `kind`; ответ — половина мысли, его никто не ждёт.

    Хвост журнала — «нормальный» `turn/end` (не `interrupted`): для бокса задача кажется
    сделанной. Пара кругов подставная: задача-клад доски с требованием формата; вызовы
    пары считаются в `pairs` — дешёвый фильтр обязан проходить без него.
    """
    import time
    posts = []

    def post(route, body, **_kw):
        posts.append((route, body))
        if route == 'continuous-agent.tool':
            return {'value': {'goals': [{'id': 'goal-9', 'session': card,
                                         'text': body['args']['text'], 'status': 'active'}]}}
        return {}

    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)
    monkeypatch.setattr(dsh_board, 'dsh_api_post', post)
    monkeypatch.setattr(dsh_board, 'dsh_api_get', lambda route, **kw: {
        'workspaces': [], 'robots': [card], 'archived': [], 'goals': list(goals),
        'models': [MODEL], 'sessionModel': MODEL})
    monkeypatch.setattr(dsh_board, 'dsh_session_list', lambda **kw: [
        {'sessionId': card, 'running': False, 'updatedAt': (time.time() - ago) * 1000}])
    end = {'type': 'turn/end', 'seq': seq, 'time': (time.time() - ago) * 1000,
           'data': {'reason': {'kind': kind}}}
    history = events if events is not None else [end] + list(tail)
    monkeypatch.setattr(dsh_board, 'dsh_session_history', lambda s, span=2, **kw: list(history))
    monkeypatch.setattr(dsh_board, 'dsh_session_cursor', lambda session, **_kw: 11)

    def pair(session, **_kw):
        if pairs is not None:
            pairs.append(session)
        return {'task': 'доведи задачу' + dsh_board.DSH_BOARD_BRIEF_ASK, 'answer': answer, 'via': 'goal'}

    monkeypatch.setattr(dsh_board, 'dsh_session_round_pair', pair)
    monkeypatch.setattr(dsh_session, 'dsh_api_call',
                        lambda route, body, **_kw: sandbox.calls.append((route, body)) or {})
    return posts


def test_resume_dry_lists_cut_answer_rounds(sandbox, monkeypatch):
    """`revive --dry` видит круг, конченный сетевой ошибкой с половинным ответом: строка с причиной.

    03.12: весь ответ — «…then commit:», а прежний `revive` таких не видел вовсе:
    `turn/end` не `interrupted` — значит, «не оборван». Копия репо — при строке.
    """
    posts = _half_answer_board(sandbox, monkeypatch)
    _dsh_json(sandbox.meta, {'card-1': _tree()})

    rows = dsh_board.dsh_board_resume(dry=True, base='http://h')

    assert len(rows) == 1 and rows[0]['session'] == 'card-1'
    assert rows[0]['reason'] == 'нет SUMMARY' and rows[0]['worktree'] == COPY
    assert not posts and not sandbox.calls                    # `--dry` — только посмотреть


def test_resume_continues_cut_answer_on_board_not_by_prompt(sandbox, monkeypatch):
    """Продолжение оборванного ответа — клад в бокс (`quotaRounds: 1`), а не прямой промпт.

    Прямой промпт спящей карточке лёг бы в журнал и круг бы не начал — та чёрная дыра,
    в которую пропала ручная подсказка 03.12. Ждун заводилы перевзводится с `fmt`.
    """
    from dsh_ import dsh_saving, dsh_wait
    posts = _half_answer_board(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('card-1', owner='orch-7')

    rows = dsh_board.dsh_board_resume(base='http://h')

    adds = [body for route, body in posts if route == 'continuous-agent.tool']
    assert len(adds) == 1 and adds[0]['name'] == 'continuous_add'
    assert adds[0]['args']['text'].startswith(dsh_board.DSH_BOARD_CONTINUE_TEXT)
    assert adds[0]['args']['model'] == MODEL and adds[0]['args']['quotaRounds'] == 1
    assert not [c for c in sandbox.calls if c[0] == 'session/prompt']     # молчаливой дыры нет
    assert dsh_wait.dsh_wait_pending('orch-7') == ['card-1']              # ждун вернулся к заводиле
    assert dsh_board.dsh_board_resume(base='http://h') == []              # второй проход не трогает


def test_resume_skips_card_with_live_goal(sandbox, monkeypatch):
    """На доске незакрытая цель карточки — продолжение поставит очередь, не `revive`."""
    _half_answer_board(sandbox, monkeypatch,
                       goals=[{'id': 'g1', 'session': 'card-1', 'status': 'active'}])
    assert dsh_board.dsh_board_resume(dry=True, base='http://h') == []


def test_resume_skips_round_someone_already_continued(sandbox, monkeypatch):
    """После конца круга карточку уже тронули — репликой человека или кладом доски: обрыв не наш."""
    _half_answer_board(sandbox, monkeypatch, tail=[
        {'type': 'user/message', 'seq': 43, 'data': {'source': {'kind': 'user'}}}])
    assert dsh_board.dsh_board_resume(dry=True, base='http://h') == []
    _half_answer_board(sandbox, monkeypatch, tail=[
        {'type': 'agent/inbox/spliced', 'seq': 43, 'data': {'target': 'next-turn', 'text': 'продолжай'}}])
    assert dsh_board.dsh_board_resume(dry=True, base='http://h') == []


def test_resume_does_not_page_completed_round_with_reply(sandbox, monkeypatch):
    """`completed` с репликой в окне — целый круг: до страницы журнала `revive` не доходит.

    Иначе ручное `--dry` по хосту на 577 карточек было бы по кругу страниц на каждую.
    """
    import time
    pairs = []
    _half_answer_board(sandbox, monkeypatch, kind='completed', pairs=pairs, events=[
        {'type': 'assistant/message', 'seq': 40, 'data': {'text': 'SUMMARY: готово'}},
        {'type': 'turn/end', 'seq': 42, 'time': time.time() * 1000,
         'data': {'reason': {'kind': 'completed'}}}])

    assert dsh_board.dsh_board_resume(dry=True, base='http://h') == []
    assert not pairs                                          # и пару кругов не собирали


def test_resume_reports_refused_place_instead_of_swallowing(sandbox, monkeypatch):
    """Клад не лёг (карточка не жива) — `revive` называет причину с подсказкой, а не молчит.

    Прежний тихий промпт в этом месте и был чёрной дырой; теперь строка с `error`,
    метка не снята — следующий вызов попробует снова.
    """
    _half_answer_board(sandbox, monkeypatch)

    def tool(session, name, args, *, base=None):
        raise dsh_board.DshApiError(f'robot {session} is not live')

    monkeypatch.setattr(dsh_board, 'dsh_board_tool', tool)

    rows = dsh_board.dsh_board_resume(base='http://h')

    assert '--model' in rows[0]['error'] and 'не жива' in rows[0]['error']
    assert dsh_board.dsh_board_resume(base='http://h') != []  # обрыв не снят — попробует снова


def test_box_place_refuses_when_model_not_named(sandbox, monkeypatch):
    """Модель карточки не названа — цель шла бы «неположенной»: громкий отказ с подсказкой `add`."""
    monkeypatch.setattr(dsh_board, 'dsh_board_model_of', lambda session, **kw: None)
    monkeypatch.setattr(dsh_board, 'dsh_session_cursor', lambda session, **_kw: 11)

    with pytest.raises(dsh_board.DshBoardError, match='--model'):
        dsh_board.dsh_board_ask('card-1', 'задача', timeout=5)
    assert not sandbox.calls                                  # прямого промпта вместо клада нет


def test_box_place_refuses_when_card_not_live(sandbox, monkeypatch):
    """Доска не принимает задачу от мёртвого агента (`not live`) — отказ с подсказкой, не промпт."""
    monkeypatch.setattr(dsh_board, 'dsh_board_model_of', lambda session, **kw: MODEL)
    monkeypatch.setattr(dsh_board, 'dsh_session_cursor', lambda session, **_kw: 11)
    monkeypatch.setattr(dsh_session, 'dsh_api_call',
                        lambda route, body, **_kw: sandbox.calls.append((route, body)) or {})

    def tool(session, name, args, *, base=None):
        raise dsh_board.DshApiError(f'robot {session} is not live')

    monkeypatch.setattr(dsh_board, 'dsh_board_tool', tool)

    with pytest.raises(dsh_board.DshBoardError, match='не жива'):
        dsh_board.dsh_board_ask('card-1', 'задача', timeout=5)
    assert not [c for c in sandbox.calls if c[0] == 'session/prompt']


def test_fanout_flags_half_answer_in_results(sandbox, monkeypatch):
    """`fanout` сам замечает половину мысли в ответе: строка с `incomplete` и причиной."""
    ask = dsh_board.DSH_BOARD_BRIEF_ASK
    _box(monkeypatch, sandbox, {'первая' + ask: 'SUMMARY: ровно\n\nCommit:',
                               'вторая' + ask: 'SUMMARY: ок\n\nготово'})
    rows = dsh_board.dsh_board_fanout([{'cwd': '/p/1', 'text': 'первая' + ask},
                                       {'cwd': '/p/2', 'text': 'вторая' + ask}], 5)
    assert rows[0].get('incomplete') and rows[0]['reason'] == 'обрван на ":"'
    assert not rows[1].get('incomplete')


def test_cli_fanout_with_out_dir_exits_5_on_cut_answer(sandbox, monkeypatch, capsys):
    """CLI `fanout --out-dir`: оборванный ответ — ⚠ с подсказкой в сводке, файл цел, выход 5."""
    tasks = sandbox.tmp / 'tasks.json'
    tasks.write_text(json.dumps([{'text': 'раз'}, {'text': 'два'}]), encoding='utf-8')
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_same', lambda *a, **kw: False)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_fanout',
                        lambda task_list, timeout, on_start=None, on_done=None, **kw: [
                            {'session': 'card-1', 'error': '', 'answer': 'SUMMARY: ок\n\nготово'},
                            {'session': 'card-2', 'error': '', 'answer': 'SUMMARY: ок\n\nCommit:',
                             'incomplete': True, 'reason': 'обрван на ":"'}])

    rc = dsh_board_cli_main(['fanout', str(tasks), '--out-dir', str(sandbox.tmp / 'out'), '--timeout', '5'])

    out = capsys.readouterr().out
    assert rc == 5
    assert '⚠ card-2 — ответ оборван на ":"' in out
    assert 'dsh-board ask card-2 "continue the task to completion"' in out
    assert 'полный ответ' in out                              # файл с тем, что пришло, — на месте


def test_cli_collect_flags_cut_answer_with_exit_5(sandbox, monkeypatch, capsys):
    """CLI `collect`: дописанный без итога ответ — ⚠ в сводке раздачи, выход 5.

    Журнал настоящий: строки закрыты `fanout`-ом до правки (`_flag_done_answers` их
    добирает правилом), хост трогать нечего — все карточки уже `done`."""
    from dsh_ import dsh_fanout_log
    out_dir = str(sandbox.tmp / 'out')
    answers = ['Fixing a typo in a comment:Final diff review, then commit:', 'SUMMARY: мало\n\nдетали']
    for n, answer in enumerate(answers):
        dsh_fanout_log.dsh_fanout_log_start(
            out_dir, n, {'session': f'card-{n + 1}'}, 'а' if n == 0 else 'б',
            ('раз' if n else 'два') + dsh_board.DSH_BOARD_BRIEF_ASK)
        dsh_fanout_log.dsh_fanout_log_done(out_dir, n, {'answer': answer})
    monkeypatch.setattr(dsh_board, 'dsh_board_working', lambda **kw: [])

    rc = dsh_board_cli_main(['collect', out_dir])

    out = capsys.readouterr().out
    assert rc == 5
    assert '⚠ а — ответ без SUMMARY' in out
    assert '⚠ б —' not in out                                # годный ответ — без пометки


def test_cli_wait_names_colon_break(sandbox, monkeypatch, capsys):
    """CLI `wait` с `reason` от правила: подсказка говорит про «:», а не про отсутствующий итог."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_wait_run', lambda *a, **kw: [
        {'session': 'card-9', 'title': 'обзор', 'out': str(sandbox.tmp / 'c9.md'),
         'brief': 'Commit:', 'incomplete': True, 'reason': 'обрван на ":"'}])

    rc = dsh_board_cli_main(['wait', '--out-dir', str(sandbox.tmp / 'out'), '--session', 'o1'])

    assert rc == 5
    assert '⚠ обзор — ответ оборван на ":"' in capsys.readouterr().out


def test_cli_revive_names_reason_and_dirty_copy(sandbox, monkeypatch, capsys):
    """CLI `revive --dry`: строка карточки — с причиной обрыва; у worktree-карточки — грязь копии."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_resume', lambda dry=False, **kw: [
        {'session': 'card-1', 'title': 'обзор', 'reason': 'нет SUMMARY', 'worktree': COPY},
        {'session': 'card-2', 'title': 'сборка', 'reason': 'interrupted'}])
    _dsh_json(sandbox.meta, {'card-1': _tree()})
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_dirt', lambda path: ['a.py', 'b.py'])

    rc = dsh_board_cli_main(['revive', '--dry'])

    out = capsys.readouterr().out
    assert rc == 0
    assert '🤖 обзор — ответ оборван: нет SUMMARY, продолжим' in out
    assert f'в копии {COPY}: незакоммиченных файлов: 2' in out
    assert '🤖 сборка — круг оборван перезапуском хоста, продолжим' in out


def test_cli_add_marks_wait_like_ask(sandbox, monkeypatch, capsys):
    """03.12: `add` из сессии Claude Code ставит метку «ждём ответ», как `ask`.

    Lead положил goal'ы через `add`, запустил `wait --out-dir` — тот сказал «ждать было
    нечего»: ждун видел только метки, а целей он не знал. Теперь у цели та же метка,
    `fmt` — по требованию формата в её тексте.
    """
    from dsh_ import dsh_wait
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-add')
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_model_of', lambda session, **kw: MODEL)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_tool',
                        lambda session, name, args, **kw: {'goals': [{'id': 'goal-9'}]})

    rc = dsh_board_cli_main(['add', 'card-1', 'сверить выгрузку\n\n' + dsh_board.DSH_BOARD_BRIEF_ASK])

    assert rc == 0
    marks = json.loads((sandbox.home / dsh_wait.DSH_WAIT_FILE).read_text(encoding='utf-8'))
    assert marks['card-1']['owner'] == 'orch-add' and marks['card-1'].get('fmt')
    capsys.readouterr()


def test_cli_add_from_terminal_leaves_no_mark(sandbox, monkeypatch, capsys):
    """Человеческий `add` из терминала (без `CLAUDE_CODE_SESSION_ID`) — ждать некому, метки нет."""
    from dsh_ import dsh_wait
    monkeypatch.delenv('CLAUDE_CODE_SESSION_ID', raising=False)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_model_of', lambda session, **kw: MODEL)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_tool',
                        lambda session, name, args, **kw: {'goals': [{'id': 'goal-9'}]})

    rc = dsh_board_cli_main(['add', 'card-1', 'проверить сборку'])

    assert rc == 0
    assert not (sandbox.home / dsh_wait.DSH_WAIT_FILE).exists()
    capsys.readouterr()


# ── область revive: карточки заводилы (04.12) ──

def _cut_cards(sandbox, monkeypatch, cards=('own-1', 'foreign-2'), ago=300):
    """Доска `cards` роботов, все круги оборваны перезапуском хоста — заготовка области `revive`."""
    import time
    monkeypatch.setattr(dsh_session, 'dsh_api_call',
                        lambda route, body, **_kw: sandbox.calls.append((route, body)) or {})
    monkeypatch.setattr(dsh_board, 'dsh_api_get', lambda route, **kw: {
        'workspaces': [], 'robots': list(cards), 'archived': [],
        'models': [MODEL], 'sessionModel': MODEL})
    monkeypatch.setattr(dsh_board, 'dsh_session_list', lambda **kw: [
        {'sessionId': c, 'running': False, 'updatedAt': (time.time() - ago) * 1000} for c in cards])
    monkeypatch.setattr(dsh_board, 'dsh_session_history', lambda s, span=2, **kw: [
        {'type': 'turn/end', 'seq': 42, 'time': (time.time() - ago) * 1000,
         'data': {'reason': {'kind': 'interrupted'}}}])


def test_resume_from_session_continues_only_its_cards(sandbox, monkeypatch):
    """04.12: `revive` из сессии продолжал круги чужих карточек — чужой проект правит не тот,
    кто доводил. Область — заводила: свои — те, что эта сессия завела или на которые ждёт."""
    from dsh_ import dsh_saving, dsh_wait
    _cut_cards(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('own-1', owner='orch-7')
    dsh_saving.dsh_saving_owner_mark('foreign-2', owner='orch-9')
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-7')

    rows = dsh_board.dsh_board_resume(base='http://h')

    assert [(r['session'], bool(r.get('foreign'))) for r in rows] == [('own-1', False), ('foreign-2', True)]
    prompts = [c[1]['request']['sessionId'] for c in sandbox.calls if c[0] == 'session/prompt']
    assert prompts == ['own-1']                                  # в чужую карточку не послано ничего
    assert dsh_wait.dsh_wait_pending('orch-7') == ['own-1']
    assert dsh_wait.dsh_wait_pending('orch-9') == []             # и чужой ждун не разбужен


def test_resume_all_sessions_touches_foreign_cards(sandbox, monkeypatch):
    """`revive --all` — прежний хост целиком: чужие карточки тоже продолжены, метки на строках нет."""
    from dsh_ import dsh_saving
    _cut_cards(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('own-1', owner='orch-7')
    dsh_saving.dsh_saving_owner_mark('foreign-2', owner='orch-9')
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-7')

    rows = dsh_board.dsh_board_resume(all_sessions=True, base='http://h')

    assert [r['session'] for r in rows] == ['own-1', 'foreign-2']
    assert not any(r.get('foreign') for r in rows)
    prompts = [c[1]['request']['sessionId'] for c in sandbox.calls if c[0] == 'session/prompt']
    assert sorted(prompts) == ['foreign-2', 'own-1']


def test_resume_from_terminal_touches_cards_of_known_owners(sandbox, monkeypatch):
    """У человека в терминале заводилы в окружении нет: отделить своё от чужого нельзя —
    трогать всё, как раньше, и строки чужими не помечать."""
    from dsh_ import dsh_saving
    _cut_cards(sandbox, monkeypatch)
    dsh_saving.dsh_saving_owner_mark('own-1', owner='orch-7')
    dsh_saving.dsh_saving_owner_mark('foreign-2', owner='orch-9')

    rows = dsh_board.dsh_board_resume(base='http://h')

    assert [r['session'] for r in rows] == ['own-1', 'foreign-2']
    assert not any(r.get('foreign') for r in rows)


def test_resume_treats_card_waited_for_by_caller_as_own(sandbox, monkeypatch):
    """Карточку завёл другой, но ответ ждёт эта сессия — карточка своя: метка ждуна
    свежее реестра заводов, хозяин берётся по ней."""
    from dsh_ import dsh_saving, dsh_wait
    _cut_cards(sandbox, monkeypatch, cards=('own-1',))
    dsh_saving.dsh_saving_owner_mark('own-1', owner='orch-9')
    dsh_wait.dsh_wait_expect('own-1', owner='orch-7')
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-7')

    rows = dsh_board.dsh_board_resume(base='http://h')

    assert [r['session'] for r in rows] == ['own-1'] and not rows[0].get('foreign')


def test_resume_skips_foreign_half_answer_card(sandbox, monkeypatch):
    """Полумысль на чужой карточке — ни клада в бокс, ни промпта: показать чужой и пройти мимо;
    приход заводилы карточку не снимает — она продолжится на его круге."""
    from dsh_ import dsh_saving, dsh_wait
    posts = _half_answer_board(sandbox, monkeypatch, card='foreign-2')
    dsh_saving.dsh_saving_owner_mark('foreign-2', owner='orch-9')
    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-7')

    rows = dsh_board.dsh_board_resume(base='http://h')

    assert rows[0]['session'] == 'foreign-2' and rows[0]['foreign'] is True
    assert not [body for route, body in posts if route == 'continuous-agent.tool']
    assert not sandbox.calls
    assert dsh_wait.dsh_wait_pending('orch-7') == [] and dsh_wait.dsh_wait_pending('orch-9') == []

    monkeypatch.setenv('CLAUDE_CODE_SESSION_ID', 'orch-9')       # пришёл хозяин — продолжил
    rows = dsh_board.dsh_board_resume(base='http://h')
    assert rows[0]['session'] == 'foreign-2' and not rows[0].get('foreign')
    assert [body for route, body in posts if route == 'continuous-agent.tool']


def test_cli_revive_lists_foreign_cards_skipped(sandbox, monkeypatch, capsys):
    """CLI `revive`: свои — строкой, чужие — списком ниже, с подсказкой `--all`."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_resume', lambda dry=False, **kw: [
        {'session': 'own-1', 'title': 'обзор', 'reason': 'interrupted'},
        {'session': 'foreign-2', 'title': 'сборка', 'reason': 'interrupted', 'foreign': True}])

    rc = dsh_board_cli_main(['revive'])

    out = capsys.readouterr().out
    assert rc == 0
    assert '🤖 обзор — круг оборван перезапуском хоста, продолжен' in out
    assert '🤖 сборка' not in out
    assert 'чужих карточек не тронуто: 1' in out
    assert '· сборка' in out and 'dsh-board revive --all' in out


# ── id карточки в финальной строке (04.12) ──

def test_cli_ask_wait_ends_with_card_line(sandbox, monkeypatch, capsys):
    """Ответ `ask --wait` не говорил, чей он — id искали грёбом каталога хоста. Последняя
    строка — якорь карточки, с веткой копии, если она есть."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', lambda *a, **kw: 'SUMMARY: готово')
    _dsh_json(sandbox.meta, {'card-1': _tree()})

    rc = dsh_board_cli_main(['ask', 'card-1', 'сделай', '--wait', '--timeout', '5'])

    out = capsys.readouterr().out
    assert rc == 0
    assert out.rstrip().endswith('карточка card-1 — ветка dsh/pravka')


def test_cli_ask_without_wait_says_box_not_queue(sandbox, monkeypatch, capsys):
    """`ask` без `--wait`: задача лежит не в очереди карточки, а в боксе доски, и строка
    говорит это прямо — ниже, чем в какой карточке, и кто ответ заберёт."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', lambda *a, **kw: '')

    rc = dsh_board_cli_main(['ask', 'card-1', 'задача'])

    out = capsys.readouterr().out
    assert rc == 0
    assert 'в боксе доски' in out and 'dsh-board wait' in out
    assert 'карточка card-1' in out


def test_cli_new_ask_wait_ends_with_card_and_branch(sandbox, monkeypatch, capsys):
    """`new --worktree --ask --wait`: ветку копии было видно только в stderr — оркестратору
    она не доходила. Теперь ветка на последней строке, рядом с id карточки."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_worktree_new', lambda cwd, title: _tree())
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_session_new', lambda *a, **kw: 'card-1')
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_ask', lambda *a, **kw: 'SUMMARY: готово')
    _dsh_json(sandbox.meta, {'card-1': _tree()})

    rc = dsh_board_cli_main(['new', '/repo', 'правка', '--worktree', '--ask', 'сделай',
                             '--wait', '--timeout', '5'])

    out = capsys.readouterr().out
    assert rc == 0
    assert out.splitlines()[0] == 'card-1'
    assert out.rstrip().endswith('карточка card-1 — ветка dsh/pravka')


def test_cli_collect_names_card_of_every_task(sandbox, monkeypatch, capsys):
    """Строка задачи `collect` начинается с id карточки: заголовок ответа для `land` неказал, кого мержить."""
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_collect', lambda *a, **kw: [
        {'session': 'card-1', 'title': 'первая', 'state': 'done'},
        {'session': 'card-2', 'title': 'вторая', 'state': 'done', 'branch': 'dsh/x'}])

    rc = dsh_board_cli_main(['collect', str(sandbox.tmp / 'out')])

    out = capsys.readouterr().out
    assert rc == 0
    assert '✓ #1 card-1 — первая' in out
    assert '✓ #2 card-2 — ветка dsh/x — вторая' in out


def test_cli_fanout_row_names_branch_of_copy(sandbox, monkeypatch, capsys):
    """Строка результата `fanout`: задаче с копией — ветка, откуда её потом мержить."""
    tasks = sandbox.tmp / 'tasks.json'
    tasks.write_text(json.dumps([{'text': 'раз', 'worktree': True}]), encoding='utf-8')
    monkeypatch.setattr(dsh_board_cli, 'dsh_fanout_log_same', lambda *a, **kw: False)
    monkeypatch.setattr(dsh_board_cli, 'dsh_board_fanout',
                        lambda task_list, timeout, on_start=None, on_done=None, **kw: [
                            {'session': 'card-1', 'error': '', 'answer': 'готово',
                             'worktree': COPY, 'branch': 'dsh/task'}])

    rc = dsh_board_cli_main(['fanout', str(tasks), '--timeout', '5'])

    assert rc == 0
    assert '#1 card-1 — ветка dsh/task' in capsys.readouterr().out
