"""Platform support boundary (D4-06).

The 2.5 release declared evolution/assets unsupported on Windows (D4-05).
The 2.6 A branch makes the same no-follow directory authority portable with
Windows handle-level validation, so the verbs are supported where tested.
"""
from __future__ import annotations

import os
import sys


def is_windows():
    return os.name == 'nt' or sys.platform.startswith('win')


def unsupported_evolution_assets():
    """Declare evolution/assets unsupported; None where supported (all platforms in 2.6)."""
    return None


def evolution_assets_status():
    return unsupported_evolution_assets() or {'status': 'supported'}
