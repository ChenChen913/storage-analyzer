#!/usr/bin/env python3
"""Inject an analysis JSON into the HTML template -> a standalone report.

Usage:
    build_report.py <analysis.json> [output.html] [--scan scan.json] [--env env.json]
                    [--probe probe.json]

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

import history
import report_model
from report_util import json_for_script

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = os.path.join(HERE, "..", "assets", "report_template.html")


def static_html(data):
    with open(TEMPLATE, "r", encoding="utf-8") as f:
        template = f.read()
    return template.replace("__DELETE_CONFIG__", "null").replace(
        "__REPORT_DATA__", json_for_script(data))


def main():
    ap = argparse.ArgumentParser(description="生成静态存储分析报告")
    ap.add_argument("src", help="analysis JSON")
    ap.add_argument("out", nargs="?", default=os.path.expanduser("~/Desktop/storage-report.html"))
    ap.add_argument("--diff", default=None, help="registry.py diff 写出的 last_diff.json")
    ap.add_argument("--registry", default=None, help="state/registry.json")
    ap.add_argument("--no-history", action="store_true", help="不标注新增/复发与活跃度")
    ap.add_argument("--scan", default="", help="scan.py 的 JSON（取 scan_id 与起止时间）")
    ap.add_argument("--env", default="", help="environment.py 的 JSON")
    ap.add_argument("--probe", default="", help="probe.py 的 JSON（执行状态探测）")
    args = ap.parse_args()

    with open(args.src, "r", encoding="utf-8") as f:
        data = json.load(f)
    if not args.no_history:
        try:
            stats = history.annotate(data, reg_path=args.registry, diff_path=args.diff)
            print(f"增量标注: 新发现 {stats['new']} | 删后复发 {stats['resurrected']} "
                  f"| 活跃度 {stats['activity']} | 档案命中 {stats['known']}")
        except Exception as e:
            print(f"增量标注跳过: {e}", file=sys.stderr)
    try:
        data, warnings = report_model.normalize(
            data, report_model._load(args.scan), report_model._load(args.env),
            report_model._load(args.probe))
        for w in warnings:
            print(f"归一化警告: {w}", file=sys.stderr)
    except Exception as e:
        print(f"归一化失败（报告将缺少空间账本与时间基准）: {e}", file=sys.stderr)
    html = static_html(data)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"报告已生成: {args.out}")


if __name__ == "__main__":
    main()
