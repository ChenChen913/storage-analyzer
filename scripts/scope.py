"""Pure coverage and comparison rules. Identity proofs are supplied out of band."""

import contracts


REASONS = {
    "redacted": "请选择本机原始报告",
    "no_previous": "首次观察，尚无同范围基线",
    "origin_unknown": "缺少来源记录，请先用 --history-mode record 建立同范围基线",
    "same_scan": "两份报告来自同一轮扫描",
    "time_unknown": "缺少采集时刻",
    "out_of_order": "采集时刻未递增",
    "host_changed": "设备不同",
    "volume_changed": "卷或挂载身份改变",
    "scope_changed": "扫描范围或筛选条件改变",
    "source_changed": "逐卷采集方法不一致",
    "metric_changed": "计量单位不一致",
    "policy_changed": "分析规则不一致",
    "incomplete": "扫描受限或存在读取失败",
    "root_incomplete": "指定根有缺失、拒读或跳过挂载",
    "stale_source": "复用或过期清单",
}


def volume_key(name):
    if len(name) >= 2 and name[1] == ":":
        return name.rstrip("\\/").upper()
    return name.rstrip("/") or "/"


def description(report):
    cov = contracts.coverage_facts(report.get("coverage"))
    mac = cov.get("scope") == "mac_roots"
    roots = cov.get("roots") or []
    drives = sorted(volume_key(d) for d in cov.get("drives") or [])
    details = cov.get("drives_detail") or []
    sources = {volume_key(d["drive"]): d.get("source") for d in details if d.get("drive")}
    problem = None
    if report.get("redacted"):
        problem = "redacted"
    elif (
        cov.get("reused")
        or cov.get("fresh") is False
        or cov.get("reused_csv")
        or (report.get("file_inventory") or {}).get("reused")
    ):
        problem = "stale_source"
    elif (
        not drives
        or len(set(drives)) != len(drives)
        or len(sources) != len(details)
        or sorted(sources) != drives
        or not all(sources.values())
        or any(
            cov.get(k)
            for k in (
                "errors",
                "suspect",
                "limited",
                "denied_dirs",
                "unknown_size_files",
                "failed",
                "size_conflicts",
            )
        )
        or any(
            d.get("suspect")
            or d.get("failed")
            or d.get("errors")
            or d.get("denied")
            or d.get("reused")
            or d.get("fresh") is False
            for d in details
        )
    ):
        problem = "incomplete"
    elif mac:
        if (
            not roots
            or cov.get("method") != "walk"
            or not all(s == "walk" for s in sources.values())
            or type(cov.get("top")) is not int
            or type(cov.get("min_bytes")) is not int
            or any(
                not isinstance(r, dict)
                or r.get("status") != "ok"
                or r.get("failed")
                or r.get("denied")
                or r.get("mounts_skipped")
                or not r.get("path")
                or r.get("device") is None
                or r.get("inode") is None
                or volume_key(r.get("drive", "")) not in drives
                for r in roots
            )
        ):
            problem = "root_incomplete"
    elif (
        cov.get("complete") is not True
        or cov.get("partial")
        or not cov.get("method")
        or cov.get("scope") == "mac_summary"
        or any(s in ("du", "none") for s in sources.values())
        or any(
            d.get("status", "ok") != "ok"
            or d.get("partial")
            or (d.get("source") == "walk" and d.get("denied") != 0)
            for d in details
        )
    ):
        problem = "incomplete"
    config = dict(
        mode=cov.get("scope") or "windows_inventory",
        drives=drives,
        roots=sorted([[r["path"], r.get("drive"), r["device"], r["inode"]] for r in roots])
        if mac and not problem
        else [],
        filters=[cov.get(k) for k in ("top", "min_bytes", "filters", "exclusions")],
        sources=sources,
        method=cov.get("method"),
        metric=cov.get("metric", "logical_path"),
        policy=[cov.get("policy_version", 1), cov.get("rule_set", "usage-1")],
    )
    return config, problem


