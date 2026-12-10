#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Read-only directory drilldown helper for storage-analyzer.

两种数据访问模式（不能混用）：

- **Live Probe**（默认）：读真实文件系统，递归统计子目录大小。慢，但是「现在」的。
- **Inventory**（`--csv`）：只读已有扫描清单，不碰文件系统。快、可复现，
  但数据是导出那一刻的。

Usage:
    python drilldown.py <path> [--min-mb 50] [--depth 1] [--limit 30]
    python drilldown.py <path> --csv %TEMP%\\scan_C.csv [%TEMP%\\scan_D.csv] [--depth 2]

Output: JSON {path, mode, data_captured_at, total_visible_kb, total_visible_h,
              item_count, children:[{name, path, size_kb, size_h, is_dir, is_link}],
              truncated, omitted_count, caveats}
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import inventory  # noqa: E402

FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def human(kb):
    n = float(kb) * 1024
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit not in ("B", "KB") else f"{int(n)} {unit}"
        n /= 1024


def is_reparse(path):
    """junction / 符号链接 / 其他 reparse point。

    Windows 上 junction 对 is_symlink() 返回 False，只用它会跟随链接递归，
    pnpm store 这类目录会虚增（实测幻增 61GB）。"""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    attrs = getattr(st, "st_file_attributes", 0)
    return bool(attrs & FILE_ATTRIBUTE_REPARSE_POINT) or os.path.islink(path)


def dir_size_bytes(path):
    """递归大小：跳过 reparse point 与无权限项。"""
    total = 0
    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        elif e.is_file(follow_symlinks=False):
                            total += st.st_size
                    except (PermissionError, OSError):
                        continue
        except (PermissionError, OSError):
            pass
    return total


def _emit(path, mode, children, min_kb, limit, caveats, captured_at="", total_kb=None):
    results = [c for c in children if c["size_kb"] >= min_kb]
    results.sort(key=lambda r: r["size_kb"], reverse=True)
    if total_kb is None:
        total_kb = sum(r["size_kb"] for r in results)
    output = {
        "path": path,
        "mode": mode,
        "data_captured_at": captured_at,
        "total_visible_kb": total_kb,
        "total_visible_h": human(total_kb),
        "item_count": len(results),
        "children": results[:limit],
    }
    if len(results) > limit:
        output["truncated"] = True
        output["omitted_count"] = len(results) - limit
    if caveats:
        output["caveats"] = caveats
    print(json.dumps(output, ensure_ascii=False, indent=2))


def drilldown_live(path, min_kb=51200, limit=30, depth=1):
    if not os.path.isdir(path):
        print(json.dumps({"error": "not_a_directory", "path": path}, ensure_ascii=False))
        return
    try:
        entries = sorted(os.listdir(path))
    except PermissionError:
        print(json.dumps({"error": "permission_denied", "path": path}, ensure_ascii=False))
        return

    children = []
    caveats = []
    for name in entries:
        if name in (".", ".."):
            continue
        child = os.path.join(path, name)
        if is_reparse(child):
            children.append({"name": name, "path": child, "size_kb": 0,
                             "size_h": human(0), "is_dir": True, "is_link": True})
            caveats.append("%s 是链接（junction/符号链接），未跟随统计" % name)
            continue
        try:
            if os.path.isfile(child):
                kb = os.path.getsize(child) // 1024
                is_dir = False
            elif os.path.isdir(child):
                kb = dir_size_bytes(child) // 1024 if depth >= 1 else 0
                is_dir = True
            else:
                continue
        except (PermissionError, OSError):
            continue
        children.append({"name": name, "path": child, "size_kb": kb,
                         "size_h": human(kb), "is_dir": is_dir, "is_link": False})
    if depth > 1:
        caveats.append("Live 模式只统计每个子项的完整子树；--depth>1 请用 --csv 走清单模式")
    _emit(path, "live", children, min_kb, limit, caveats,
          captured_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def drilldown_csv(path, csvs, min_kb=51200, limit=30, depth=1):
    """清单模式下钻：不碰文件系统，只读 CSV。

    文件直接挂在 path 下的逐个列出；子目录按 depth 层聚合（每行大小计入其所有
    ≤depth 的祖先键），因此一次遍历即可得到多层下钻结果。
    """
    base = path.rstrip("\\/")
    sep = inventory.sep_of(base)
    low_base = base.lower() + sep.lower()
    files = {}
    dirs = {}
    used = 0
    newest = ""
    for csv_path in csvs:
        if not os.path.exists(csv_path):
            print("CSV 不存在，跳过: %s" % csv_path, file=sys.stderr)
            continue
        used += 1
        ident = inventory.csv_identity(csv_path)
        if ident and ident["mtime"] > newest:
            newest = ident["mtime"]
        for p, sz in inventory.iter_rows(csv_path):
            if not p.lower().startswith(low_base):
                continue
            rest = p[len(base) + 1:]
            parts = [x for x in rest.split(sep) if x]
            if not parts:
                continue
            if len(parts) == 1:
                files[parts[0]] = files.get(parts[0], 0) + sz
            else:
                for k in range(1, min(depth, len(parts) - 1) + 1):
                    key = sep.join(parts[:k])
                    dirs[key] = dirs.get(key, 0) + sz
    if not used:
        print(json.dumps({"error": "no_csv", "path": path, "csv": list(csvs)},
                         ensure_ascii=False))
        return
    children = []
    for name, b in files.items():
        children.append({"name": name, "path": base + sep + name,
                         "size_kb": b // 1024, "size_h": human(b // 1024),
                         "is_dir": False, "is_link": False})
    for key, b in dirs.items():
        children.append({"name": key, "path": base + sep + key,
                         "size_kb": b // 1024, "size_h": human(b // 1024),
                         "is_dir": True, "is_link": False})
    # depth>1 时 children 同时含一级与更深层条目，直接求和会重复计数；
    # 总量只按一级条目（目录键不含分隔符 + 直接文件）计算。
    level1_kb = sum(b // 1024 for k, b in dirs.items() if sep not in k) \
        + sum(b // 1024 for b in files.values())
    caveats = ["清单模式：数据是导出时刻的状态，未做实时校验"]
    _emit(path, "inventory", children, min_kb, limit, caveats, captured_at=newest,
          total_kb=level1_kb)


def parse_args():
    args = {"min_kb": 51200, "limit": 30, "depth": 1, "csv": []}
    i = 1
    while i < len(sys.argv):
        a = sys.argv[i]
        if a == "--min-mb" and i + 1 < len(sys.argv):
            args["min_kb"] = int(sys.argv[i + 1]) * 1024
            i += 2
        elif a == "--limit" and i + 1 < len(sys.argv):
            args["limit"] = int(sys.argv[i + 1])
            i += 2
        elif a == "--depth" and i + 1 < len(sys.argv):
            args["depth"] = max(1, int(sys.argv[i + 1]))
            i += 2
        elif a == "--csv":
            i += 1
            while i < len(sys.argv) and not sys.argv[i].startswith("--"):
                args["csv"].append(sys.argv[i])
                i += 1
        else:
            if "path" not in args:
                args["path"] = a
            i += 1
    return args


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    a = parse_args()
    path = a.get("path", "")
    if a["csv"]:
        drilldown_csv(path, a["csv"], min_kb=a["min_kb"], limit=a["limit"], depth=a["depth"])
    else:
        drilldown_live(path, min_kb=a["min_kb"], limit=a["limit"], depth=a["depth"])
