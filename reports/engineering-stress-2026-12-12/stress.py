"""Run installed RPE versions against six repository-derived tasks. No network or model."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from hashlib import sha256
import io
import json
from math import ceil
import os
from pathlib import Path
import re
import sqlite3
from statistics import median
import subprocess
import sys
from tempfile import TemporaryDirectory
from time import perf_counter

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts'))
from compare_delivery_stage import draft  # noqa: E402

VERSIONS = {
    'rpe': ('e8dd019fb16c43fe750ee9ac23054a6cf5650bdc', '863f57b2388a74fec8dd398f6412e17d7708bddc'),
    'uaek': ('b127819a3ea314f3f3d478fa5ae51138aceeda5b', '95d0ab9538a3c04c84c71adeb2b1b8ec869a62c9'),
}
MATRIX = ((1, False), (3, False), (6, False), (6, True))


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def digest(data):
    return sha256(data).hexdigest()


def csv_data(rows):
    buffer = io.StringIO(newline='')
    csv.writer(buffer).writerows(rows)
    return buffer.getvalue().encode()


def inventory(root, project):
    """Input is newest tree then older tree. Oracle is older map overlaid with new blobs."""
    header = ['project', 'path', 'blob', 'revision']
    trees = []
    for rev in VERSIONS[project]:
        entries = subprocess.check_output(['git', '-C', str(root), 'ls-tree', '-rz', rev, '--',
                                           'src', 'tests', 'scripts', 'integrations',
                                           '.github/workflows', 'pyproject.toml'])
        tree = {}
        for entry in entries.decode().rstrip('\0').split('\0'):
            meta, path = entry.split('\t', 1)
            tree[path] = [project, path, meta.split()[2], rev]
        trees.append(tree)
    new, old = trees
    merged = old | new
    order = list(new) + [p for p in old if p not in new]
    require(new.keys() & old.keys() and any(new[k][2] != old[k][2] for k in new.keys() & old.keys()),
            'missing overlap or changed blobs')
    return (project + '_inventory', csv_data([header, *new.values(), *old.values()]),
            ['project', 'path'], [header] + [merged[p] for p in order])


def ci_paths(root):
    rows, header = [], ['path', 'job', 'line']
    job = ''
    for no, line in enumerate((root/'.github/workflows/ci.yml').read_text().splitlines(), 1):
        if re.fullmatch(r'  [\w-]+:', line):
            job = line.strip()[:-1]
        if re.fullmatch(r'tests/[\w./-]+\.py', line.strip()):
            require(job and (root/line.strip()).is_file(), 'missing CI job or test file')
            rows.append([line.strip(), job, str(no)])
    first = {row[0]: row for row in reversed(rows)}
    require(0 < len(first) < len(rows), 'no repeated CI selection')
    return ('ci_files', csv_data([header, *rows]), ['path'],
            [header] + sorted(first.values(), key=lambda row: int(row[-1])))


def compact(raw):
    # Strip whitespace between tokens only. No RPE code or re-rendered numbers in the oracle.
    return re.sub(rb'"(?:[^"\\]|\\.)*"|[ \t\n\r]+',
                  lambda m: m[0] if m[0].startswith(b'"') else b'', raw)


def json_case(name, path, style):
    body = path.read_bytes()
    parsed = json.loads(body)
    wanted = (compact(body) if style == 'minify' else
              json.dumps(parsed, ensure_ascii=False, allow_nan=False, indent=2).encode()) + b'\n'
    require(json.loads(wanted) == parsed and compact(wanted) == compact(body), 'oracle loses tokens')
    return (name, body, style, wanted)


def cases(rc, uaek):
    return [inventory(ROOT, 'rpe'), inventory(uaek, 'uaek'), ci_paths(rc),
            json_case('skills', rc/'data/skill_index.json', 'minify'),
            json_case('audit', uaek/'benchmarks/results/audit.json', 'pretty'),
            json_case('hermes', rc/'reports/v1.2.0/evidence/hermes-repeated-comparison.json', 'minify')]


def identity(python, source):
    observed = json.loads(subprocess.check_output([str(python), '-BI', '-c', """
from pathlib import Path
import json, hashlib, platform, importlib.metadata as md, rpe_harness
p = Path(rpe_harness.__file__).parent
print(json.dumps({'version':rpe_harness.__version__,'python':platform.python_version(),
    'deps':{i:md.version(i) for i in ('openpyxl','cloudpickle','et-xmlfile')},
    'files':{str(f.relative_to(p)):hashlib.sha256(f.read_bytes()).hexdigest()
             for f in sorted(p.rglob('*.py'))}}))
