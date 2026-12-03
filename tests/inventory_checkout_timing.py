"""Validate checkout traces, workflow timestamps and their run identity offline."""
from datetime import datetime
import re

REPO = "example/project"
ACTION = "a" * 40


def require(ok, message):
    if not ok:
        raise ValueError(message)


def binding(rec):
    job = rec.get("active_job") or rec.get("job")
    require(job, "missing job binding")
    job_id = job.get("job_id") or job["id"]
    require(re.fullmatch(r"[a-f0-9]{40}", rec["target"]) and re.fullmatch(r"[a-f0-9]{64}", rec["container"]["id"])
            and all(type(n) is int and n > 0 for n in [rec["run_id"], job_id, rec["runner"]["id"]]),
            "invalid receipt identifiers")
    return {"target": rec["target"], "run_id": rec["run_id"], "job_id": job_id,
            "runner_id": rec["runner"]["id"], "container_id": rec["container"]["id"]}


def ts(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def period(start, end):
    seconds = (ts(end) - ts(start)).total_seconds()
    require(seconds >= 0, "reversed phase boundaries")
    return round(seconds, 6)


def timings(markers, transport):
    order = ["lookup", "download", "setup_done", "checkout_action", "init_start", "init_end",
             "fetch_start", "fetch_end", "worktree_start", "worktree_end", "target_verified", "preflight"]
    groups = {}
    for kind, stamp in markers:
        groups.setdefault(kind, []).append(stamp)
    require(all(row in markers for row in transport.get("runner_log_markers", [])),
            "live runner log and GitHub log disagree")
    times = {}
    for kind in order:
        require(len(groups.get(kind, [])) == 1, f"missing or ambiguous timestamp for {kind}")
        times[kind] = groups[kind][0]
    for a, b in zip(order, order[1:]):
        period(times[a], times[b])
    raw = transport["fetches"]
    commands = groups.get("fetch_command", [])
    require(len(raw) == len(commands) > 0 and all(r["exit"] != 0 for r in raw[:-1])
            and raw[-1]["exit"] == 0, "fetch attempt count disagrees with trace")
    result = {}
    for name, a, b in [
        ("action_lookup", "lookup", "download"), ("action_archive_and_extract", "download", "setup_done"),
        ("before_init", "checkout_action", "init_start"), ("repository_init", "init_start", "init_end"),
        ("git_configuration", "init_end", "fetch_start"), ("git_fetch_and_ref_check", "fetch_start", "fetch_end"),
        ("prepare_checkout", "fetch_end", "worktree_start"), ("checkout_worktree", "worktree_start", "worktree_end"),
        ("verify_sha_and_finish_checkout", "worktree_end", "preflight"),
        ("checkout_action_through_next_step", "checkout_action", "preflight"),
    ]:
        result[name] = period(times[a], times[b])
    by_attempt = []
    for index, (r, command) in enumerate(zip(raw, commands)):
        # Runner output timestamps are assigned on receipt. Trace2 and runner both use the same host UTC clock.
        require(ts(times["fetch_start"]).timestamp() - 1 <= ts(r["start"]).timestamp()
                <= ts(r["end"]).timestamp() <= ts(times["fetch_end"]).timestamp() + 1
                and abs((ts(r["start"]) - ts(command)).total_seconds()) < 2,
                "Git trace does not belong to this workflow fetch")
        require(r["remote"] == "https://github.com/" + REPO, "unexpected Git helper transport")
        item = {"attempt": index + 1, "exit": r["exit"], "git_process": period(r["start"], r["end"])}
        regions = r["regions_utc"]
        last = r["start"]
        for region, label in [("remote_refs", "remote_reference_discovery"), ("fetch_refs", "fetch_objects_and_update")]:
            if region + "_start" in regions and region + "_end" in regions:
                start, end = regions[region + "_start"], regions[region + "_end"]
                period(last, start)
                period(end, r["end"])
                item[label] = period(start, end)
                last = end
            else:
                item[label] = None
        sub = r.get("negotiation", [])
        item["nested_negotiation"] = None
        if [e["boundary"] for e in sub] == ["region_enter", "region_leave"]:
            period(r["start"], sub[0]["utc"])
            period(sub[1]["utc"], r["end"])
            item["nested_negotiation"] = period(sub[0]["utc"], sub[1]["utc"])
        processors = r.get("object_processors", [])
        item["nested_pack_processing"] = []
        for child in processors:
            if "end" in child:
                period(r["start"], child["start"])
                period(child["end"], r["end"])
                item["nested_pack_processing"].append(period(child["start"], child["end"]))
        if len(processors) == 1 and "end" in processors[0]:
            proc = processors[0]
            item["before_pack_processor"] = period(r["start"], proc["start"])
            item["after_pack_processor"] = period(proc["end"], r["end"])
            proto = r.get("protocol_observations", [])
            if len(proto) == 1:
                require(proto[0]["version"] in (0, 1, 2), "unexpected Git protocol")
                item["protocol_version"] = proto[0]["version"]
                item["start_to_protocol_observation"] = period(r["start"], proto[0]["utc"])
                item["protocol_observation_to_pack_processor"] = period(proto[0]["utc"], proc["start"])
        by_attempt.append(item)
    require(any(row["event"] == "http_success" for row in transport["action_requests"]),
            "missing actual action HTTP success")
    for row in transport["action_requests"]:
        require(row["host"] in ("api.github.com", "codeload.github.com", "github.com") and
                ts(times["download"]).timestamp() - 1 <= ts(row["utc"]).timestamp() <= ts(times["setup_done"]).timestamp() + 1,
                "action HTTP observation is outside its checkout setup")
    return {"stages_seconds": result, "git_attempts_seconds": by_attempt, "git_retries": len(raw)-1,
            "archive_failures": len(groups.get("archive_failure", [])),
            "archive_reported_backoffs": len(groups.get("archive_backoff", []))}


def validate_binding(rec, transport):
    identity = binding(rec)
    require(all(transport[k] == v for k,v in identity.items()) and transport["action"] == ACTION
            and transport["effective_origin"] == "https://github.com/" + REPO
            and not rec.get("checkout_cache_requested") and "checkout_cache" not in rec,
            "checkout evidence belongs to another job or used prepared Git objects")
    return identity
