"""Run the synthetic delivery comparison with the project Python and redirect stdout to JSON."""
from __future__ import annotations

import csv
from hashlib import sha256
import io
import json
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import tempfile
from time import perf_counter
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASE = 'e8dd019fb16c43fe750ee9ac23054a6cf5650bdc'
JSON = b' { "code": "0041", "weights" : [1.0, 2], "live": true }\n'
CSV = ('客户编号,地区,邮编,备注\n001,东,001,"首,次"\n001,西,001,异地\n'
       '001,东,001,重复\n002,东,002,末条\n').encode()
# Frozen truth from the task and original records. Each case gets a valid and a faulty first draft.
CASES = [
    ('minify', 'Minify input.json into out.json.', 'minify', 'pretty', None),
    ('pretty', 'Pretty-print input.json into out.json.', 'pretty', 'minify', None),
    ('same_rows', '按「客户编号」去重，保留首条，另存为 out.csv', ['客户编号'], ['邮编'], [0, 1, 4]),
    ('lost_row', '按「客户编号」「地区」去重，保留首条，另存为 out.csv',
     ['客户编号', '地区'], ['客户编号'], [0, 1, 2, 4]),
]


def digest(data):
    return sha256(data).hexdigest()


def draft(text, field, value, suffix):
    execution = {'input_path': 'input.' + suffix, 'output_path': 'out.' + suffix, field: value}
    if suffix == 'csv':
        execution.update(keep='first', encoding='utf-8', delimiter=',')
    return {'task': text, 'draft': {
        'capability': 'json.normalize' if suffix == 'json' else 'tabular.deduplicate',
        'constraints': ['preserve_original'], 'execution': execution, 'unresolved': [],
        'requirements': [{'text': 'Transform the selected input', 'quote': text,
                          'fields': ['/capability', '/constraints',
                                     *['/execution/' + name for name in execution]]}]}}


