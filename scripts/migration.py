"""Pure, read-only capacity modelling. All arguments are already collected data."""

from decimal import Decimal, InvalidOperation, ROUND_CEILING, localcontext

import contracts
from scope import volume_key

GIB = 2**30
ROUTES = {
    "model": (
        "核实服务账户、完整模型清单与 OLLAMA_MODELS 支持",
        "核对模型列表、离线加载及新写入位置",
        "恢复原配置，保留旧仓库",
    ),
    "project": (
        "人工核对未提交和未跟踪文件、工作树、子模块与 IDE 路径",
        "核对文件清单、版本状态和构建",
        "切回原工作区",
    ),
    "venv": ("确认可重建的依赖清单，在目标端新建环境", "测试解释器、包导入、项目和编辑器", "切回旧解释器"),
    "WSL": ("核实发行版与受管理的导出导入方式及暂存预算", "独立名称验证用户、文件和工作目录", "切回原实例"),
    "Docker": (
        "核对后端与产品支持的映像设置，WSL 2 需另行验证",
        "核对容器、镜像和持久卷",
        "按产品说明恢复，保留原映像",
    ),
    "user_data": (
        "需在应用内核实导出或更改位置支持，保留独立备份",
        "核对历史、附件、同步及离线访问",
        "恢复原配置与原始资料",
    ),
}


def valid(n):
    return type(n) is int and n >= 0


def target_bytes(value, total=None):
    try:
        n = Decimal(str(value))
        if not n.is_finite() or n < 0 or n.adjusted() > 30:
            raise ValueError
        with localcontext() as ctx:
            ctx.prec = max(40, len(n.as_tuple().digits) + 12)
            size = int((n * GIB).to_integral_value(rounding=ROUND_CEILING))
    except (InvalidOperation, ValueError):
        raise ValueError("--target-free-gib 需要有限的非负数") from None
    if valid(total) and size > total:
        raise ValueError("--target-free-gib 超过源卷总容量")
    return size


def resolve(volumes, value):
    key = volume_key(value + ":" if len(value) == 1 and value.isalpha() else value)
    found = [v for v in volumes if key == volume_key(v["mount"]) or value == v.get("volume_ref")]
    if len(found) != 1:
        raise ValueError("未识别卷，请从本轮枚举的卷重选 --focus-volume 或 --destination")
    return found[0]


