"""Offline navigation hints: known bytes only, never evidence of a tool read."""
import json

import pytest
from test_acp_freeform import coding as coding
from test_acp_lane import CAPTURES, Peer
from test_acp_scope import dispatch, install, writer as writer
from test_acp_sessions import REVISION, attach, brief, reader as reader


def large(declaration, line=400):
    return (b'\r\n' * (line - 1)) + ('  ' + declaration + '  \r\n').encode()


@pytest.mark.parametrize(('name', 'decl'), [
    ('app.kt', 'internal suspend fun lookup(id: Int): String {'),
    ('app.kt', 'data class Record(val id: Int)'), ('app.kt', 'object Registry {'),
    ('Main.java', 'public final class Main {'), ('App.cs', 'public enum Results {'),
    ('test.py', 'async def fetch():'), ('t.ts', 'export type Kind = string;'),
    ('t.ts', 'interface Foo {'), ('t.js', 'export default function parse() {'),
    ('app.go', 'type Runner struct {'), ('app.go', 'func (r Runner) Start() {'),
    ('a.rs', 'impl Display for Sample {'), ('a.rs', 'pub trait Report {'), ('a.rs', 'struct State;'),
    ('faq.md', '# Header'), ('faq.md', '## Details'), ('faq.md', '### Examples'),
])
def test_threshold_and_locations(name, decl):
    from hermes_teammates.acp_outline import navigation
    hints = navigation({name: large(decl), 'short': large(decl, 399)})
    assert hints['staged_line_counts'] == {name: 400, 'short': 399}
    assert hints['staged_outlines'] == {name: dict(total_lines=400, truncated=False, entries=['L400: ' + decl])}
    assert hints['outline_note'] == 'Use staged_outlines and staged_line_counts to read targeted StartLine/EndLine ranges via read_file instead of paging sequentially.'


def test_schema_keys_and_assignments_do_not_crowd_out_declarations():
    from hermes_teammates.acp_outline import navigation
    noise = ["type: 'string',", "enum: ['a'],", 'object: {},', 'default: false,',
             'record: null,', "class: 'btn',", 'export: true,', 'function: fn,',
             "type = 'x'", 'enum  : []', 'record=value', 'type' + ' ' * 256 + ': 1']
    data = ('\n'.join(noise * 34) + '\nexport const value = 1;\nfunction handle() {}').encode()
    item = navigation({'api.mjs': data})['staged_outlines']['api.mjs']
    assert item['entries'] == ['L409: export const value = 1;', 'L410: function handle() {}']
    assert not item['truncated']


@pytest.mark.parametrize('name', ['spec.mjs', 'spec.js', 'spec.ts', 'spec.tsx'])
def test_quoted_test_blocks_and_locations(name):
    from hermes_teammates.acp_outline import navigation
    lines = ["  test('first', run)", 'test(value)', 'describe("suite", run)', 'it(`case`, run)',
             "test.skip('skip', run)", 'describe.only ( "only", run)', 'it.todo(`later`)',
             "test.concurrent('parallel', run)", 'test.each("data")', 'it.skip(value)']
    data = ('\n'.join(lines) + '\n' * 400).encode()
    outlines = navigation({name: data, 'helpers.py': data})['staged_outlines']
    assert list(outlines) == [name]
    assert outlines[name]['entries'] == [f'L{n}: {lines[n - 1].strip()}' for n in (1, 3, 4, 5, 6, 7, 8, 9)]


def test_bom_and_text_line_separators_do_not_forge_locations():
    from hermes_teammates.acp_outline import navigation
    data = ('\ufeffclass Report:\u2028def false_location():\n' + '\n' * 398 + 'def last():').encode()
    entries = navigation({'a.py': data})['staged_outlines']['a.py']['entries']
    assert entries == ['L1: class Report:', 'L400: def last():']


def test_no_matches_or_non_text():
    from hermes_teammates.acp_outline import navigation
    files = {'empty': b'', 'short': b'def f(): pass', 'plain': b'plain\n' * 400,
             'invalid': b'\xff' + large('def ignored():'), 'binary': large('def ignored():') + b'\0'}
    assert navigation(files) == {'staged_line_counts': {'empty': 0, 'short': 1, 'plain': 400,
                                                        'invalid': 400, 'binary': 401}}
    assert navigation({}) == {'staged_line_counts': {}}


