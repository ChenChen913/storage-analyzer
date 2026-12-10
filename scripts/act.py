#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""act.py —— 命令行统一执行入口（storage-analyzer 0.4.0）

Agent 需要在命令行里动手时，只能走这个脚本：它与网页服务共用
`server.execute_action()`，因此白名单、允许根、高危路径保护、审计日志完全一致。

能力边界（有意为之）：
- 只支持 `trash`（L1 移回收站/废纸篓）与 `open`（在文件管理器打开）。
- **不支持永久删除**。L2 永久删除只能在报告网页上由用户逐路径授权后执行，
  命令行不提供任何绕过授权的路径。
- 路径必须来自报告的 `trash_paths` 白名单，且不在高危保护范围内。

用法：
    python scripts/act.py --report "%TEMP%\\storage_analysis.json" \
        --mode trash --paths "C:\\path\\a" "C:\\path\\b" --yes
    python scripts/act.py --report "%TEMP%\\storage_analysis.json" --mode open --paths "C:\\path"

退出码：0 全部成功；1 有失败或被拒绝；2 参数错误。
"""
import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import server  # noqa: E402  统一实现：白名单 / 根 / 安全 / 审计


def build_parser():
    ap = argparse.ArgumentParser(description="命令行统一执行入口（仅移回收站/打开目录）")
    ap.add_argument("--report", required=True, help="analysis JSON（白名单来源）")
    ap.add_argument("--mode", required=True, choices=("trash", "open", "rm"),
                    help="trash=移回收站；open=打开目录；rm 会被拒绝（仅网页授权可用）")
    ap.add_argument("--paths", nargs="+", required=True, help="要处理的绝对路径")
    ap.add_argument("--allow-root", action="append", default=[], metavar="PATH",
                    help="额外允许的根目录，可重复（与 server.py 同义）")
    ap.add_argument("--yes", action="store_true",
                    help="非交互：不再逐条确认（仍会打印全部路径与结果）")
    return ap


def main():
    args = build_parser().parse_args()
    if args.mode == "rm":
        print("拒绝执行：命令行不提供永久删除。"
              "L2 永久删除只能在报告网页上由用户逐路径授权后执行。", file=sys.stderr)
        return 1
    if not os.path.isfile(args.report):
        print("报告不存在：%s" % args.report, file=sys.stderr)
        return 2

    server.DATA, server.TPL, server.RM_ALLOW, server.TRASH_ALLOW, server.OPEN_ALLOW = \
        server.load(args.report)
    server.ALLOW_RM = False      # 命令行永不开放 L2
    server.READ_ONLY = False
    server.GRANTS = None

    roots = [server.HOME]
    if sys.platform.startswith("win"):
        roots.append(os.environ.get("ProgramFiles", r"C:\Program Files"))
        roots.append(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    else:
        roots.append("/Applications")
    for p in args.allow_root:
        rp = os.path.realpath(os.path.expanduser(p))
        if not os.path.isdir(rp):
            print("警告：--allow-root 不是有效目录，已忽略：%s" % p, file=sys.stderr)
            continue
        roots.append(rp)
    server.ROOTS = list(dict.fromkeys(roots))

    print("即将执行：%s，共 %d 个路径" % (args.mode, len(args.paths)))
    for p in args.paths:
        print("  " + p)
    if not args.yes:
        ans = input("确认执行？输入 y 继续：").strip().lower()
        if ans != "y":
            print("已取消。")
            return 1

    code, payload = server.execute_action(args.mode, args.paths)
    print(json.dumps(payload, ensure_ascii=False, indent=1))
    return 0 if (code == 200 and payload.get("ok")) else 1


if __name__ == "__main__":
    sys.exit(main())