def reserve(dest):
    n = dest.get("total_bytes")
    minimum = dest.get("reserve_bytes", 0)
    if valid(n) and valid(minimum):
        return max(5 * GIB, (n + 19) // 20, minimum)


def budget(dest, selected=0):
    keep = reserve(dest)
    free = dest.get("free_bytes")
    if valid(keep) and valid(free) and free <= dest["total_bytes"] and valid(selected):
        return max(0, free - keep - selected)


def combine(source, dest, plans, selected_paths=(), gap_bytes=None):
    """Reject overlap first. Never consume capacity twice or count a speculative gain."""
    available = budget(dest)
    peak = scratch = relief = 0
    seen, objects = set(), set()
    paths = [contracts.path_key(p) for p in selected_paths]
    blockers = []
    for p in plans:
        refs = set(p.get("source_refs", ())) | set(p.get("shared_refs", ()))
        group = p.get("exclusive_group")
        keys = [contracts.path_key(v) for v in p.get("paths", ())]
        if (
            (group and group in seen)
            or refs & objects
            or any(k[: len(o)] == o or o[: len(k)] == k for k in keys for o in paths)
        ):
            blockers.append("overlap")
            continue
        seen.add(group)
        objects |= refs
        paths.extend(keys)
        blockers.extend(p.get("blockers", []))
        if p.get("status") in ("blocked", "needs_evidence", "unavailable"):
            blockers.append("not_reviewable")
        peak = peak + p["peak_bytes"] if valid(peak) and valid(p.get("peak_bytes")) else None
        scratch = (
            scratch + p["source_scratch_bytes"]
            if valid(scratch) and valid(p.get("source_scratch_bytes"))
            else None
        )
        n = p.get("source_relief_estimate_bytes")
        relief = relief + n if valid(relief) and valid(n) else None
    free = source.get("free_bytes")
    missing = max(0, peak - available) if valid(peak) and valid(available) else None
    if missing is None or not valid(free) or not valid(scratch):
        blockers.append("capacity_unknown")
    if missing:
        blockers.append("target_short")
    if valid(free) and valid(scratch) and scratch > free:
        blockers.append("scratch_short")
    return dict(
        feasible=not blockers,
        blockers=list(dict.fromkeys(blockers)),
        short_bytes=missing,
        peak_bytes=peak,
        source_scratch_bytes=scratch,
        retained_relief_bytes=0,
        source_relief_estimate_bytes=None if blockers else relief,
        gap_after_retirement_bytes=(
            max(0, gap_bytes - relief) if not blockers and valid(relief) and valid(gap_bytes) else None
        ),
    )


def plan(source, dest, item, now_us, explicit=False):
    reasons = []
    if volume_key(source["mount"]) == volume_key(dest["mount"]) or (
        source.get("volume_ref") and source["volume_ref"] == dest.get("volume_ref")
    ):
        reasons.append("same_volume")
    if not source.get("volume_ref") or not dest.get("volume_ref"):
        reasons.append("identity_unknown")
    if not source.get("pool_ref") or not dest.get("pool_ref"):
        reasons.append("pool_unknown")
    elif source["pool_ref"] == dest["pool_ref"]:
        reasons.append("same_pool")
    if dest.get("image_backing_ref") and dest["image_backing_ref"] == source.get("volume_ref"):
        reasons.append("image_on_source")
    if dest.get("connection_kind") != "fixed" and not (
        explicit and dest.get("connection_kind") == "removable"
    ):
        reasons.append("connection_unknown")
    if dest.get("online") is not True or dest.get("writable_evidence") is not True:
        reasons.append("not_writable")
        if dest.get("online") is False or dest.get("writable_evidence") is False:
            reasons.append("read_only")
    if any(
        not valid(v.get("captured_us")) or not 0 <= now_us - v["captured_us"] <= 900_000_000
        for v in (source, dest)
    ):
        reasons.append("stale")
    if dest.get("connection_kind") == "image" and not dest.get("image_backing_ref"):
        reasons.append("image_unknown")
    if (
        item.get("preflight_complete") is not True
        or not dest.get("filesystem")
        or not source.get("mount")
        or item.get("unknown_size_files")
    ):
        reasons.append("preflight")
    if item.get("active") or item.get("incompatible"):
        reasons.append("incompatible")
    logical = item.get("bytes")
    peak = item.get("peak_bytes")
    if not valid(peak):
        terms = [
            logical,
            item.get("allocation_overhead"),
            item.get("temporary_bytes"),
            item.get("verification_bytes"),
        ]
        peak = sum(terms) if all(map(valid, terms)) else None
    if not valid(logical) or not valid(peak) or peak < logical:
        reasons.append("peak_unknown")
        peak = None
    scratch = item.get("source_scratch_bytes")
    remaining = budget(dest)
    if not all(map(valid, (remaining, scratch, source.get("free_bytes")))):
        reasons.append("capacity_unknown")
    if valid(remaining) and valid(logical) and (peak if valid(peak) else logical) > remaining:
        reasons.append("target_short")
    if valid(scratch) and valid(source.get("free_bytes")) and scratch > source["free_bytes"]:
        reasons.append("scratch_short")
    blocked = {
        "same_volume",
        "same_pool",
        "image_on_source",
        "target_short",
        "scratch_short",
        "incompatible",
        "read_only",
    }
    status = "blocked" if blocked.intersection(reasons) else "needs_evidence" if reasons else "reviewable"
    route = item["workload"]
    pre, verify, rollback = ROUTES[route]
    exclusive = item.get("exclusive_bytes")
    if not valid(exclusive) or not valid(logical) or exclusive > logical:
        exclusive = None
    return dict(
        source_refs=[item["id"]],
        destination_ref=dest.get("volume_ref"),
        mount=dest["mount"],
        pool_ref=dest.get("pool_ref"),
        workload=route,
        status=status,
        blockers=reasons,
        peak_bytes=peak,
        logical_bytes=logical,
        source_scratch_bytes=scratch,
        exclusive_group=item.get("exclusive_group", item["id"]),
        shared_refs=item.get("shared_refs", []),
        reserve_bytes=reserve(dest),
        budget_bytes=remaining,
        source_relief_estimate_bytes=exclusive if status == "reviewable" else None,
        preconditions=[pre, "检查活动写入、名称与路径、权限、加密、同步、链接和单文件上限"],
        verification=verify,
        rollback=rollback,
    )


def build(data, args, live, now_us):
    diag, system = data["diagnostics"], data["system"]
    diag["planning"] = args.plan_migration
    vols = [dict(v) for v in system.get("volumes", []) if v.get("mount")]
    selected = {volume_key(s["mount"]) for s in diag["scopes"]}
    selected.update(volume_key(d) for d in data["coverage"].get("drives", []))
    sources = [v for v in vols if volume_key(v["mount"]) in selected]
    # A measured source can lack capacity counters. Never promote it to a destination.
    missing = selected - {volume_key(v["mount"]) for v in sources}
    sources.extend(dict(mount=d) for d in sorted(missing))
    if not sources and args.target_free_gib is None and not args.focus_volume and not args.destination:
        return
    if not args.focus_volume and len(sources) != 1:
        raise ValueError("请用 --focus-volume 选择本轮扫描的源卷")
    src = resolve(sources, args.focus_volume) if args.focus_volume else sources[0]
    diag["focus_volume"] = src["mount"]
    if args.target_free_gib is not None:
        target = target_bytes(args.target_free_gib, src.get("total_bytes"))
        free = src.get("free_bytes")
        diag["target"] = dict(
            mount=src["mount"],
            target_free_bytes=target,
            gap_bytes=max(0, target - free) if valid(free) else None,
        )
    if not args.plan_migration:
        return
    if args.destination:
        targets = [resolve(vols, v) for v in dict.fromkeys(args.destination)]
        targets = list({volume_key(v["mount"]): v for v in targets}.values())
    else:
        targets = [v for v in vols if volume_key(v["mount"]) != volume_key(src["mount"])]
    plans = []
    ids = {s["id"] for s in diag["scopes"] if volume_key(s["mount"]) == volume_key(src["mount"])}
    for app in diag["apps"]:
        if app["scope_id"] not in ids:
            continue
        for part in app["parts"]:
            role = part["role"]
            workload = app["app_id"] if app["app_id"] in ("WSL", "Docker") else role
            if role == "runtime" and any(inventory_path(d["path"]) for d in part["directories"]):
                workload = "venv"
            if workload not in ROUTES:
                continue
            for dest in targets:
                p = plan(src, dest, dict(part, workload=workload), now_us, bool(args.destination))
                if not live:
                    p["blockers"].append("offline")
                    if p["status"] == "reviewable":
                        p.update(status="needs_evidence", source_relief_estimate_bytes=None)
                p["app_id"] = app["app_id"]
                plans.append(p)
    plans.sort(key=lambda p: (p["status"] != "reviewable", p["status"] == "blocked", -p["logical_bytes"]))
    diag["migration"] = dict(
        status=plans[0]["status"] if plans else "unavailable",
        source_free_bytes=src.get("free_bytes"),
        plans=plans,
        reasons=[] if plans else ["no_independent_target" if not targets else "no_workload"],
    )


def inventory_path(path):
    return any(p in ("venv", ".venv") for p in contracts.path_key(path))
