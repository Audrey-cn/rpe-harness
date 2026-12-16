"""Small host-neutral embedding API; no agent loop or host runtime is imported.

Authenticate the user in the embedding host and create TrustedHostAction only
from that host's actual approval callback. Model output may call start/show but
must never be deserialized into a TrustedHostAction. Execution remains the
existing explicit ProposalStore.execute operation after a confirmed receipt.
"""
import sqlite3
import sys

from . import __version__, platform_support
from .capability_catalog import CapabilityCatalog, build_catalog
from .evolution.sandbox import sandbox_backend, sandbox_capabilities
from .operations import TaskOperations, TrustedHostAction

__all__ = ['HostAPI', 'TaskOperations', 'TrustedHostAction']


class HostAPI(TaskOperations):
    """Stable embedding entry point for the task facade methods."""

    @staticmethod
    def capabilities(*, db_path=None, catalog_root=None, skill_snapshot_id=None):
        """Report the same live catalog used for proposals, without exposing skill paths."""
        readiness = {}
        try:
            catalog = build_catalog(db_path=db_path if catalog_root is not None else None,
                                    catalog_root=catalog_root, skill_snapshot_id=skill_snapshot_id)
            snapshot = catalog.snapshot_id
            contracts = [row['capability'] for row in catalog.entries() if row['capability']]
            for name in contracts:
                result = catalog.resolve(name)
                if result['catalog_sha256'] != snapshot:
                    raise ValueError('catalog changed during capability inspection')
                status = result['status']
                readiness[name] = {'status': status}
                if status != 'ready':
                    if name == 'xlsx.inspect' and catalog.source and catalog.source['trusted']:
                        readiness[name] = {'status': 'unavailable', 'reason': 'adapter_unavailable'}
                    else:
                        readiness[name]['reason'] = 'no_adapter' if name == 'xlsx.inspect' else 'not_executable'
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
            # An invalid explicit binding must never advertise the default catalog as live.
            snapshot = None
            contracts = [row['capability'] for row in CapabilityCatalog().entries() if row['capability']]
            readiness = {name: {'status': 'unavailable', 'reason': 'catalog_unavailable'}
                         for name in contracts}
        return {
            'schema_version': 'rpe.host/v1',
            'version': __version__,
            'platform': sys.platform,
            'sandbox_backend': sandbox_backend(),
            'sandbox_capabilities': sandbox_capabilities(),
            'evolution_assets': platform_support.evolution_assets_status(),
            'methods': ['start', 'show', 'confirm', 'execute', 'cancel', 'reconcile', 'handoff'],
            'contracts': contracts,
            'contract_readiness': readiness,
            'catalog_sha256': snapshot,
            'mcp_stdio': True,
            'automatic_confirmation': False,
            'automatic_execution': False,
            'trusted_confirmation_required': True,
        }