def test_entry_and_file_limits():
    from hermes_teammates.acp_outline import navigation
    data = ('def first():  ' + 'z' * 300 + '\n' + 'def f(): pass\n' * 399).encode()
    item = navigation({'a.py': data})['staged_outlines']['a.py']
    assert item['total_lines'] == 400 and item['truncated'] is True
    assert len(item['entries']) == 120 and item['entries'][-1] == 'L120: def f(): pass'
    assert item['entries'][0].startswith('L1: def first():') and max(map(len, item['entries'])) <= 100


def test_shared_budget_includes_escaped_text_paths_and_metadata():
    from hermes_teammates.acp_outline import navigation
    line = ('class Name:  # ' + '\"🔎界' * 40 + '\n').encode()
    files = {f'界/{n}.py': line * 410 for n in range(12)}
    hints = navigation(files)['staged_outlines']
    assert list(hints) == sorted(files)
    assert json.dumps(hints) == json.dumps(navigation(dict(reversed(files.items())))['staged_outlines'])
    assert len(json.dumps(hints).encode()) <= 16_384
    assert len(json.dumps(hints, ensure_ascii=False).encode()) <= 16_384
    assert all(v['entries'] and v['truncated'] for v in hints.values())


def test_changed_only_across_real_fork(reader, tmp_path):
    for name in ('rules.txt', 'code.py'):
        (reader.source / name).write_bytes(large('def original():'))
    reader.args['read_paths'].append('code.py')
    assert dispatch(reader)['kanban_outcome'] == 'review'
    assert set(brief(reader.peer)['staged_outlines']) == {'rules.txt', 'code.py'}
    peer = attach(reader, tmp_path)
    (reader.source / 'code.py').write_bytes(large('def changed():', 520))
    result = dispatch(reader, **REVISION)
    assert result['session_mode'] == 'forked' and result['kanban_outcome'] == 'review'
    sent = brief(peer)
    assert sent['staged_line_counts'] == {'code.py': 520, 'rules.txt': 400}
    assert list(sent['staged_outlines']) == ['code.py']
    assert sent['staged_outlines']['code.py']['entries'] == ['L520: def changed():']
    same = attach(reader, tmp_path)
    assert dispatch(reader, **REVISION)['session_mode'] == 'forked'
    assert brief(same)['staged_line_counts'] == sent['staged_line_counts']
    assert not {'staged_outlines', 'outline_note'} & brief(same).keys()


@pytest.mark.parametrize('mutation', [False, True])
def test_hints_cannot_replace_a_read_or_hide_writes(reader, tmp_path, mutation):
    (reader.source / 'rules.txt').write_bytes(large('class Library:'))
    peer = reader.peer if mutation else attach(reader, tmp_path, Peer)
    if mutation:
        peer.violation = 'mutation'
    result = dispatch(reader)
    assert brief(peer)['staged_outlines']['rules.txt']['entries'] == ['L400: class Library:']
    assert result['kanban_outcome'] == 'blocked'
    assert ('disk_mismatch' if mutation else 'no_completed_read') in result['error']


def test_writer_uses_existing_files_only(coding):
    (coding.source / 'index.py').write_bytes(large('def helper():', 520))
    coding.args['read_paths'].append('index.py')
    coding.args['writable_paths'].append('absent.py')
    assert dispatch(coding)['kanban_outcome'] == 'review'
    sent = brief(coding.peer)
    assert sent['staged_line_counts'] == {'index.py': 520, 'logic.py': 1, 'contract.txt': 1}
    assert list(sent['staged_outlines']) == ['index.py'] and sent['new_paths'] == ['absent.py']
    assert sorted(p.name for p in coding.peer.stage.iterdir()) == sorted(sent['staged_line_counts'])


def test_no_hints_for_exact_plan(writer):
    assert dispatch(writer)['kanban_outcome'] == 'review'
    assert 'edit_plan' in brief(writer.peer)
    assert not {'staged_line_counts', 'staged_outlines', 'outline_note'} & brief(writer.peer).keys()


def test_no_hints_for_public(desk, tmp_path):
    peer = Peer(json.loads(CAPTURES.read_text())['scope'])
    install(desk, tmp_path, 'web_only', peer)
    desk.args.update(goal='Public question', public_brief='Public source')
    assert dispatch(desk)['kanban_outcome'] == 'review'
    assert brief(peer) == {'goal': 'Public question', 'instructions': 'Public source'}
