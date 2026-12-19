#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""report_model.py —— 报告数据归一化（storage-analyzer 0.4.0）

Agent 手写的 analysis JSON 口径很松（大小是字符串、没有执行状态、没有测量时间）。
这里把它归一化成报告真正需要的形状，并补上三件以前没有的东西：

1. **双维度**：清理性质（green/yellow/red）与执行状态（likely_available/...）分开存，
   不合并成一个枚举。
2. **空间账本**：用 contracts.SpaceLedger 做互斥分桶，六个执行状态桶之和必须等于
   候选总量；红档（不建议清理）单独统计，不混进「候选可释放」。
3. **时间基准**：扫描 / 体检 / 探测 / 报告 / 执行 / 复扫 各自的时间分开记，
   实时值不伪装成扫描时的历史值。
4. **扫描覆盖**：`ledger.coverage` 单独记录完整/受限/未知，未读取区域不写 0，
   也不混进候选执行状态桶。

硬性原则：
- 不伪造：拿不到的数据一律 unknown，不填 0 冒充，不把估算写成实测。
- 候选 ≠ 已释放：actual_released 只有在复扫验证通过后才输出。
- 「当前可尝试执行」只是「现在可以试」，不是「保证释放」。

用法：
    python scripts/report_model.py analysis.json [--scan scan.json] [--env env.json]
                                  [--probe probe.json] [--out normalized.json]
