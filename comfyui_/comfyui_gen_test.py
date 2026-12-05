"""Тесты драйвера прогонов — офлайн: httpx/подпроцесс подменены, фермы нет.

Проверяются решения драйвера, а не сеть: чем заполняется граф, при какой
памяти отправлять и когда отказать, как переживается рестарт приложения,
как кадр получает имя и строку манифеста. Живые прогоны, детекторы и ssh
в подменённых точках.
"""
import hashlib
import json
import sys
import time
import types

import pytest
from PIL import Image

import comfyui_.comfyui_gen as gen
from comfyui_.comfyui_gen import (COMFYUI_GEN_MEM_MARGIN, _gen_await, _save,
                                 _swap_render, _wf_fill, _wf_set,
                                 comfyui_gen_batch, comfyui_gen_free,
                                 comfyui_gen_model, comfyui_gen_train,
                                 comfyui_gen_upload)

BASE = 'http://farm:8188'


class _Resp:
    """Ответ httpx-подмены: json/текст/статус из аргументов."""

    def __init__(self, payload=None, status=200, text='', content=b''):
        self._payload = payload if payload is not None else {}
        self.status_code = status
        self.text = text
        self.content = content
        self.is_success = 200 <= status < 300

    def json(self):
        return self._payload

    def raise_for_status(self):
        if not self.is_success:
            raise RuntimeError(f'http {self.status_code}')


def _gib(n):
    return int(n * 2 ** 30)


def _png(tmp_path, name, w=64, h=80):
    p = tmp_path / name
    Image.new('RGB', (w, h), 'gray').save(p)
    return p


def _wf(tmp_path, graph, name='wf.json'):
    p = tmp_path / name
    p.write_text(json.dumps(graph), encoding='utf-8')
    return p


def _graph():
    """Граф с маркерами в проектную форму (`_cls`), плюс `_mem`-верхним ключом."""
    return {'_mem': 18,
            '1': {'_cls': 'CheckpointLoader', 'inputs': {'ckpt_name': 'flux.safetensors'}},
            '2': {'_cls': 'CLIPTextEncode',
                  'inputs': {'text': '__PROMPT__', 'style': 'женский, __DETAIL__'}},
            '3': {'_cls': 'KSampler',
                  'inputs': {'seed': '__SEED__', 'denoise': '__DENOISE__'}}}


SCENE = {'id': 's1', 'prompt': 'sunset', 'nsfw': False, 'face_on': True}


# ————— подстановка маркеров —————

def test_wf_fill_whole_marker_takes_value_as_is():
    """Строка-маркер целиком отдаётся значением без окаймления (число — числом)."""
    got = _wf_fill({'a': '__WIDTH__', 'b': 'x__WIDTH__y', 'c': 5, 'd': ['__SEED__']},
                   {'__WIDTH__': 1024, '__SEED__': '7'})
    assert got == {'a': 1024, 'b': 'x1024y', 'c': 5, 'd': ['7']}


def test_wf_fill_leaves_unknown_strings_alone():
    """Строка без наших маркеров (путь, имя модели) не трогается."""
    assert _wf_fill({'m': 'flux-v1.safetensors'}, {'__SEED__': '1'})['m'] == \
        'flux-v1.safetensors'


def test_wf_fill_reaches_nested_lists():
    """Маркер в глубине списков/словарей — по всему дереву, а не по верхнему слою."""
    graph = {'n': {'inputs': {'lora': [['x'], {'y': '__LORA__'}]}}}
    assert _wf_fill(graph, {'__LORA__': '0.8'})['n']['inputs']['lora'][1]['y'] == '0.8'


def test_wf_set_writes_node_input_by_path():
    """`_wf_set` точечно правит `узел.вход` без маркеров."""
    graph = {'12': {'inputs': {'image': 'old.png'}}}
    _wf_set(graph, '12.image', 'new.png')
    assert graph['12']['inputs']['image'] == 'new.png'


# ————— _swap_render: рендер в пропорциях выкройки —————

def test_swap_render_keeps_aspect_multiples_of_16():
    """400×200 при длинной 768 → 768×384: аспект жив, обе стороны /16."""
    assert _swap_render((0, 0, 400, 200), 768) == (768, 384)