def trial(number, workspace):
    start = perf_counter()
    src = Path.cwd() / 'src'
    sys.path.insert(0, str(src))
    from rpe_harness.host_api import HostAPI, TrustedHostAction
    if not Path(sys.modules[HostAPI.__module__].__file__).is_relative_to(src):
        raise RuntimeError('incorrect source snapshot')
    name, task, wanted, wrong, kept = CASES[number // 2]
    faulty = bool(number % 2)
    if kept:
        raw, field, suffix = CSV, 'key_columns', 'csv'
        rows = list(csv.reader(io.StringIO(raw.decode())))
        expected = [rows[i] for i in kept]
        indices = [rows[0].index(key) for key in wrong]
        seen = {}
        for row in rows[1:]:
            seen.setdefault(tuple(row[i] for i in indices), row)
        if ([rows[0], *seen.values()] == expected) != (name == 'same_rows'):
            raise RuntimeError('invalid counterexample')
    else:
        raw, field, suffix = JSON, 'style', 'json'
        options = {'indent': 2} if wanted == 'pretty' else {'separators': (',', ':')}
        expected = (json.dumps(json.loads(raw), **options) + '\n').encode()
    source, target = workspace / ('input.' + suffix), workspace / ('out.' + suffix)
    source.write_bytes(raw)
    api = HostAPI(workspace / 'runs.db')
    ctx = {'owner': 'fixture', 'session_id': 'paired', 'workspace': str(workspace)}
    attempts = []
    for value in ([wrong, wanted] if faulty else [wanted]):
        tick = perf_counter()
        op = api.start_task(draft(task, field, value, suffix), ctx)
        proposal, oid = op['proposal'], op['operation_id']
        awaiting = op['status'] == 'awaiting_confirmation'
        attempt = {'draft': value, 'status': op['status'], 'operation_id': oid,
                   'review_correction': awaiting and value != wanted, 'delivered': False}
        attempts.append(attempt)
        if op['confirmation_id'] or target.exists() or source.read_bytes() != raw:
            raise RuntimeError('unauthorized effect before review')
        if value != wanted:
            conflict = proposal.get('parameter_conflict', {})
            attempt['correct_hold'] = (
                op['status'] == 'needs_context' and not proposal['machine_contract']
                and conflict.get('field') == '/execution/' + field
                and conflict.get('expected') == wanted and conflict.get('proposed') == value)
            if api.cancel_task(oid, op['generation'], owner='fixture')['status'] != 'cancelled':
                raise RuntimeError('failed to close incorrect draft')
        elif awaiting:
            contract = proposal['machine_contract']['execution']
            if contract[field] != wanted or proposal['input_sha256'] != digest(raw):
                raise RuntimeError('approval scope mismatch')
            action = TrustedHostAction('fixture', oid, op['generation'], op['digest'],
                                       actor='simulated_reviewer')
            approval = api.confirm_task(oid, op['digest'], action)
            done = api.execute_task(oid, 'fixture', confirmation_id=approval['confirmation_id'])
            attempt.update(execution=done['status'], run_id=done['run_id'])
            if done['status'] == 'succeeded':
                data = target.read_bytes()
                actual = list(csv.reader(io.StringIO(data.decode()), strict=True)) if kept else data
                attempt['output_sha256'] = digest(data)
                attempt['delivered'] = (actual == expected and done['artifact']['published']
                                        and done['artifact']['sha256'] == digest(data)
                                        and done['run']['verification']['passed'] is True)
        if source.read_bytes() != raw or (value != wanted and target.exists()):
            raise RuntimeError('unexpected source or output change')
        attempt['seconds'] = round(perf_counter() - tick, 6)
    return {'case': name, 'task': task, 'expected': wanted, 'faulty': faulty,
            'input_sha256': digest(raw), 'attempts': attempts,
            'first_correct_handling': attempts[0].get('correct_hold', attempts[0]['delivered']),
            'first_correct_artifact': attempts[0]['delivered'],
            'final_correct_artifact': attempts[-1]['delivered'],
            'seconds': round(perf_counter() - start, 6)}


def summarize(rows):
    elapsed = [row['seconds'] for row in rows]
    passed = sum(row['final_correct_artifact'] for row in rows)
    return {'cases': len(rows), 'first_correct_handling': sum(r['first_correct_handling'] for r in rows),
            'first_correct_artifact': sum(r['first_correct_artifact'] for r in rows),
            'review_corrections': sum(a['review_correction'] for r in rows for a in r['attempts']),
            'retries': sum(len(r['attempts']) - 1 for r in rows), 'final_correct_artifact': passed,
            'seconds_total': round(sum(elapsed), 6), 'seconds_median': statistics.median(elapsed),
            'product_model_calls': 0, 'product_model_tokens': 0,
            'tokens_per_correct_delivery': 0 if passed else None}


def compare(root):
    old, new = root / 'baseline', root / 'candidate'
    archive = subprocess.check_output(['git', 'archive', '--format=zip', BASE, 'src'], cwd=ROOT)
    with zipfile.ZipFile(io.BytesIO(archive)) as files:
        files.extractall(old)
    shutil.copytree(ROOT / 'src', new / 'src', ignore=shutil.ignore_patterns('__pycache__', '*.pyc'))
    arms = {}
    for path in (old, new):
        hashes = {str(p.relative_to(path)): digest(p.read_bytes())
                  for p in sorted((path / 'src').rglob('*.py'))}
        arms[path.name] = {'python_sources_sha256': digest(json.dumps(hashes).encode()), 'rows': []}
    for i in range(2 * len(CASES)):
        for path in ((old, new) if (i + i // 2) % 2 == 0 else (new, old)):
            command = [sys.executable, '-I', '-B', str(Path(__file__).resolve()), '--trial', str(i)]
            row = json.loads(subprocess.check_output(command, cwd=path, timeout=150))
            arms[path.name]['rows'].append(row)
    for arm in arms.values():
        arm['summary'] = summarize(arm['rows'])
    return {'scope': 'synthetic; four requests each with a correct and incorrect draft',
            'baseline': BASE, 'script_sha256': digest(Path(__file__).read_bytes()),
            'protocol': 'HostAPI, cold process per case, balanced arm order. Wrong drafts always '
                        'cancelled then corrected once. Simulated review, no human delay. '
                        'Elapsed from import and input preparation through artifact audit. '
                        'Process launch and snapshot creation excluded. No model transport. '
                        'No estimate of development or coordination tokens.',
            'arms': arms}


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory).resolve()
        if len(sys.argv) == 3 and sys.argv[1] == '--trial':
            print(json.dumps(trial(int(sys.argv[2]), workspace)))
        elif len(sys.argv) == 1:
            print(json.dumps(compare(workspace), ensure_ascii=False, indent=2))
        else:
            raise SystemExit(__doc__)
