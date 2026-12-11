#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""verify.py —— 清理前后测量与验证（storage-analyzer 0.4.0）

「实际释放了多少」不能靠估算，必须用清理前后的文件系统测量说话。

两步用法（清理前跑 snapshot，清理后跑 compare）：

    python scripts/verify.py snapshot --paths "C:\\a" "C:\\b" --drive C: --out before.json
    ...在这里执行清理（act.py / server.py）...
    python scripts/verify.py compare  --before before.json --out before_after.json

compare 的输出直接就是报告模板的 `before_after` 字段（report_model 会校验
verification_status，未验证就不允许出现 actual_released_bytes）。

规则：
- 只测量、只读，不删除任何东西。
- 目录大小用 os.scandir 递归，**不跟随** junction / 符号链接（避免把链接目标算进来）。
- 任一测量失败：verification_status=failed，宁可不给数字，也不给假数字。
- 清理后反而变大：计入 regenerated_paths（系统自动回收或重新生成），不冲抵释放量。
"""
import argparse
import json
import os
import shutil
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import safety  # noqa: E402

FILE_ATTRIBUTE_REPARSE_POINT = 0x400
FILE_ATTRIBUTE_SPARSE_FILE = 0x200
FILE_ATTRIBUTE_COMPRESSED = 0x800
MAX_ERRORS = 20


def _allocated_bytes(path, st):
    """磁盘实际占用（近似）。逻辑大小会把稀疏/压缩文件算大，这里单独给一份。

    POSIX 用 st_blocks；Windows 只对压缩/稀疏文件调 GetCompressedFileSizeW，
    普通文件直接按 st_size（未计簇对齐，宁可标成近似也不逐文件调 API 拖慢复扫）。
    """
    try:
        if os.name == "nt":
            attrs = getattr(st, "st_file_attributes", 0)
            if attrs & (FILE_ATTRIBUTE_COMPRESSED | FILE_ATTRIBUTE_SPARSE_FILE):
                import ctypes
                hi = ctypes.c_ulong(0)
                fn = ctypes.windll.kernel32.GetCompressedFileSizeW
                fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(ctypes.c_ulong)]
                fn.restype = ctypes.c_ulong
                low = fn(str(path), ctypes.byref(hi))
                if low != 0xFFFFFFFF:
                    return (int(hi.value) << 32) + int(low)
            return int(st.st_size)
        blocks = getattr(st, "st_blocks", None)
        if blocks is not None:
            return int(blocks) * 512
    except Exception:
        pass
    return int(st.st_size)


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _is_link(st):
    """符号链接 / Windows reparse point。POSIX 上没有 st_file_attributes，
    只判 reparse 会把符号链接当普通文件（isdir 又会跟随），必须看 st_mode。"""
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def measure_path(path, errors=None):
    """-> {exists, bytes, allocated_bytes, files, links, error}。不跟随链接，不抛异常。"""
    errors = errors if errors is not None else []
    info = {"path": path, "exists": os.path.lexists(path), "bytes": 0,
            "allocated_bytes": 0, "files": 0, "links": 0, "error": ""}
    if not info["exists"]:
        info["error"] = "路径不存在"
        return info
    try:
        st = os.lstat(path)
    except OSError as e:
        info["error"] = str(e)
        return info
    if _is_link(st):
        # 链接本身：只计链接，不计目标
        info["links"] = 1
        return info
    if not os.path.isdir(path):
        info["bytes"] = st.st_size
        info["allocated_bytes"] = _allocated_bytes(path, st)
        info["files"] = 1
        return info

    stack = [path]
    while stack:
        cur = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    try:
                        est = e.stat(follow_symlinks=False)
                    except OSError as e2:
                        if len(errors) < MAX_ERRORS:
                            errors.append({"path": e.path, "error": str(e2)})
                        continue
                    if _is_link(est):
                        info["links"] += 1
                        continue
                    if e.is_dir(follow_symlinks=False):
                        stack.append(e.path)
                    else:
                        info["bytes"] += est.st_size
                        info["allocated_bytes"] += _allocated_bytes(e.path, est)
                        info["files"] += 1
        except OSError as e:
            if len(errors) < MAX_ERRORS:
                errors.append({"path": cur, "error": str(e)})
            info["error"] = info["error"] or str(e)
    return info


def disk_usage(drive):
    try:
        t, u, f = shutil.disk_usage(drive)
    except OSError as e:
        return {"drive": drive, "error": str(e)}
    return {"drive": drive, "total_bytes": t, "used_bytes": u, "free_bytes": f,
            "measured_at": _now()}


def snapshot(paths, drive=""):
    errors = []
    items = [measure_path(p, errors) for p in paths or []]
    payload = {
        "taken_at": _now(),
        "drive": drive,
        "disk": disk_usage(drive) if drive else {},
        "items": items,
        "total_bytes": sum(i["bytes"] for i in items),
        "total_allocated_bytes": sum(i.get("allocated_bytes", 0) for i in items),
        "errors": errors,
        "note": "清理前测量：目录大小按文件系统实测（不跟随链接）；"
                "磁盘可用空间用于交叉核对",
    }
    return payload


def compare(before, paths=None):
    """重新测量 -> before_after（报告模板直接可用）。"""
    before = before or {}
    b_items = {i["path"]: i for i in before.get("items") or [] if i.get("path")}
    targets = list(paths or b_items.keys())

    errors = []
    rows, failed, remaining, regenerated = [], [], [], []
    released = 0
    alloc_released = 0
    has_alloc = any("allocated_bytes" in i for i in before.get("items") or [])
    ok_all = True
    for p in targets:
        b = b_items.get(p) or {"bytes": 0, "exists": True}
        a = measure_path(p, errors)
        if a["error"] and a["exists"]:
            ok_all = False
            failed.append(p)
        if a["exists"]:
            if b.get("exists", True) and not b.get("error"):
                # 仍然存在：可能是还有残留，也可能是系统已重建
                if a["bytes"] > 0:
                    remaining.append(p)
            else:
                remaining.append(p)
        delta = int(b.get("bytes") or 0) - int(a["bytes"] or 0)
        if delta > 0:
            released += delta
        elif delta < 0:
            regenerated.append(p)
        alloc_delta = int(b.get("allocated_bytes") or 0) - int(a.get("allocated_bytes") or 0)
        if has_alloc and alloc_delta > 0:
            alloc_released += alloc_delta
        rows.append({"path": p, "before_bytes": int(b.get("bytes") or 0),
                     "after_bytes": a["bytes"], "delta_bytes": delta,
                     "before_allocated_bytes": int(b.get("allocated_bytes") or 0),
                     "after_allocated_bytes": int(a.get("allocated_bytes") or 0),
                     "allocated_delta_bytes": alloc_delta,
                     "existed_before": bool(b.get("exists", True)),
                     "exists_after": a["exists"]})

    disk_before = before.get("disk") or {}
    disk_after = disk_usage(disk_before.get("drive")) if disk_before.get("drive") else {}
    free_gain = None
    if disk_before.get("free_bytes") is not None and disk_after.get("free_bytes"):
        free_gain = int(disk_after["free_bytes"]) - int(disk_before["free_bytes"])

    status = "verified_by_rescan" if (ok_all and not errors) else "failed"
    payload = {
        "verification_status": status,
        "executed_at": "",                      # 由调用方（清理记录）填写
        "rescan_at": _now(),
        "measured_before_at": before.get("taken_at", ""),
        "actual_released_bytes": released,
        "actual_released_allocated_bytes": alloc_released if has_alloc else None,
        "dir_delta_bytes": released,
        "disk_free_delta_bytes": free_gain,
        "disk_used_before": _fmt(disk_before.get("used_bytes")),
        "disk_used_after": _fmt(disk_after.get("used_bytes")),
        "items": rows,
        "failed_paths": failed,
        "remaining_paths": remaining,
        "regenerated_paths": regenerated,
        "measure_errors": errors,
        "note": "actual_released_bytes 是同一批路径清理前后的大小差（文件系统实测），"
                "不含系统自动回收；actual_released_allocated_bytes 是按磁盘占用的差值"
                "（POSIX 取 st_blocks，Windows 对压缩/稀疏文件取 GetCompressedFileSize），"
                "硬链接或稀疏文件较多时它更接近真实释放；disk_free_delta_bytes 是磁盘"
                "可用空间的变化，会受其它进程同时写入影响，仅作交叉核对",
    }
    if not ok_all:
        payload["note"] += "；存在测量失败，验证状态记为 failed"
    return payload


def _fmt(n):
    if n is None:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return ""


def main():
    ap = argparse.ArgumentParser(description="清理前后测量与验证（只读）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="清理前测量")
    s.add_argument("--paths", nargs="+", required=True)
    s.add_argument("--drive", default="", help="用于交叉核对的盘符，如 C:")
    s.add_argument("--out", default="")

    c = sub.add_parser("compare", help="清理后复测并生成 before_after")
    c.add_argument("--before", required=True)
    c.add_argument("--paths", nargs="*", default=None, help="只核对这些路径（默认全部）")
    c.add_argument("--out", default="")

    args = ap.parse_args()
    if args.cmd == "snapshot":
        payload = snapshot(args.paths, args.drive)
    else:
        if not os.path.exists(args.before):
            print("找不到清理前测量文件：%s" % args.before, file=sys.stderr)
            return 2
        with open(args.before, encoding="utf-8-sig") as f:
            payload = compare(json.load(f), args.paths)

    blob = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("已写出 %s" % args.out, file=sys.stderr)
    else:
        print(blob)
    if args.cmd == "compare":
        print("验证状态：%s | 实测释放：%s | 磁盘可用变化：%s"
              % (payload["verification_status"], _fmt(payload["actual_released_bytes"]),
                 _fmt(payload["disk_free_delta_bytes"])), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
