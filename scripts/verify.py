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
from pathlib import Path
import shutil
import stat
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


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
    info = {"path": path, "exists": True, "bytes": 0,
            "allocated_bytes": 0, "files": 0, "links": 0, "error": ""}
    try:
        st = os.lstat(os.path.normpath(path))
    except FileNotFoundError:
        info.update(exists=False, error="路径不存在")
        return info
    except (OSError, ValueError) as e:
        info["error"] = str(e)
        return info
    info["object_id"] = str(st.st_ino)
    if _is_link(st):
        # 链接本身：只计链接，不计目标
        info["links"] = 1
        return info
    if not stat.S_ISDIR(st.st_mode):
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
    except (OSError, ValueError) as e:
        return {"drive": drive, "error": str(e)}
    return {"drive": drive, "total_bytes": t, "used_bytes": u, "free_bytes": f,
            "measured_at": _now()}


def _key(path):
    # Lexical only. Do not follow links to compute coverage.
    return Path(os.path.abspath(path))


def _roots(keys):
    keys = set(keys)
    return {key for key in keys if keys.isdisjoint(key.parents)}


def snapshot(paths, drive="", *, scan_id="", scope_key="", event_id=""):
    errors, items = [], {}
    for path in paths or []:
        key = _key(path)
        if key not in items:
            items[key] = measure_path(os.fspath(path), errors)
    roots = _roots(items)
    for key, row in items.items():
        row["counted"] = key in roots
    return {
        "scan_id": scan_id, "scope_key": scope_key, "event_id": event_id,
        "taken_us": time.time_ns() // 1000, "taken_at": _now(), "drive": drive,
        "disk": disk_usage(drive) if drive else {},
        "items": list(items.values()),
        "total_bytes": sum(items[k]["bytes"] for k in roots),
        "total_allocated_bytes": sum(items[k]["allocated_bytes"] for k in roots),
        "errors": errors,
        "note": "仅合计独立路径，已覆盖的子项保留明细。链接不跟随。",
    }


def _size(value):
    return type(value) is int and value >= 0


def _baseline(items):
    result = {}
    for item in items:
        path = item.get("path") if isinstance(item, dict) else None
        if not isinstance(path, str) or not path or "\x00" in path:
            raise ValueError("快照缺少有效路径")
        key = _key(path)
        previous = result.get(key)
        if previous and any(previous.get(k) != item.get(k) for k in
                            ("bytes", "allocated_bytes", "exists", "error")):
            raise ValueError("快照重复路径测量冲突：" + path)
        result[key] = item
    return result


