"""D4-04 (C-25): built-in CSV/XLSX budgets reject over-limit input, forged
archive sizes, member bombs and over-budget outputs before any parser runs;
the dedupe path reads the source once per stage and streams instead of
materializing full record lists."""
from __future__ import annotations

import io
import struct
import tracemalloc
import zipfile

import pytest

from rpe_harness import tabular_budget
from rpe_harness.contracts import ExecutionPlan
from rpe_harness.execution import cleanup_staging, prepare_deduplication, publish_output
from rpe_harness.runtime import HarnessRuntime
from rpe_harness.verification import verify_deduplication


def _csv_bytes(rows):
    lines = ['id,value,note']
    lines += [f'{index},{index * 2},row-{index}' for index in rows]
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _write_csv(tmp_path, name='input.csv', rows=None):
    rows = rows if rows is not None else range(3)
    path = tmp_path / name
    path.write_bytes(_csv_bytes(rows))
    return path


def _request(tmp_path, input_name='input.csv', output_name='out.csv', **execution):
    payload = {
        'schema_version': 2, 'event_id': 'budget-run', 'capability': 'tabular.deduplicate',
        'goal': 'deduplicate rows by id', 'constraints': [],
        'execution': {'input_path': str(tmp_path / input_name),
                      'output_path': str(tmp_path / output_name), 'key_columns': ['id']},
    }
    payload['execution'].update(execution)
    return payload


def _forge_member_size(data, claimed=64):
    """Rewrite local/central header uncompressed sizes to claim a tiny member."""
    raw = bytearray(data)
    assert raw[0:4] == b'PK\x03\x04'
    struct.pack_into('<I', raw, 22, claimed)
    central = raw.rfind(b'PK\x01\x02')
    assert central > 0
    struct.pack_into('<I', raw, central + 24, claimed)
    return bytes(raw)


def _archive(members):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, content in members:
            archive.writestr(name, content)
    return buffer.getvalue()


def test_default_limits_and_env_validation(monkeypatch):
    for name in ('RPE_MAX_INPUT_BYTES', 'RPE_MAX_OUTPUT_BYTES', 'RPE_MAX_DECOMPRESSED_BYTES',
                 'RPE_MAX_COMPRESSION_RATIO', 'RPE_MAX_ARCHIVE_MEMBERS',
                 'RPE_CSV_MAX_INPUT_BYTES'):
        monkeypatch.delenv(name, raising=False)
    assert tabular_budget.limits() == {
        'input_bytes': 16 * 1048576, 'output_bytes': 16 * 1048576,
        'decompressed_bytes': 64 * 1048576, 'compression_ratio': 100,
        'archive_members': 2048}
    assert tabular_budget.csv_input_limit() == (16 * 1048576, [])
    monkeypatch.setenv('RPE_MAX_INPUT_BYTES', '1024')
    assert tabular_budget.limits()['input_bytes'] == 1024
    with pytest.raises(ValueError):
        monkeypatch.setenv('RPE_MAX_OUTPUT_BYTES', '0')
        tabular_budget.limits()
    with pytest.raises(ValueError):
        monkeypatch.setenv('RPE_MAX_DECOMPRESSED_BYTES', 'huge')
        tabular_budget.limits()
    with pytest.raises(ValueError):
        monkeypatch.setenv('RPE_CSV_MAX_INPUT_BYTES', 'zero')
        tabular_budget.csv_input_limit()


def test_csv_over_input_budget_is_rejected_before_parsing(tmp_path, monkeypatch):
    source = _write_csv(tmp_path, rows=range(50))
    monkeypatch.setenv('RPE_MAX_INPUT_BYTES', str(len(source.read_bytes()) - 1))
    runtime = HarnessRuntime(db_path=tmp_path / 'runs.sqlite')
    result = runtime.run(_request(tmp_path))
    assert result['status'] == 'rejected'
    assert result['error']['type'] == 'BudgetExceeded'
    assert 'byte budget' in result['error']['message']
    assert not (tmp_path / 'out.csv').exists()


