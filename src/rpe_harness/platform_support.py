"""Platform support boundary (D4-05).

2.5 runs the evolution/assets upgrade loop only on POSIX hosts. On Windows
those verbs fail closed with a structured declaration: they run nothing and
promise nothing, while the fixed built-in contracts stay available.
"""
from __future__ import annotations

import os
import sys


def is_windows():
    return os.name == 'nt' or sys.platform.startswith('win')


def unsupported_evolution_assets():
    """Declare Windows unsupported for evolution/assets; None where supported."""
    if not is_windows():
        return None
    return {'status': 'unsupported', 'error_code': 'unsupported_platform',
            'reason': 'evolution and assets are POSIX-only in 2.5; '
                      'built-in contracts remain available on Windows'}


def evolution_assets_status():
    return unsupported_evolution_assets() or {'status': 'supported'}
