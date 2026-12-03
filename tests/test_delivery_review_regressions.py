"""Resource-boundary regressions from the independent delivery review."""
import json
import os
import subprocess
import sys

import pytest


@pytest.mark.skipif(not hasattr(os, 'mkfifo'), reason='POSIX FIFO control')
def test_semantic_cache_fifo_is_rejected_without_blocking(tmp_path):
    os.mkfifo(tmp_path / ('a' * 64 + '.json'), 0o600)
    probe = (
        'import json; from pathlib import Path; '
        'from rpe_harness.semantic_skills import _read_cached_intent; '
        f'print(json.dumps(_read_cached_intent(Path({str(tmp_path)!r}), "a" * 64)))'
    )
    result = subprocess.run([sys.executable, '-c', probe], capture_output=True, text=True,
                            check=True, timeout=2)
    intent, reason = json.loads(result.stdout)
    assert intent is None
    assert reason in ('invalid_permissions', 'invalid_entry')
