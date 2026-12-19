#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""growth.py —— 空间增长监测与主动建议（storage-analyzer 0.4.0）

从「帮用户清理已经产生的垃圾」升级到「发现空间为什么持续被占用」。

数据来源（都要说清出处）：
- registry.json 的目录大小样本（registry.py baseline 每轮记录，有上限）
- state/audit.jsonl 的清理事件（server.py 写入，只认成功的 rm / trash）
- 本轮 CSV（只用于「下载目录大文件」这一条建议）

原则：
- 样本不足就说样本不足，不编造增长速度。
- 每条建议都带证据与可信度；目录 mtime 不等于文件 atime，涉及「长期未使用」的
  结论一律标 low。
- 只读：不删除任何东西，不修改 registry。

用法：
    python scripts/growth.py [--csv ...] [--days 7] [--min-mb 100] [--out growth.json]
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import contracts
import math
import inventory  # noqa: E402

try:
    import rules as _rules
except Exception:  # pragma: no cover
    _rules = None

STATE_DIR = os.environ.get("STORAGE_ANALYZER_STATE") or os.path.join(HERE, "..", "state")
REG_FILE = os.path.join(STATE_DIR, "registry.json")
AUDIT_LOG = os.path.join(STATE_DIR, "audit.jsonl")

SAFE_CACHE_BASENAMES = getattr(_rules, "SAFE_CACHE_BASENAMES", {
    "code cache", "gpucache", "shadercache", "grshadercache", "dawncache",
    "component_crx_cache", "extensions_crx_cache", "crashdumps", "imagecache",
    "jcef_cache", "icon-cache", "compile-cache", "cef_cache", "webview2cache",
    "cacheddata", "cachedextensionvsixs", "cachestorage", "sharedclientcache",
})
DEV_TOOL_APPS = {"npm", "pnpm", "pip", "Gradle", "Maven", "Cargo", "Docker",
                 "VSCode", "Cursor", "Trae", "JetBrains", "Playwright"}

MIN_SAMPLES = 2
BIG_FILE_BYTES = 500 * 2 ** 20
IDLE_DAYS = 60


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _norm(p):
    return contracts.path_key(str(p))


def _parse_ts(s):
    if not s:
        return None
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return None


def load_registry(path=REG_FILE):
    if not os.path.exists(path):
        return {}
    try:
        with open(path, encoding="utf-8-sig") as f:
            reg = json.load(f)
    except (OSError, ValueError):
        return {}
    return reg if isinstance(reg, dict) else {}


def load_cleanup_events(path=AUDIT_LOG):
    """-> {规范化路径: {ts, at, mode}}，只取成功的 rm / trash，最后一次为准。"""
    events = {}
    if not os.path.exists(path):
        return events
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if (not isinstance(e, dict) or e.get("mode") not in ("rm", "trash")
                        or e.get("ok") is not True or e.get("dry_run")
                        or e.get("status") not in (None, "deleted", "trashed")):
                    continue
                if e.get("action") == "batch" or not e.get("path"):
                    continue
                ts = e["event_us"] / 1e6 if type(e.get("event_us")) is int else _parse_ts(e.get("ts"))
                if not ts:
                    continue
                key = _norm(e["path"])
                if key not in events or ts >= events[key]["ts"]:
                    events[key] = dict(e, ts=ts, at=e.get("ts"))
    except OSError:
        return events
    return events


def dir_series(ent):
    series = ent.get("history") or []
    if ent.get("incomplete") or ent.get("unobserved") or any(
            not isinstance(h, dict) or type(h.get("size")) is not int or h["size"] < 0
            or type(h.get("ts")) not in (int, float) or not math.isfinite(h["ts"])
            or h.get("observed") not in (None, "present", "measured_zero")
            or (i and h["ts"] <= series[i - 1]["ts"]) for i, h in enumerate(series)):
        return []
    return series