def test_explicit_csv_override_lifts_the_cap_with_a_warning(tmp_path, monkeypatch):
    source = _write_csv(tmp_path, rows=range(50))
    monkeypatch.setenv('RPE_MAX_INPUT_BYTES', '128')
    monkeypatch.setenv('RPE_CSV_MAX_INPUT_BYTES', 'unlimited')
    result = HarnessRuntime(db_path=tmp_path / 'runs.sqlite').run(_request(tmp_path))
    assert result['status'] == 'succeeded'
    assert (tmp_path / 'out.csv').exists()
    warnings = result['verification']['budget_warnings']
    assert warnings == [tabular_budget._UNLIMITED_WARNING]
    monkeypatch.setenv('RPE_CSV_MAX_INPUT_BYTES', str(len(source.read_bytes())))
    clean = HarnessRuntime(db_path=tmp_path / 'runs2.sqlite').run(
        _request(tmp_path, output_name='out2.csv'))
    assert clean['status'] == 'succeeded'
    assert 'budget_warnings' not in clean['verification']


def test_forged_zip_member_size_cannot_fake_or_hide_decompression(tmp_path, monkeypatch):
    # The scan counts the bytes it really reads: a forged small claim fails
    # closed (CRC mismatch), a forged huge claim on tiny content is not trusted.
    forged = _forge_member_size(_archive([('xl/worksheets/sheet1.xml', 'x' * 1_000_000)]))
    with zipfile.ZipFile(io.BytesIO(forged)) as archive:
        info = archive.infolist()[0]
        assert info.file_size == 64  # the forged claim
        with pytest.raises(zipfile.BadZipFile):
            archive.read(info)  # truncated content fails its CRC
    monkeypatch.setenv('RPE_MAX_DECOMPRESSED_BYTES', '1024')
    with pytest.raises(ValueError, match='invalid xlsx archive'):
        tabular_budget.check_archive(forged)
    # A member that really decompresses over budget is rejected before openpyxl.
    bomb = _archive([('xl/worksheets/sheet1.xml', 'x' * 1_000_000)])
    with pytest.raises(tabular_budget.BudgetExceeded):
        tabular_budget.check_archive(bomb)

    def forbidden(*args, **kwargs):
        raise AssertionError('openpyxl must not run on an over-budget archive')

    monkeypatch.setattr('openpyxl.load_workbook', forbidden)
    source = tmp_path / 'bomb.xlsx'
    source.write_bytes(bomb)
    with pytest.raises(tabular_budget.BudgetExceeded):
        ExecutionPlan.from_request({
            'schema_version': 2, 'event_id': 'bomb', 'capability': 'tabular.deduplicate',
            'goal': 'inspect', 'constraints': [],
            'execution': {'input_path': str(source), 'output_path': str(tmp_path / 'o.xlsx'),
                          'key_columns': ['id'], 'sheet': None}})
    assert not (tmp_path / 'o.xlsx').exists()
    # An oversized claim on tiny content passes only because the actual
    # decompressed bytes (64), not ZipInfo, decide the budget.
    oversized = _forge_member_size(_archive([('xl/worksheets/sheet1.xml', b'y' * 64)]),
                                   claimed=0x10000000)
    with zipfile.ZipFile(io.BytesIO(oversized)) as archive:
        assert archive.infolist()[0].file_size == 0x10000000
    tabular_budget.check_archive(oversized)


def test_member_count_and_compression_ratio_budgets(monkeypatch):
    many = _archive([(f'f{index}.txt', b'') for index in range(20)])
    monkeypatch.setenv('RPE_MAX_ARCHIVE_MEMBERS', '10')
    with pytest.raises(tabular_budget.BudgetExceeded):
        tabular_budget.check_archive(many)
    monkeypatch.delenv('RPE_MAX_ARCHIVE_MEMBERS')
    ratio = _archive([('payload.txt', b'a' * 200_000)])
    monkeypatch.setenv('RPE_MAX_COMPRESSION_RATIO', '10')
    with pytest.raises(tabular_budget.BudgetExceeded):
        tabular_budget.check_archive(ratio)


