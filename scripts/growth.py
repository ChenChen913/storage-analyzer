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
    return os.path.normpath(str(p)).rstrip("\\/").lower()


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
                if e.get("mode") not in ("rm", "trash") or not e.get("ok"):
                    continue
                if e.get("action") == "batch" or not e.get("path"):
                    continue
                ts = _parse_ts(e.get("ts"))
                if not ts:
                    continue
                key = _norm(e["path"])
                if key not in events or ts > events[key]["ts"]:
                    events[key] = {"ts": ts, "at": e.get("ts"), "mode": e.get("mode")}
    except OSError:
        return events
    return events


def dir_series(ent):
    hist = [h for h in (ent.get("history") or [])
            if isinstance(h, dict) and isinstance(h.get("size"), (int, float))]
    return sorted(hist, key=lambda h: h.get("ts") or 0)


def growth_of(ent, window_days):
    """窗口内增长：-> dict；样本不足返回 None。"""
    series = dir_series(ent)
    if len(series) < MIN_SAMPLES:
        return None
    latest = series[-1]
    cutoff = (latest.get("ts") or 0) - window_days * 86400
    base = None
    for h in series:
        if (h.get("ts") or 0) <= cutoff:
            base = h
        else:
            break
    if base is None:
        base = series[0]
    span_days = max(0.0, ((latest.get("ts") or 0) - (base.get("ts") or 0)) / 86400.0)
    if span_days < 0.5:
        return None
    delta = int(latest["size"]) - int(base["size"])
    return {
        "from_at": base.get("at"), "to_at": latest.get("at"),
        "span_days": round(span_days, 2),
        "from_bytes": int(base["size"]), "to_bytes": int(latest["size"]),
        "delta_bytes": delta,
        "bytes_per_day": int(delta / span_days),
        "samples": len(series),
    }


def _size_at(ent, ts):
    """清理时刻附近的目录大小：取 ts 之前最近的一个样本。"""
    series = dir_series(ent)
    if not series:
        return None
    before = [h for h in series if (h.get("ts") or 0) <= ts]
    return int((before[-1] if before else series[0])["size"])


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
    app_growth = {}
    dirs_with_history = 0

    for path, ent in dirs.items():
        if not isinstance(ent, dict) or ent.get("deleted"):
            continue
        if (ent.get("size") or 0) < thresh:
            continue
        if len(dir_series(ent)) >= MIN_SAMPLES:
            dirs_with_history += 1
        g = growth_of(ent, window_days)
        if not g:
            continue
        app, _ev, _conf = inventory.app_of(path)
        cat, cat_ev, _cat_conf = inventory.category_of(path)
        base = inventory.base_of(path).lower()
        item = dict(g, path=path, app=app or "unknown_app", category=cat,
                    category_evidence=cat_ev, tier=ent.get("tier"),
                    last_active_days=(None if not ent.get("mtime")
                                      else int((time.time() - ent["mtime"]) / 86400)))
        if g["delta_bytes"] > 0:
            growing.append(item)
            if app:
                agg = app_growth.setdefault(app, {"app": app, "delta_bytes": 0, "dirs": 0,
                                                 "samples": 0})
                agg["delta_bytes"] += g["delta_bytes"]
                agg["dirs"] += 1
                agg["samples"] += g["samples"]

        # 清理后重新增长
        ev = events.get(_norm(path))
        if ev:
            before = _size_at(ent, ev["ts"])
            now_size = int((dir_series(ent)[-1] or {}).get("size", 0)) if dir_series(ent) else 0
            if before is not None and now_size - before > 100 * 2 ** 20:
                days = max(0.0, (time.time() - ev["ts"]) / 86400.0)
                rg = {"path": path, "cleaned_at": ev["at"], "mode": ev["mode"],
                      "days_since_cleanup": round(days, 2),
                      "size_at_cleanup_bytes": before, "current_bytes": now_size,
                      "regrowth_bytes": now_size - before,
                      "is_cache": base in SAFE_CACHE_BASENAMES or cat == "cache"}
                regrowth.append(rg)
                if rg["is_cache"]:
                    recurrence.append(rg)

        # 长期占用异常：30 天窗口增长超过 5 GB
        g30 = growth_of(ent, 30)
        if g30 and g30["delta_bytes"] >= 5 * 2 ** 30:
            long_term.append(dict(g30, path=path, app=app or "unknown_app", category=cat))

    growing.sort(key=lambda x: -x["delta_bytes"])
    regrowth.sort(key=lambda x: -x["regrowth_bytes"])
    recurrence.sort(key=lambda x: -x["regrowth_bytes"])
    long_term.sort(key=lambda x: -x["delta_bytes"])

    suggestions = []
    for app, agg in sorted(app_growth.items(), key=lambda kv: -kv[1]["delta_bytes"]):
        if agg["delta_bytes"] < 1 * 2 ** 30:
            continue
        suggestions.append({
            "text": "「%s」最近 %d 天增长 %.1f GB" % (app, window_days,
                                                agg["delta_bytes"] / 2 ** 30),
            "evidence": "来自 %d 个目录的大小样本（共 %d 个样本）"
                        % (agg["dirs"], agg["samples"]),
            "confidence": "medium",
            "kind": "app_growth",
        })
    for rg in recurrence[:5]:
        suggestions.append({
            "text": "缓存「%s」清理后 %.1f 天又增长 %.1f GB"
                    % (inventory.base_of(rg["path"]), rg["days_since_cleanup"],
                       rg["regrowth_bytes"] / 2 ** 30),
            "evidence": "清理记录 %s（%s）；清理时 %.1f GB → 现在 %.1f GB"
                        % (rg["cleaned_at"], rg["mode"],
                           rg["size_at_cleanup_bytes"] / 2 ** 30,
                           rg["current_bytes"] / 2 ** 30),
            "confidence": "high",
            "kind": "cache_recurrence",
        })
    for it in growing:
        if it["category"] == "logs" and it["delta_bytes"] >= 500 * 2 ** 20:
            suggestions.append({
                "text": "「%s」持续产生大型日志：%s（%d 天 +%.1f GB）"
                        % (it["app"], it["path"], it["span_days"],
                           it["delta_bytes"] / 2 ** 30),
                "evidence": "路径分类证据：%s" % it["category_evidence"],
                "confidence": "medium",
                "kind": "log_growth",
            })
    for it in long_term:
        if it["app"] in DEV_TOOL_APPS:
            suggestions.append({
                "text": "开发工具缓存长期增长：「%s」30 天 +%.1f GB"
                        % (it["app"], it["delta_bytes"] / 2 ** 30),
                "evidence": "目录 %s，样本 %d 个" % (it["path"], it["samples"]),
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
                "text": "下载目录里有 %d 个大文件，合计 %.1f GB%s"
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
