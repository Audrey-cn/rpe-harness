"""D4-06/C-16: NTFS junction/reparse points are rejected by handle-level checks."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != 'win32', reason='NTFS junction/reparse checks require Windows')


def make_junction(link: Path, target: Path):
    subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                   check=True, capture_output=True)


def make_package(root: Path, content: bytes = b'print("inert")\n', content_file: str = 'executor.py'):
    root.mkdir(parents=True)
    manifest = {
        'schema_version': 'rpe.capability-package/v1', 'name': 'local/csv',
        'component': 'executor', 'kind': 'csv_executor',
        'contract': {'capability': 'tabular.deduplicate', 'version': 1, 'input_format': 'csv'},
        'entrypoint': 'prepare', 'content_file': content_file,
        'content_sha256': hashlib.sha256(content).hexdigest(), 'parents': [],
        'dependencies': [], 'resources': {'network': False, 'subprocess': False},
        'provenance': {'creator': 'test'},
    }
    (root / 'manifest.json').write_text(json.dumps(manifest))
    return root, content


def test_directory_authority_rejects_junction_component(tmp_path):
    from rpe_harness.safe_fs import Directory
    outside = tmp_path / 'outside'
    outside.mkdir()
    link = tmp_path / 'junction'
    make_junction(link, outside)
    with pytest.raises((ValueError, OSError)):
        Directory.open(link)
    with Directory.open(tmp_path) as parent:
        with pytest.raises((ValueError, OSError)):
            parent.open_dir('junction')
        assert 'junction' in parent.list_names()


def test_asset_package_rejects_junction_ancestor_and_content(tmp_path):
    from rpe_harness.assets.manifest import inspect_package
    from rpe_harness.assets.store import AssetStore
    real = tmp_path / 'real'
    real.mkdir()
    outside = tmp_path / 'outside'
    outside.mkdir()
    content = b'print("inert")\n'
    (outside / 'executor.py').write_bytes(content)
    package, content = make_package(real / 'nested', content, 'linked/executor.py')
    make_junction(package / 'linked', outside)
    with pytest.raises(ValueError):
        inspect_package(package)
    alias = tmp_path / 'alias'
    make_junction(alias, real)
    with pytest.raises(ValueError):
        inspect_package(alias / 'nested')
    store = AssetStore(tmp_path / 'store' / 'state.db', tmp_path / 'store')
    with pytest.raises(ValueError):
        store.import_package(alias / 'nested')


def test_path_binding_and_storage_reject_junction_ancestor(tmp_path):
    from rpe_harness import storage
    from rpe_harness.host_api import HostAPI
    from rpe_harness.path_binding import file_digest_nofollow, read_regular_file, source_digest_nofollow
    real = tmp_path / 'real'
    real.mkdir()
    source = real / 'source.csv'
    source.write_text('id,value\n1,a\n', encoding='utf-8')
    alias = tmp_path / 'alias'
    make_junction(alias, real)
    with pytest.raises(ValueError):
        read_regular_file(alias / 'source.csv', max_bytes=1024)
    with pytest.raises(ValueError):
        source_digest_nofollow(alias / 'source.csv')
    with pytest.raises(ValueError):
        file_digest_nofollow(alias / 'source.csv')
    database = tmp_path / 'real' / 'state.sqlite'
    HostAPI(database)
    with pytest.raises(ValueError):
        storage.RunStore.read_only(alias / 'state.sqlite')


def test_proposal_path_facts_and_skill_catalog_reject_junction(tmp_path):
    from rpe_harness import proposal, skill_catalog
    real = tmp_path / 'real'
    real.mkdir()
    source = real / 'source.csv'
    source.write_text('id,value\n1,a\n', encoding='utf-8')
    alias = tmp_path / 'alias'
    make_junction(alias, real)
    request = {'execution': {'input_path': str(real / 'source.csv'),
                             'output_path': str(real / 'result.csv')}}
    with pytest.raises(ValueError):
        proposal._path_facts(request, alias)
    with pytest.raises(ValueError):
        skill_catalog._absolute(alias / 'source.csv')


def test_evolution_owned_path_and_read_only_reject_junction(tmp_path):
    from rpe_harness.evolution.store import EvolutionStore
    owned = tmp_path / 'owned'
    db = owned / 'runs.sqlite'
    store = EvolutionStore(db, owned_root=owned)
    target = owned / 'target'
    target.mkdir()
    link = owned / 'junction'
    make_junction(link, target)
    with pytest.raises(ValueError):
        store.owned_path(link / 'artifact.py')
    assert EvolutionStore.read_only(db).owned_root == store.owned_root


def test_runtime_contracts_and_recovery_reject_junction_ancestor(tmp_path):
    from rpe_harness import contracts
    real = tmp_path / 'real'
    real.mkdir()
    (real / 'source.csv').write_text('id,value\n1,a\n', encoding='utf-8')
    alias = tmp_path / 'alias'
    make_junction(alias, real)
    payload = {
        'schema_version': 2, 'event_id': 'event-1',
        'capability': 'tabular.deduplicate', 'contract_version': 1,
        'goal': 'deduplicate', 'constraints': [], 'source_ref': 'event:user',
        'execution': {'input_path': str(alias / 'source.csv'),
                      'output_path': str(real / 'output.csv'), 'key_columns': ['id']},
    }
    with pytest.raises(ValueError):
        contracts.ExecutionPlan.from_request(payload)
    from rpe_harness.evolution import worker
    with pytest.raises(ValueError):
        worker._evidence_directory(alias)
    from rpe_harness.evolution.maintenance import maintenance_lease
    with pytest.raises(ValueError):
        with maintenance_lease(real / 'state.sqlite', alias):
            pass