def capabilities(scan, context):
    config, problem = description(scan)
    cov = scan.get("coverage") or {}
    measured = cov.get("measured_us")
    local = bool(context.get("live") and not scan.get("redacted") and not cov.get("reused"))
    fresh = local and not problem and bool(scan.get("scan_id")) and type(measured) is int and measured > 0
    roots = config["mode"] == "mac_roots"
    inventory = roots or bool((scan.get("file_inventory") or {}).get("csv"))
    all_fixed = bool(context.get("all_fixed") and cov.get("scope") == "windows_all")
    return dict(
        reason=problem,
        record=bool(fresh and inventory),
        registry=bool(
            fresh and not roots and all_fixed and context.get("matched_origin") and context.get("write_state")
        ),
        evidence=bool(fresh and inventory and context.get("deep")),
        migration=bool(fresh and inventory),
        deep=inventory and not scan.get("redacted"),
    )


def stamp(data):
    return dict(
        scan_id=data.get("scan_id"),
        measured_us=(data.get("coverage") or {}).get("measured_us"),
        config=description(data)[0],
        inventory=[d.get("csv") for d in (data.get("coverage") or {}).get("drives_detail", [])],
    )


def compare(before, after, proofs=None):
    """proofs maps scan ids to verified local identities, never to report-local v1/i1 IDs."""

    def blocked(reason):
        return dict(status="blocked", unit_pairs=[], reasons=[reason])

    if before.get("redacted") or after.get("redacted"):
        return blocked("redacted")
    if not before:
        return blocked("no_previous")
    ids = [r.get("scan_id") for r in (before, after)]
    if all(ids) and ids[0] == ids[1]:
        return blocked("same_scan")
    devices = [(r.get("system") or {}).get("device") or {} for r in (before, after)]
    for field in ("model", "platform"):
        a, b = (d.get(field) for d in devices)
        if a and b and a != b:
            return blocked("host_changed")
    times = [(r.get("coverage") or {}).get("measured_us") for r in (before, after)]
    if not all(type(t) is int and t > 0 for t in times):
        return blocked("time_unknown")
    if times[0] >= times[1]:
        return blocked("out_of_order")
    if not all(ids) or not all((proofs or {}).get(i) for i in ids):
        return blocked("origin_unknown")
    left, right = [proofs[i] for i in ids]
    if not left.get("host") or left["host"] != right.get("host"):
        return blocked("host_changed")
    old, first_error = description(before)
    new, last_error = description(after)
    for field, reason in (
        ("mode", "scope"),
        ("drives", "scope"),
        ("roots", "scope"),
        ("filters", "scope"),
        ("method", "source"),
        ("sources", "source"),
        ("metric", "metric"),
        ("policy", "policy"),
    ):
        if old[field] != new[field]:
            return blocked(reason + "_changed")
    if first_error or last_error:
        return blocked(first_error or last_error)
    for drive in new["drives"]:
        v = left.get("volumes", {}).get(drive)
        if not v or v != right.get("volumes", {}).get(drive):
            return blocked("volume_changed")
    return dict(status="comparable", reasons=[], unit_pairs=new["drives"])


def item_change(prior, current):
    if not prior:
        return None, "unobserved"
    if prior.get("kind", "directory") != current.get("kind", "directory"):
        return None, "kind_changed"
    if prior.get("role") != current.get("role"):
        return None, "policy_changed"
    if prior.get("object_id") and current.get("object_id") and prior["object_id"] != current["object_id"]:
        return None, "replaced"
    if any(
        type(i.get("size_bytes")) is not int
        or i["size_bytes"] < 0
        or i.get("incomplete")
        or i.get("observed") in ("unobserved", "incomplete")
        for i in (prior, current)
    ):
        return None, "unknown_size"
    return current["size_bytes"] - prior["size_bytes"], None