def growth_of(ent, window_days=None):
    series = dir_series(ent)
    if len(series) < MIN_SAMPLES:
        return None
    latest = series[-1]
    start = len(series) - 2
    if window_days:
        cutoff = latest["ts"] - window_days * 86400
        start = min(range(len(series) - 1), key=lambda i: abs(series[i]["ts"] - cutoff))
    base = series[start]
    span = latest["ts"] - base["ts"]
    days = span / 86400
    delta = latest["size"] - base["size"]
    return dict(from_at=base.get("at"), to_at=latest.get("at"),
                from_ts=base["ts"], to_ts=latest["ts"], span_days=round(days, 4), span_seconds=span,
                window_days=window_days if window_days and abs(days-window_days) <= min(1, window_days * .1) else None,
                from_bytes=base["size"], to_bytes=latest["size"], delta_bytes=delta,
                bytes_per_day=int(delta / days) if span >= 43200 else None,
                sustained=len(series) >= 3 and series[-3]["size"] < series[-2]["size"] < latest["size"],
                samples=len(series) - start)


def post_event(path, ent, ev):
    """Only a matching verified post-check can anchor a change. Never substitute an ordinary sample."""
    series = dir_series(ent)
    if (not series or ev.get("mode") not in ("rm", "trash") or ev.get("ok", True) is not True
            or ev.get("action") == "batch" or ev.get("dry_run") or ev.get("cancelled")
            or ev.get("status") not in (None, "deleted", "trashed")
            or (ev.get("path") and _norm(ev["path"]) != _norm(path))):
        return None
    t = ev["event_us"] / 1e6 if ev.get("event_us") else ev.get("ts")
    if not isinstance(t, (int, float)) or series[-1]["ts"] <= t:
        return None
    last = series[-1]
    row = dict(path=path, mode=ev["mode"], cleaned_at=ev.get("at"), event_id=ev.get("event_id"),
               current_bytes=last["size"], days_since_cleanup=round((last["ts"] - t) / 86400, 2),
               status="missing_rescan")
    check = ev.get("check", ev)
    after = check.get("after_bytes")
    verified = check.get("verified_us", 0) / 1e6
    before = check.get("before_bytes")
    if (not ev.get("event_id") or ev["event_id"] != check.get("event_id")
            or check.get("verification_status") != "verified_by_rescan"
            or not ent.get("scope_key") or ent["scope_key"] != check.get("scope_key")
            or (ev.get("scope_key") and ev["scope_key"] != ent["scope_key"])
            or (check.get("path") and _norm(check["path"]) != _norm(path))
            or type(after) is not int or after < 0 or type(before) is not int or before < 0
            or not 0 < check.get("taken_us", 0) / 1e6 <= t <= verified < last["ts"]):
        return row
    row.update(size_at_cleanup_bytes=after, before_bytes=before, after_bytes=after,
               verified_us=check["verified_us"], dir_delta_bytes=max(0, before - after),
               since_before_bytes=last["size"] - before, post_delta_bytes=last["size"] - after)
    if not check.get("exists_after", True) or (last.get("object_id") and check.get("after_id")
                                               and last["object_id"] != check["after_id"]):
        row.update(status="reappeared")
    elif before <= after:
        row.update(status="no_reduction")
    else:
        row.update(status="verified", regrowth_bytes=last["size"] - after,
                   is_cache=inventory.category_of(path)[0] == "cache")
    return row


def independent_changes(items):
    nodes = {_norm(i["path"]): i for i in items}
    totals, windows, excluded = {}, {}, set()
    for key, item in nodes.items():
        app = item["app"]
        window = item["from_ts"], item["to_ts"]
        if windows.setdefault(app, window) != window:
            excluded.add(app)
        parent = next((nodes[key[:i]] for i in range(1, len(key)) if key[:i] in nodes), None)
        if parent:
            if parent["app"] != app:
                excluded.update((parent["app"], app))
            continue
        agg = totals.setdefault(app, dict(app=app, gross_growth=0, gross_reduction=0, net=0,
                                           dirs=0, samples=0, span_days=item["span_days"]))
        change = item["delta_bytes"]
        agg["dirs"] += 1
        agg["samples"] += item["samples"]
        agg["gross_growth"] += max(change, 0)
        agg["gross_reduction"] += max(-change, 0)
        agg["net"] += change
        agg["delta_bytes"] = agg["net"]
    return {k: v for k, v in totals.items() if k not in excluded and k != "unknown_app"}


