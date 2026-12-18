#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""environment.py —— 扫描前环境体检（storage-analyzer 0.4.0）

独立模块，不与 scan.py 耦合：体检失败、某一项超时或读不到，都不得阻止扫描。
每一项检测都记录「什么时候查的、怎么查的、结果是什么」，无法确认一律 unknown。

硬性约束：
- **只读**：不启停服务、不改注册表、不写文件、不结束进程。
- **每项检测有超时**：单项失败不影响其它项，也不影响扫描。
- **不凭单一标志下结论**：只有「确实有更新相关进程在跑」才说 update_status=working；
  只有注册表标志时最多算证据，状态给 unknown。
- 无法确认 ≠ 安全：unknown 就是 unknown。

用法：
    python scripts/environment.py [--drives C,D] [--candidates <path> ...] [--out FILE]
"""
import argparse
import json
import os
import platform
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import contracts  # noqa: E402

IS_WIN = sys.platform.startswith("win")

# 与「正在更新 / 正在安装」直接相关的进程名（小写）
UPDATE_PROCESSES = {"tiworker", "trustedinstaller", "usoclient", "mousocoreworker",
                    "wuauclt", "usocoreworker"}
INSTALLER_PROCESSES = {"msiexec", "setup", "install", "installer", "uninstall",
                       "unins000", "update", "updater", "patch", "squirrel"}

# 待重启证据：强证据 vs 弱证据
REBOOT_KEYS = [
    ("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\Component Based Servicing",
     "RebootPending", "strong"),
    ("HKLM\\SOFTWARE\\Microsoft\\Windows\\CurrentVersion\\WindowsUpdate\\Auto Update",
     "RebootRequired", "strong"),
    ("HKLM\\SYSTEM\\CurrentControlSet\\Control\\Session Manager",
     "PendingFileRenameOperations", "weak"),
]


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _timed(name, fn, timeout=10.0):
    """跑一项检测：超时/异常都变成 unknown，绝不抛出。"""
    started = time.time()
    entry = {"name": name, "checked_at": _now(), "status": "unknown",
             "value": None, "detail": "", "timeout_sec": timeout}
    try:
        entry["value"] = fn()
        entry["status"] = "ok"
    except subprocess.TimeoutExpired:
        entry["detail"] = "检测超时（%.0fs）" % timeout
    except Exception as e:  # 体检不允许因为单项失败而失败
        entry["detail"] = "%s: %s" % (type(e).__name__, e)
    entry["duration_ms"] = int((time.time() - started) * 1000)
    return entry


def _run(cmd, timeout):
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return r.stdout


def _ps(script, timeout=15.0):
    """只读 PowerShell 查询（固定脚本，不含外部输入）。"""
    return _run(["powershell", "-NoProfile", "-Command", script], timeout)


def _parse_json_maybe(text):
    text = (text or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# 单项检测
# ---------------------------------------------------------------------------


def check_os_info():
    return {
        "platform": sys.platform,
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "python": platform.python_version(),
    }


def check_permission():
    """当前用户是否提权。读不到就 unknown，不猜。"""
    if not IS_WIN:
        try:
            return {"admin": os.geteuid() == 0, "method": "os.geteuid"}
        except AttributeError:
            return {"admin": None, "method": "unavailable"}
    import ctypes
    try:
        return {"admin": bool(ctypes.windll.shell32.IsUserAnAdmin()),
                "method": "shell32.IsUserAnAdmin"}
    except Exception as e:
        return {"admin": None, "method": "failed: %s" % e}


def check_processes():
    """进程清单（名称 + PID + 可执行路径）。只读。"""
    if not IS_WIN:
        # macOS comm may be an absolute executable path containing spaces.
        out = _run(["ps", "-ax", "-o", "pid=,comm="], 15.0)
        rows = []
        for line in out.splitlines():
            parts = line.split(None, 1)
            if len(parts) == 2 and parts[0].isdigit():
                pid, command = parts
                rows.append({"name": os.path.basename(command), "id": pid,
                             "path": command if os.path.isabs(command) else ""})
        if not rows:
            raise OSError("进程列表不可读")
        return rows
    data = _parse_json_maybe(_ps(
        "Get-Process | Select-Object Name,Id,Path | ConvertTo-Json -Compress", 20.0))
    if data is None:
        raise OSError("进程列表不可读")
    if isinstance(data, dict):
        data = [data]
    return [{"name": str(d.get("Name", "")), "id": d.get("Id"),
             "path": d.get("Path") or ""} for d in data]


def check_services():
    if not IS_WIN:
        return {}
    data = _parse_json_maybe(_ps(
        "Get-Service wuauserv,UsoSvc,TrustedInstaller,bits -ErrorAction SilentlyContinue "
        "| Select-Object Name,Status | ConvertTo-Json -Compress", 15.0))
    if data is None:
        raise OSError("服务状态不可读")
    if isinstance(data, dict):
        data = [data]
    return {str(d.get("Name", "")).lower(): str(d.get("Status", "")) for d in data}


def _reboot_status(evidence):
    """证据 -> 状态。只有强证据才判 pending；弱证据单条只能算 unknown。"""
    strong = [e for e in evidence if e["weight"] == "strong" and e["present"]]
    weak = [e for e in evidence if e["weight"] == "weak" and e["present"]]
    if strong:
        return "pending"
    if weak:
        # PendingFileRenameOperations 很多程序都会写，单凭它不能说「待重启」
        return "unknown"
    return "none"


def check_reboot():
    """待重启证据：逐条记录，不凭单一标志下结论。"""
    if not IS_WIN:
        return {"status": "unknown", "evidence": [], "note": "非 Windows"}
    import winreg
    evidence = []
    for subkey, name, weight in REBOOT_KEYS:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey) as k:
                try:
                    winreg.QueryValueEx(k, name)
                    evidence.append({"key": subkey + "\\" + name, "weight": weight,
                                     "present": True})
                except OSError:
                    evidence.append({"key": subkey + "\\" + name, "weight": weight,
                                     "present": False})
        except OSError as e:
            evidence.append({"key": subkey + "\\" + name, "weight": weight,
                             "present": None, "error": str(e)})
    return {"status": _reboot_status(evidence), "evidence": evidence,
            "note": "只有强证据（CBS / WindowsUpdate 标志）才判 pending；"
                    "PendingFileRenameOperations 单条只算弱证据"}


def check_disk_pressure(drives=None):
    out = []
    for d in drives or ([os.environ.get("SystemDrive", "C:") + "\\"] if IS_WIN else ["/"]):
        try:
            t, u, f = shutil.disk_usage(d)
        except OSError as e:
            out.append({"drive": d, "error": str(e)})
            continue
        out.append({
            "drive": d, "total_bytes": t, "used_bytes": u, "free_bytes": f,
            "free_pct": round(f / t * 100, 1) if t else None,
            "low": bool(t and f / t < 0.10),
        })
    return out


def check_temp_write_rate(max_entries=3000, window_minutes=10):
    """临时目录是否正在大量写入：只统计最近 N 分钟被改过的条目（只读）。"""
    import tempfile
    tmp = tempfile.gettempdir()
    cutoff = time.time() - window_minutes * 60
    recent = 0
    scanned = 0
    truncated = False
    try:
        with os.scandir(tmp) as it:
            for e in it:
                scanned += 1
                if scanned > max_entries:
                    truncated = True
                    break
                try:
                    if e.stat(follow_symlinks=False).st_mtime >= cutoff:
                        recent += 1
                except OSError:
                    continue
    except OSError as e:
        raise OSError("临时目录不可读：%s" % e)
    return {"dir": tmp, "scanned": scanned, "recent_modified": recent,
            "window_minutes": window_minutes, "truncated": truncated,
            "busy": recent >= 50,
            "note": "只统计顶层条目，是写入活跃度的粗略指标，不等于精确写入速率"}


# ---------------------------------------------------------------------------
# 汇总
# ---------------------------------------------------------------------------


def _update_status(processes, services):
    # Shell Infrastructure Host (sihost) runs on a normal desktop. Only use
    # update-specific process evidence. PowerShell may serialize service enums as 1/4.
    if any(str(p.get("name", "")).casefold().removesuffix(".exe") in UPDATE_PROCESSES
           for p in processes):
        return "working"
    if processes and services and all(str(v).lower() in ("stopped", "1")
                                      for v in services.values()):
        return "idle"
    return "unknown"


def snapshot(drives=None, candidates=None, timeout=15.0):
    """跑一遍体检，返回 EnvironmentSnapshot 的 dict。"""
    checks = []
    snap = contracts.EnvironmentSnapshot(captured_at=_now())

    c = _timed("os_info", check_os_info, timeout)
    checks.append(c)
    snap.os_info = c["value"] or {}

    c = _timed("permission", check_permission, timeout)
    checks.append(c)
    perm = c["value"] or {}
    snap.permission_status = ("admin" if perm.get("admin") is True
                              else "standard" if perm.get("admin") is False
                              else "unknown")

    proc_entry = _timed("processes", check_processes, timeout)
    checks.append(proc_entry)
    procs = proc_entry["value"] or []

    c = _timed("services", check_services, timeout)
    checks.append(c)
    services = c["value"] or {}

    c = _timed("reboot", check_reboot, timeout)
    checks.append(c)
    reb = c["value"] or {}
    snap.reboot_status = reb.get("status", "unknown")

    # 更新状态：必须「确实有更新相关进程在跑」才判 working
    snap.active_installers = [
        {"name": p.get("name"), "id": p.get("id")} for p in procs
        if str(p.get("name", "")).lower() in INSTALLER_PROCESSES][:20]
    snap.update_status = _update_status(procs, services)
    if services and snap.update_status == "unknown":
        snap.warnings.append("仅凭服务状态无法确认更新活动（%s）"
                             % (", ".join("%s=%s" % (k, services[k]) for k in sorted(services))))

    c = _timed("disk_pressure", lambda: check_disk_pressure(drives), timeout)
    checks.append(c)
    snap.disk_pressure = {"drives": c["value"] or []}

    c = _timed("temp_write_rate", check_temp_write_rate, timeout)
    checks.append(c)
    if c["status"] == "ok":
        snap.disk_pressure["temp"] = c["value"]
    else:
        snap.warnings.append("临时目录写入活跃度不可测：%s" % c["detail"])

    # 与候选目录相关的进程（可选）
    if candidates:
        rel = []
        for p in procs:
            path = os.path.normcase(p.get("path") or "")
            if not path:
                continue
            for cand in candidates:
                root = os.path.normcase(os.path.normpath(cand))
                if path == root or path.startswith(os.path.join(root, "")):
                    rel.append({"name": p.get("name"), "id": p.get("id"),
                                "path": p.get("path"), "matched": cand})
                    break
        snap.relevant_processes = rel[:50]
        if not procs:
            snap.warnings.append("进程列表不可读，无法判断候选目录是否被占用")

    snap.checks = checks
    failed = [c for c in checks if c["status"] != "ok"]
    if failed:
        snap.warnings.append("%d 项检测未成功（%s），相关结论按 unknown 处理"
                             % (len(failed), ", ".join(c["name"] for c in failed)))
    snap.confidence = "high" if not failed else ("medium" if len(failed) <= 2 else "low")
    return snap.to_dict()


def main():
    ap = argparse.ArgumentParser(description="扫描前环境体检（只读）")
    ap.add_argument("--drives", default="", help="逗号分隔盘符，如 C,D")
    ap.add_argument("--candidates", nargs="*", default=None,
                    help="候选目录，用于找相关进程")
    ap.add_argument("--out", default="", help="写入 JSON 文件（UTF-8 无 BOM）")
    ap.add_argument("--timeout", type=float, default=15.0, help="单项检测超时（秒）")
    args = ap.parse_args()
    drives = [d.strip() + ":\\" for d in args.drives.split(",") if d.strip()] or None
    data = snapshot(drives=drives, candidates=args.candidates, timeout=args.timeout)
    blob = json.dumps(data, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("environment written to %s" % args.out, file=sys.stderr)
    else:
        print(blob)


if __name__ == "__main__":
    main()