def test_swap_render_offset_box_same_result():
    """Смещение бокса не важно: считается только ширина×высота."""
    assert _swap_render((10, 20, 110, 120), 768) == (768, 768)


def test_swap_render_clamps_thin_side_to_16():
    """Сверхузкая выкройка: тонкая сторона не бывает меньше 16 px (страйд VAE)."""
    assert _swap_render((0, 0, 1, 1000), 768) == (16, 768)


# ————— comfyui_gen_free: гейт памяти перед задачей —————

def test_free_reuse_keeps_cache_when_enough(monkeypatch):
    """`reuse` и свободного хватает — кэш не трогаем, /free не дёргаем."""
    monkeypatch.setattr(gen, '_gen_alive', lambda base: 20.0)
    posts = []
    monkeypatch.setattr(gen.httpx, 'post', lambda *a, **k: posts.append(a))
    assert comfyui_gen_free(BASE, need=10.0, reuse=True) == 20.0
    assert posts == []


def test_free_reuse_insufficient_then_unloads(monkeypatch):
    """При `reuse` мало — идём обычным путём: /free, и вот теперь хватает."""
    alive = iter([5.0, 60.0])
    monkeypatch.setattr(gen, '_gen_alive', lambda base: next(alive))
    posts = []
    monkeypatch.setattr(gen.httpx, 'post',
                        lambda url, **k: posts.append(url) or _Resp())
    assert comfyui_gen_free(BASE, need=10.0, reuse=True) == 60.0
    assert posts == [BASE + '/free']


def test_free_refuses_without_farm_ssh(monkeypatch):
    """Выгрузить нечем (нет farm_ssh) и не влезает — отказ «не отправляю»."""
    monkeypatch.setattr(gen, '_gen_alive', lambda base: 5.0)
    monkeypatch.setattr(gen.httpx, 'post', lambda url, **k: _Resp())
    with pytest.raises(RuntimeError, match='не отправляю'):
        comfyui_gen_free(BASE, need=10.0)


def test_free_silent_farm_words_differently(monkeypatch):
    """Ферма на /free не ответила вовсе — отказ говорит «и не ответила»."""
    monkeypatch.setattr(gen, '_gen_alive', lambda base: 5.0)
    monkeypatch.setattr(gen.httpx, 'post',
                        lambda *a, **k: (_ for _ in ()).throw(gen.httpx.ConnectError('down')))
    with pytest.raises(RuntimeError, match='и не ответила'):
        comfyui_gen_free(BASE, need=10.0)


def test_free_restarts_container_and_waits(monkeypatch):
    """Есть farm_ssh — рестарт контейнера и возврат свежего объёма."""
    alive = iter([5.0, 90.0])
    monkeypatch.setattr(gen, '_gen_alive', lambda base: next(alive))
    monkeypatch.setattr(gen.httpx, 'post', lambda url, **k: _Resp())
    runs = []
    monkeypatch.setattr(gen.subprocess, 'run',
                        lambda cmd, **k: runs.append(cmd))
    got = comfyui_gen_free(BASE, farm_ssh='user@farm', farm_container='comfy',
                           need=10.0)
    assert got == 90.0
    assert runs == [['ssh', 'user@farm', 'docker restart comfy']]


def test_free_margin_is_included_in_gate(monkeypatch):
    """Порог — need + запас COMFYUI_GEN_MEM_MARGIN, ровно на границе пускаем."""
    monkeypatch.setattr(gen, '_gen_alive', lambda base: 10.0 + COMFYUI_GEN_MEM_MARGIN)
    assert comfyui_gen_free(BASE, need=10.0, reuse=True) == 10.0 + COMFYUI_GEN_MEM_MARGIN


# ————— _gen_await: отправка и ожидание через рестарты —————