def test_output_over_budget_is_rejected_and_staging_cleaned(tmp_path, monkeypatch):
    source = _write_csv(tmp_path, rows=range(20))
    monkeypatch.setenv('RPE_MAX_OUTPUT_BYTES', '10')
    with pytest.raises(tabular_budget.BudgetExceeded):
        prepare_deduplication(source, tmp_path / 'out.csv', ['id'])
    assert not (tmp_path / 'out.csv').exists()
    assert not list(tmp_path.glob('.rpe-*')), 'staging must be cleaned on budget rejection'
    result = HarnessRuntime(db_path=tmp_path / 'runs.sqlite').run(_request(tmp_path, output_name='out2.csv'))
    assert result['status'] == 'rejected'
    assert result['error']['type'] == 'BudgetExceeded'
    assert not (tmp_path / 'out2.csv').exists()


def test_source_is_read_once_by_the_contract_and_once_per_stage(tmp_path, monkeypatch):
    from rpe_harness import contracts, execution, path_binding
    _write_csv(tmp_path)
    counts = {'contracts': 0, 'execution': 0, 'verify': 0}
    for module, key in ((contracts, 'contracts'), (execution, 'execution')):
        original = module.read_source

        def counted(*args, _original=original, _key=key, **kwargs):
            counts[_key] += 1
            return _original(*args, **kwargs)

        monkeypatch.setattr(module, 'read_source', counted)
    original_binding = path_binding.read_source

    def counted_binding(*args, **kwargs):
        counts['verify'] += 1
        return original_binding(*args, **kwargs)

    monkeypatch.setattr(path_binding, 'read_source', counted_binding)
    result = HarnessRuntime(db_path=tmp_path / 'runs.sqlite').run(_request(tmp_path))
    assert result['status'] == 'succeeded'
    assert counts == {'contracts': 1, 'execution': 1, 'verify': 1}, counts


def test_publish_hashes_the_staging_artifact_in_a_stream(tmp_path):
    import pathlib
    from rpe_harness.tasks import plan_from_request
    source = _write_csv(tmp_path, rows=range(5))
    plan = plan_from_request(_request(tmp_path))
    prepared = prepare_deduplication(source, tmp_path / 'out.csv', ['id'])
    report = verify_deduplication(prepared, plan)
    assert report['passed'] is True
    reads = []

    def forbidden(self, *args, **kwargs):
        reads.append(self)
        raise AssertionError('publish must not load the staging artifact whole')

    try:
        import unittest.mock
        with unittest.mock.patch.object(pathlib.Path, 'read_bytes', forbidden):
            publish_output(prepared, plan=plan)
    finally:
        cleanup_staging(prepared)
    assert reads == []
    published = (tmp_path / 'out.csv').read_bytes().decode('utf-8-sig')
    assert published.replace('\r\n', '\n') == (
        'id,value,note\n0,0,row-0\n1,2,row-1\n2,4,row-2\n3,6,row-3\n4,8,row-4\n')


def test_streaming_dedupe_memory_stays_bounded(tmp_path):
    source = tmp_path / 'large.csv'
    rows = 120_000
    lines = ['id,value,note']
    # Only 100 distinct keys: a full record list would retain every duplicate
    # row; a streaming scan keeps only the seen keys.
    lines += [f'{index % 100},{index},row-{index}' for index in range(rows)]
    source.write_bytes(('\n'.join(lines) + '\n').encode('utf-8'))
    size = source.stat().st_size
    tracemalloc.start()
    try:
        prepared = prepare_deduplication(source, tmp_path / 'out.csv', ['id'])
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    try:
        assert prepared['input_rows'] == rows and prepared['output_rows'] == 100
        assert peak < 3 * size + 4 * 1048576, (peak, size)
    finally:
        cleanup_staging(prepared)
    assert not (tmp_path / 'out.csv').exists()
