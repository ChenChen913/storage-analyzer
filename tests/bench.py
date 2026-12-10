#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""bench.py —— 性能基准（storage-analyzer 0.4.0）

构造 10 万 / 100 万 / 300 万行的文件清单，实测：
CSV 读取、目录树构建、多维聚合、目录下钻、内存峰值。

用法：
    python tests/bench.py [--rows 100000,1000000,3000000] [--keep]

输出 Markdown 表格，可直接粘进 CHANGELOG / 交付说明。
基准用的是合成清单（路径结构接近真实 Windows 用户目录），不是全盘扫描结果，
所以只看规模趋势，不代表真实磁盘 I/O 时间。
"""
import argparse
import os
import random
import shutil
import sys
import tempfile
import time
import tracemalloc

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import inspector  # noqa: E402
import inventory  # noqa: E402
import report_model  # noqa: E402

APPS = ["Google\\Chrome\\User Data\\Default", "Microsoft\\Edge\\User Data\\Default",
        "Mozilla\\Firefox\\Profiles\\abcd", "Tencent\\xwechat", "Code\\Cache",
        "npm-cache", "pip\\Cache", "Docker\\wsl", "JetBrains\\IdeaIC2024",
        "Microsoft VS Code\\Cache"]
SUBS = ["Cache", "Code Cache\\js", "GPUCache", "logs", "IndexedDB\\db",
        "Local Storage\\leveldb", "Crashpad\\reports", "Temp\\sub", "data", "media"]
EXTS = [".tmp", ".log", ".db", ".js", ".bin", ".dat", ".png", ".json", ".dll", ".txt"]


def gen_csv(path, rows, seed=7):
    """合成清单：先造少量「重目录」，再灌文件，保证目录树有层次。"""
    rnd = random.Random(seed)
    dirs = []
    for app in APPS:
        for sub in SUBS:
            for k in range(3):
                dirs.append("C:\\Users\\me\\AppData\\Local\\%s\\%s\\p%d" % (app, sub, k))
    docs = ["C:\\Users\\me\\Documents\\proj%d\\src" % i for i in range(20)]
    dirs.extend(docs)
    dirs.extend(["C:\\Program Files\\App%d\\bin" % i for i in range(15)])
    written = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        buf = []
        while written < rows:
            d = dirs[rnd.randrange(len(dirs))]
            name = "f%08d%s" % (written, EXTS[rnd.randrange(len(EXTS))])
            size = rnd.randrange(1, 200 * 1024)
            buf.append('"%s\\%s",%d\n' % (d, name, size))
            written += 1
            if len(buf) >= 10000:
                f.write("".join(buf))
                buf = []
        if buf:
            f.write("".join(buf))
    return os.path.getsize(path)


def timed(fn, *a, **kw):
    t0 = time.perf_counter()
    out = fn(*a, **kw)
    return (time.perf_counter() - t0), out


def bench_one(rows, keep=False, timeout=600):
    tmp = tempfile.mkdtemp(prefix="sa_bench_")
    csv = os.path.join(tmp, "scan_C.csv")
    gen_s, gen_b = timed(gen_csv, csv, rows)
    res = {"rows": rows, "csv_mb": round(gen_b / 2 ** 20, 1),
           "gen_s": round(gen_s, 2)}

    # 1) CSV 读取
    def read_all():
        n = 0
        for _ in inventory.iter_rows(csv):
            n += 1
        return n
    t, n = timed(read_all)
    res["read_s"] = round(t, 2)
    res["read_rows"] = n
    res["read_rows_per_s"] = int(rows / t) if t else 0

    # 2) 目录树构建（tracemalloc 测峰值）
    tracemalloc.start()
    t, (direct, used) = timed(inventory.load_direct, [csv])
    res["direct_dirs"] = len(direct)
    t2, tree = timed(inventory.build_tree, direct)
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    res["tree_s"] = round(t + t2, 2)
    res["tree_dirs"] = len(tree)
    res["tree_peak_mb"] = round(peak / 2 ** 20, 1)

    # 3) 多维聚合（inspect all：类型/大文件/用户数据/缓存 + 应用画像，单次遍历）
    b = inspector.Budget(timeout=timeout)
    t, agg = timed(inspector.cmd_all, [csv], b, 25, 100.0, 50, False)
    res["agg_s"] = round(t, 2)
    res["agg_types"] = len(agg["types"]["types"])
    res["agg_apps"] = len(agg["apps"]["apps"])
    res["agg_rows"] = b.stats()["rows"]

    # 4) 目录下钻（构建子目录索引 + 两层下钻）
    t, idx = timed(inventory.children_index, tree)
    base = "C:\\Users\\me\\AppData\\Local"
    t2, kids = timed(inspector._descendants, tree, idx, base, 3, 0, 100)
    res["drill_s"] = round(t + t2, 2)
    res["drill_children"] = len(kids)

    # 5) 报告归一化（含空间账本）
    analysis = {"generated_at": "2026-12-10 12:00:00",
                "system": {"os": "Windows 11", "disk_total": "1 TB", "disk_used": "800 GB"},
                "green": [{"name": "样例 %d" % i, "path": c,
                           "size_bytes": sz, "is_estimate": False}
                          for i, (c, sz) in enumerate(sorted(direct.items(),
                                                             key=lambda x: -x[1])[:200])],
                "yellow": [], "red": [], "top5": [], "denied": [], "summary": {}}
    t, _ = timed(report_model.normalize, analysis)
    res["normalize_s"] = round(t, 3)

    if not keep:
        shutil.rmtree(tmp, ignore_errors=True)
    else:
        print("保留清单：%s" % csv, file=sys.stderr)
    return res


def main():
    ap = argparse.ArgumentParser(description="性能基准")
    ap.add_argument("--rows", default="100000,1000000,3000000")
    ap.add_argument("--keep", action="store_true", help="保留生成的 CSV")
    ap.add_argument("--out", default="")
    args = ap.parse_args()
    sizes = [int(x) for x in args.rows.split(",") if x.strip()]

    print("| 清单行数 | CSV | 读取 s | 行/s | 树构建 s | 目录数 | 树峰值内存 | "
          "多维聚合 s | 下钻 s | 归一化 s |")
    print("|---|---|---|---|---|---|---|---|---|---|")
    lines = []
    for n in sizes:
        r = bench_one(n, keep=args.keep)
        line = ("| {rows:,} | {csv_mb} MB | {read_s} | {read_rows_per_s:,} | {tree_s} | "
                "{tree_dirs:,} | {tree_peak_mb} MB | {agg_s} | {drill_s} | "
                "{normalize_s} |").format(**r)
        print(line, flush=True)
        lines.append(line)

    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write("| 清单行数 | CSV | 读取 s | 行/s | 树构建 s | 目录数 | 树峰值内存 | "
                    "多维聚合 s | 下钻 s | 归一化 s |\n")
            f.write("|---|---|---|---|---|---|---|---|---|---|\n")
            f.write("\n".join(lines) + "\n")
        print("基准结果已写入 %s" % args.out, file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