def big_files_in_downloads(csvs, min_bytes=BIG_FILE_BYTES, limit=200):
    """只扫 CSV 里路径含 downloads 的大文件，不做全盘 stat。"""
    out = []
    rows = 0
    for p in csvs:
        if not os.path.exists(p):
            continue
        for path, sz in inventory.iter_rows(p):
            rows += 1
            if sz < min_bytes:
                continue
            if "\\downloads\\" not in path.lower() and "/downloads/" not in path.lower():
                continue
            out.append({"path": path, "bytes": sz})
    out.sort(key=lambda x: -x["bytes"])
    return out[:limit], rows


def analyze(registry=None, csvs=None, events=None, window_days=7, min_mb=100,
            reg_path=REG_FILE, audit_log=AUDIT_LOG):
    reg = registry if registry is not None else load_registry(reg_path)
    events = events if events is not None else load_cleanup_events(audit_log)
    dirs = reg.get("dirs") or {}
    thresh = min_mb * 2 ** 20
    warnings = []

    growing, regrowth, recurrence, long_term = [], [], [], []
    changes, observations = [], []
    dirs_with_history = 0

    for path, ent in dirs.items():
        if not isinstance(ent, dict) or ent.get("deleted"):
            continue
        ev = events.get(_norm(path))
        observation = post_event(path, ent, ev) if ev else None
        if observation:
            observations.append(observation)
            if observation.get("regrowth_bytes", 0) > 100 * 2**20:
                regrowth.append(observation)
                if observation["is_cache"]:
                    recurrence.append(observation)
        if len(dir_series(ent)) >= MIN_SAMPLES:
            dirs_with_history += 1
        g = growth_of(ent, window_days)
        if not g:
            continue
        app, _ev, _conf = inventory.app_of(path)
        cat, cat_ev, _cat_conf = inventory.category_of(path)
        item = dict(g, path=path, app=app or "unknown_app", category=cat,
                    category_evidence=cat_ev, tier=ent.get("tier"),
                    last_active_days=(None if not ent.get("mtime")
                                      else int((time.time() - ent["mtime"]) / 86400)))
        changes.append(item)
        if (ent.get("size") or 0) < thresh:
            continue
        if g["delta_bytes"] > 0:
            growing.append(item)

        # 长期占用异常：30 天窗口增长超过 5 GB
        g30 = growth_of(ent, 30)
        if g30 and g30["window_days"] and g30["delta_bytes"] >= 5 * 2 ** 30:
            long_term.append(dict(g30, path=path, app=app or "unknown_app", category=cat))

    app_growth = independent_changes(changes)
    growing.sort(key=lambda x: -x["delta_bytes"])
    regrowth.sort(key=lambda x: -x["regrowth_bytes"])
    recurrence.sort(key=lambda x: -x["regrowth_bytes"])
    long_term.sort(key=lambda x: -x["delta_bytes"])

    suggestions = []
    for app, agg in sorted(app_growth.items(), key=lambda kv: -kv[1]["delta_bytes"]):
        if agg["delta_bytes"] < 1 * 2 ** 30:
            continue
        suggestions.append({
            "text": "「%s」在 %.4g 天内增长 %.1f GiB" % (app, agg["span_days"],
                                                agg["delta_bytes"] / 2 ** 30),
            "evidence": "来自 %d 个目录的大小样本（共 %d 个样本）"
                        % (agg["dirs"], agg["samples"]),
            "confidence": "medium",
            "kind": "app_growth",
        })
    for rg in recurrence[:5]:
        suggestions.append({
            "text": "缓存清理后 %.1f 天又增长 %.1f GiB"
                    % (rg["days_since_cleanup"],
                       rg["regrowth_bytes"] / 2 ** 30),
            "evidence": "清理记录 %s（%s）；清理时 %.1f GiB → 现在 %.1f GiB"
                        % (rg["cleaned_at"], rg["mode"],
                           rg["size_at_cleanup_bytes"] / 2 ** 30,
                           rg["current_bytes"] / 2 ** 30),
            "confidence": "high",
            "kind": "cache_recurrence",
        })
    for it in growing:
        if it["category"] == "logs" and it["delta_bytes"] >= 500 * 2 ** 20:
            suggestions.append({
                "text": "「%s」日志增加（%.4g 天 +%.1f GiB）"
                        % (it["app"], it["span_days"],
                           it["delta_bytes"] / 2 ** 30),
                "evidence": "路径分类证据：%s" % it["category_evidence"],
                "confidence": "medium",
                "kind": "log_growth",
            })
    for it in long_term:
        if it["app"] in DEV_TOOL_APPS:
            suggestions.append({
                "text": "开发工具缓存长期增长：「%s」30 天 +%.1f GiB"
                        % (it["app"], it["delta_bytes"] / 2 ** 30),
                "evidence": "同范围样本 %d 个" % it["samples"],
                "confidence": "medium",
                "kind": "dev_cache_growth",
            })

    big_files, rows = ([], 0)
    if csvs:
        big_files, rows = big_files_in_downloads(csvs)
        if big_files:
            total = sum(f["bytes"] for f in big_files)
            idle = [it for it in growing if it["path"].lower().find("download") >= 0]
            days_idle = min([it["last_active_days"] for it in idle
                             if it["last_active_days"] is not None] or [None]) \
                if idle else None
            suggestions.append({
                "text": "下载目录里有 %d 个大文件，合计 %.1f GiB%s"
                        % (len(big_files), total / 2 ** 30,
                           ("，目录已 %d 天无活动" % days_idle)
                           if days_idle is not None and days_idle >= IDLE_DAYS else ""),
                "evidence": "来自本轮 CSV（%d 行）中路径含 downloads 且 >= 500 MB 的文件；"
                            "目录 mtime 不等于文件 atime" % rows,
                "confidence": "low",
                "kind": "downloads_big_files",
            })
    else:
        warnings.append("未提供 CSV，跳过「下载目录大文件」建议")

    if dirs_with_history == 0:
        warnings.append("档案里没有足够的大小样本（每个目录至少需要 %d 个），"
                        "本轮无法计算增长速度" % MIN_SAMPLES)

    return {
        "tool": "growth",
        "generated_at": _now(),
        "window_days": window_days,
        "inputs": {"registry": reg_path, "audit_log": audit_log,
                   "csv": [os.path.basename(p) for p in (csvs or []) if os.path.exists(p)]},
        "stats": {"dirs_total": len(dirs), "dirs_with_history": dirs_with_history,
                  "cleanup_events": len(events), "csv_rows": rows},
        "growing": growing[:50],
        "regrowth_after_cleanup": regrowth[:30],
        "post_event_observations": observations[:100],
        "cache_recurrence": recurrence[:30],
        "long_term": long_term[:30],
        "app_growth": sorted(app_growth.values(), key=lambda x: -x["delta_bytes"])[:20],
        "suggestions": suggestions,
        "warnings": warnings,
        "note": "增长速度来自 registry 的历史大小样本，不是实时测量；"
                "建议只作提示，清理决策仍需回到目录内容与规则",
    }


def main():
    ap = argparse.ArgumentParser(description="空间增长监测与主动建议（只读）")
    ap.add_argument("--csv", nargs="*", default=None)
    ap.add_argument("--days", type=int, default=7)
    ap.add_argument("--min-mb", type=int, default=100)
    ap.add_argument("--registry", default=REG_FILE)
    ap.add_argument("--audit-log", default=AUDIT_LOG)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    csvs = inventory.resolve_csvs(args.csv) if args.csv else []
    payload = analyze(csvs=csvs, window_days=args.days, min_mb=args.min_mb,
                      reg_path=args.registry, audit_log=args.audit_log)
    blob = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("增长分析已写入 %s" % args.out, file=sys.stderr)
    else:
        print(blob)
    for s in payload["suggestions"]:
        print("建议：%s（可信度 %s）" % (s["text"], s["confidence"]), file=sys.stderr)
    for w in payload["warnings"]:
        print("提示：%s" % w, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
