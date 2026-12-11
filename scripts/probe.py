#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""probe.py —— 执行状态探测（storage-analyzer 0.4.0）

只对**已经被判定为清理候选**的目录做轻量探测，不逐个文件扫全盘。

结论只是风险评估，不是保证：
- 没检测到占用 ≠ 一定能删（探测有采样上限，Restart Manager 也看不到所有句柄）。
- 探测失败**不会**自动变成安全状态，一律 unknown。
- 不结束任何进程：只给出「请先退出哪个应用」的建议。

状态取值（与清理性质独立）：
    likely_available / in_use / permission_blocked / pending_restart / unknown

用法：
    python scripts/probe.py --paths "C:\\path\\a" "C:\\path\\b" [--env env.json] [--out probe.json]
"""
import argparse
import ctypes
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import contracts  # noqa: E402
import safety  # noqa: E402

IS_WIN = sys.platform.startswith("win")
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# 探测采样上限：超过就截断并写进 caveats
MAX_FILES = 200
MAX_DEPTH = 2


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------------------
# Restart Manager（Windows）
# ---------------------------------------------------------------------------


class _FILETIME(ctypes.Structure):
    """必须用两个 32 位字段：用 c_ulonglong 会被对齐到 8 字节，结构体整体错位，
    读出来的进程名会变成乱码（实测会截成 'thon'）。"""
    _fields_ = [("dwLowDateTime", ctypes.c_ulong),
                ("dwHighDateTime", ctypes.c_ulong)]


class _RM_UNIQUE_PROCESS(ctypes.Structure):
    _fields_ = [("dwProcessId", ctypes.c_ulong),
                ("ProcessStartTime", _FILETIME)]


class _RM_PROCESS_INFO(ctypes.Structure):
    _fields_ = [("Process", _RM_UNIQUE_PROCESS),
                ("strAppName", ctypes.c_wchar * 256),
                ("strServiceShortName", ctypes.c_wchar * 64),
                ("ApplicationType", ctypes.c_ulong),
                ("AppStatus", ctypes.c_ulong),
                ("TSSessionId", ctypes.c_ulong),
                ("bRestartable", ctypes.c_int)]


def rm_processes(paths):
    """用 Restart Manager 查哪些进程持有这些文件。

    返回 (processes, error)。error 非空表示探测失败——调用方必须按 unknown 处理。
    """
    if not IS_WIN:
        return [], "非 Windows，无 Restart Manager"
    try:
        rstrtmgr = ctypes.WinDLL("rstrtmgr")
        session = ctypes.c_ulong(0)
        key = ctypes.create_unicode_buffer(33)
        rc = rstrtmgr.RmStartSession(ctypes.byref(session), 0, key)
        if rc != 0:
            return [], "RmStartSession 失败（错误码 %d）" % rc
        try:
            arr = (ctypes.c_wchar_p * len(paths))(*paths)
            rc = rstrtmgr.RmRegisterResources(session, len(paths), arr, 0, None, 0, None)
            if rc != 0:
                return [], "RmRegisterResources 失败（错误码 %d）" % rc
            needed = ctypes.c_uint(0)
            count = ctypes.c_uint(0)
            reason = ctypes.c_ulong(0)
            rc = rstrtmgr.RmGetList(session, ctypes.byref(needed), ctypes.byref(count),
                                    None, ctypes.byref(reason))
            if rc == 234:  # ERROR_MORE_DATA
                count = ctypes.c_uint(needed.value)
                buf = (_RM_PROCESS_INFO * needed.value)()
                rc = rstrtmgr.RmGetList(session, ctypes.byref(needed), ctypes.byref(count),
                                        buf, ctypes.byref(reason))
                if rc != 0:
                    return [], "RmGetList 失败（错误码 %d）" % rc
                out = []
                for i in range(count.value):
                    info = buf[i]
                    out.append({"pid": int(info.Process.dwProcessId),
                                "name": info.strAppName,
                                "service": info.strServiceShortName,
                                "restartable": bool(info.bRestartable)})
                return out, ""
            if rc != 0:
                return [], "RmGetList 失败（错误码 %d）" % rc
            return [], ""
        finally:
            rstrtmgr.RmEndSession(session)
    except Exception as e:
        return [], "Restart Manager 不可用：%s" % e


# ---------------------------------------------------------------------------
# 采样
# ---------------------------------------------------------------------------


def sample_files(root, max_files=MAX_FILES, max_depth=MAX_DEPTH):
    """在候选目录里取一批文件用于探测。跳过 reparse point，不跟随链接。"""
    out = []
    truncated = False
    stack = [(root, 0)]
    while stack:
        cur, depth = stack.pop()
        try:
            with os.scandir(cur) as it:
                for e in it:
                    if len(out) >= max_files:
                        truncated = True
                        return out, truncated
                    try:
                        st = e.stat(follow_symlinks=False)
                        if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                            continue
                        if e.is_file(follow_symlinks=False):
                            out.append(e.path)
                        elif e.is_dir(follow_symlinks=False) and depth + 1 < max_depth:
                            stack.append((e.path, depth + 1))
                    except OSError:
                        continue
        except OSError:
            continue
    return out, truncated


def write_probe(paths, interval=0.3, limit=5):
    """检测文件是否正在被写入：短间隔内复查 size/mtime。"""
    changed = []
    for p in paths[:limit]:
        try:
            st1 = os.stat(p)
            time.sleep(interval)
            st2 = os.stat(p)
        except OSError:
            continue
        if (st1.st_size, st1.st_mtime_ns) != (st2.st_size, st2.st_mtime_ns):
            changed.append(p)
    return changed


# ---------------------------------------------------------------------------
# 评估
# ---------------------------------------------------------------------------


def _permission_state(path):
    """os.access 在 Windows 上是近似判断，结论只作风险提示。"""
    parent = os.path.dirname(path.rstrip("\\/")) or path
    try:
        w_ok = os.access(path, os.W_OK)
        p_ok = os.access(parent, os.W_OK)
    except OSError as e:
        return "unknown", "权限探测失败：%s" % e
    if w_ok and p_ok:
        return "ok", ""
    return "blocked", "os.access 判定不可写（近似判断，实际以执行结果为准）"


def allocation_flags(files):
    """采样文件的硬链接 / 压缩 / 稀疏标记 -> (hardlinks, compressed, sparse)。

    只看采样，不扫全目录；结论是提示而不是承诺。Windows 上没有 st_blocks，
    这里只给标记，不猜「实际占用」。
    """
    hard = compressed = sparse = 0
    for p in files:
        try:
            st = os.stat(p, follow_symlinks=False)
        except OSError:
            continue
        if getattr(st, "st_nlink", 1) > 1:
            hard += 1
        attrs = getattr(st, "st_file_attributes", 0)
        if attrs & 0x800:       # FILE_ATTRIBUTE_COMPRESSED
            compressed += 1
        if attrs & 0x200:       # FILE_ATTRIBUTE_SPARSE_FILE
            sparse += 1
    return hard, compressed, sparse


def assess(path, nature="green", env=None, max_files=MAX_FILES,
           max_depth=MAX_DEPTH, do_write_probe=True):
    """对单个候选目录给出执行状态评估（ExecutionAssessment 的 dict）。"""
    a = contracts.ExecutionAssessment(assessed_at=_now(), target_path=path,
                                      cleanup_suitability=nature)
    caveats = []

    if not os.path.lexists(path):
        a.availability_status = "unknown"
        a.confidence = "unknown"
        a.caveats = ["路径已不存在（可能已被清理或移动）"]
        return a.to_dict()

    if safety.is_reparse_point(path):
        caveats.append("目标是链接（junction/符号链接）：执行时只会删除链接本身")

    perm, perm_note = _permission_state(path)
    a.permission_status = perm
    if perm_note:
        caveats.append(perm_note)

    files, truncated = sample_files(path, max_files=max_files, max_depth=max_depth)
    if truncated:
        caveats.append("采样达到上限 %d 个文件，未覆盖整个目录" % max_files)

    hard, compressed, sparse = allocation_flags(files)
    if hard:
        caveats.append("采样中 %d 个文件存在硬链接：删除本路径后磁盘空间可能不会释放"
                       "（其他链接仍指向同一数据）" % hard)
    if compressed or sparse:
        caveats.append("采样中 %d 个压缩文件、%d 个稀疏文件：逻辑大小可能大于实际占用，"
                       "实际释放以复扫的磁盘可用空间为准" % (compressed, sparse))

    procs, rm_err = rm_processes(files) if files else ([], "")
    if rm_err:
        a.availability_status = "unknown"
        a.confidence = "unknown"
        caveats.append("占用探测失败：%s（探测失败不等于安全）" % rm_err)
        a.caveats = caveats
        return a.to_dict()

    if procs:
        a.blocking_processes = procs
        a.availability_status = "in_use"
        a.confidence = "high" if not truncated else "medium"
        caveats.append("检测到 %d 个进程持有文件；请先退出相关应用后重试" % len(procs))
        a.caveats = caveats
        return a.to_dict()

    writing = write_probe(files) if do_write_probe and files else []
    if writing:
        a.availability_status = "in_use"
        a.blocking_processes = [{"pid": None, "name": "(正在写入)", "path": p}
                                for p in writing]
        a.confidence = "medium"
        caveats.append("以下文件在探测期间被写入：%s" % "; ".join(writing[:3]))
        a.caveats = caveats
        return a.to_dict()

    if perm == "blocked":
        a.availability_status = "permission_blocked"
        a.confidence = "medium"
        a.caveats = caveats
        return a.to_dict()

    # 环境因素：更新中 / 待重启
    env = env or {}
    update_status = env.get("update_status", "unknown")
    reboot_status = env.get("reboot_status", "unknown")
    a.reboot_requirement = "required" if reboot_status == "pending" else "none"
    if reboot_status == "pending" or update_status == "working":
        low = path.lower()
        if any(k in low for k in ("\\windows\\", "\\program files", "\\windowsapps",
                                  "\\appdata\\local\\programs")):
            a.availability_status = "pending_restart"
            a.confidence = "medium"
            caveats.append("系统正在更新或待重启，该目录建议等更新结束后处理")
            a.caveats = caveats
            return a.to_dict()
        caveats.append("系统正在更新或待重启，执行可能失败")

    a.availability_status = "likely_available"
    if env.get("confidence") in (None, "unknown"):
        a.confidence = "low"
        caveats.append("环境体检不可用，无法排除更新/重启影响")
    else:
        a.confidence = "medium"
    caveats.append("未检测到占用不代表一定能删除；最终以实际执行结果为准")
    if not files:
        caveats.append("目录内没有可采样的文件，占用探测覆盖有限")
    a.caveats = caveats
    return a.to_dict()


def close_suggestions(assessments):
    """对 in_use 的候选给出关闭建议。**不结束任何进程**。"""
    out = []
    for a in assessments:
        if a.get("availability_status") != "in_use":
            continue
        names = sorted({p.get("name") or "未知进程" for p in a.get("blocking_processes") or []})
        out.append({
            "path": a.get("target_path"),
            "suggestion": "请先手动退出：%s（不要用脚本强杀）" % "、".join(names[:5]),
            "processes": a.get("blocking_processes"),
            "note": "关闭后可以重新跑一次探测确认",
        })
    return out


def assess_many(paths, nature_map=None, env=None, **kw):
    nature_map = nature_map or {}
    out = []
    for p in paths:
        out.append(assess(p, nature=nature_map.get(p, "green"), env=env, **kw))
    return out


def main():
    ap = argparse.ArgumentParser(description="清理候选执行状态探测（只读，不结束进程）")
    ap.add_argument("--paths", nargs="+", required=True)
    ap.add_argument("--env", default="", help="environment.py 的 JSON 输出")
    ap.add_argument("--out", default="")
    ap.add_argument("--max-files", type=int, default=MAX_FILES)
    ap.add_argument("--max-depth", type=int, default=MAX_DEPTH)
    ap.add_argument("--no-write-probe", action="store_true")
    args = ap.parse_args()
    env = {}
    if args.env and os.path.exists(args.env):
        with open(args.env, encoding="utf-8") as f:
            env = json.load(f)
    results = assess_many(args.paths, env=env, max_files=args.max_files,
                          max_depth=args.max_depth,
                          do_write_probe=not args.no_write_probe)
    payload = {
        "assessed_at": _now(),
        "env_used": bool(env),
        "assessments": results,
        "close_suggestions": close_suggestions(results),
        "note": "探测结果只是风险评估；未检测到占用不代表一定能删除，"
                "探测失败一律 unknown，不自动转成安全状态",
    }
    blob = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("probe written to %s" % args.out, file=sys.stderr)
    else:
        print(blob)


if __name__ == "__main__":
    main()
