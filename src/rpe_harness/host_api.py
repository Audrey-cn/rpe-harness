"""Small host-neutral embedding API; no agent loop or host runtime is imported.

Authenticate the user in the embedding host and create TrustedHostAction only
from that host's actual approval callback. Model output may call start/show but
must never be deserialized into a TrustedHostAction. Execution remains the
existing explicit ProposalStore.execute operation after a confirmed receipt.
"""
import sqlite3
from pathlib import Path

from . import __version__, capability_catalog, platform_support
from .capability_catalog import CapabilityCatalog, build_catalog, capability_metadata, execution_schema
from .contract_sdk import DEFAULT_REGISTRY
from .evolution.sandbox import sandbox_backend, sandbox_capabilities
from .operations import TaskOperations, TrustedHostAction

__all__ = ['HostAPI', 'TaskOperations', 'TrustedHostAction']


class HostAPI(TaskOperations):
    """Stable embedding entry point for the task facade methods."""

    @staticmethod
    def capabilities(*, db_path=None, catalog_root=None, skill_snapshot_id=None):
        """Report the same live catalog used for proposals, without exposing skill paths."""
        readiness, metadata, schemas = {}, {}, {}
        try:
            trusted_db = Path(db_path).expanduser().resolve() if db_path is not None else None
            trusted_root = (Path(catalog_root).expanduser().resolve()
                            if catalog_root is not None else None)
            catalog = build_catalog(db_path=trusted_db if trusted_root is not None else None,
                                    catalog_root=trusted_root, skill_snapshot_id=skill_snapshot_id)
            snapshot = catalog.snapshot_id
            entries = [row for row in catalog.entries() if row['capability']]
            contracts = [row['capability'] for row in entries]
            for entry in entries:
                name = entry['capability']
                schema = execution_schema(entry)
                metadata[name] = capability_metadata(entry)
                schemas[name] = schema
                result = catalog.resolve(name)
                if result['catalog_sha256'] != snapshot:
                    raise ValueError('catalog changed during capability inspection')
                status, reason = result['status'], result.get('reason')
                if status == 'ready' and schema is not None:
                    readiness[name] = {'status': 'ready'}
                elif reason in ('platform_unsupported', 'sandbox_unavailable'):
                    readiness[name] = {'status': 'unavailable', 'reason': reason}
                elif reason == 'schema_pending' or schema is None:
                    readiness[name] = {'status': 'schema_pending', 'reason': 'schema_unavailable'}
                elif name == 'xlsx.inspect':
                    if catalog.source and catalog.source['trusted']:
                        readiness[name] = {'status': 'unavailable', 'reason': 'adapter_unavailable'}
                    else:
                        readiness[name] = {'status': 'unsupported', 'reason': 'no_adapter'}
                else:
                    readiness[name] = {'status': status, 'reason': reason or 'not_executable'}
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
            # An invalid explicit binding must never advertise the default catalog as live.
            snapshot = None
            default_entries = [row for row in CapabilityCatalog().entries() if row['capability']]
            contracts = [row['capability'] for row in default_entries]
            metadata, schemas = {}, {}
            for entry in default_entries:
                name = entry['capability']
                metadata[name] = capability_metadata(entry)
                schemas[name] = execution_schema(entry)
            readiness = {name: {'status': 'unavailable', 'reason': 'catalog_unavailable'}
                         for name in contracts}
        DEFAULT_REGISTRY.load_entry_points()
        plugin_load_errors = [dict(item) for item in DEFAULT_REGISTRY.load_errors]
        return {
            'schema_version': 'rpe.host/v1',
            'version': __version__,
            'platform': capability_catalog.host_platform(),
            'sandbox_backend': sandbox_backend(),
            'sandbox_capabilities': sandbox_capabilities(),
            'evolution_assets': platform_support.evolution_assets_status(),
            'methods': ['start', 'show', 'confirm', 'execute', 'cancel', 'reconcile', 'handoff'],
            'contracts': contracts,
            'contract_readiness': readiness,
            'contract_metadata': metadata,
            'contract_schemas': schemas,
            'plugin_load_errors': plugin_load_errors,
            'catalog_sha256': snapshot,
            'mcp_stdio': True,
            'scoped_json_v1': True,
            'automatic_confirmation': False,
            'automatic_execution': False,
            'trusted_confirmation_required': True,
        }