"""]))
    actual = observed.pop('files')
    if source:
        src = source/'src/rpe_harness'
        expected = {str(p.relative_to(src)): digest(p.read_bytes()) for p in src.rglob('*.py')}
    else:
        import tarfile
        archive = subprocess.check_output(['git', '-C', str(ROOT), 'archive', VERSIONS['rpe'][0],
                                           '--', 'src/rpe_harness'])
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            expected = {i.name.removeprefix('src/rpe_harness/'): digest(tar.extractfile(i).read())
                        for i in tar if i.isfile() and i.name.endswith('.py')}
    require(actual == expected, 'installed files do not match the selected source')
    observed['package_py_sha256'] = digest(json.dumps(actual, sort_keys=True).encode())
    return observed


def execute(work, db, python, arm, case, row):
    name, body, value, expected = case
    work.mkdir()
    tabular = isinstance(value, list)
    ext = 'csv' if tabular else 'json'
    source, out = work/('input.'+ext), work/('out.'+ext)
    source.write_bytes(body)
    field = 'key_columns' if tabular else 'style'
    task = ('按'+''.join('「'+s+'」' for s in value)+'去重，保留首条，另存为 out.csv' if tabular else
            ('Minify' if value == 'minify' else 'Pretty-print') + ' input.json into out.json.')

    def host(*args, request=None):
        command = [str(python), '-BI', '-m', 'rpe_harness', 'host', *args,
                   '--owner', name, '--db', str(db)]
        t = perf_counter()
        cmd = {'op': args[0]}
        row['commands'].append(cmd)
        try:
            result = subprocess.run(command, cwd=work, capture_output=True, text=True, timeout=60,
                                    env=dict(HOME=str(work), TMPDIR=str(work), PATH=os.defpath),
                                    input=json.dumps(request) if request else None)
        finally:
            cmd['s'] = round(perf_counter()-t, 6)
        cmd['exit'] = result.returncode
        require(result.returncode == 0, args[0] + ' failed: ' + (result.stderr or result.stdout)[-230:])
        response = json.loads(result.stdout)
        cmd['status'] = response['status']
        return response

    begin = ('start', '--workspace', str(work), '--session-id', name)
    if arm == 'base':
        op = host(*begin, '--request', '-', request=draft(task, field, value, ext))
    else:
        op = host(*begin, '--text', task, '--attachment', source.name, '--attachment-sha256', digest(body))
    oid = row['operation'] = op['operation_id']
    require(op['status'] == 'awaiting_confirmation' and not op.get('confirmation_id')
            and not out.exists() and op['source']['raw'] == task
            and op['proposal']['input_sha256'] == digest(body)
            and op['proposal']['machine_contract']['execution'][field] == value, 'invalid proposal')
    confirmation = host('confirm', oid, '--generation', str(op['generation']), '--digest', op['digest'],
                        '--trusted-action', '--actor', 'offline-reviewer')
    require(confirmation['status'] == 'confirmed' and not out.exists(), 'premature execution')
    cid = row['confirmation'] = confirmation['confirmation_id']
    result = host('execute', oid, '--confirmation-id', cid)
    row['run'] = result['run_id']
    require(result['status'] == 'succeeded' and result['run']['verification']['passed']
            and result['artifact']['published'] and source.read_bytes() == body, 'incorrect result')
    if arm == 'rc':
        require(result['delivery_verdict']['passed'], 'business review failed')
    data = out.read_bytes()
    row['output'] = digest(data)
    actual = (list(csv.reader(io.StringIO(data.decode('utf-8-sig'), newline=''), strict=True))
              if tabular else data)
    require(actual == expected and row['output'] == result['artifact']['sha256'], 'content mismatch')


def audit_db(path, rows):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True)) as db:
        require(db.execute('pragma integrity_check').fetchall() == [('ok',)], 'integrity check')
        operations = db.execute('select owner, operation_id, confirmation_id, run_id from rpe_operations')
        actual = sorted(operations)
        require(actual == sorted((r['case'], r['operation'], r['confirmation'], r['run']) for r in rows),
                'ownership or receipt mismatch')
        for table in ['runs', 'rpe_confirmations', 'rpe_proposals', 'rpe_proposal_executions']:
            require(db.execute(f'select count(*) from {table}').fetchone()[0] == len(rows), table)
        require(sorted(db.execute('select run_id,status,verification_ok from runs')) ==
                sorted((r['run'], 'succeeded', 1) for r in rows), 'unexpected executions')


def batch(python, arm, inputs, width, shared, repeat):
    record = dict(arm=arm, width=width, shared=shared, repeat=repeat)
    with TemporaryDirectory(prefix='engineering-') as directory:
        root = Path(directory).resolve()

        def run(case):
            started = perf_counter()
            row = dict(case=case[0], commands=[], queue=round(started-t0, 6))
            try:
                execute(root/case[0], root/('shared.db' if shared else case[0]+'.db'),
                        python, arm, case, row)
                row['passed'] = True
            except Exception as err:
                row.update(passed=False, error=str(err).replace(str(root), '<tmp>')[:300])
            row['seconds'] = round(perf_counter()-started, 6)
            return row

        t0 = perf_counter()
        with ThreadPoolExecutor(max_workers=width) as pool:
            record['rows'] = list(pool.map(run, inputs))
        record['seconds'] = round(perf_counter()-t0, 6)
        record['passed'] = all(row['passed'] for row in record['rows'])
        if record['passed']:
            try:
                if shared:
                    audit_db(root/'shared.db', record['rows'])
                else:
                    for row in record['rows']:
                        audit_db(root/(row['case']+'.db'), [row])
                record['audited_dbs'] = 1 if shared else len(inputs)
            except Exception as err:
                record.update(passed=False, error=str(err)[:150])
        record['with_audit'] = round(perf_counter()-t0, 6)
    return record


def results(batches):
    summary = []
    rows = [row for b in batches for row in b['rows']]
    require(len(rows) == 144 and len(batches) == 24 and all(b['passed'] for b in batches), 'failed batches')
    for field in ['operation', 'confirmation', 'run']:
        require(len({r[field] for r in rows}) == len(rows), 'duplicate '+field)
    for name in {r['case'] for r in rows}:
        group = [r for r in rows if r['case'] == name]
        require(len(group) == 24 and len({r['output'] for r in group}) == 1, 'byte mismatch')
    for width, shared in MATRIX:
        for arm in ('base', 'rc'):
            group = [b for b in batches if (b['width'], b['shared'], b['arm']) == (width, shared, arm)]
            require(sorted(b['repeat'] for b in group) == [1, 2, 3], 'incomplete matrix')
            tasks = [r for b in group for r in b['rows']]

            def p95(field):
                return sorted(r[field] for r in tasks)[ceil(.95*len(tasks))-1]

            summary.append(dict(arm=arm, width=width, shared=shared, correct=len(tasks),
                                wall_median=median(b['seconds'] for b in group),
                                queue_p95=p95('queue'), service_p95=p95('seconds')))
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('base', 'rc', 'source', 'uaek', 'out'):
        parser.add_argument('--'+name, required=True, type=Path)
    args = parser.parse_args()
    interpreters = {'base': args.base.absolute(), 'rc': args.rc.absolute()}
    info = {arm: identity(py, args.source if arm == 'rc' else None) for arm, py in interpreters.items()}
    for key in ('python', 'deps'):
        require(info['base'][key] == info['rc'][key], 'different runtimes')
    require(info['rc']['version'] == '2.4.0' and info['base']['version'] == '2.3.2', 'wrong versions')
    inputs = cases(args.source, args.uaek)
    require(len(set(digest(c[1]) for c in inputs)) == len(inputs) == 6, 'bad workload')
    report = dict(script_sha256=digest(Path(__file__).read_bytes()), installations=info, trees=VERSIONS,
                  plan_sha256=digest(Path(__file__).with_name('PLAN.md').read_bytes()),
                  inputs=[dict(name=n, sha256=digest(data), size=len(data), options=value,
                               input_rows=len(list(csv.reader(io.StringIO(data.decode()))))-1
                               if isinstance(want, list) else None,
                               expected_rows=len(want)-1 if isinstance(want, list) else None)
                          for n, data, value, want in inputs], batches=[], passed=False)
    with args.out.open('x') as f:
        def save():
            f.seek(0)
            json.dump(report, f, ensure_ascii=False, indent=2)
            f.truncate()
            f.flush()
        save()
        for repeat in range(1, 4):
            for i, (width, shared) in enumerate(MATRIX):
                for arm in (('base', 'rc') if (i+repeat) % 2 else ('rc', 'base')):
                    block = batch(interpreters[arm], arm, inputs, width, shared, repeat)
                    report['batches'].append(block)
                    save()
                    print(repeat, width, shared, arm, block['seconds'], block['passed'], flush=True)
                    if not block['passed']:
                        print(block.get('error'), [r.get('error') for r in block['rows'] if not r['passed']])
                        raise SystemExit(1)
        report['summary'] = results(report['batches'])
        report['passed'] = True
        save()


if __name__ == '__main__':
    main()
