#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""audit.py —— 自适应历史审计（storage-analyzer 0.4.0）

跨轮记忆（registry.py / history.py）保留，但不再每轮都做同等强度的审计。
三种模式：

- **light 轻量复核**：短时间内重复扫描、清单变化很小。复用已有定性结果，只查
  异常增长、清理后复发、清单是否变化；不重复分析大量已知目录。
- **standard 标准增量**：日常扫描。新目录、显著增长、删后复发、未定性目录、
  应用变化、规则命中变化。
- **full 完整审计**：长时间未审计、重大变化、档案异常或用户主动要求。全面检查
  目录档案、重新核对历史定性、应用归属、长期增长、异常清理结果。

判据**不只看时间**：距离上次完整审计的时间、文件清单变化率、新增目录数量、
大目录增长量、是否刚执行过清理、是否出现新应用、上次扫描覆盖率、历史数据是否
损坏。

铁律：每次扫描仍然必须生成本轮独立的数据与覆盖情况。轻量复核只是少做重复定性，
**不是**复用旧 CSV 假装完成了新扫描；用户可以随时 `--force full`。

用法：
    python scripts/audit.py plan   [--csv ...] [--scan scan.json] [--force MODE]
    python scripts/audit.py commit --mode full|standard|light
"""
import argparse
import glob
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import inventory  # noqa: E402
import statefile  # noqa: E402

STATE_DIR = os.environ.get("STORAGE_ANALYZER_STATE") or os.path.join(HERE, "..", "state")
AUDIT_STATE = os.path.join(STATE_DIR, "audit_state.json")
REG_FILE = os.path.join(STATE_DIR, "registry.json")
AUDIT_LOG = os.path.join(STATE_DIR, "audit.jsonl")

FULL_AFTER_DAYS = 30
LIGHT_MAX_DAYS = 3
LIGHT_MAX_CHANGE = 0.05          # 清单变化率 <= 5%
LIGHT_MAX_NEW_DIRS = 3
FULL_MIN_CHANGE = 0.40           # 变化率 >= 40% 直接完整审计
FULL_MIN_NEW_APPS = 3
FULL_MIN_NEW_DIRS = 50           # 新增大目录 >= 50 个直接完整审计
FULL_MIN_GROWTH_RATIO = 0.30     # 大目录累计增长 >= 清单总量 30% 直接完整审计
CLEANUP_WINDOW_HOURS = 48
HISTORY_KEEP = 20

MODES = {
    "light": {
        "checks": ["csv_identity_changed", "abnormal_growth", "resurrection_after_cleanup",
                   "registry_sanity"],
        "skips": ["reclassify_known_dirs", "app_attribution_reaudit", "long_term_growth"],
        "note": "复用已有定性结果；只查异常增长、清理后复发、清单是否变化",
    },
    "standard": {
        "checks": ["new_dirs", "significant_growth", "resurrection", "unclassified_dirs",
                   "app_changes", "rule_hit_changes", "abnormal_growth"],
        "skips": ["reclassify_known_dirs", "long_term_growth"],
        "note": "日常增量：新目录 / 显著增长 / 删后复发 / 未定性 / 应用与规则变化",
    },
    "full": {
        "checks": ["all_standard_checks", "reverify_historical_classification",
                   "app_attribution", "long_term_growth", "abnormal_cleanup_results",
                   "registry_sanity"],
        "skips": [],
        "note": "全面检查目录档案、重新核对历史定性、应用归属、长期增长、异常清理结果",
    },
}

MUST_DO = [
    "本轮必须独立生成 scan_id、起止时间与 coverage，禁止复用旧 CSV 冒充新扫描",
    "CSV 身份（大小 / mtime / 行数）必须与本轮 scan_id 对应，过期清单不得进入清理决策",
    "覆盖率（complete/partial/limited/suspect）必须如实记录，受保护目录与权限拒绝要计数",
]


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _parse_ts(s):
    if not s:
        return None
    try:
        return time.mktime(time.strptime(str(s)[:19], "%Y-%m-%d %H:%M:%S"))
    except (ValueError, TypeError):
        return None


def load_state():
    with statefile.locked(AUDIT_STATE):
        st = statefile.load_json(AUDIT_STATE, {})
    if not isinstance(st, dict):
        st = {}
    if st.get("version", 1) != 1:
        raise ValueError("不支持的审计状态版本，请保留原始文件")
    st.setdefault("version", 1)
    st.setdefault("last_full_audit_at", "")
    st.setdefault("last_run_at", "")
    st.setdefault("last_mode", "")
    st.setdefault("last_scan", {})
    st.setdefault("known_apps", [])
    st.setdefault("history", [])
    return st


def save_state(st):
    with statefile.locked(AUDIT_STATE):
        st["history"] = (st.get("history") or [])[-HISTORY_KEEP:]
        statefile.save_json(AUDIT_STATE, st)


def _registry_corrupt():
    """statefile 会把损坏文件隔离成 *.corrupt-*；存在即说明历史数据损坏过。"""
    return bool(glob.glob(os.path.join(STATE_DIR, "*.corrupt-*")))


def _recent_cleanup(hours=CLEANUP_WINDOW_HOURS):
    """最近是否执行过清理（读服务审计日志）。读不到就按「未知」处理。"""
    if not os.path.exists(AUDIT_LOG):
        return False, "无审计日志"
    cutoff = time.time() - hours * 3600
    try:
        with open(AUDIT_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                if e.get("mode") not in ("rm", "trash") or not e.get("ok"):
                    continue
                ts = _parse_ts(e.get("ts"))
                if ts and ts >= cutoff:
                    return True, "最近 %d 小时内有清理记录（%s）" % (hours, e.get("ts"))
    except OSError as e:
        return False, "审计日志不可读：%s" % e
    return False, "最近 %d 小时无清理记录" % hours


def _single_pass(csvs, app_limit=400000):
    """一次遍历同时拿到：行数、总字节、目录直接大小、应用集合。

    不重复读清单：审计判据需要的四个量在同一遍里取完。
    """
    rows = total = 0
    direct = {}
    apps = set()
    truncated = False
    for p in csvs:
        if not os.path.exists(p):
            continue
        for path, sz in inventory.iter_rows(p):
            rows += 1
            total += sz
            d = inventory.parent_of(path)
            direct[d] = direct.get(d, 0) + sz
            if not truncated:
                name, _ev, _conf = inventory.app_of(path)
                if name:
                    apps.add(name)
                if rows >= app_limit:
                    truncated = True
    return rows, total, direct, apps, truncated


def _load_registry():
    if not os.path.exists(REG_FILE):
        return {}
    try:
        with open(REG_FILE, encoding="utf-8-sig") as f:
            reg = json.load(f)
    except (OSError, ValueError):
        return {}
    return reg if isinstance(reg, dict) else {}


def _registry_delta(direct, min_mb=100):
    """新增目录数量 + 大目录增长量（对比档案里的上一轮大小）。"""
    reg = _load_registry()
    dirs = reg.get("dirs") or {}
    tree = inventory.build_tree(direct) if direct else {}
    thresh = min_mb * 2 ** 20
    new_dirs = growth = 0
    for d, sz in tree.items():
        if sz < thresh:
            continue
        ent = dirs.get(d)
        if ent is None:
            new_dirs += 1
            continue
        delta = sz - (ent.get("size") or 0)
        if delta > 0:
            growth += delta
    return {
        "known_dirs": len(dirs),
        "unclassified": sum(1 for e in dirs.values() if not e.get("tier")),
        "deleted": sum(1 for e in dirs.values() if e.get("deleted")),
        "new_dirs": new_dirs,
        "big_growth_bytes": growth,
    }


def collect_signals(csvs, scan=None, min_mb=100):
    scan = scan or {}
    cov = scan.get("coverage") or {}
    inv = scan.get("file_inventory") or {}

    rows, total, direct, apps, apps_truncated = _single_pass(csvs)
    used_csv = [os.path.basename(p) for p in csvs if os.path.exists(p)]

    # 扫描记录与清单不一致必须处理：不能按「轻量复核」走
    recorded_rows = inv.get("rows")
    mismatch = None
    if isinstance(recorded_rows, int) and rows:
        mismatch = abs(rows - recorded_rows) / float(recorded_rows or 1)
    if mismatch is not None and mismatch > 0.05:
        cov_status = "suspect"
    else:
        cov_status = cov.get("status") or ("complete" if cov.get("complete") else "")

    st = load_state()
    last = st.get("last_scan") or {}
    prev_rows = last.get("rows") or 0
    prev_bytes = last.get("bytes") or 0
    change_rows = abs(rows - prev_rows) / prev_rows if prev_rows else 1.0
    change_bytes = abs(total - prev_bytes) / prev_bytes if prev_bytes else 1.0

    known = set(st.get("known_apps") or [])
    new_apps = sorted(apps - known)

    last_full = _parse_ts(st.get("last_full_audit_at"))
    days_since_full = (time.time() - last_full) / 86400 if last_full else None
    cleanup, cleanup_note = _recent_cleanup()
    reg = _registry_delta(direct, min_mb=min_mb)

    return {
        "rows": rows,
        "bytes": total,
        "csv": used_csv,
        "prev_rows": prev_rows,
        "prev_bytes": prev_bytes,
        "change_rate_rows": round(change_rows, 4),
        "change_rate_bytes": round(change_bytes, 4),
        "inventory_mismatch": None if mismatch is None else round(mismatch, 4),
        "apps": sorted(apps),
        "apps_truncated": apps_truncated,
        "new_apps": new_apps,
        "days_since_full_audit": None if days_since_full is None else round(days_since_full, 2),
        "recent_cleanup": cleanup,
        "recent_cleanup_note": cleanup_note,
        "last_coverage_complete": bool(cov.get("complete")) and not (mismatch or 0) > 0.05,
        "last_coverage_status": cov_status,
        "registry_corrupt": _registry_corrupt(),
        "registry": reg,
        "scan_id": scan.get("scan_id") or "",
    }


def decide(signals, force=None):
    """-> (mode, reasons)。force 永远优先：用户可以随时强制完整审计。"""
    if force in MODES:
        return force, ["用户强制：--force %s" % force]

    reasons = []
    if signals.get("registry_corrupt"):
        reasons.append("历史档案出现过损坏文件（*.corrupt-*），需要完整重建")
    if not signals.get("last_coverage_complete"):
        reasons.append("上一轮扫描覆盖不完整（%s），不能按轻量复核处理"
                       % (signals.get("last_coverage_status") or "未知"))
    mismatch = signals.get("inventory_mismatch")
    if mismatch is not None and mismatch > 0.05:
        reasons.append("扫描记录的文件数与清单不一致（差 %.1f%%），结果可疑"
                       % (mismatch * 100))
    days = signals.get("days_since_full_audit")
    if days is None:
        reasons.append("没有完整审计记录（首次运行或状态丢失）")
    elif days > FULL_AFTER_DAYS:
        reasons.append("距上次完整审计 %.1f 天（阈值 %d 天）" % (days, FULL_AFTER_DAYS))
    if signals.get("change_rate_rows", 1) >= FULL_MIN_CHANGE:
        reasons.append("文件数量变化率 %.1f%%（阈值 %.0f%%）"
                       % (signals["change_rate_rows"] * 100, FULL_MIN_CHANGE * 100))
    if len(signals.get("new_apps") or []) >= FULL_MIN_NEW_APPS:
        reasons.append("出现 %d 个新应用：%s"
                       % (len(signals["new_apps"]), "、".join(signals["new_apps"][:5])))
    reg = signals.get("registry") or {}
    total = signals.get("bytes") or 0
    if reg.get("new_dirs", 0) >= FULL_MIN_NEW_DIRS:
        reasons.append("新增大目录 %d 个（阈值 %d）" % (reg["new_dirs"], FULL_MIN_NEW_DIRS))
    if total and reg.get("big_growth_bytes", 0) >= FULL_MIN_GROWTH_RATIO * total:
        reasons.append("大目录累计增长 %.1f GB，占清单总量 %.1f%%"
                       % (reg["big_growth_bytes"] / 2 ** 30,
                          reg["big_growth_bytes"] * 100.0 / total))
    if reasons:
        return "full", reasons

    light_blockers = []
    if days is not None and days > LIGHT_MAX_DAYS:
        light_blockers.append("距上次完整审计 %.1f 天 > %d 天" % (days, LIGHT_MAX_DAYS))
    if signals.get("change_rate_rows", 1) > LIGHT_MAX_CHANGE:
        light_blockers.append("文件数量变化率 %.1f%% > %.0f%%"
                              % (signals["change_rate_rows"] * 100, LIGHT_MAX_CHANGE * 100))
    if signals.get("recent_cleanup"):
        light_blockers.append(signals.get("recent_cleanup_note") or "刚执行过清理，需要查复发")
    if signals.get("new_apps"):
        light_blockers.append("出现新应用：%s" % "、".join(signals["new_apps"][:5]))
    if reg.get("new_dirs", 0) > LIGHT_MAX_NEW_DIRS:
        light_blockers.append("新增大目录 %d 个 > %d" % (reg["new_dirs"], LIGHT_MAX_NEW_DIRS))
    if reg.get("unclassified", 0) > 20:
        light_blockers.append("未定性目录 %d 个，需要继续定性" % reg["unclassified"])
    if mismatch is not None and mismatch > 0:
        light_blockers.append("扫描记录与清单有差异（%.1f%%），需要复核"
                              % (mismatch * 100))
    if light_blockers:
        return "standard", light_blockers

    return "light", ["距上次完整审计 %.1f 天、清单变化 %.1f%%、无新应用、无新增大目录、无近期清理"
                     % (days or 0, signals.get("change_rate_rows", 0) * 100)]


def build_plan(csvs, scan=None, force=None):
    signals = collect_signals(csvs, scan)
    mode, reasons = decide(signals, force)
    return {
        "generated_at": _now(),
        "mode": mode,
        "reasons": reasons,
        "checks": MODES[mode]["checks"],
        "skips": MODES[mode]["skips"],
        "note": MODES[mode]["note"],
        "must_do": MUST_DO,
        "signals": signals,
    }


def commit(mode, scan=None, csvs=None, *, scope_key=None):
    """记录本轮审计已完成；full 才会刷新 last_full_audit_at。"""
    st = load_state()
    scan = scan or {}
    signals = collect_signals(csvs or [], scan) if csvs else None
    now = _now()
    if scope_key:
        st["scope_key"] = scope_key
    st["last_run_at"] = now
    st["last_mode"] = mode
    if mode == "full":
        st["last_full_audit_at"] = now
    if signals:
        st["last_scan"] = {"scan_id": signals.get("scan_id", ""), "rows": signals["rows"],
                           "bytes": signals["bytes"], "csv": signals.get("csv", []),
                           "coverage_complete": signals.get("last_coverage_complete")}
        if signals.get("apps"):
            st["known_apps"] = sorted(set(st.get("known_apps") or []) | set(signals["apps"]))
    st["history"] = (st.get("history") or []) + [{"at": now, "mode": mode}]
    save_state(st)
    return st


def main():
    ap = argparse.ArgumentParser(description="自适应历史审计（light / standard / full）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p = sub.add_parser("plan", help="根据本轮信号决定审计强度")
    p.add_argument("--csv", nargs="*", default=None)
    p.add_argument("--scan", required=True, help="本机 record 生成的 analysis.json")
    p.add_argument("--force", choices=sorted(MODES), default=None)
    p.add_argument("--out", default="")

    c = sub.add_parser("commit", help="记录本轮审计已完成")
    c.add_argument("--mode", choices=sorted(MODES), required=True)
    c.add_argument("--csv", nargs="*", default=None)
    c.add_argument("--scan", required=True, help="本机 record 生成的 analysis.json")

    args = ap.parse_args()

    def _load(path):
        if path and os.path.exists(path):
            with open(path, encoding="utf-8-sig") as f:
                return json.load(f)
        return {}

    import observations
    import sqlite3
    csvs = inventory.resolve_csvs(args.csv)
    try:
        key, _, _ = observations.archive_scope(args.scan, csvs)
        reg, audit_state = _load_registry(), load_state()
        if (reg.get("scope_key") not in (None, key) or (reg.get("dirs") and not reg.get("scope_key"))
                or audit_state.get("scope_key") not in (None, key)
                or (audit_state.get("history") and not audit_state.get("scope_key"))):
            ap.error("档案来源或范围不符，请使用独立的状态目录")
    except (ValueError, OSError, KeyError, TypeError, sqlite3.Error) as exc:
        ap.error(str(exc))
    if args.cmd == "plan":
        plan = build_plan(csvs, _load(args.scan), args.force)
        blob = json.dumps(plan, ensure_ascii=False, indent=1)
        if args.out:
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(blob)
            print("审计计划已写入 %s" % args.out, file=sys.stderr)
        else:
            print(blob)
        print("\n审计模式：%s —— %s" % (plan["mode"], plan["note"]), file=sys.stderr)
        for r in plan["reasons"]:
            print("  依据：%s" % r, file=sys.stderr)
        return 0

    st = commit(args.mode, _load(args.scan), csvs, scope_key=key)
    print("已记录审计：mode=%s last_full_audit_at=%s"
          % (st["last_mode"], st["last_full_audit_at"] or "（尚未完整审计）"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