build_report.py 会自动调用 normalize()。
"""
import argparse
import json
import os
import re
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import contracts  # noqa: E402

SECTIONS = ("green", "yellow", "red")

_SIZE_RE = re.compile(r"([\d.,]+)\s*(TB|GB|MB|KB|B)\b", re.I)
_UNITS = {"B": 1, "KB": 2 ** 10, "MB": 2 ** 20, "GB": 2 ** 30, "TB": 2 ** 40}


def now_str():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def parse_size_bytes(text):
    """'约 12.3 GB' -> (bytes, is_estimate)。解析不出来返回 (None, True)。"""
    if text is None:
        return None, True
    if isinstance(text, (int, float)):
        return int(text), False
    m = _SIZE_RE.search(str(text))
    if not m:
        return None, True
    try:
        val = float(m.group(1).replace(",", ""))
    except ValueError:
        return None, True
    return int(val * _UNITS[m.group(2).upper()]), True


def _norm_path(p):
    return os.path.normpath(str(p)).rstrip("\\/").lower()


def _index_by_path(items, key="target_path"):
    out = {}
    for it in items or []:
        if isinstance(it, dict) and it.get(key):
            out[_norm_path(it[key])] = it
    return out


def _match_probe(path, probe_index):
    """先精确匹配，再退到「探测的是祖先目录」：取最长前缀命中。"""
    if not path or not probe_index:
        return None
    np = _norm_path(path)
    if np in probe_index:
        return probe_index[np]
    for k in sorted(probe_index, key=len, reverse=True):
        if np.startswith(k + "\\") or np.startswith(k + "/"):
            return probe_index[k]
    return None


def _load(path):
    if not path or not os.path.exists(path):
        return None
    with open(path, encoding="utf-8-sig") as f:
        return json.load(f)


def normalize_item(it, tier, probe_index, warnings):
    """补齐单项的执行状态与出处字段。拿不到就是 unknown，不猜。"""
    it.setdefault("tier", tier)
    path = it.get("path") or ""

    # ---- 大小与出处 ----
    raw_bytes = it.get("size_bytes")
    if isinstance(raw_bytes, (int, float)) and raw_bytes >= 0:
        size_bytes, is_estimate = int(raw_bytes), bool(it.get("is_estimate", False))
        source = it.get("source") or "analysis JSON（size_bytes）"
        confidence = it.get("confidence") or "medium"
    else:
        size_bytes, is_estimate = parse_size_bytes(it.get("size") or it.get("size_estimate"))
        source = it.get("source") or "analysis JSON（字符串估算）"
        confidence = it.get("confidence") or ("low" if size_bytes else "unknown")
    it["size_bytes"] = size_bytes
    it["is_estimate"] = bool(is_estimate)
    it["source"] = source
    it["confidence"] = confidence if confidence in contracts.CONFIDENCE else "unknown"
    it["measured_at"] = it.get("measured_at") or ""
    if size_bytes is None:
        warnings.append("%s：无法解析大小，空间账本不计入该项" % (path or it.get("name") or "?"))

    # ---- 执行状态（独立维度）----
    probe = _match_probe(path, probe_index)
    status = it.get("exec_status")
    if status not in contracts.EXEC_STATUS:
        status = (probe or {}).get("availability_status") or "unknown"
    it["exec_status"] = status
    it["exec_confidence"] = (it.get("exec_confidence")
                             or (probe or {}).get("confidence") or "unknown")
    it["permission_status"] = (it.get("permission_status")
                               or (probe or {}).get("permission_status") or "unknown")
    it["blocking_processes"] = (it.get("blocking_processes")
                                or (probe or {}).get("blocking_processes") or [])
    it["needs_close_app"] = bool(it.get("needs_close_app") or it["blocking_processes"])
    it["needs_reboot"] = bool(it.get("needs_reboot") or status == "pending_restart")
    it["exec_caveats"] = (it.get("exec_caveats") or (probe or {}).get("caveats") or [])[:5]
    if status == "unknown" and not it["exec_caveats"]:
        it["exec_caveats"] = ["未做执行状态探测，无法确认现在能不能删"]

    it["recommended_action"] = it.get("recommended_action") or _default_action(tier, status)
    return it


def _default_action(tier, status):
    if tier == "red":
        return "不建议直接清理：走应用内清理或正规卸载"
    if status == "in_use":
        return "先退出占用它的应用，再重新探测"
    if status == "permission_blocked":
        return "权限不足：需要提权或人工在文件管理器处理"
    if status == "pending_restart":
        return "等系统更新结束或重启后再处理"
    if status == "user_keep":
        return "你要求保留，本轮不动"
    if tier == "yellow":
        return "人工确认内容后再决定（可先在文件管理器打开查看）"
    return "可尝试移入回收站；执行结果以实际为准"


def build_coverage(scan, times=None):
    """扫描覆盖是独立口径，不能混进候选账本。

    未读取的磁盘区域是 unknown（未知），不是 0，也不属于任何一个执行状态桶。
    `permission_blocked` 只统计「候选路径本身权限不足」，不是「整盘还有多少没读到」。
    """
    times = times or {}
    cov = contracts.coverage_facts((scan or {}).get("coverage"))
    note = ("扫描覆盖与候选账本分开：未读取区域是未知，不是 0，也不计入候选可释放；"
            "permission_blocked 只表示候选路径本身权限不足。完整覆盖只表示目录可读，"
            "不代表 CSV 逻辑字节等于磁盘已用；WinSxS 等硬链接可能重复计入。")
    if not cov:
        return {
            "status": "unknown", "complete": False, "partial": None, "limited": None,
            "suspect": None, "reused": None, "method": "", "files_scanned": None,
            "drives": [], "denied_dirs": None, "wiztree_admin": None,
            "caveats": ["未提供扫描 JSON，无法确认覆盖范围"],
            "measured_at": times.get("scan_finished_at") or "",
            "note": note,
        }

    complete = bool(cov.get("complete"))
    partial = bool(cov.get("partial"))
    limited = bool(cov.get("limited"))
    suspect = bool(cov.get("suspect"))
    reused = bool(cov.get("reused"))
    if suspect:
        status = "suspect"
    elif reused:
        status = "reused"
    elif limited:
        status = "limited"
    elif partial or not complete:
        status = "partial"
    else:
        status = "complete"

    caveats = [str(x) for x in (cov.get("caveats") or []) if str(x).strip()]
    if not complete and not caveats:
        caveats = ["扫描未声明完整覆盖；未读取区域不能按 0 计，也不能计入候选可释放量"]

    return {
        "status": status,
        "complete": complete,
        "partial": partial,
        "limited": limited,
        "suspect": suspect,
        "reused": reused,
        "method": cov.get("method") or "",
        "files_scanned": cov.get("files_scanned"),
        "drives": list(cov.get("drives") or []),
        "denied_dirs": cov.get("denied_dirs"),
        "wiztree_admin": cov.get("wiztree_admin"),
        "caveats": caveats[:5],
        "measured_at": times.get("scan_finished_at") or "",
        "note": note,
    }


def _groups(data):
    """Group all overlapping entries before choosing a representative."""
    by_path = {}
    for tier in SECTIONS:
        for item in data.get(tier) or []:
            if isinstance(item, dict):
                key = contracts.path_key(item.get("path"))
                by_path.setdefault(key, []).append((tier, item))
    groups = {}
    for key in sorted(by_path):
        root = next((key[:i] for i in range(1, len(key)) if key[:i] in by_path), key)
        groups.setdefault(root, {})[key] = by_path[key]
    return groups.values()


def _conflict(group):
    direct = {}
    children = {}
    states = set()
    for key, entries in group.items():
        if not key:
            return "缺少路径"
        sizes = {item.get("size_bytes") for _, item in entries}
        if len(sizes) != 1 or None in sizes:
            return "同一路径大小冲突或未知"
        states.update((tier, item["exec_status"]) for tier, item in entries)
        direct[key] = sizes.pop()
        parent = next((key[:i] for i in range(len(key)-1, 0, -1) if key[:i] in group), None)
        if parent:
            children[parent] = children.get(parent, 0) + direct[key]
    if len(states) > 1:
        return "清理性质或执行状态冲突"
    if any(direct[key] < size for key, size in children.items()):
        return "父目录小于已知子目录合计"
    return ""


def build_ledger(data, warnings, times=None, scan=None):
    """互斥分桶：候选（绿+黄）按执行状态分桶，红档单独统计。

    measured_at 取「扫描结束时间」而不是报告生成时间：账本统计的是扫描时看到的量。
    没有扫描时间才退回报告生成时间，并在 note 里写清楚。
    """
    times = times or {}
    measured_at = times.get("scan_finished_at") or data.get("generated_at") or now_str()
    time_note = "" if times.get("scan_finished_at") else "（无扫描时间，按报告生成时间）"
    cand = contracts.SpaceLedger(scope="本轮清理候选（绿+黄）", source="analysis JSON")
    by_nature = {n: 0 for n in contracts.NATURE}
    pending = 0
    for group in _groups(data):
        entries = [entry for batch in group.values() for entry in batch]
        tier, it = entries[0]
        reason = _conflict(group)
        labels = []
        if len(entries) > len(group):
            labels.append("重复")
        if len(group) > 1:
            labels.append("父子重叠")
        if reason or labels:
            detail = "待核对，未计入候选：" + reason if reason else "只统计一次"
            cand.errors.append("%s %s %s" % (it.get("path") or "未知路径", "、".join(labels), detail))
        for index, (nature, item) in enumerate(entries):
            item["ledger_status"] = ("pending" if reason else "covered" if index else "counted")
            if reason and nature != "red":
                pending += 1
        # Red entries stay separate even when a candidate covers them.
        red_keys = set()
        for key, batch in group.items():
            sizes = {row["size_bytes"] for nature, row in batch if nature == "red"}
            if key and len(sizes) == 1 and None not in sizes and not any(
                    key[:i] in red_keys for i in range(1, len(key))):
                by_nature["red"] += sizes.pop()
                red_keys.add(key)
        if reason or tier == "red":
            continue
        if cand.add(contracts.SpaceItem(
                path=it["path"], nature=tier, exec_status=it["exec_status"],
                bytes=it["size_bytes"], measured_at=it.get("measured_at") or measured_at,
                source=it.get("source", ""), confidence=it.get("confidence", "unknown"),
                is_estimate=bool(it.get("is_estimate", True)))):
            by_nature[tier] += it["size_bytes"]

    totals = cand.totals(measured_at=measured_at)
    errs = cand.check_exclusive()
    for e in errs:
        warnings.append("空间账本：%s" % e)

    def _m(value, scope, note=""):
        return contracts.Measurement(
            value=value, unit="bytes", measured_at=measured_at,
            source="analysis JSON", scope=scope,
            confidence="medium" if value else "unknown", is_estimate=True,
            note=note).to_dict()

    return {
        "scope": "本轮清理候选（绿+黄）",
        "measured_at": measured_at,
        "buckets": {k: totals[k] for k in contracts.EXEC_STATUS},
        "candidate_total": totals["candidate_total"],
        "by_nature": {k: _m(v, "按清理性质统计（%s）" % k) for k, v in by_nature.items()},
        "not_recommended_total": _m(by_nature["red"], "红档：不建议直接清理",
                                    "不计入候选可释放空间"),
        "coverage": build_coverage(scan, times),
        "items": len(cand.items), "pending_count": pending,
        "errors": errs,
        "note": time_note + "六个执行状态桶互斥且之和等于候选总量；「当前可尝试执行」只是现在可以试，"
                "不保证释放；实际释放量以清理后复扫为准",
    }


def collect_times(data, scan, env, probe):
    """五类时间分开记，缺哪项就是空，不拿别的时间顶替。"""
    scan = scan or {}
    env = env or {}
    probe = probe or {}
    ba = data.get("before_after") or {}
    prior = data.get("times") or {}
    return {
        "scan_id": scan.get("scan_id") or data.get("scan_id") or prior.get("scan_id", ""),
        "scan_started_at": scan.get("scan_started_at") or data.get("scan_started_at") or prior.get("scan_started_at", ""),
        "scan_finished_at": scan.get("scan_finished_at") or data.get("scan_finished_at") or prior.get("scan_finished_at", ""),
        "env_captured_at": env.get("captured_at") or prior.get("env_captured_at", ""),
        "probe_assessed_at": (probe.get("assessed_at", "") if "assessments" in probe
                              else prior.get("probe_assessed_at", "")),
        "report_generated_at": data.get("generated_at") or now_str(),
        "cleanup_executed_at": ba.get("executed_at") or "",
        "rescan_at": ba.get("rescan_at") or "",
        "note": "每一项都是它自己的采集时间；实时值（探测/体检）不会冒充扫描时的历史值",
    }


def _consistent_rows(rows, value):
    """Reject missing, malformed or double-counted evidence in imported reports."""
    if type(value) is not int or not isinstance(rows, list) or not rows:
        return False
    deltas = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("path"), str):
            return False
        key = contracts.path_key(row["path"])
        before, after = row.get("before_bytes"), row.get("after_bytes")
        if not key or type(before) is not int or type(after) is not int or min(before, after) < 0:
            return False
        if key in deltas or row.get("delta_bytes", before - after) != before - after:
            return False
        deltas[key] = before - after
    return value == sum(max(0, delta) for key, delta in deltas.items()
                        if not any(key[:i] in deltas for i in range(1, len(key))))


def normalize_before_after(data, warnings):
    """清理前后对比：未复扫验证就不许出现「实际释放」数字。"""
    ba = data.get("before_after")
    if not isinstance(ba, dict):
        return None
    status = ba.get("verification_status") or "unverified"
    if status not in ("verified_by_rescan", "unverified", "failed"):
        warnings.append("before_after.verification_status 非法：%s，按 unverified 处理" % status)
        status = "unverified"
    if status == "verified_by_rescan":
        value = ba.get("actual_released_bytes")
        rows = ba.get("items")
        if (not _consistent_rows(rows, value) or ba.get("failed_paths") or ba.get("measure_errors")):
            warnings.append("复扫证据缺失或存在测量错误，已取消验证状态")
            status = "failed"
    out = dict(ba)
    out["verification_status"] = status
    if status != "verified_by_rescan":
        if out.get("actual_released_bytes") is not None:
            warnings.append("清理前后对比未经复扫验证，已移除 actual_released_bytes，"
                            "避免把估算当成实测释放量")
        out.pop("actual_released_bytes", None)
        out.pop("actual_released_allocated_bytes", None)
        out.pop("dir_delta_bytes", None)
        out["actual_released_note"] = "验证失败" if status == "failed" else "未复扫验证"
    else:
        out["actual_released_bytes"] = int(out.get("actual_released_bytes") or 0)
        if out.get("actual_released_allocated_bytes") is not None:
            out["actual_released_allocated_bytes"] = int(
                out["actual_released_allocated_bytes"])
    for key in ("failed_paths", "remaining_paths", "regenerated_paths"):
        out[key] = out[key] if isinstance(out.get(key), list) else []
    items = out.get("items")
    out["items"] = [i for i in items if isinstance(i, dict)] if isinstance(items, list) else []
    return out


def shared_data(data):
    """Rebuild a shared import from public counters only, preserving the original ledger totals."""
    def count(n):
        return n if type(n) is int and 0 <= n < 2**53 else None

    def measure(row):
        return {"value": count(row.get("value")) if isinstance(row, dict) else None}

    ledger = data.get("ledger") or {}
    cov = ledger.get("coverage") or {}
    status = cov.get("status")
    coverage = dict(status=status if status in ("limited", "suspect", "unknown", "reused") else "partial",
                    complete=False, partial=True, method="脱敏副本", files_scanned=count(cov.get("files_scanned")))
    totals = dict(coverage=coverage, pending_count=count(ledger.get("pending_count")))
    for k in ("candidate_total", "not_recommended_total"):
        totals[k] = measure(ledger.get(k))
    for k, names in (("buckets", contracts.EXEC_STATUS), ("by_nature", SECTIONS)):
        totals[k] = {name: measure((ledger.get(k) or {}).get(name)) for name in names}
    out = dict(schema_version=1, redacted=True, system={}, ledger=totals, coverage=coverage,
               notices=["脱敏副本保留分级、状态、精确数量和字节数。"])
    index = 0
    for tier in SECTIONS:
        out[tier] = []
        for row in data.get(tier, []):
            index += 1
            kind = "file" if row.get("kind") == "file" else "directory"
            name = ("文件 " if kind == "file" else "目录 ") + str(index).zfill(3)
            state, entry = row.get("exec_status"), row.get("ledger_status")
            out[tier].append(dict(name=name, path="/已脱敏/" + name, kind=kind, is_estimate=True,
                                  files=count(row.get("files")), size_bytes=count(row.get("size_bytes")),
                                  exec_status=state if state in contracts.EXEC_STATUS else "unknown",
                                  ledger_status=entry if entry in ("counted", "covered", "pending") else "pending"))
    return out


def normalize(data, scan=None, env=None, probe=None):
    """就地归一化 analysis JSON，返回 (data, warnings)。"""
    warnings = []
    data = data if isinstance(data, dict) else {}
    if type(data.get("schema_version", 1)) is not int or data.get("schema_version", 1) != 1:
        raise ValueError("不支持的 schema_version，请保留原始报告")
    if data.get("redacted") and (scan or env or probe):
        raise ValueError("脱敏副本不可补充来源，请选择本机原始报告")
    if data.get("redacted"):
        return shared_data(data), []
    if scan:
        if scan.get("scan_id") and data.get("scan_id") and scan["scan_id"] != data["scan_id"]:
            raise ValueError("scan_id 与本轮不符，请检查扫描和分析文件")
        # Prefer measured fields, keeping annotations absent from the scan.
        data["system"] = {**(data.get("system") or {}), **(scan.get("system") or {})}
        for key in ("scan_id", "scan_started_at", "scan_finished_at", "scan_seconds", "coverage"):
            if key in scan and scan[key] is not None and scan[key] != "":
                data[key] = scan[key]
    data.setdefault("system", {})
    if not isinstance(data["system"], dict):
        raise ValueError("system 应为对象")
    if data.get("coverage"):
        data["coverage"] = contracts.coverage_facts(data["coverage"])
    if scan is None and data.get("coverage"):
        scan = data
    if probe is not None:
        if probe.get("scan_id") and probe["scan_id"] != data.get("scan_id"):
            raise ValueError("probe.scan_id 与本轮不符，请重新探测")
        if not isinstance(probe.get("assessments"), list):
            raise ValueError("probe.assessments 应为数组")
        data["notices"] = [msg for msg in data.get("notices", []) if not msg.startswith("未提供探测")]
    probe_index = _index_by_path((probe or {}).get("assessments") or [])

    for tier in SECTIONS:
        items = data.setdefault(tier, [])
        if not isinstance(items, list):
            raise ValueError(f"{tier} 应为数组")
        for index, it in enumerate(items):
            if not isinstance(it, dict):
                raise ValueError(f"{tier}[{index}] 应为对象")
            if it.get("scan_id") and data.get("scan_id") and it["scan_id"] != data["scan_id"]:
                raise ValueError(f"{tier}[{index}].scan_id 与本轮不符")
            # A normalized draft may contain "unknown" or an older probe.
            # Preserve manual notes and explicit keep decisions across refreshes.
            if probe is not None and it.get("exec_status") != "user_keep":
                if it.get("recommended_action") == _default_action(tier, it.get("exec_status")):
                    it.pop("recommended_action", None)
                for key in ("exec_status", "exec_confidence", "exec_caveats",
                            "blocking_processes", "permission_status", "needs_close_app",
                            "needs_reboot"):
                    it.pop(key, None)
            normalize_item(it, tier, probe_index, warnings)

    data["schema_version"] = 1
    data["before_after"] = normalize_before_after(data, warnings)
    data["times"] = collect_times(data, scan, env, probe)
    data["ledger"] = build_ledger(data, warnings, data["times"], scan=scan)
    data["scan_id"] = data["times"]["scan_id"]
    import diagnostics
    diagnostics.normalize(data, warnings)
    data["normalized_at"] = now_str()
    return data, warnings


def main():
    ap = argparse.ArgumentParser(description="归一化 analysis JSON（双维度 + 空间账本 + 时间基准）")
    ap.add_argument("src", help="analysis JSON")
    ap.add_argument("--scan", default="", help="扫描 JSON（源设备、磁盘、覆盖范围与时间）")
    ap.add_argument("--env", default="", help="environment.py 的 JSON")
    ap.add_argument("--probe", default="", help="probe.py 的 JSON")
    ap.add_argument("--out", default="", help="写出归一化后的 JSON")
    args = ap.parse_args()

    data = _load(args.src) or {}
    data, warnings = normalize(data, _load(args.scan), _load(args.env), _load(args.probe))
    for w in warnings:
        print("警告：%s" % w, file=sys.stderr)
    blob = json.dumps(data, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("已写出 %s" % args.out, file=sys.stderr)
    else:
        print(blob)
    return 0


if __name__ == "__main__":
    sys.exit(main())
