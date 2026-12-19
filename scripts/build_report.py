#!/usr/bin/env python3
"""Inject an analysis JSON into the HTML template -> a standalone report.

Usage:
    build_report.py <analysis.json> [output.html] [--scan scan.json] [--env env.json]
                    [--probe probe.json] [--inspection inspection.json] [--template v4|classic]

The analysis JSON is produced by Claude after interpreting scan.py output.
Schema (all sections optional except system):

{
  "generated_at": "2026-05-28 12:00:00",
  "scan_seconds": 42.1,
  "system": {os, build, arch, user, home, filesystem,
             disk_total, disk_used, disk_free, purgeable},
  "top5": [{rank, tier(green|yellow|red), size, type, name, path, note}],
  "green":  [{name, path, size_estimate, kill_processes:[], trash_paths:[...], commands:[{label,cmd}]}],
  "yellow": [{name, path, size, content_profile, why_manual, disposal, risk, trash_paths:[...]?, open_note?}],
  "red":    [{name, path, size, why_keep, indirect_release, auto_reclaim, app_paths:[...]?}],
  "denied": ["/path/one", ...],
  "summary": {overview, tier_stats:{green,yellow,red}, priority:[...], long_term:[...]}
}

0.4.0 起可选字段（缺失一律按 unknown 处理，不会被伪造）：
  每项：size_bytes / measured_at / source / confidence / is_estimate /
        exec_status / exec_confidence / permission_status / blocking_processes /
        needs_close_app / needs_reboot / recommended_action / result
  顶层：before_after（清理前后对比）、scan_id、scan_started_at、scan_finished_at

归一化（双维度 + 空间账本 + 时间基准）由 report_model.normalize() 完成，
静态报告与 server.py 服务版走同一条路径，保证两边口径一致。
"""
import argparse
import json
import os
import sys

import report_model
from report_util import json_for_script

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATES = {
    "v4": os.path.join(HERE, "..", "assets", "report_v4.html"),
    "classic": os.path.join(HERE, "..", "assets", "report_template.html"),
}


def add_options(parser):
    parser.add_argument("--template", choices=TEMPLATES, default="v4",
                        help="默认 v4，classic 使用原版报告")
    parser.add_argument("--inspection", help="本轮 inspector.py all 输出的 JSON")


def read_json(path):
    if not path:
        return None
    with open(path, encoding="utf-8-sig") as f:
        value = json.load(f)
    if not isinstance(value, dict):
        raise ValueError(f"{path} 应为 JSON 对象")
    return value


def attach_inspection(data, path, sources=None):
    """Import aggregate results only. Never follow paths supplied by a report."""
    if not path:
        return
    if data.get("redacted"):
        raise ValueError("脱敏副本不可补充明细，请选择本机原始报告")
    report = read_json(path)
    if report.get("command") != "all" or not isinstance(report.get("result"), dict):
        raise ValueError("--inspection 需要 inspector.py all 的输出")
    if report.get("scan_id") and report["scan_id"] != data.get("scan_id"):
        raise ValueError("inspection.scan_id 与本轮不符")
    inputs = report.get("inputs") or {}
    identities = inputs.get("csv_identity") if isinstance(inputs, dict) else None
    if sources and identities:
        def signature(rows):
            return sorted((r["size_bytes"], r["mtime"]) for r in rows)

        if not isinstance(identities, list) or not all(
                isinstance(r, dict) and "size_bytes" in r and "mtime" in r for r in identities):
            raise ValueError("inspection.inputs.csv_identity 无效")
        if all("size_bytes" in r and "mtime" in r for r in sources):
            if signature(identities) != signature(sources):
                raise ValueError("清单分析与本轮 CSV 大小或修改时间不符")
    data["inspection"] = report["result"]
    data["inspection_time"] = report.get("generated_at", "")
    data["inspection_warnings"] = report.get("warnings") or []


def prepare_data(data, scan_path="", env_path="", probe_path="", inspection_path=""):
    scan = read_json(scan_path) or {}
    probe = read_json(probe_path)
    data, warnings = report_model.normalize(data, scan or None, read_json(env_path), probe)
    attach_inspection(data, inspection_path, (scan.get("file_inventory") or {}).get("csv"))
    for warning in warnings:
        print(f"归一化警告: {warning}", file=sys.stderr)
    if warnings:
        data["notices"] = list(dict.fromkeys(data.get("notices", []) + warnings))
    return data


def static_html(data, template="v4", *, service=False):
    with open(TEMPLATES[template], encoding="utf-8") as f:
        page = f.read()
    if service and template == "v4":
        page = page.replace('id="load"', 'id="load" data-classic="/classic"', 1)
    blob = json_for_script(data)
    if template == "v4":
        blob = blob.replace("<", r"\u003c")
    return page.replace("__DELETE_CONFIG__", "null").replace("__REPORT_DATA__", blob, 1)


def main():
    ap = argparse.ArgumentParser(description="生成静态存储分析报告")
    ap.add_argument("src", help="analysis JSON")
    ap.add_argument("out", nargs="?", default=os.path.expanduser("~/Desktop/storage-report.html"))
    ap.add_argument("--diff", default=None, help="registry.py diff 写出的 last_diff.json")
    ap.add_argument("--registry", default=None, help="state/registry.json")
    ap.add_argument("--no-history", action="store_true", help="不标注新增/复发与活跃度")
    ap.add_argument("--scan", default="", help="扫描 JSON（源设备、磁盘、覆盖范围与时间）")
    ap.add_argument("--env", default="", help="environment.py 的 JSON")
    ap.add_argument("--probe", default="", help="probe.py 的 JSON（执行状态探测）")
    add_options(ap)
    args = ap.parse_args()

    try:
        data = read_json(args.src)
    except (ValueError, OSError) as exc:
        ap.error(str(exc))
    try:
        data = prepare_data(data, args.scan, args.env, args.probe, args.inspection)
        if not args.no_history and (args.registry or args.diff) and not data.get("redacted"):
            import history
            try:
                matched = history.annotate(data, reg_path=args.registry, diff_path=args.diff)
            except Exception:
                matched = None
            if not matched:
                data.setdefault("notices", []).append("未匹配本轮来源，已跳过档案标注")
        html = static_html(data, args.template)
    except (ValueError, OSError, TypeError) as exc:
        ap.error(str(exc))
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"报告已生成: {args.out}")


if __name__ == "__main__":
    main()
