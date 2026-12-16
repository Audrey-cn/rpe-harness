"""D6b: append-only evidence, corrections, replay package and docs minimal set."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import shutil
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "reports" / "release-2.4.1"

# Historical records must keep their exact bytes (append-only policy).
OLD_SHA256 = {
    "reports/v1.18.0/c3-multimodel-comparison/results.json":
        "1ecf613ffec3bc762355555cfa44949ca7956978e7c5266c8262146af83bd746",
    "reports/v2.3.2/long-horizon-benchmark/results.json":
        "20b6a5d35bebe51f87ccffacf454e7d0f74a56f3747b60ccf77447eb0b9218fd",
    "reports/v2.3.2/long-horizon-benchmark/results-deepseek-chat.json":
        "468dc64f54b46a1623841a2eba34a8bf6bb43dd303a097a898b7d8f628421672",
    "reports/v2.3.2/long-horizon-benchmark/results-gemini.json":
        "f309ab48dfccc2582efbee02c4d17d62b1145e305921ba4104c3bb1a12520b08",
    "reports/v2.3.2/long-horizon-benchmark/results-gpt-6.1-sol.json":
        "0654d130a99efa17d1c8c697e41b82638fc9fa6c72ab5924bad051f5b7dc4549",
    "reports/v2.3.2/long-horizon-benchmark/results-mimo-v2.6-pro.json":
        "8959c1b624533f3c2234fcac788fe9cc59a6b5acdfdb5abb55d5e0f0a1b9a132",
    "reports/release-2.4.1/evidence.sha256":
        "6bb75821006614c2aa66dc846262c04b1c66fcc12904a2ffa61514c6a762d793",
    "reports/release-2.4.1/replay/results.json":
        "7db1d41b7f32131c66401f1398d7342e5ae4e16f752b6e2ff637a34c137da276",
}


def digest(path: Path) -> str:
    return sha256(path.read_bytes()).hexdigest()


def load(relative: str):
    return json.loads((ROOT / relative).read_text(encoding="utf-8"))


def test_historical_records_keep_baseline_bytes():
    for relative, expected in OLD_SHA256.items():
        assert digest(ROOT / relative) == expected, relative


def test_c3_correction_matches_unchanged_source_and_splits_probes():
    correction = load("reports/v1.18.0/c3-multimodel-comparison/correction.json")
    source = load("reports/v1.18.0/c3-multimodel-comparison/results.json")
    assert correction["correction"]["default_metric"] == "positive_tasks_only"
    assert correction["source_sha256"] == OLD_SHA256[
        "reports/v1.18.0/c3-multimodel-comparison/results.json"
    ]
    positive = set(correction["correction"]["task_split"]["positive_tasks"])
    probes = set(correction["correction"]["task_split"]["negative_probes"])
    assert positive == {"dispatch-tabs", "json-lexical-minify"}
    assert probes == {"pending-account-key", "conflicting-sources"}
    rows = {row["model"]: row for row in correction["models"]}
    for model in source["results"]:
        row = rows[model["model"]]
        pos = [c for c in model["cases"] if c["case_id"] in positive]
        neg = [c for c in model["cases"] if c["case_id"] in probes]
        if "token_reduction_pct" in model["totals"]:
            rpe = sum(c["rpe"]["total_tokens"] for c in pos)
            native = sum(c["native"]["total_tokens"] for c in pos)
            assert row["positive_tasks"]["rpe_total_tokens"] == rpe
            assert row["positive_tasks"]["native_total_tokens"] == native
            assert row["positive_tasks"]["token_reduction_pct"] == round((1 - rpe / native) * 100, 1)
            assert sum(c["rpe"]["total_tokens"] for c in neg) == 0
            assert row["negative_probes"]["rpe_model_calls"] == 0
            assert row["negative_probes"]["native_total_tokens"] == sum(
                c["native"]["total_tokens"] for c in neg
            )
        else:
            rpe_chars = sum(c["rpe"]["output_chars"] for c in pos)
            native_chars = sum(c["native"]["output_chars"] for c in pos)
            assert row["positive_tasks"]["rpe_output_chars"] == rpe_chars
            assert row["positive_tasks"]["native_output_chars"] == native_chars
            assert row["positive_tasks"]["output_char_change_pct"] == (
                round((rpe_chars / native_chars - 1) * 100, 1)
            )
            assert row["negative_probes"]["rpe_output_chars"] == 0
            assert row["negative_probes"]["rpe_model_calls"] == 0


def test_v232_correction_marks_historical_scoring_and_legacy_ratio():
    correction = load("reports/v2.3.2/long-horizon-benchmark/correction.json")
    assert correction["correction"]["policy"] == "append-only"
    field = correction["correction"]["field_corrections"]["wall_time_speedup_x"]
    assert field["seven_step_speedup"] is None
    assert field["status"] == "misleading_legacy_field_name_kept_in_original_records"
    for run in correction["runs"]:
        source_path = ROOT / "reports" / "v2.3.2" / "long-horizon-benchmark" / run["record"]
        assert digest(source_path) == run["record_sha256"]
        summary = json.loads(source_path.read_text(encoding="utf-8"))["summary"]
        assert run["recorded_wall_time_speedup_x"] == summary.get("wall_time_speedup_x")
        if summary.get("wall_time_speedup_x") is not None:
            assert abs(
                summary["native_total_seconds"] / summary["rpe_total_seconds"]
                - summary["wall_time_speedup_x"]
            ) < 0.01


def test_controlled_manifest_covers_files_and_excludes_local_logs():
    root = RELEASE
    entries = {}
    for line in (root / "evidence.controlled.sha256").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        expected, relative = line.split("  ", 1)
        assert relative not in entries
        entries[relative] = expected
    local = json.loads((root / "evidence.local-logs.json").read_text(encoding="utf-8"))
    assert local["optional"] is True and local["required_in_clean_checkout"] is False
    local_paths = {item["path"] for item in local["files"]}
    assert local_paths == {"full.log", "full-final.log"}
    for item in local["files"]:
        assert len(item["sha256"]) == 64 and item["size"] > 0 and item["retention"]
    for relative, expected in entries.items():
        assert digest(root / relative) == expected, relative
    assert not (local_paths & set(entries))
    present = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
        and path.name != "evidence.controlled.sha256"
        and path.name != ".DS_Store"
        and path.relative_to(root).as_posix() not in local_paths
        and "__pycache__" not in path.parts
    }
    assert present == set(entries)
    result = subprocess.run(
        [sys.executable, str(root / "verify_controlled.py")],
        capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "OK:" in result.stdout and "controlled files verified" in result.stdout


def test_replay_minimal_inputs_and_help_from_standalone_release_dir(tmp_path):
    results = load("reports/release-2.4.1/replay/results.json")
    inputs = RELEASE / "replay" / "inputs"
    assert digest(inputs / "stress.py") == results["protocol"]["stress.py"]
    assert digest(inputs / "faults/check.py") == results["protocol"]["faults/check.py"]
    assert digest(inputs / "PLAN.md") == results["protocol"]["PLAN.md"]
    assert digest(inputs / "compare_delivery_stage.py") == results["draft_helper_sha256"]
    assert digest(inputs / "matrix.json") == (
        "a721cbcf43f48e6ad1eab01ae997f5defb4cdd60899db98d883f5be9ef41fd2e"
    )
    assert digest(inputs / "faults/attempt-2.json") == (
        "51f6b7e2e97fc6a02181530dd9e8407a032039ad063ea21829a0aa2c1b170ea9"
    )
    assert digest(inputs / "candidate.json") == (
        "54e1143117e3702717d90d1bfc34565f30764324d3e746059c149e300c09d8eb"
    )
    # Existing sibling inputs referenced by replay/README.md stay byte-identical.
    for name in ("PLAN.md", "stress.py", "faults/check.py"):
        assert digest(ROOT / "reports/engineering-stress-2026-12-12" / name) == digest(
            inputs / name
        )
    copied = tmp_path / "reports" / "release-2.4.1"
    shutil.copytree(
        RELEASE, copied,
        ignore=shutil.ignore_patterns("full.log", "full-final.log", "__pycache__", ".DS_Store"),
    )
    result = subprocess.run(
        [sys.executable, str(copied / "replay" / "replay.py"), "--help"],
        cwd=tmp_path, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "usage: replay.py" in result.stdout


def test_prospective_registry_status_is_tracked_zero_of_twenty():
    root = ROOT / "reports/uaek-joint-acceptance/prospective-engineering-20"
    status = json.loads((root / "status.json").read_text(encoding="utf-8"))
    assert status["capacity"] == 20
    assert status["enrolled"] == 0 and status["completed"] == 0
    assert status["status"] == "0/20"
    protocol = json.loads((root / "protocol.json").read_text(encoding="utf-8"))
    assert protocol["capacity"] == 20
    assert digest(root / "protocol.json") == status["protocol_json_sha256"]
    plan = (ROOT / "reports/engineering-stress-2026-12-12/PLAN.md").read_text(encoding="utf-8")
    target = "../uaek-joint-acceptance/prospective-engineering-20/README.md"
    assert target in plan
    assert ((ROOT / "reports/engineering-stress-2026-12-12") / target).resolve().is_file()


def test_readmes_use_split_c3_tables_positive_reductions_and_historical_scoring():
    en = (ROOT / "README.md").read_text(encoding="utf-8")
    zh = (ROOT / "README.zh-CN.md").read_text(encoding="utf-8")
    assert "five runs" not in en and "five model runs" in en
    assert "五组运行" not in zh and "五次模型运行" in zh
    for text in (en, zh):
        assert "historical scoring" in text
        assert "correction.json" in text
        assert "2 positive + 2 negative probes" in text or "2 正例 + 2 负例探针" in text
    for figure in (
        "362 tok", "575 tok", "−37.0%", "309 tok", "589 tok", "−47.5%",
        "219 tok", "364 tok", "−39.8%", "28,156 tok", "51,001 tok", "−44.8%",
        "159 chars", "157 chars", "+1.3%", "310 tok", "280 tok", "177 tok",
        "37,085 tok",
    ):
        assert figure in en, figure
    for figure in (
        "362 tok", "575 tok", "−37.0%", "309 tok", "589 tok", "−47.5%",
        "219 tok", "364 tok", "−39.8%", "28,156 tok", "51,001 tok", "−44.8%",
        "159 chars", "157 chars", "+1.3% 字符", "310 tok", "280 tok", "177 tok",
        "37,085 tok", "0 次调用",
    ):
        assert figure in zh, figure
    assert "0 calls" in en and "46 chars" in en and "46 字符" in zh


def test_english_minimal_doc_set_chinese_counterparts_and_zh_markers():
    pairs = {
        "docs/releases/2.4.1.md": "docs/releases/2.4.1.zh-CN.md",
        "docs/host-selected-delivery.md": "docs/host-selected-delivery.zh-CN.md",
        "docs/capability-addressing.md": "docs/capability-addressing.zh-CN.md",
        "integrations/hermes/README.md": "integrations/hermes/README.zh-CN.md",
    }
    for english, chinese in pairs.items():
        assert (ROOT / english).is_file() and (ROOT / chinese).is_file()
    assert "## Try the CLI" in (ROOT / "docs/host-selected-delivery.md").read_text(encoding="utf-8")
    en_readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "docs/host-selected-delivery.md#try-the-cli" in en_readme
    assert "docs/host-selected-delivery.md#试用-cli" not in en_readme
    assert "Research Preview" in (ROOT / "docs/capability-addressing.md").read_text(encoding="utf-8")
    assert "研究预览" in (ROOT / "docs/capability-addressing.zh-CN.md").read_text(encoding="utf-8")
    hermes = (ROOT / "integrations/hermes/README.md").read_text(encoding="utf-8")
    assert "rpe_task" in hermes and "plugin.yaml" in hermes
    assert "SQLite lock fix" in (ROOT / "docs/releases/2.4.1.md").read_text(encoding="utf-8")
    chinese_only = [
        "docs/architecture.md", "docs/clean-source.md", "docs/fusion.md",
        "docs/hermes-delivery.md", "docs/json-upgrades.md", "docs/learning-loop.md",
        "docs/mcsi-spec.md", "docs/real-skills.md", "docs/registry-prepublish.md",
        "docs/release-inventory-check.md", "docs/review-skill-context.md",
        "docs/task-review.md", "docs/troubleshooting.md",
        "docs/releases/1.0.0.md", "docs/releases/1.11.0.md", "docs/releases/1.12.0.md",
        "docs/releases/1.13.0.md", "docs/releases/2.4.0.md",
        "docs/superpowers/README.md",
    ]
    for relative in chinese_only:
        head = "\n".join((ROOT / relative).read_text(encoding="utf-8").splitlines()[:6])
        assert "[ZH]" in head, relative
    superpowers_files = [
        p for p in (ROOT / "docs/superpowers").rglob("*.md") if p.name != "README.md"
    ]
    assert len(superpowers_files) >= 34
    for path in superpowers_files:
        assert "历史计划（Historical plan" in path.read_text(encoding="utf-8"), path


def test_open_source_minimal_set_and_templates():
    for relative in (
        "CONTRIBUTING.md", "SECURITY.md", "CHANGELOG.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/config.yml",
    ):
        assert (ROOT / relative).is_file(), relative
    for relative in (
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/config.yml",
    ):
        assert isinstance(yaml.safe_load((ROOT / relative).read_text(encoding="utf-8")), dict)
    contributing = (ROOT / "CONTRIBUTING.md").read_text(encoding="utf-8")
    assert 'pip install -e ".[dev]"' in contributing
    assert "test_evidence_append_only.py" in contributing
    assert "Python >= 3.11" in contributing
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "security/advisories/new" in security
    assert "same OS user" in security or "same-UID" in security
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "docs/releases/2.4.1.md" in changelog and "reports/EVIDENCE_POLICY.md" in changelog