class _Script:
    """Скрипт ответов httpx-подмены: список (verb, payload/exception) по порядку."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = []

    def __call__(self, verb, url, **kw):
        self.calls.append((verb, url))
        item = self.script[min(len(self.calls) - 1, len(self.script) - 1)]
        if isinstance(item, Exception):
            raise item
        return item


def _http(monkeypatch, script):
    s = _Script(script)
    monkeypatch.setattr(gen.httpx, 'post', lambda url, **k: s('post', url, **k))
    monkeypatch.setattr(gen.httpx, 'get', lambda url, **k: s('get', url, **k))
    return s


def test_gen_await_returns_history_entry(monkeypatch):
    """Обычный успех: /prompt принял, /history отдал success — запись истории."""
    entry = {'status': {'status_str': 'success'}, 'outputs': {}}
    s = _http(monkeypatch, [_Resp({'prompt_id': 'pid1'}), _Resp({'pid1': entry})])
    assert _gen_await({'prompt': {}}, BASE, time.monotonic() + 60, 60) == entry
    assert [u for v, u in s.calls] == [BASE + '/prompt', BASE + '/history/pid1']


def test_gen_await_error_status_words(monkeypatch):
    """status_str error — RuntimeError с pid и телом статуса, не молчание."""
    _http(monkeypatch, [_Resp({'prompt_id': 'pid1'}),
                         _Resp({'pid1': {'status': {'status_str': 'error',
                                                    'messages': []}}})])
    with pytest.raises(RuntimeError, match='workflow pid1'):
        _gen_await({'prompt': {}}, BASE, time.monotonic() + 60, 60)


def test_gen_await_prompt_rejected_raises_immediately(monkeypatch):
    """/prompt 400 со словами валидации — RuntimeError со статусом и текстом."""
    s = _http(monkeypatch, [_Resp(status=400, text='bad node')])
    with pytest.raises(RuntimeError, match=r'/prompt 400: bad node'):
        _gen_await({'prompt': {}}, BASE, time.monotonic() + 60, 60)
    assert len(s.calls) == 1


def test_gen_await_resends_after_graph_vanished(monkeypatch):
    """Граф пропал с живой фермы (queue чист, history пуст) — досыл, без потери задачи."""
    sleeps = []
    monkeypatch.setattr(gen.time, 'sleep', lambda s: sleeps.append(s))
    _http(monkeypatch, [_Resp({'prompt_id': 'p'}),
                         _Resp({}),
                         _Resp({'queue_running': [], 'queue_pending': []}),
                         _Resp({'prompt_id': 'p'}),
                         _Resp({'p': {'status': {'status_str': 'success'}}})])
    got = _gen_await({'prompt': {}}, BASE, time.monotonic() + 60, 60)
    assert got['status']['status_str'] == 'success'
    assert sleeps == [5]  # пауза на рестарт приложения — без живых секунд


def test_gen_await_lost_past_deadline_becomes_timeout(monkeypatch):
    """Досылать уже поздно — _GenLost оборачивается TimeoutError с причиной."""
    _http(monkeypatch, [_Resp({'prompt_id': 'p'}),
                         _Resp({'queue_running': [], 'queue_pending': []})])
    with pytest.raises(TimeoutError) as e:
        _gen_await({'prompt': {}}, BASE, time.monotonic() - 1, 60)
    assert isinstance(e.value.__cause__, gen._GenLost)


def test_gen_await_still_queued_past_deadline_times_out(monkeypatch):
    """Граф до сих пор в очереди, время вышло — TimeoutError «не закончил»."""
    _http(monkeypatch, [_Resp({'prompt_id': 'p'}), _Resp({}),
                         _Resp({'queue_running': [['meta', 'p']], 'queue_pending': []})])
    with pytest.raises(TimeoutError, match='не закончил'):
        _gen_await({'prompt': {}}, BASE, time.monotonic() - 1, 60)


def test_gen_await_transport_gap_then_success(monkeypatch):
    """Connection refused в щель рестарта — ждём, досылаем, доводим до конца."""
    sleeps = []
    monkeypatch.setattr(gen.time, 'sleep', lambda s: sleeps.append(s))
    _http(monkeypatch, [gen.httpx.ConnectError('refused'),
                         _Resp({'prompt_id': 'p'}),
                         _Resp({'p': {'status': {'status_str': 'success'}}})])
    assert _gen_await({'prompt': {}}, BASE, time.monotonic() + 60, 60)['status']
    assert sleeps == [5]


# ————— _run_one: гейт памяти, конверсия формы, кадр на диск —————

def _farm_stats(monkeypatch, free_gib):
    """system_stats в подмене: сколько свободно ГиБ; /view отдаёт байты."""
    def fake_get(url, params=None, timeout=None):
        if url.endswith('/system_stats'):
            return _Resp({'system': {'ram_total': _gib(120),
                                     'ram_free': _gib(free_gib)}})
        return _Resp(content=b'PNGBYTES')
    monkeypatch.setattr(gen.httpx, 'get', fake_get)


def test_run_one_refuses_when_memory_short(monkeypatch):
    """После чистки не влезает (need+запас) — отказ, /prompt не тронут."""
    _farm_stats(monkeypatch, 10.0)
    sent = []
    monkeypatch.setattr(gen, '_gen_await', lambda *a, **k: sent.append(a))
    graph = _graph()
    graph.pop('_mem')  # `_mem` — забота batch-драйвера, _run_one его не ждёт
    with pytest.raises(RuntimeError, match='не отправляю'):
        gen._run_one(graph, SCENE, '', BASE, 1, need=50)
    assert sent == []


def test_run_one_sends_when_memory_ok(monkeypatch):
    """Свободно с запасом — задача уходит, классы переложены в API-форму."""
    _farm_stats(monkeypatch, 100.0)
    sent = {}

    def fake_await(body, base, deadline, timeout):
        sent.update(body)
        return {'outputs': {}}

    monkeypatch.setattr(gen, '_gen_await', fake_await)
    graph = _graph()
    graph.pop('_mem')
    assert gen._run_one(graph, SCENE, '', BASE, 1, need=50) == []
    assert sent['prompt']['1'] == {'inputs': {'ckpt_name': 'flux.safetensors'},
                                   'class_type': 'CheckpointLoader'}


@pytest.mark.xfail(strict=True, reason='BUG: _run_one на узле без `_cls` тонет в '
                   'KeyError (n.setdefault("class_type", n.pop("_cls")) вычисляет pop '
                   'до проверки) — docstring обещает API-JSON')
def test_run_one_accepts_pure_api_format(monkeypatch):
    """API-форма без `_cls` (только `class_type`) — прогон идёт, как обещано."""
    _farm_stats(monkeypatch, 100.0)
    sent = {}
    monkeypatch.setattr(gen, '_gen_await',
                        lambda body, *a, **k: sent.update(body) or {'outputs': {}})
    gen._run_one({'1': {'class_type': 'Sampler', 'inputs': {}}}, SCENE, '', BASE, 1)
    assert sent['prompt']['1']['class_type'] == 'Sampler'


def test_run_one_saves_frames_and_clears_farm(monkeypatch):
    """Кадр: байты с /view → _save, готовый файл стёрт на ферме; temp не трогаем."""
    _farm_stats(monkeypatch, 100.0)
    monkeypatch.setattr(gen, '_gen_await', lambda *a, **k: {'outputs': {
        '9': {'images': [{'filename': 'a-001.png', 'subfolder': '', 'type': 'output'},
                         {'filename': 'a-002.png', 'subfolder': '', 'type': 'temp'}]}}})
    saved, wiped = [], []
    monkeypatch.setattr(gen, '_save',
                        lambda data, ext, *a, **k: saved.append((data, ext)) or {'file': 'x.png'})
    monkeypatch.setattr(gen, '_farm_sh',
                        lambda h, c, sh: wiped.append(sh))
    rows = gen._run_one({'1': {'_cls': 'X', 'inputs': {}}}, SCENE, '/out', BASE, 7,
                        farm_ssh='u@f')
    assert [e for _, e in saved] == ['.png', '.png'] and len(rows) == 2
    assert wiped == ['rm -f /opt/ComfyUI/output/a-001.png']


# ————— _save: имя-хеш, EXIF, манифест —————

def _no_exiftool(monkeypatch):
    calls = []
    monkeypatch.setattr(gen.subprocess, 'run',
                        lambda cmd, **k: calls.append(cmd) and types.SimpleNamespace())
    return calls


def test_save_names_by_content_hash(tmp_path, monkeypatch):
    """Имя файла — sha256[:32] содержимого + расширение фермы; EXIF стёрт вызовом."""
    calls = _no_exiftool(monkeypatch)
    row = _save(b'BYTES', '.jpg', str(tmp_path), SCENE, 3)
    assert row['file'] == hashlib.sha256(b'BYTES').hexdigest()[:32] + '.jpg'
    assert (tmp_path / row['file']).read_bytes() == b'BYTES'
    assert calls and calls[0][:2] == ['exiftool', '-all=']


def test_save_appends_manifest_rows(tmp_path, monkeypatch):
    """Каждый кадр — строка в manifest.json с scene/seed/face_on и пустым вердиктом."""
    _no_exiftool(monkeypatch)
    _save(b'one', '.png', str(tmp_path), SCENE, 1)
    _save(b'two', '.png', str(tmp_path), SCENE, 2)
    man = json.loads((tmp_path / 'manifest.json').read_text())
    assert [r['seed'] for r in man] == [1, 2]
    assert man[0] == {'file': man[0]['file'], 'scene': 's1', 'seed': 1, 'nsfw': False,
                      'face_on': True, 'score': None, 'pass': None}


def test_save_same_bytes_same_name(tmp_path, monkeypatch):
    """Те же байты — то же имя: перекадрка не плодит копии разными файлами."""
    _no_exiftool(monkeypatch)
    a = _save(b'SAME', '.png', str(tmp_path), SCENE, 1)
    b = _save(b'SAME', '.png', str(tmp_path), SCENE, 2)
    assert a['file'] == b['file']


# ————— comfyui_gen_batch: пачка над сценой —————

def _batch_env(monkeypatch, tmp_path, graph=None, alive=True):
    """Обвязка батча: wf на диске, uploads/free/run_qa/qa в подмене; ловит тела прогонов."""
    wf = _wf(tmp_path, graph or _graph())
    bodies, seeds = [], []
    monkeypatch.setattr(gen, 'comfyui_gen_free',
                        lambda base, h, c, need, **k: None)
    monkeypatch.setattr(gen, 'comfyui_gen_upload',
                        lambda path, base, **k: 'up.png')

    def fake_run(body, scene, out, base, seed, need, **k):
        bodies.append(body)
        seeds.append(seed)
        return [{'file': f'f{seed}.png', 'seed': seed, 'pass': None}]

    monkeypatch.setattr(gen, '_run_one', fake_run)
    qa_seen = []

    def fake_qa(rows, out, anchor, det, qa_pass):
        qa_seen.append([r['seed'] for r in rows])
        for r in rows:
            r['pass'] = r['seed'] >= 1001

    monkeypatch.setattr(gen, '_comfy_gen_qa', fake_qa)
    return wf, bodies, seeds, qa_seen


def test_batch_fills_prompt_with_persona_prefix(tmp_path, monkeypatch):
    """Промпт кадра — «персона, сцена»; маркеры в подстроках тоже подставляются."""
    wf, bodies, seeds, _ = _batch_env(monkeypatch, tmp_path)
    comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE, persona='diana', seed=7)
    assert bodies[0]['2']['inputs']['text'] == 'diana, sunset'
    assert bodies[0]['2']['inputs']['style'] == 'женский, 0.22'
    assert bodies[0]['3']['inputs'] == {'seed': '7', 'denoise': '1.0'}


def test_batch_without_persona_drops_stray_comma(tmp_path, monkeypatch):
    """Персоны нет — за запятой не остаётся мусора: просто текст сцены."""
    wf, bodies, _, _ = _batch_env(monkeypatch, tmp_path)
    comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE, seed=1)
    assert bodies[0]['2']['inputs']['text'] == 'sunset'


def test_batch_seeds_step_and_wfs_never_bleed(tmp_path, monkeypatch):
    """n кадров: seed, seed+1; wf не mutated — маркер живёт до каждого прогона."""
    wf, bodies, seeds, _ = _batch_env(monkeypatch, tmp_path)
    comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE, seed=5, n=3)
    assert seeds == [5, 6, 7]
    assert bodies[0]['2']['inputs']['text'] == bodies[2]['2']['inputs']['text'] == 'sunset'
    assert json.loads(wf.read_text())['2']['inputs']['text'] == '__PROMPT__'


def test_batch_drops_mem_key_from_sent_graph(tmp_path, monkeypatch):
    """`_mem` — служебный ключ драйвера: в /prompt ему делать нечего."""
    wf, bodies, _, _ = _batch_env(monkeypatch, tmp_path)
    comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE)
    assert '_mem' not in bodies[0]


def test_batch_anchor_uploaded_and_filled(tmp_path, monkeypatch):
    """Якорь загружен в input, его новое имя — вместо __ANCHOR__ и через anchor_input."""
    graph = _graph()
    graph['4'] = {'_cls': 'LoadImage', 'inputs': {'image': '__ANCHOR__'}}
    wf, bodies, _, _ = _batch_env(monkeypatch, tmp_path, graph)
    comfyui_gen_batch(wf, {'id': 's', 'prompt': '', 'nsfw': False}, str(tmp_path),
                      base=BASE, anchor=tmp_path / 'a.png')
    assert bodies[0]['4']['inputs']['image'] == 'up.png'


def test_batch_anchor_input_overwrites_explicit_field(tmp_path, monkeypatch):
    """Workflow без маркера: anchor_input «узел.вход» переписывается именем загрузки."""
    graph = _graph()
    graph['4'] = {'_cls': 'LoadImage', 'inputs': {'image': 'stale.png'}}
    wf, bodies, _, _ = _batch_env(monkeypatch, tmp_path, graph)
    comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE,
                      anchor=tmp_path / 'a.png', anchor_input='4.image')
    assert bodies[0]['4']['inputs']['image'] == 'up.png'


def test_batch_qa_failure_resows_on_seed_plus_1000(tmp_path, monkeypatch):
    """Лицо не сошлось — тот же кадр досеивается seed+1000 и скоруется заново."""
    wf, bodies, seeds, qa_seen = _batch_env(monkeypatch, tmp_path)
    rows = comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE, seed=1,
                             qa_anchor='anchor.png')
    assert seeds == [1, 1001]
    assert rows[0]['pass'] is True and rows[0]['seed'] == 1001


def test_batch_qa_pass_zero_never_resows(tmp_path, monkeypatch):
    """qa_pass=0 — «не пересевать»: прогон один, даже с браком."""
    wf, bodies, seeds, _ = _batch_env(monkeypatch, tmp_path)
    comfyui_gen_batch(wf, SCENE, str(tmp_path), base=BASE, seed=1,
                      qa_anchor='a.png', qa_pass=0)
    assert seeds == [1]


def test_batch_faceless_scene_skips_qa(tmp_path, monkeypatch):
    """Сцена без лица (face_on=False) — скоринга нет, досева нет."""
    wf, _, seeds, qa_seen = _batch_env(monkeypatch, tmp_path)
    comfyui_gen_batch(wf, dict(SCENE, face_on=False), str(tmp_path), base=BASE,
                      seed=1, qa_anchor='a.png')
    assert seeds == [1] and qa_seen == []


# ————— comfyui_gen_train —————

def _train_env(monkeypatch, tmp_path, graph):
    """Обвязка train: uploads/run/ssh в подмене; манифест — заглушкой."""
    wf = _wf(tmp_path, graph, 'train.json')
    ups, runs = [], []
    monkeypatch.setattr(gen, 'comfyui_gen_free', lambda *a, **k: None)
    monkeypatch.setattr(gen, 'comfyui_gen_upload',
                        lambda path, base, **k: ups.append((str(path), k.get('subfolder'))))

    def fake_run(body, scene, out, base, seed, need, **kw):
        runs.append(body)
        return []

    monkeypatch.setattr(gen, '_run_one', fake_run)
    man = types.ModuleType('image_manifest')
    saved = []
    man.image_manifest_save = lambda got, out, **k: saved.append((got, k))
    monkeypatch.setitem(sys.modules, 'image_.image_manifest', man)
    return wf, ups, runs, saved


def _train_graph():
    return {'_mem': 42,
            '1': {'_cls': 'LoadImageTextDataSetFromFolder',
                  'inputs': {'folder': 'old'}},
            '2': {'_cls': 'TrainLoraNode', 'inputs': {'steps': 900, 'rank': 16,
                                                      'lr': '1e-4'}},
            '3': {'_cls': 'SaveLoRA', 'inputs': {'prefix': 'loras/diana'}},
            '4': {'_cls': 'Foo', 'inputs': {'seed': '__SEED__'}}}


def test_train_points_dataset_folder_at_caption(tmp_path, monkeypatch):
    """Папка датасета на ферме = caption персоны; заодно маркер __SEED__."""
    wf, ups, runs, _ = _train_env(monkeypatch, tmp_path, _train_graph())
    comfyui_gen_train(wf, [_png(tmp_path, 'a.png')], base=BASE, caption='diana',
                      seed=9)
    assert runs[0]['1']['inputs']['folder'] == 'diana'
    assert runs[0]['4']['inputs']['seed'] == '9'


def test_train_uploads_frames_under_caption_subfolder(tmp_path, monkeypatch):
    """Кадр в бюджет влезает — грузится как есть, в подпапку caption."""
    wf, ups, _, _ = _train_env(monkeypatch, tmp_path, _train_graph())
    f = _png(tmp_path, 'a.png', 64, 80)
    comfyui_gen_train(wf, [f], base=BASE, caption='diana')
    assert ups == [(str(f), 'diana')]


def test_train_downscales_to_budget_by_area(tmp_path, monkeypatch):
    """Кадр сверх бюджета площади — жмётся пропорционально и до /16, оригинал цел."""
    wf, ups, _, _ = _train_env(monkeypatch, tmp_path, _train_graph())
    f = _png(tmp_path, 'big.png', 1000, 1000)
    comfyui_gen_train(wf, [f], base=BASE, caption='d', budget=(512, 512))
    assert len(ups) == 1 and ups[0][0] != str(f)
    with Image.open(ups[0][0]) as im:
        assert im.size == (512, 512)
    with Image.open(f) as im:
        assert im.size == (1000, 1000)


def test_train_steps_marker_replaced_when_given(tmp_path, monkeypatch):
    """steps задан — маркер __STEPS__ закрыт числом (замер пика коротким прогоном)."""
    graph = _train_graph()
    graph['2']['inputs']['steps'] = '__STEPS__'
    wf, _, runs, _ = _train_env(monkeypatch, tmp_path, graph)
    comfyui_gen_train(wf, [], base=BASE, caption='d', steps=8)
    assert runs[0]['2']['inputs']['steps'] == '8'


def test_train_pulls_lora_and_clears_farm(tmp_path, monkeypatch):
    """С farm_ssh готовая лора снимается в out и стирается на ферме; паспорт — рядом."""
    wf, ups, runs, saved = _train_env(monkeypatch, tmp_path, _train_graph())
    monkeypatch.setattr(gen, '_farm_sh',
                        lambda h, c, sh: 'diana-000096.safetensors notes.txt'
                        if sh.startswith('ls ') else '')
    pulled = []

    def fake_pull(h, c, remote, rel, out, name):
        pulled.append((rel, name))
        return out / name

    monkeypatch.setattr(gen, '_farm_pull', fake_pull)
    got = comfyui_gen_train(wf, [_png(tmp_path, 'a.png')], base=BASE, caption='d',
                            out=str(tmp_path / 'o'), farm_ssh='u@f', farm_container='c')
    assert pulled == [('loras/diana-000096.safetensors', 'diana.safetensors')]
    [(files, params)] = saved
    assert params['steps'] == 900 and params['params']['rank'] == 16
    assert params['dataset'] == 1 and params['caption'] == 'd'


def test_train_without_farm_ssh_leaves_lora_on_farm(tmp_path, monkeypatch):
    """Без farm_ssh лора остаётся на ферме — локальных путей нет, ssh не дёрган."""
    wf, ups, runs, saved = _train_env(monkeypatch, tmp_path, _train_graph())
    called = []
    monkeypatch.setattr(gen, '_farm_sh',
                        lambda h, c, sh: called.append(sh) or '')
    assert comfyui_gen_train(wf, [], base=BASE, caption='d') == []
    assert called == [] and saved == []


@pytest.mark.xfail(strict=True, reason='BUG: comfyui_gen_train читает `n["_cls"]` '
                   'напрямую — чистый API-JSON (только class_type) тонет в KeyError, '
                   'хотя ниже тот же код бережётся через n.get("class_type", n.get("_cls"))')
def test_train_accepts_pure_api_format(tmp_path, monkeypatch):
    """API-форма графа обучения — folder датасета подставлен, прогона не отменили."""
    graph = _train_graph()
    for n in graph.values():
        if isinstance(n, dict) and '_cls' in n:
            n['class_type'] = n.pop('_cls')
    wf, _, runs, _ = _train_env(monkeypatch, tmp_path, graph)
    comfyui_gen_train(wf, [], base=BASE, caption='d')
    assert runs[0]['1']['inputs']['folder'] == 'd'


# ————— comfyui_gen_upload / comfyui_gen_model —————

def test_upload_posts_file_with_subfolder(tmp_path, monkeypatch):
    """/upload/image: имя файла в multipart, subfolder и overwrite — в data."""
    seen = []
    monkeypatch.setattr(gen.httpx, 'post',
                        lambda url, **k: seen.append(k) or _Resp({'name': 'in.png'}))
    f = tmp_path / 'anchor.png'
    f.write_bytes(b'ABCD')
    assert comfyui_gen_upload(f, BASE, subfolder='diana') == 'in.png'
    assert seen[0]['files']['image'] == ('anchor.png', b'ABCD')
    assert seen[0]['data'] == {'subfolder': 'diana', 'overwrite': 'true'}


def test_model_splits_ssh_options_and_restarts(monkeypatch):
    """farm_ssh с флагами: scp получает опции отдельно, хост — последним словом; рестарт есть."""
    runs = []
    monkeypatch.setattr(gen.subprocess, 'run',
                        lambda cmd, **k: runs.append(cmd))
    monkeypatch.setattr(gen, '_gen_alive', lambda base: 90.0)
    got = comfyui_gen_model(['lora.safetensors'], BASE,
                            '-i ~/.ssh/id user@farm', 'comfy')
    assert got == ['lora.safetensors']
    assert runs[0][:3] == ['scp', '-i', '~/.ssh/id']
    assert runs[0][-1] == 'user@farm:/tmp/lora.safetensors'
    assert runs[-1] == ['ssh', '-i', '~/.ssh/id', 'user@farm',
                        'docker restart comfy']


# ————— _comfy_gen_qa: вердикт по лицу —————

def test_comfy_gen_qa_scores_rows_and_manifest(tmp_path, monkeypatch):
    """Скоринг: score/pass в строки и манифест; лицо не нашлось — 0.0 и провал."""
    out = tmp_path / 'out'
    out.mkdir()
    rows = [{'file': 'a.png', 'seed': 1, 'score': None, 'pass': None},
            {'file': 'b.png', 'seed': 2, 'score': None, 'pass': None}]
    for r in rows:
        (out / r['file']).write_bytes(b'x')
    (out / 'manifest.json').write_text(json.dumps(rows))
    fake = types.ModuleType('ai_face')
    fake.ai_face_crop = lambda src, dst, det_size=None: dst.write_bytes(b'crop')
    scores = {'a.png': 0.9, 'b.png': None}  # None — детекция бросает (лица нет)

    def fake_score(crop, anchor, det_size=None):
        s = scores[crop.stem + '.png']
        if s is None:
            raise ValueError('лицо не найдено')
        return s

    fake.ai_face_score = fake_score
    monkeypatch.setitem(sys.modules, 'ai.ai_face', fake)
    gen._comfy_gen_qa(rows, str(out), 'anchor.png', (320, 320), 0.5)
    assert rows[0]['score'] == 0.9 and rows[0]['pass'] is True
    assert rows[1]['score'] == 0.0 and rows[1]['pass'] is False
    man = json.loads((out / 'manifest.json').read_text())
    assert [r['pass'] for r in man] == [True, False]
