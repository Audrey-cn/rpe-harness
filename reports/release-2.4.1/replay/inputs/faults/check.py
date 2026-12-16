"""Offline fault isolation against an installed candidate. Print evidence even on unexpected failures."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
from importlib import metadata
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from time import perf_counter

HERE = Path(__file__).resolve().parent
FILES = [
    ('rpe', 'integrations/dsh/package.json'),
    ('rpe', 'data/skill_index.json'),
    ('uaek', 'benchmarks/results/audit.json'),
    ('rpe', 'reports/v1.15.0/validation/preservation-baseline.json'),
    ('uaek', 'benchmarks/evidence/external/local-campaign-001/summary.json'),
    ('rpe', 'reports/v1.2.0/evidence/hermes-repeated-comparison.json'),
]
FAULTS = ('wrong_digest', 'replaced_after_confirmation', 'edited_after_delivery')
TASK = 'Minify input.json into out.json.'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def digest(data):
    return sha256(data).hexdigest()


def source_map(root):
    return {str(p.relative_to(root)): digest(p.read_bytes()) for p in root.rglob('*.py')}


def compact(data):
    """The oracle removes whitespace only outside JSON strings, retaining raw token bytes."""
    text = data.decode('utf-8')
    result, index = [], 0
    while index < len(text):
        if text[index] == '"':
            _, end = json.decoder.scanstring(text, index + 1)
            result.append(text[index:end])
            index = end
        else:
            if text[index] not in ' \t\n\r':
                result.append(text[index])
            index += 1
    expected = (''.join(result) + '\n').encode()
    require(json.loads(data) == json.loads(expected), 'oracle changed JSON')
    return expected


def run_task(root, row, data, other, expected):
    owner, fault = row['owner'], row['fault']
    work = root / owner
    work.mkdir()
    src, out = work / 'input.json', work / 'out.json'
    src.write_bytes(data)
    row['input_sha256'] = digest(data)
    chosen = row['selected_sha256'] = digest(other if fault == FAULTS[0] else data)

    def host(*args, status, code=0):
        command = [sys.executable, '-BI', '-m', 'rpe_harness', 'host', *args,
                   '--owner', owner, '--db', str(root / 'host.sqlite')]
        item = {'op': args[0]}
        row['commands'].append(item)
        start = perf_counter()
        try:
            result = subprocess.run(command, cwd=work, capture_output=True, timeout=60,
                                    env=dict(PATH=os.defpath, HOME=str(work), TMPDIR=str(work)))
        finally:
            item['s'] = round(perf_counter() - start, 6)
        item['exit'] = result.returncode
        if result.stderr:
            item['stderr_sha256'] = digest(result.stderr)
        response = json.loads(result.stdout)
        item['status'] = response['status']
        for field in ('reason', 'error_code'):
            if field in response:
                item[field] = response[field]
        require(item['status'] == status and item['exit'] == code, 'unexpected ' + args[0] + ' response')
        return response

    wrong = fault == FAULTS[0]
    op = host('start', '--workspace', str(work), '--session-id', owner, '--text', TASK,
              '--attachment', src.name, '--attachment-sha256', chosen,
              status='conflict' if wrong else 'awaiting_confirmation', code=2 if wrong else 0)
    require(not op.get('confirmation_id') and not out.exists() and src.read_bytes() == data,
            'effects before approval')
    if wrong:
        require(op['reason'] == 'attachment_changed' and not op.get('operation_id')
                and not op.get('proposal_id') and not op.get('run_id'), 'unsafe selection')
        row['published'] = False
        return
    oid, proposal = row['operation'], row['proposal'] = op['operation_id'], op['digest']
    require(op['owner'] == owner and op['source']['raw'] == TASK
            and op['proposal']['input_sha256'] == chosen and op['proposal_id'] == proposal
            and op['proposal']['machine_contract']['execution']['style'] == 'minify'
            and op['draft']['execution'] == dict(input_path=src.name, output_path=out.name, style='minify'),
            'incorrect proposal')
    receipt = host('confirm', oid, '--generation', str(op['generation']), '--digest', proposal,
                   '--trusted-action', '--actor', 'offline-reviewer', status='confirmed')
    cid = row['confirmation'] = receipt['confirmation_id']
    require(receipt['owner'] == owner and receipt['operation_id'] == oid and receipt['digest'] == proposal
            and not out.exists() and src.read_bytes() == data, 'confirmation linkage or premature delivery')
    if fault == FAULTS[1]:
        src.write_bytes(other)
        row['replaced_input_sha256'] = digest(other)
        rejected = host('execute', oid, '--confirmation-id', cid, status='error', code=2)
        require(rejected['error_code'] == 'invalid_request'
                and rejected['error'] == 'minimal state source input changed', 'wrong replacement rejection')
        row['reason'] = rejected['error']
        held = host('show', oid, status='confirmed')
        require(not out.exists() and not held.get('run_id') and not held.get('artifact')
                and held['confirmation_id'] == cid and src.read_bytes() == other,
                'substituted bytes published or admitted')
        row['published'] = False
        return

    done = host('execute', oid, '--confirmation-id', cid, status='succeeded')
    row['run'] = done['run_id']
    actual = out.read_bytes()
    row['output_sha256'] = digest(actual)
    row['published'] = done['artifact']['published']
    require(done['owner'] == owner and done['operation_id'] == oid and done['confirmation_id'] == cid
            and done['run']['verification']['passed'] and done['delivery_verdict']['passed']
            and row['published'] and Path(done['artifact']['path']) == out
            and done['artifact']['sha256'] == digest(actual) and actual == expected
            and json.loads(actual) == json.loads(data) and src.read_bytes() == data,
            'independent delivery audit failed')
    edited = fault == FAULTS[2]
    if edited:
        out.write_bytes(other)
        row['edited_output_sha256'] = digest(other)
    view = host('show', oid, status='failed' if edited else 'succeeded', code=1 if edited else 0)
    verdict = view['delivery_verdict']
    row['live_audit_passed'] = verdict['passed']
    row['historical_status'] = view['run']['status']
    require(view['run_id'] == row['run'] and view['run'] == done['run']
            and view['artifact'] == done['artifact'] and row['historical_status'] == 'succeeded'
            and src.read_bytes() == data and out.read_bytes() == (other if edited else actual)
            and verdict['passed'] is not edited, 'history or live verification mismatch')
    if edited:
        require(verdict['reason'] == 'artifact_mismatch', 'wrong edit verdict')
        row['reason'] = verdict['reason']


def audit(root, rows, scenario):
    counts = {}
    tables = ('rpe_proposals', 'rpe_operations', 'rpe_confirmations', 'rpe_proposal_executions', 'runs')
    with closing(sqlite3.connect((root / 'host.sqlite').as_uri() + '?mode=ro', uri=True)) as db:
        counts['integrity_check'] = db.execute('PRAGMA integrity_check').fetchall()
        require(counts['integrity_check'] == [('ok',)] and not db.execute('PRAGMA foreign_key_check').fetchall(),
                'database integrity failure')
        for table in tables:
            counts[table] = db.execute('SELECT count(*) FROM ' + table).fetchone()[0]
        approvals = 5 if scenario == FAULTS[0] else 6
        runs = 6 if scenario == FAULTS[2] else 5
        require([counts[k] for k in tables] == [approvals] * 3 + [runs] * 2, 'database count mismatch')
        linked = db.execute('''SELECT o.owner, o.operation_id, o.proposal_id, o.confirmation_id, o.run_id,
                    r.status, r.artifact_json, e.event_id, x.event_id
                FROM rpe_operations o JOIN rpe_confirmations c ON o.confirmation_id = c.confirmation_id
                    AND o.proposal_id = c.proposal_id
                LEFT JOIN runs r ON r.run_id = o.run_id
                LEFT JOIN events e ON e.id = r.event_fk
                LEFT JOIN rpe_proposal_executions x ON x.confirmation_id = c.confirmation_id''').fetchall()
        require(len(linked) == approvals, 'database linkage missing')
        by_owner = {r['owner']: r for r in rows}
        require({t[0] for t in linked} == {r['owner'] for r in rows if 'confirmation' in r},
                'owner mismatch')
        for owner, oid, pid, cid, rid, status, artifact, event, execution in linked:
            row = by_owner[owner]
            require((oid, pid, cid, rid) == (row['operation'], row['proposal'], row['confirmation'],
                                            row.get('run')), 'cross-linked receipt')
            if rid:
                require(status == 'succeeded' and json.loads(artifact)['sha256'] == row['output_sha256']
                        and event == execution == 'review-' + cid, 'historical run linkage changed')
            else:
                require(row['fault'] == FAULTS[1] and execution is None, 'unexplained missing run')
    return counts


def batch(scenario, corpus):
    barrier = Barrier(6)
    rows = [{'owner': 'lane-' + str(i), 'fault': scenario if i == 0 else None, 'commands': []}
            for i in range(6)]
    with TemporaryDirectory(dir=HERE) as temp:
        root = Path(temp)
        start = perf_counter()

        def task(i):
            row = rows[i]
            barrier.wait(timeout=60)
            begin = perf_counter()
            row['queue_s'] = round(begin - start, 6)
            try:
                run_task(root, row, corpus[i][0], corpus[(i + 1) % 6][0], corpus[i][1])
                row['passed'] = True
            except Exception as exc:
                row['passed'] = False
                row['error'] = type(exc).__name__ + (': ' + str(exc) if type(exc) is ValueError else '')
            finally:
                row['processing_s'] = round(perf_counter() - begin, 6)

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(task, range(6)))
        result = {'scenario': scenario, 'wall_s': round(perf_counter() - start, 6), 'rows': rows}
        before = perf_counter()
        try:
            result['database'] = audit(root, rows, scenario)
        except Exception as exc:
            result['audit_error'] = type(exc).__name__ + (': ' + str(exc) if type(exc) is ValueError else '')
        result['audit_s'] = round(perf_counter() - before, 6)
        result['passed'] = 'database' in result and all(r['passed'] for r in rows)
        return result


def main():
    roots = {'rpe': Path(os.environ['RPE_CHECKOUT']).resolve(),
             'uaek': Path(os.environ.get('UAEK_CHECKOUT', HERE.parents[3] / 'universal-agent-embedding-kit'))}
    dist = metadata.distribution('rpe-harness')
    package = source_map(dist.locate_file('rpe_harness'))
    require(dist.version == '2.4.0' and package == source_map(roots['rpe'] / 'src/rpe_harness'),
            'installed candidate differs from checkout')
    paths = [roots[project] / name for project, name in FILES]
    body = [p.read_bytes() for p in paths]
    require(len(set(body)) == 6, 'inputs must differ')
    corpus = [(data, compact(data)) for data in body]
    samples = [dict(owner='lane-' + str(i), project=project, file=name,
                    size=len(body[i]), sha256=digest(body[i])) for i, (project, name) in enumerate(FILES)]
    batches = [batch(scenario, corpus) for scenario in FAULTS]
    unique = {}
    for field in ('operation', 'confirmation', 'run'):
        ids = [row[field] for group in batches for row in group['rows'] if field in row]
        unique[field] = len(set(ids))
    unchanged = body == [p.read_bytes() for p in paths]
    passed = (unchanged and all(group['passed'] for group in batches)
              and unique == {'operation': 17, 'confirmation': 17, 'run': 16})
    print(json.dumps(dict(version=dist.version, script_sha256=digest(Path(__file__).read_bytes()),
                          package_py_sha256=digest(json.dumps(package, sort_keys=True).encode()),
                          task=TASK, inputs=samples, batches=batches, unique=unique,
                          source_files_unchanged=unchanged, passed=passed), indent=2))
    return 0 if passed else 1


if __name__ == '__main__':
    sys.exit(main())
