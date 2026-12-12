"""Matrioska (layered pack): doors, optional levels, the governing sentence, and the phone-preview lint."""
import json
import os
import subprocess
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_pack  # noqa: E402
import pack_lint  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
GOV = 'We propose A as the core plan.'
DOC = f'<html><head><style>body{{margin:0}}</style></head><body><p>{GOV}</p><h2>1 Why</h2><p>a</p><h2>2 How</h2><h3>Food first</h3><p>b</p></body></html>'


def test_resolve_numbered_named_and_missing():
    hs = build_pack.headings(DOC)
    assert build_pack.resolve('1min item 1; §2 table', hs)[:3] == ('h2', 1, '2 How')
    assert build_pack.resolve('§Food', hs)[:3] == ('h3', 0, 'Food first')
    assert build_pack.resolve('p.12', hs) is None


def test_door_only_where_the_ledger_resolves():
    ledger = {'C01': ('S1', '§2'), 'C02': ('S1', 'p.4')}
    short = dict(key='short', raw='<body><section data-claims="C01"></section><section data-claims="C02"></section></body>')
    full = dict(key='full', source='S1', raw=DOC, heads=build_pack.headings(DOC))
    doors, misses = build_pack.door_map([short, full], {}, ledger)
    assert [(d['unit'], d['to'], d['tag'], d['idx']) for d in doors] == [(0, 'full', 'h2', 1)]
    assert misses == ['short[1] C02']


def test_explicit_door_map_wins_over_the_ledger():
    short = dict(key='short', raw='<body></body>')
    full = dict(key='full', source='S1', raw=DOC, heads=build_pack.headings(DOC))
    doors, misses = build_pack.door_map([short, full], {'short>full': {'0': 0, '1': 'h3:Food', '2': 'h3:Nope'}}, {})
    assert [(d['unit'], d['tag'], d['idx']) for d in doors] == [(0, 'h2', 0), (1, 'h3', 0)]
    assert misses == ['short[2] -> h3:Nope']


def _pack(tmp_path, levels=None, gov=GOV):
    (tmp_path / 'short.html').write_text(f'<html><body><section class="beat" data-claims="C01"><h2>Pick A</h2><p>{GOV} It costs €50M.</p></section></body></html>')
    (tmp_path / 'full.html').write_text(DOC)
    (tmp_path / 'ledger.md').write_text('| id | type | claim | source | locator | words |\n|---|---|---|---|---|---|\n| C01 | number | A costs €50M | S1 | §2 | "€50M" |\n')
    cfg = dict(title='T', ledger='ledger.md', opening=dict(title='Pick A', governing=gov, why='w', different='d', ask='a'),
               levels=levels if levels is not None else [dict(key='short', title='The short version', kind='page', html='short.html', units='section.beat'),
                                                         dict(key='full', title='The full document', html='full.html', source='S1')])
    (tmp_path / 'pack.json').write_text(json.dumps(cfg))
    return tmp_path / 'pack.json'


def test_build_without_video_then_lint_passes_and_catches_each_rule(tmp_path):
    out = tmp_path / 'pack.html'
    build_pack.build(str(_pack(tmp_path)), str(out))
    s = out.read_text()
    assert '"doors": [{"frm": "short", "unit": 0, "to": "full", "tag": "h2", "idx": 1' in s
    assert '<video' not in s and 'mx-top--solo' in s and 'id="mx-voice"' not in s
    assert 'Level 1 of 2' in s and 'Two levels' in s and s.count('class="mx-step"') == 2
    lint = [sys.executable, os.path.join(HERE, 'pack_lint.py'), str(out), '--ledger', str(tmp_path / 'ledger.md')]
    assert subprocess.run(lint, capture_output=True).returncode == 0
    for bad in (s.replace('initial-scale=1', 'initial-scale=1, viewport-fit=cover'),
                s.replace('<main id="mx-main">', '<main id="mx-main"><video controls playsinline preload="none"><track kind="subtitles" src="data:text/vtt;base64,"></video>'),
                s.replace('<main id="mx-main">', '<main id="mx-main"><p>The video is sent with this pack.</p>'),
                s.replace('<main id="mx-main">', '<main id="mx-main"><img src="logo.png">'),
                s.replace('It costs €50M.', 'It costs €517M.')):
        out.write_text(bad)
        assert subprocess.run(lint, capture_output=True).returncode == 1


def test_one_level_is_refused(tmp_path):
    cfg = _pack(tmp_path, levels=[dict(key='full', title='The full document', html='full.html')])
    with pytest.raises(SystemExit, match='at least two levels'):
        build_pack.build(str(cfg), str(tmp_path / 'pack.html'))


def test_governing_sentence_must_be_word_for_word_in_every_layer(tmp_path):
    cfg = _pack(tmp_path, gov='We propose B as the core plan.')
    with pytest.raises(SystemExit, match='not word for word'):
        build_pack.build(str(cfg), str(tmp_path / 'pack.html'))


def test_video_creator_player_has_no_track_in_markup():
    player = open(os.path.join(HERE, '..', '..', 'video-creator', 'design', 'player.html')).read()
    assert '<track' not in pack_lint.outside_templates(player.split('<script>')[0])
