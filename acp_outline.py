"""Bounded navigation hints computed only from verified, in-memory stage bytes."""
import json
import re


# Line anchors, not a parser. Keep the prefix scan bounded even for minified input.
_DECL = re.compile(
    r'(?:(?:public|private|protected|internal|static|abstract|final|open|sealed|data|partial|'
    r'override|suspend|inline|async|default|declare|readonly|companion|pub(?:\([^)]*\))?)\s+)*'
    r'(?:class|object|interface|enum|fun|def|function|export|type|struct|impl|trait|func|fn|record)\b'
    r'(?=\s*[^\s:=?])'  # Require more than a keyword, property separator or assignment.
    r'|(?:public|private|protected|internal)\s+(?:[\w<>,.?\[\]]+\s+)+\w+\s*\('
)
_JS_TEST = re.compile(r"""(?:test|describe|it)(?:\.(?:only|skip|todo|concurrent|each))?\s*\(\s*['"`]""")
_HEADING = re.compile(r'#{1,3}\s+\S')
_BUDGET = 16_384
_NOTE = ('Use staged_outlines and staged_line_counts to read targeted StartLine/EndLine ranges via '
         'read_file instead of paging sequentially.')


def _outline(name, lines):
    name = name.lower()
    match = _HEADING.match if name.endswith(('.md', '.markdown', '.mdx')) else _DECL.match
    js = name.endswith(('.js', '.jsx', '.mjs', '.cjs', '.ts', '.tsx', '.mts', '.cts'))
    entries = []
    truncated = False
    for number, raw in enumerate(lines, 1):
        text = raw.decode('utf-8-sig' if number == 1 else 'utf-8').strip()
        if not text:
            continue
        prefix = text[:256]
        if not (match(prefix) or (js and _JS_TEST.match(prefix))):
            continue
        if len(entries) == 120:
            truncated = True
            break
        entry = f'L{number}: {text}'
        # A Unicode separator inside one physical line must not create a second label.
        sample = entry[:100].splitlines()[0].rstrip()
        truncated |= len(sample) < len(entry)
        entries.append(sample)
    return dict(total_lines=len(lines), truncated=truncated, entries=entries)


def _fit(candidates):
    # Match the prompt's json.dumps defaults (ASCII escapes, including in path keys).
    # Reserve a first entry per file before filling in sorted order, so a dense
    # first file cannot crowd all the others out. Switching false to true only saves space.
    result = {}
    for name, item in candidates.items():
        result[name] = dict(item, entries=item['entries'][:1])
        if len(json.dumps(result)) > _BUDGET:
            del result[name]
    remaining = _BUDGET - len(json.dumps(result))
    for name, item in result.items():
        for entry in candidates[name]['entries'][1:]:
            size = len(json.dumps(entry)) + 2  # comma and space
            if size > remaining:
                item['truncated'] = True
                break
            item['entries'].append(entry)
            remaining -= size
    return result


def navigation(expected, changed=None):
    """Count every existing file; on forks only index added or changed paths."""
    counts, candidates = {}, {}
    for name in sorted(expected):
        data = expected[name]
        lines = data.splitlines()
        counts[name] = len(lines)
        if len(lines) < 400 or (changed is not None and name not in changed) or b'\0' in data:
            continue
        try:
            item = _outline(name, lines)
        except UnicodeDecodeError:
            continue
        if item['entries']:
            candidates[name] = item
    hints = {'staged_line_counts': counts}
    outlines = _fit(candidates)
    if outlines:
        hints.update(staged_outlines=outlines, outline_note=_NOTE)
    return hints
