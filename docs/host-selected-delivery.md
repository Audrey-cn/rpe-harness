# Create proposals from the original request and selected files

<p><strong>English</strong> | <a href="host-selected-delivery.zh-CN.md"><strong>简体中文</strong></a></p>

> **Scope:** RPE-Harness is a local verifiable execution and approval kernel. Its capability surface is deterministic data cleaning and transformation (CSV/JSON/env/SQLite) over fixed contracts, not a general-purpose programming or arbitrary file-operation platform. This page covers the JSON formatting and CSV deduplication instructions.

This branch's Host CLI and Python interface both accept the following three complete instructions directly. The host records the path and SHA-256 when the user selects a file. RPE reads the original request to create a proposal and shows a preview to the approver. Confirmation and execution remain separate. The whole path runs in the local CLI without Hermes, Docker or a model key.

| Original request example | File requirements | Delivery verification |
| --- | --- | --- |
| `按「客户编号」「地区」去重，保留首条，另存为 out.csv` (deduplicate by "customer ID" and "region", keep the first row, save as out.csv) | Selected CSV inside the workspace; single key writes one column | Independently recompute retained rows; check row order, leading zeros and the original file field by field |
| `Minify input.json into out.json.` | The selected workspace-root file must be input.json | Change whitespace only; preserve numeric literals, string escapes and field order |
| `Pretty-print input.json into out.json.` | Same as above | Preserve the original tokens the same way; check two-space indentation and trailing newline |

The file stem uses 1 to 100 letters, digits, underscores or hyphens; the target must be a new file inside the workspace. JSON input must be strict UTF-8 JSON of at most 1 MiB; duplicate fields are rejected. CSV requirements are in [file limits](hermes-delivery.md) [ZH]. Stop on extra actions, ambiguous instructions, or a file/digest mismatch; never continue execution from a failed result.

## Try the CLI

First install the candidate version into a separate Python environment and open a terminal from it. The example below uses only temporary files. The `mktemp` in the first command creates a new directory; run the remaining commands in the same terminal.

```sh
work="$(mktemp -d)"
work="$(cd "$work" && pwd -P)"
printf '%s\n' '{ "code": "0041", "price": 1.00e+2 }' > "$work/input.json"
selected_sha="$(python -c 'import hashlib,sys; print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$work/input.json")"
rpe-harness host start --db "$work/host.sqlite" --workspace "$work" \
  --owner local --session-id demo --attachment input.json --attachment-sha256 "$selected_sha" \
  --text 'Minify input.json into out.json.' > "$work/proposal.json"
python -m json.tool "$work/proposal.json"
```

Check `status=awaiting_confirmation`, `source.raw`, `proposal.input_sha256`, `draft.execution` and `delivery_preview`. There is no output file yet. Keep the proposal where the model cannot write, and confirm directly using the displayed operation ID, generation and digest. The following example simulates a local trusted approver; run it separately only after the user agrees.

```sh
operation="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["operation_id"])' "$work/proposal.json")"
digest="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["digest"])' "$work/proposal.json")"
generation="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["generation"])' "$work/proposal.json")"
rpe-harness host confirm "$operation" --owner local --db "$work/host.sqlite" \
  --generation "$generation" --digest "$digest" --trusted-action > "$work/approval.json"
python -m json.tool "$work/approval.json"
```

Execute only after confirmation returns `confirmed`. If the source changed or the confirmation expired, reselect the file and review the new proposal.

```sh
confirmation="$(python -c 'import json,sys; print(json.load(open(sys.argv[1]))["confirmation_id"])' "$work/approval.json")"
rpe-harness host execute "$operation" --owner local --db "$work/host.sqlite" \
  --confirmation-id "$confirmation"
rpe-harness host show "$operation" --owner local --db "$work/host.sqlite"
```

Delivery requires both `status=succeeded` and `delivery_verdict.passed=true`. In this example the file content must be `{"code":"0041","price":1.00e+2}` with a trailing newline. Later `host show` calls re-check the current file. If the content changed, business verification fails while the historical run record is kept.

## Embed in an existing host

```python
op = api.start_task(
    raw_user_request,
    {"owner": owner, "session_id": session_id, "workspace": str(workspace)},
    selected_input={"path": selected_filename, "sha256": digest_at_selection},
)
```

`selected_input` is supplied only by the host and cannot be mixed with a model draft, `--request` or `--from-operation`. Existing APIs without selection information keep the normal drafting flow; conflicts between the original request and the draft are still blocked. User-provided text cannot serve as approval. When connecting a model, isolate the trusted approval endpoint from the terminal the model can run.

Older versions can read normal run status but do not provide the newer live business verification. Settle pending confirmations before rolling back, and use a version supporting `delivery_verdict` when delivering.