def compare(before, paths=None, *, events=None):
    """Only a complete comparison can publish positive root deltas."""
    result = {
        "verification_status": "unverified", "executed_at": "", "rescan_at": _now(),
        "measured_before_at": "", "items": [], "failed_paths": [],
        "remaining_paths": [], "regenerated_paths": [], "measure_errors": [],
        "disk_free_delta_bytes": None, "drive": "",
        "note": "缺少测量目标，请先生成清理前快照",
    }

    def fail(reason):
        result.update(verification_status="failed", note=reason)
        return result

    if before is None or before == {}:
        return result
    if not isinstance(before, dict) or not isinstance(before.get("items"), list):
        return fail("快照结构无效，items 应为数组")
    if before.get("errors") or not isinstance(before.get("errors", []), list):
        result["measure_errors"] = before.get("errors")
        return fail("清理前快照存在读取错误，请重新测量")
    if not before["items"] or paths == []:
        return result
    result.update({k: before.get(k) for k in ("scan_id", "scope_key", "taken_us")})
    result["measured_before_at"] = before.get("taken_at", "")
    try:
        baseline = _baseline(before["items"])
        targets = ({_key(p): os.fspath(p) for p in paths} if paths is not None
                   else {k: v["path"] for k, v in baseline.items()})
    except (ValueError, TypeError, OSError) as e:
        return fail(str(e))
    if not targets:
        return result
    roots = _roots(targets)
    actions = {_key(p): e for p, e in (events or {}).items()}
    errors = result["measure_errors"]
    released = allocated = 0
    has_alloc = True
    for key, path in targets.items():
        b = baseline.get(key, {})
        if (b.get("error") or b.get("exists") is not True or not _size(b.get("bytes"))
                or ("allocated_bytes" in b and not _size(b["allocated_bytes"]))):
            result["failed_paths"].append(path)
            errors.append({"path": path, "error": b.get("error") or "缺少有效基线"})
            continue
        local_errors = []
        a = measure_path(path, local_errors)
        if local_errors or (a["exists"] and a["error"]):
            result["failed_paths"].append(path)
            errors.extend(local_errors or [{"path": path, "error": a["error"]}])
            continue
        if a["exists"] and a["bytes"]:
            result["remaining_paths"].append(path)
        delta = b["bytes"] - a["bytes"]
        alloc_delta = (b["allocated_bytes"] - a["allocated_bytes"]
                       if "allocated_bytes" in b else None)
        if key in roots:
            released += max(0, delta)
            if delta < 0:
                result["regenerated_paths"].append(path)
            if alloc_delta is None:
                has_alloc = False
            else:
                allocated += max(0, alloc_delta)
        event = actions.get(key, {})
        result["items"].append({
            "event_id": event.get("event_id") or b.get("event_id") or before.get("event_id"),
            "event_us": event.get("event_us"), "after_id": a.get("object_id"),
            "path": path, "counted": key in roots, "before_bytes": b["bytes"],
            "after_bytes": a["bytes"], "delta_bytes": delta,
            "before_allocated_bytes": b.get("allocated_bytes"),
            "after_allocated_bytes": a["allocated_bytes"],
            "allocated_delta_bytes": alloc_delta, "existed_before": True,
            "exists_after": a["exists"],
        })
    if errors:
        return fail("测量失败：" + str(errors[0]["error"]))
    disk = before.get("disk", {})
    if not isinstance(disk, dict) or not isinstance(disk.get("drive", ""), str):
        return fail("快照中的磁盘信息无效")
    drive = disk.get("drive", "")
    after = disk_usage(drive) if drive else {}
    if _size(disk.get("free_bytes")) and _size(after.get("free_bytes")):
        result["disk_free_delta_bytes"] = after["free_bytes"] - disk["free_bytes"]
    result.update(
        verification_status="verified_by_rescan", drive=drive,
        verified_us=time.time_ns() // 1000, free_after_bytes=after.get("free_bytes"),
        actual_released_bytes=released, dir_delta_bytes=released,
        actual_released_allocated_bytes=allocated if has_alloc else None,
        disk_used_before=_fmt(disk.get("used_bytes")) if _size(disk.get("used_bytes")) else "",
        disk_used_after=_fmt(after.get("used_bytes")) if _size(after.get("used_bytes")) else "",
        note="仅累加独立路径的正差。移入回收站后原路径变小，清空前可能没有腾出空间。"
             "硬链接、压缩与稀疏文件影响占用估算。卷净变化还受其他写入影响。",
    )
    return result


def _fmt(n):
    if n is None:
        return "未知"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return ""


def main():
    ap = argparse.ArgumentParser(description="清理前后测量与验证（只读）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("snapshot", help="清理前测量")
    s.add_argument("--paths", nargs="+", required=True)
    s.add_argument("--drive", default="", help="用于交叉核对的盘符，如 C:")
    s.add_argument("--scan-id", default="")
    s.add_argument("--scope-key", default="")
    s.add_argument("--out", default="")

    c = sub.add_parser("compare", help="清理后复测并生成 before_after")
    c.add_argument("--audit-log", help="关联逐路径成功事件")
    c.add_argument("--before", required=True)
    c.add_argument("--paths", nargs="*", default=None, help="只核对这些路径（默认全部）")
    c.add_argument("--out", default="")

    args = ap.parse_args()
    if args.cmd == "snapshot":
        payload = snapshot(args.paths, args.drive, scan_id=args.scan_id, scope_key=args.scope_key)
    else:
        if not os.path.exists(args.before):
            print("找不到清理前测量文件：%s" % args.before, file=sys.stderr)
            return 2
        try:
            with open(args.before, encoding="utf-8-sig") as f:
                import growth
                events = growth.load_cleanup_events(args.audit_log) if args.audit_log else {}
                payload = compare(json.load(f), args.paths, events={e["path"]: e for e in events.values()})
        except (OSError, ValueError) as exc:
            payload = compare(None)
            payload.update(verification_status="failed", note=str(exc))

    blob = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("已写出 %s" % args.out, file=sys.stderr)
    else:
        print(blob)
    if args.cmd == "compare":
        print("验证状态：%s | %s" % (payload["verification_status"], payload["note"]),
              file=sys.stderr)
        if payload["verification_status"] != "verified_by_rescan":
            return 1
        print("原路径逻辑大小减少 %s | 原路径磁盘占用估算减少 %s | 所测卷可用空间净变化 (%s) %s"
              % (_fmt(payload["actual_released_bytes"]),
                 _fmt(payload["actual_released_allocated_bytes"]),
                 payload["drive"] or "未指定", _fmt(payload["disk_free_delta_bytes"])),
              file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
