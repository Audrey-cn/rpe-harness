"""Documentation consistency checks (metadata, badges, limits, links).

These tests are local and network-free: external links are not fetched.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
README = ROOT / "README.md"
README_ZH = ROOT / "README.zh-CN.md"
PYPROJECT = ROOT / "pyproject.toml"
NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
CANONICAL_EN = "local verifiable execution and approval kernel"
CANONICAL_ZH = "本地可验证执行与审批内核"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_code_blocks(markdown: str) -> str:
    return re.sub(r"```.*?```", "", markdown, flags=re.S)


def _github_anchors(markdown: str) -> set[str]:
    anchors: set[str] = set()
    counts: dict[str, int] = {}
    in_fence = False
    for line in markdown.splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{1,6})\s+(.*?)\s*$", line)
        if not match:
            continue
        heading = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", match.group(2))
        heading = heading.replace("`", "").strip().lower()
        slug = "".join(ch for ch in heading if ch in " -_" or ch.isalnum())
        slug = slug.replace(" ", "-")
        count = counts.get(slug, 0)
        counts[slug] = count + 1
        anchors.add(slug if count == 0 else f"{slug}-{count}")
    return anchors


def _relative_targets(markdown: str) -> list[str]:
    targets = re.findall(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)", markdown)
    targets += re.findall(r'(?:href|src)="([^"]+)"', markdown)
    return [t for t in targets if not t.startswith(("http://", "https://", "mailto:"))]


def _honest_limits_section(path: Path, heading: str) -> str:
    lines = _read(path).splitlines()
    collected: list[str] = []
    inside = False
    for line in lines:
        if line.startswith("## ") and heading in line:
            inside = True
            continue
        if inside and (line.startswith("## ") or line.strip() == "---"):
            break
        if inside:
            collected.append(line)
    assert collected, f"missing Honest Limits section in {path.name}"
    return "\n".join(collected)


def test_positioning_metadata_is_consistent():
    description = tomllib.loads(_read(PYPROJECT))["project"]["description"]

    import rpe_harness

    docstring = rpe_harness.__doc__ or ""
    assert CANONICAL_EN in description.lower()
    assert CANONICAL_EN in docstring.lower()
    assert CANONICAL_EN in _read(README).lower()
    assert CANONICAL_ZH in _read(README_ZH)

    assert "deterministic data cleaning and transformation" in description.lower()
    for text in (description, docstring, _read(README), _read(README_ZH)):
        assert "State-driven capability addressing" not in text


def test_research_preview_markers_and_historical_architecture():
    assert "Research Preview" in _read(ROOT / "docs/capability-addressing.md")
    assert "研究预览" in _read(ROOT / "docs/capability-addressing.zh-CN.md")
    assert "研究预览" in _read(ROOT / "docs/mcsi-spec.md")
    architecture = _read(ROOT / "docs/architecture.md")
    assert "历史文档" in architecture
    assert "1.6 历史" in architecture.splitlines()[0]


def test_contract_badge_matches_live_capabilities(tmp_path):
    from rpe_harness.host_api import HostAPI

    caps = HostAPI.capabilities(db_path=str(tmp_path / "capabilities.sqlite"))
    assert len(caps["contracts"]) == 7
    ready = [name for name, row in caps["contract_readiness"].items() if row["status"] == "ready"]
    assert len(ready) == 6
    assert caps["contract_readiness"]["xlsx.inspect"]["status"] != "ready"
    assert set(caps["methods"]) == {
        "start", "show", "confirm", "execute", "cancel", "reconcile", "handoff",
    }

    for path in (README, README_ZH):
        text = _read(path)
        assert "6 ready + 1 adapter-gated" in text
        assert "7 Built-in" not in text
        assert "7 大内置" not in text


def test_honest_limits_terms_match_between_readmes():
    english = _honest_limits_section(README, "Honest Scope & Current Limits")
    chinese = _honest_limits_section(README_ZH, "诚实的当前边界")
    terms_en = set(re.findall(r"`([^`]+)`", english))
    terms_zh = set(re.findall(r"`([^`]+)`", chinese))
    assert terms_en == terms_zh

    required = {
        "unshare_pid",
        "fallback_no_pid_namespace",
        "candidate_execution_available=false",
        "postflight",
        "sandbox-exec",
        "bwrap",
        "bwrap --unshare-pid",
        "windows-job-object",
        "ActiveProcessLimit=1",
        "KILL_ON_JOB_CLOSE",
        "host_acl_only",
    }
    assert required <= terms_en
    for section in (english, chinese):
        assert "Linux" in section and "Windows" in section


def test_readme_links_and_anchors_resolve():
    for readme in (README, README_ZH):
        markdown = _strip_code_blocks(_read(readme))
        own_anchors = _github_anchors(markdown)
        targets = _relative_targets(markdown)
        assert len(targets) > 20
        for target in targets:
            path, _, fragment = target.partition("#")
            if not path:
                assert fragment in own_anchors, f"{readme.name}: missing anchor {target}"
                continue
            resolved = (readme.parent / path).resolve()
            assert resolved.exists(), f"{readme.name}: missing link target {target}"
            if fragment and resolved.suffix == ".md" and not re.match(r"^L\d+(-L\d+)?$", fragment):
                target_anchors = _github_anchors(_strip_code_blocks(_read(resolved)))
                assert fragment in target_anchors, (
                    f"{readme.name}: missing anchor {target}"
                )


def test_non_goals_and_target_users_sections_exist():
    english = _read(README)
    chinese = _read(README_ZH)

    assert "### Who It Is For and Non-Goals" in english
    assert "**Not a fit for:**" in english
    assert "deterministic data cleaning and transformation" in english.lower()
    assert "not a general-purpose programming or file-operation platform" in english.lower()
    assert "CSV / JSON / env / SQLite" in english

    assert "### 目标用户与不适用场景" in chinese
    assert "**不适用场景：**" in chinese
    assert "确定性数据清洗与变换" in chinese
    assert "不是泛编程或文件操作平台" in chinese
    assert "CSV / JSON / env / SQLite" in chinese


def test_host_narrative_distinguishes_dsh_and_native_hermes():
    hermes_doc = _read(ROOT / "integrations/hermes/README.md")
    assert "rpe_task" in hermes_doc
    assert "plugin.yaml" in hermes_doc
    for path in (README, README_ZH):
        text = _read(path)
        lines = text.splitlines()
        mcp_line = next(line for line in lines if "mcp_server.py" in line)
        assert "Hermes" not in mcp_line
        dsh_line = next(line for line in lines if "integrations/dsh/" in line and "execFile" in line)
        assert "host_id" in dsh_line
        hermes_line = next(
            line for line in lines if "integrations/hermes/" in line and "rpe_task" in line
        )
        assert "host_id" not in hermes_line
        assert "execFile" not in hermes_line
        assert "integrations/dsh/README.md" in text
        assert "integrations/hermes/README.md" in text
    assert "Universal Host Adapters" not in _read(README)
    assert "通用宿主薄适配层" not in _read(README_ZH)


def test_distribution_license_scope():
    project = tomllib.loads(_read(PYPROJECT))["project"]
    assert project["license"] == "LicenseRef-MITNC-1.0 AND MIT"
    assert set(project["license-files"]) == {"LICENSE", NOTICES.name}
    assert "SPDX-License-Identifier: LicenseRef-MITNC-1.0" in _read(ROOT / "LICENSE")
    for name in ("capability-package.LICENSE", "contract-plugin-package/LICENSE"):
        assert _read(ROOT / "examples" / name).startswith("MIT License")
        assert f"examples/{name}" in _read(NOTICES)


def test_third_party_notices_cover_runtime_dependencies():
    project = tomllib.loads(_read(PYPROJECT))["project"]
    names = {
        re.match(r"[A-Za-z0-9_.-]+", spec).group(0).lower()
        for spec in project["dependencies"]
    }
    assert names == {"openpyxl", "cloudpickle"}
    assert "dev" in project["optional-dependencies"]

    notices = _read(NOTICES)
    assert "applies only to RPE-Harness's own code" in notices
    assert "### openpyxl — MIT License" in notices
    assert "### cloudpickle — BSD 3-Clause License" in notices
    assert "Copyright (c) 2010 openpyxl" in notices
    assert "Copyright (c) 2015, Cloudpickle contributors." in notices
    assert "et_xmlfile" in notices

    for path in (README, README_ZH):
        text = _read(path)
        assert ".[dev]" in text
        assert "openpyxl" in text and "cloudpickle" in text
    assert "运行依赖仍仅 openpyxl" not in _read(ROOT / "docs/review-skill-context.md")


def test_cli_help_lists_all_seven_methods():
    from rpe_harness.operations import TaskOperations

    assert "seven host-neutral methods" in (TaskOperations.__doc__ or "").lower()
    expected = "host-neutral task facade (capabilities/start/show/confirm/execute/cancel/reconcile/handoff)"
    result = subprocess.run(
        [sys.executable, "-m", "rpe_harness", "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0
    # argparse may wrap the 80-column help line inside a word, so compare without whitespace.
    assert expected.replace(" ", "") in "".join(result.stdout.split())

    host_help = subprocess.run(
        [sys.executable, "-m", "rpe_harness", "host", "--help"],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert host_help.returncode == 0
    for method in ("start", "show", "confirm", "execute", "cancel", "reconcile", "handoff"):
        assert re.search(rf"\b{method}\b", host_help.stdout)
