#!/usr/bin/env python3
"""Read-only storage scanner (macOS + Windows).

Collects disk usage, system info, and per-directory size breakdowns for the
hot spots that typically eat disk, and emits one JSON blob to stdout for Claude
to interpret and classify. Auto-detects the OS and scans the right locations.

Scans only read metadata. --out writes the requested JSON report.

Output shape (same on both OSes):
{
  "generated_at", "scan_seconds",
  "system": {os, build, arch, user, home, filesystem,
             disk_total, disk_used, disk_free, purgeable,
             disks: [{name, total, used, free}]},   # all volumes/drives
  "groups": { "<group>": [{name, path, size_kb, size_h}], ... },
  "coverage": {method, drives, files_scanned, es_path, wiztree_path, ...},
  "temp_artifacts": {dir, files: [{path, size_kb, size_h}], total_kb, total_h, rule}
}
"""
import argparse
from collections import Counter
import json
import os
import shutil
import stat
import sys
import time
import csv

import contracts
import device_info
import everything
import inventory
import statefile

HOME = os.path.expanduser("~")
STATE_DIR = os.environ.get("STORAGE_ANALYZER_STATE") or os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "..", "state")


def human(kb):
    """KB number -> human string like '12.3 GB'."""
    n = float(kb) * 1024
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit not in ("B", "KB") else f"{int(n)} {unit}"
        n /= 1024


# ======================================================================
# macOS
# ======================================================================
import re
import subprocess


def run(cmd, timeout=180):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def _small_tree_kb(path, limit=128):
    """Use allocated blocks for small trees. Delegate larger or unreadable ones to du."""
    blocks = 0
    pending = [path]
    seen = set()
    while pending:
        current = pending.pop()
        meta = os.lstat(current)
        if not stat.S_ISDIR(meta.st_mode) and meta.st_nlink > 1:
            identity = (meta.st_dev, meta.st_ino)
            if identity in seen:
                continue
            seen.add(identity)
        blocks += meta.st_blocks
        if stat.S_ISDIR(meta.st_mode):
            with os.scandir(current) as entries:
                for entry in entries:
                    limit -= 1
                    if limit < 0:
                        return None
                    pending.append(entry.path)
    return (blocks + 1) // 2


def _mac_size(path, min_kb, issues, timeout=120, cache=None):
    if cache is not None and path in cache:
        kb = cache[path]
        issues["reused_sizes"] += 1
    else:
        try:
            kb = _small_tree_kb(path)
        except (OSError, AttributeError):
            kb = None
        if kb is None:
            issues["du_calls"] += 1
            kb = _du_kb(path, issues, timeout)
        if cache is not None and kb is not None:
            cache[path] = kb
    if kb is not None and kb >= min_kb:
        return {"name": os.path.basename(path), "path": path, "size_kb": kb,
                "size_h": human(kb), "kind": "directory" if os.path.isdir(path) else "file"}
    return None


def _du_kb(path, issues, timeout):
    """du can print a numeric subtotal even when part of the tree was unreadable."""
    try:
        proc = subprocess.run(["du", "-sk", path], capture_output=True, timeout=timeout,
                              env=dict(os.environ, LC_ALL="C"))
    except subprocess.TimeoutExpired:
        issues["timeout"] += 1
        return None
    except OSError:
        issues["failed"] += 1
        return None
    if proc.returncode or proc.stderr:
        denied = b"Permission denied" in proc.stderr or b"Operation not permitted" in proc.stderr
        issues["denied" if denied else "failed"] += 1
        return None
    match = re.match(rb"\s*(\d+)\s", proc.stdout)
    if not match:
        issues["failed"] += 1
        return None
    return int(match.group(1))


def du_children(path, min_kb=51200, limit=40, *, issues=None, cache=None, detail=None):
    """Size immediate children without accepting failed du subtotals."""
    if issues is None:
        issues = Counter()
    if os.path.islink(path):
        issues["links"] += 1
        return []
    try:
        entries = sorted(os.listdir(path))
    except (FileNotFoundError, NotADirectoryError):
        return []
    except PermissionError:
        issues["denied"] += 1
        return [{"name": "(permission denied)", "path": path,
                 "size_kb": 0, "size_h": "?", "denied": True}]
    except OSError:
        issues["failed"] += 1
        return []
    results = []
    for name in entries:
        child = os.path.join(path, name)
        if os.path.islink(child):
            issues["links"] += 1
            continue
        item = _mac_size(child, min_kb, issues, cache=cache)
        if item:
            results.append(item)
    results.sort(key=lambda r: r["size_kb"], reverse=True)
    if detail is not None:
        detail.update(eligible=len(results), truncated=len(results) > limit)
    return results[:limit]


MAC_TARGETS = [
    ("home", HOME, 102400),
    ("library", os.path.join(HOME, "Library"), 51200),
    ("caches", os.path.join(HOME, "Library/Caches"), 51200),
    ("containers", os.path.join(HOME, "Library/Containers"), 51200),
    ("group_containers", os.path.join(HOME, "Library/Group Containers"), 51200),
    ("app_support", os.path.join(HOME, "Library/Application Support"), 51200),
    ("applications", "/Applications", 102400),
    ("downloads", os.path.join(HOME, "Downloads"), 51200),
    ("dev_caches", None, 51200),
]

MAC_DEV_CACHE_PATHS = [
    "~/Library/Caches/pip", "~/Library/Caches/uv", "~/.cache", "~/.cargo",
    "~/.npm", "~/.pnpm-store", "~/.gradle", "~/.m2",
    "~/Library/Developer/Xcode/DerivedData", "~/Library/Developer/CoreSimulator",
    "~/Library/Developer/Xcode/iOS DeviceSupport", "~/Library/pnpm",
    "~/go/pkg", "~/.docker",
]


def dev_caches_macos(issues=None, cache=None):
    if issues is None:
        issues = Counter()
    results = []
    for p in MAC_DEV_CACHE_PATHS:
        path = os.path.expanduser(p)
        if os.path.islink(path):
            issues["links"] += 1
            continue
        try:
            mode = os.stat(path).st_mode
        except (FileNotFoundError, NotADirectoryError):
            continue
        except PermissionError:
            issues["denied"] += 1
            continue
        except OSError:
            issues["failed"] += 1
            continue
        if stat.S_ISDIR(mode):
            item = _mac_size(path, 51200, issues, timeout=180, cache=cache)
            if item:
                results.append(item)
    results.sort(key=lambda r: r["size_kb"], reverse=True)
    return results


def system_info_macos():
    info = {}
    info["os"] = "macOS " + run(["sw_vers", "-productVersion"]).strip()
    info["build"] = run(["sw_vers", "-buildVersion"]).strip()
    arch = run(["uname", "-m"]).strip()
    brand = run(["sysctl", "-n", "machdep.cpu.brand_string"]).strip()
    info["arch"] = (f"Apple Silicon (arm64){' / ' + brand if brand else ''}"
                    if arch == "arm64" else f"{arch}{' / ' + brand if brand else ''}")
    info["user"] = os.environ.get("USER", "") or run(["whoami"]).strip()
    info["home"] = HOME
    total, used, free = "?", "?", "?"
    try:
        t, u, f = shutil.disk_usage("/")
        total, used, free = human(t // 1024), human(u // 1024), human(f // 1024)
    except Exception:
        pass
    info["disk_total"], info["disk_used"], info["disk_free"] = total, used, free
    info = device_info.enrich(info)
    root = next((v for v in info.get("volumes", []) if v["mount"] == "/"), {})
    info["filesystem"] = root.get("filesystem") or ""
    info["disk_name"] = root.get("name") or "/"
    pm = re.search(r"Purgeable Space:\s*([\d.,]+ \w+)", run(["diskutil", "info", "/"]))
    info["purgeable"] = pm.group(1).strip() if pm else ""
    info["disks"] = [{"name": info["disk_name"], "total": total, "used": used, "free": free}]
    return info


def scan_macos():
    system = system_info_macos()
    groups, issues, cache, targets = {}, Counter(), {}, []
    for key, path, floor in MAC_TARGETS:
        detail = dict(group=key, min_bytes=floor * 1024, top=40, truncated=False)
        prior = issues.copy()
        if key == "dev_caches":
            groups[key] = dev_caches_macos(issues, cache)
            detail.update(paths=[os.path.expanduser(p) for p in MAC_DEV_CACHE_PATHS], top=None)
        else:
            detail["path"] = path
            groups[key] = du_children(path, min_kb=floor, issues=issues, cache=cache, detail=detail)
        diff = issues - prior
        detail["status"] = ("partial" if any(diff[k] for k in ("failed", "denied", "timeout"))
                            else "ok" if "eligible" in detail or key == "dev_caches" else "skipped")
        targets.append(detail)
    # Targets overlap. A failed du invocation is not a count of distinct denied directories.
    errors = [f"macOS 扫描{label} {issues[key]} 次，已排除对应的不完整结果"
              for key, label in (("denied", "权限不足"), ("timeout", "超时"), ("failed", "失败"))
              if issues[key]]
    note = "macOS 按分配块或 du 统计指定位置的磁盘占用，按大小和数量筛选。未扫描区域大小未知。"
    coverage = {
        "method": "du", "drives": ["/"], "files_scanned": None,
        "scope": "mac_summary", "targets": targets, "du_calls": issues["du_calls"],
        "reused_sizes": issues["reused_sizes"],
        "drives_detail": [{"drive": "/", "source": "du", "files": None, "denied": None,
                           "status": "partial", "links_skipped": issues["links"], "errors": errors}],
        "fallback_reasons": [], "denied_dirs": None, "errors": errors,
        "partial": True, "complete": False, "note": note, "caveats": [note, *errors],
    }
    return system, groups, coverage


# ======================================================================
# Windows
# ======================================================================
# 数据源策略（v2 升级）：
#   1. Everything (es.exe) 优先 —— 秒级导出全盘清单，多维聚合基于同一份 CSV，
#      零重复扫描；这是"全盘覆盖 + 反复多维度分析"的首选（实测 350 万文件
#      导出 5-6 秒/盘，聚合约 1 分钟/盘）。
#   2. WizTree (wiztree64.exe) 次选 —— 读取 MFT 导出文件清单，速度接近
#      Everything，且不需要常驻服务；没有 Everything 时的最佳替代。
#   3. 回退 os.scandir 全盘遍历 —— 两个工具都不可用时保证"全盘覆盖"而非固定目标列表。
# 三者输出都归一成 '"路径",大小' 两列 CSV，后续聚合完全一致。
# 所有聚合输出统一为 groups: {name,path,size_kb,size_h}，与 macOS 输出一致。
# ======================================================================
import re as _re
import string
import subprocess as _sp
import tempfile as _tf

# ---- Everything 探测 ----
ES_CANDIDATES = [
    "es.exe",  # PATH
    r"D:\Everything\es.exe",
    r"C:\Everything\es.exe",
    r"C:\Program Files\Everything\es.exe",
    r"C:\Program Files (x86)\Everything\es.exe",
]


def find_es():
    la = os.environ.get("LOCALAPPDATA", "")
    cands = list(ES_CANDIDATES)
    if la:
        cands.append(os.path.join(la, "Everything", "es.exe"))
    for c in cands:
        if os.path.sep in c:
            if os.path.isfile(c):
                return c
        else:
            p = shutil.which(c)
            if p:
                return p
    return None


def _es_error(stage, rc):
    reason = {8: "找不到 IPC 窗口，确认 Everything 已启动且实例名匹配",
              6: "不支持的命令行参数，请核对 es.exe 版本",
              5: "查询失败，请核对 Everything 版本和通信权限"}
    return f"{stage}失败（退出码 {rc}），" + reason.get(rc, "请检查索引状态和输出目录")


def _es_run(args, timeout):
    return _sp.run(args, capture_output=True, text=True, errors="replace",
                   timeout=timeout, creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))


def everything_ready(es, start=False, wait=30):
    """Only an explicit request may launch the adjacent GUI. Never install a service."""
    launched = False
    try:
        deadline = time.monotonic() + wait
        while True:
            proc = _es_run([es, "-get-everything-version"], 30)
            version = proc.stdout.strip()
            if proc.returncode == 0 and re.fullmatch(r"\d+(?:\.\d+){1,4}", version):
                return dict(ok=True, started=launched, version=version)
            if proc.returncode != 8 or not start:
                return dict(ok=False, started=launched, error=_es_error("Everything 通信", proc.returncode))
            if not launched:
                exe = os.path.join(os.path.dirname(os.path.abspath(es)), "Everything.exe")
                if not os.path.isfile(exe):
                    return dict(ok=False, started=False, error="es.exe 同目录没有 Everything.exe，未启动")
                _sp.Popen([exe, "-startup"], stdin=_sp.DEVNULL, stdout=_sp.DEVNULL, stderr=_sp.DEVNULL,
                          creationflags=getattr(_sp, "CREATE_NO_WINDOW", 0))
                launched = True
            if time.monotonic() >= deadline:
                return dict(ok=False, started=True, error="启动后等待 IPC 超时，请检查实例或授权提示")
            time.sleep(.5)
    except (OSError, _sp.TimeoutExpired) as exc:
        return dict(ok=False, started=launched, error=f"Everything 启动或通信失败（{type(exc).__name__}）")


def es_export_csv(es, drive, out_csv, timeout=1200):
    """Validate both the index count and a fresh export before publishing its filename."""
    query = [es, "-timeout", "30000", "-path", drive, "/a-d",
             "-full-path-and-name", "-size", "-size-format", "1", "-no-digit-grouping"]
    expected, actual = None, 0

    def failure(message):
        return dict(ok=False, expected=expected, actual=actual, error=message)

    try:
        result = _es_run(query + ["-get-result-count"], min(timeout, 90))
        if result.returncode:
            return failure(_es_error("索引计数", result.returncode))
        count = result.stdout.strip().replace(",", "")
        if not count.isdecimal():
            return failure("无法解析索引计数")
        expected = int(count)
        if not expected:
            return failure("索引计数为零，请检查卷是否在索引中或仍在建库")
        available = shutil.disk_usage(os.path.dirname(os.path.abspath(out_csv))).free
        if available < expected * 32:
            return failure("清单目录空间不足，建议使用 --scratch-dir 选择空闲空间较大的磁盘")
        # Never accept a stale file after a failed IPC call. Keep the previous CSV intact.
        with _tf.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(out_csv)), prefix="sa-es-") as tmp:
            export = os.path.join(tmp, "files.csv")
            result = _es_run(query + ["-export-csv", export, "-no-header"], timeout)
            if result.returncode:
                return failure(_es_error("导出", result.returncode))
            try:
                actual, repaired = everything.inspect_export(export, drive)
            except (OSError, ValueError, csv.Error):
                return failure("导出清单缺失或路径、大小无法用本机元数据唯一核实")
            if not actual or abs(actual - expected) > expected * .02:
                return failure(f"导出 {actual:,} 行与索引计数 {expected:,} 不符")
            with open(export, encoding="utf-8-sig", newline="") as handle:
                first = next(csv.reader(handle), [])
            if len(first) != 2 or not first[0].lower().startswith(drive.lower()) or not first[1].isdecimal():
                return failure("导出列或盘符不符，需完整路径与字节数")
            os.replace(export, out_csv)
        return dict(ok=True, expected=expected, actual=actual, repaired=repaired, error="")
    except _sp.TimeoutExpired:
        return failure("索引查询或导出超时")
    except (OSError, ValueError, csv.Error) as exc:
        return failure(f"写入或解析导出文件失败（{type(exc).__name__}）")


# ---- WizTree 探测（Everything 之外的第二数据源）----
WIZTREE_CANDIDATES = [
    "wiztree64.exe",  # PATH
    r"C:\Program Files\WizTree\WizTree64.exe",
    r"C:\Program Files (x86)\WizTree\WizTree64.exe",
    r"D:\WizTree\WizTree64.exe",
    r"D:\Program Files\WizTree\WizTree64.exe",
]
WIZTREE_ENV = "STORAGE_ANALYZER_WIZTREE"


def find_wiztree():
    env = os.environ.get(WIZTREE_ENV, "")
    if env and os.path.isfile(env):
        return env
    la = os.environ.get("LOCALAPPDATA", "")
    cands = list(WIZTREE_CANDIDATES)
    if la:
        cands.append(os.path.join(la, "WizTree", "WizTree64.exe"))
        cands.append(os.path.join(la, "Programs", "WizTree", "WizTree64.exe"))
    for c in cands:
        if os.path.sep in c:
            if os.path.isfile(c):
                return c
        else:
            p = shutil.which(c)
            if p:
                return p
    return None


def normalize_wiztree_csv(src, dst):
    """WizTree CSV -> 本项目统一的 '"路径",大小' 两列 CSV。

    WizTree 格式：File Name, Size, Allocated, Modified, Attributes, Files, Folders
    目录行的 Name 以反斜杠结尾且 Size 是子树总量，必须跳过，否则重复计数。
    使用 Size（逻辑大小）而非 Allocated，避免硬链接的 0 前缀干扰。
    """
    ok = False
    try:
        with open(src, encoding="utf-8-sig", errors="replace", newline="") as f, \
                open(dst, "w", encoding="utf-8", newline="") as out:
            rd = csv.reader(f)
            header = next(rd, None)
            if not header:
                return False
            hdr = [h.strip().lower() for h in header]
            try:
                i_name = hdr.index("file name")
                i_size = hdr.index("size")
            except ValueError:
                # 没有表头时按前两列处理
                i_name, i_size = 0, 1
                rd = iter([header] + list(rd))
            for row in rd:
                if len(row) <= max(i_name, i_size):
                    continue
                name = row[i_name]
                if not name or name.endswith("\\") or name.endswith("/"):
                    continue
                raw = row[i_size].replace(",", "").strip()
                try:
                    sz = int(float(raw))
                except ValueError:
                    continue
                if sz < 0:
                    continue
                out.write('"%s",%d\n' % (name, sz))
                ok = True
    except OSError:
        return False
    return ok and os.path.exists(dst) and os.path.getsize(dst) > 0


def wiztree_export_csv(exe, drive, out_csv, timeout=1200, admin=False):
    """WizTree 命令行导出（仅文件行，避免目录行重复计数）。

    admin=False 时用 /admin=0，不弹 UAC，但读不到 WindowsApps 等受保护目录；
    admin=True 需要当前进程已提权，走 MFT 直读，速度快且覆盖完整。
    导出的是 WizTree 原生格式，随后转成本项目统一 CSV。
    """
    raw = out_csv + ".wiz"
    args = [exe, drive, "/export=" + raw,
            "/exportfolders=0", "/exportfiles=1",
            "/admin=" + ("1" if admin else "0")]
    try:
        os.remove(raw)  # 清掉上次崩溃遗留的导出文件，避免把旧数据当新结果
    except OSError:
        pass
    try:
        _sp.run(args, capture_output=True, text=True, timeout=timeout)
    except Exception:
        pass
    ok = False
    if os.path.exists(raw) and os.path.getsize(raw) > 0:
        try:
            ok = normalize_wiztree_csv(raw, out_csv)
        finally:
            try:
                os.remove(raw)
            except OSError:
                pass
    if not ok:
        # 失败时不留半成品，否则 --reuse-csv 会把残缺清单当有效数据
        try:
            os.remove(out_csv)
        except OSError:
            pass
    return ok


# auto 的尝试顺序；显式指定 --source 时只试该数据源，失败即跳过该盘（便于基准测试）
SOURCE_CHAIN = {
    "auto": ("everything", "wiztree", "walk"),
    "everything": ("everything",),
    "wiztree": ("wiztree",),
    "walk": ("walk",),
}


# ---- 行流解析与清洗 ----
def iter_rows(csv_path):
    """流式解析 '"路径",大小' CSV。清洗 2**64-1（Everything 未知大小占位）、
    负值、畸形行。这是全部分析的单一数据源。

    实现统一在 inventory.iter_rows：scan / rules / registry / apps / orphan
    必须用同一口径，否则同一份清单在不同模块里会算出不同的目录树。"""
    return inventory.iter_rows(csv_path)


# ---- 启发式模式（负面素材库见 references/lessons-learned-windows.md）----
# 缓存目录关键字：更具体的放前面，避免 'cache' 抢匹配 'code cache' 等
CACHE_KEYWORDS = (
    "code cache", "cachedextensionvsix", "component_crx",
    "gecko_cache", "gpu cache", "grshader", "gpucache",
    "cacheddata", "web_cache", "shader", "cache", "dawn", "graphite",
)
UPDATER_KEYWORDS = (
    "auto-updater", "autoupdate", "patch_exec", "upgrade_files",
    "squirrel", "update download", "updates",
)
VERSION_SEG_RE = _re.compile(r"(?:^|\\\\)(?:app-)?\d+(?:\.\d+){1,3}$", _re.I)
INSTALLER_EXTS = (".exe", ".msi", ".msp", ".iso", ".zip", ".7z", ".rar",
                  ".tar.gz", ".tar.xz", ".cab", ".pkg", ".apk", ".appx",
                  ".msix", ".bin", ".img", ".dmg")


def _mkitem(key, sz, note=None):
    it = {"name": os.path.basename(key.rstrip("\\/")) or key, "path": key,
          "size_kb": sz // 1024, "size_h": human(sz // 1024)}
    if note:
        it["note"] = note
    return it


def combined_pass(csv_path, drive, min_dir_mb=10, big_mb=100,
                  cache_mb=30, updater_mb=30, ver_mb=50, top=80):
    """单次遍历同时完成所有维度聚合，避免多次全文件遍历。

    返回 dict: total, count, dir2[], dir3[], big[], installers[],
               cache_dirs[], updater_dirs[], version_dirs[]
    """
    drive_l = drive.lower()
    c2, c3 = {}, {}
    big, inst = [], []
    cache_d, updater_d = {}, {}
    ver_size = {}   # 版本目录 -> 大小
    total = count = 0
    for p, sz in iter_rows(csv_path):
        if not p.lower().startswith(drive_l):
            continue
        total += sz
        count += 1
        rest = p[len(drive):].lstrip("\\")
        parts = rest.split("\\")
        # depth2 / depth3 目录聚合
        k2 = "\\".join(parts[:2]) if len(parts) >= 2 else rest
        c2[k2] = c2.get(k2, 0) + sz
        if len(parts) >= 3:
            k3 = "\\".join(parts[:3])
            c3[k3] = c3.get(k3, 0) + sz
        # 大文件
        if sz >= big_mb * 1024 * 1024:
            big.append(_mkitem(p, sz))
        # 安装包
        low = p.lower()
        if sz >= big_mb * 1024 * 1024 and low.endswith(INSTALLER_EXTS):
            inst.append(_mkitem(p, sz))
        # 缓存 / 更新器目录（按命名模式）
        if sz >= cache_mb * 1024 * 1024:
            protected = inventory.category_of(p)[0] in inventory.PROTECTED_ROLES
            for kw in (() if protected else CACHE_KEYWORDS):
                i = low.find(kw)
                if i >= 0:
                    j = p.find("\\", i + len(kw))
                    key = p[:j] if j > 0 else p
                    cache_d[key] = cache_d.get(key, 0) + sz
                    break
            for kw in UPDATER_KEYWORDS:
                i = low.find(kw)
                if i >= 0:
                    j = p.find("\\", i + len(kw))
                    key = p[:j] if j > 0 else p
                    updater_d[key] = updater_d.get(key, 0) + sz
                    break
        # 版本目录（最深匹配段）
        for idx in range(len(parts) - 1, -1, -1):
            if VERSION_SEG_RE.match(parts[idx]):
                d = drive.rstrip("\\") + "\\" + "\\".join(parts[:idx + 1])
                ver_size[d] = ver_size.get(d, 0) + sz
                break
    # 组装目录聚合结果（min 过滤 + 排序）
    def to_items(counter, floor_mb, n):
        items = [_mkitem(os.path.join(drive, k), v)
                 for k, v in counter.items() if v >= floor_mb * 1024 * 1024]
        items.sort(key=lambda r: r["size_kb"], reverse=True)
        return items[:n]
    dir2 = to_items(c2, min_dir_mb, top)
    dir3 = to_items(c3, min_dir_mb, top)
    big.sort(key=lambda r: -r["size_kb"]); big = big[:top]
    inst.sort(key=lambda r: -r["size_kb"]); inst = inst[:top]
    cache_dirs = [_mkitem(k, v) for k, v in cache_d.items() if v >= cache_mb * 1024 * 1024]
    cache_dirs.sort(key=lambda r: -r["size_kb"]); cache_dirs = cache_dirs[:top]
    updater_dirs = [_mkitem(k, v) for k, v in updater_d.items() if v >= updater_mb * 1024 * 1024]
    updater_dirs.sort(key=lambda r: -r["size_kb"]); updater_dirs = updater_dirs[:top]
    # 版本目录：按父目录分组，标注"多版本并存"
    vgroups = {}
    for d, sz in ver_size.items():
        if sz >= ver_mb * 1024 * 1024:
            vgroups.setdefault(os.path.dirname(d), []).append((d, sz))
    version_dirs = []
    for parent, vers in vgroups.items():
        if len(vers) >= 2:
            vers.sort(key=lambda x: -x[1])
            note = "多版本并存: " + " | ".join(
                "%s=%s" % (os.path.basename(v[0]), human(v[1] // 1024)) for v in vers)
            version_dirs.append(_mkitem(parent, sum(v[1] for v in vers), note))
    version_dirs.sort(key=lambda r: -r["size_kb"])
    version_dirs = version_dirs[:top]
    return {"total": total, "count": count, "dir2": dir2, "dir3": dir3,
            "big": big, "installers": inst, "cache_dirs": cache_dirs,
            "updater_dirs": updater_dirs, "version_dirs": version_dirs}


# ---- Everything 不可用时的回退：os.scandir 全盘遍历（写同样格式 CSV）----
def walk_files(drive, stats):
    """Metadata only. Keep walking past unreadable directories, never traverse junctions."""
    stack = [drive]
    stats.update(files=0, denied=0, links_skipped=0, errors=[], failures=0)

    def note(exc):
        stats["failures"] += 1
        if isinstance(exc, PermissionError):
            stats["denied"] += 1
        if len(stats["errors"]) < 20:
            stats["errors"].append(str(exc))

    while stack:
        path = stack.pop()
        try:
            current = os.lstat(path)
            if stat.S_ISLNK(current.st_mode) or getattr(current, "st_file_attributes", 0) & 0x400:
                stats["links_skipped"] += 1
                continue
            with os.scandir(path) as entries:
                for item in entries:
                    try:
                        st = item.stat(follow_symlinks=False)
                        if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                            stats["links_skipped"] += 1
                        elif stat.S_ISDIR(st.st_mode):
                            stack.append(item.path)
                        elif stat.S_ISREG(st.st_mode):
                            stats["files"] += 1
                            yield item.path, st
                    except OSError as exc:
                        note(exc)
        except OSError as exc:
            note(exc)


def walk_export_csv(drive, out_csv):
    stats = {}
    with open(out_csv, "w", encoding="utf-8") as f:
        for path, st in walk_files(drive, stats):
            f.write('"%s",%d\n' % (path.replace('"', '""'), st.st_size))
    return stats


def direct_totals(drive, progress=None):
    """Independent snapshot. Sampling hard links and compression does not measure freeable bytes."""
    import verify
    stats, linked = {}, set()
    started = time.monotonic()
    logical = allocated = duplicate = checked = skipped = 0
    for path, st in walk_files(drive, stats):
        logical += st.st_size
        if st.st_size >= 2**20 and not (getattr(st, "st_file_attributes", 0) & 0x1000):
            try:
                current = os.stat(path, follow_symlinks=False)
                if (verify._is_link(current) or not stat.S_ISREG(current.st_mode)
                        or current.st_size != st.st_size):
                    skipped += 1
                    continue
                identity = current.st_dev, current.st_ino
                if current.st_nlink > 1 and current.st_ino:
                    if identity in linked:
                        duplicate += current.st_size
                    linked.add(identity)
                allocated += verify._allocated_bytes(path, current)
                checked += current.st_size
            except OSError:
                skipped += 1
        if progress and stats["files"] % 250000 == 0:
            progress(f"[直读 {drive}] 已核对 {stats['files']:,} 个文件")
    return dict(files=stats["files"], denied=stats["denied"], errors=stats["failures"],
                links_skipped=stats["links_skipped"], observed_bytes=logical,
                large_checked_bytes=checked, large_allocated_estimate=allocated, large_unread=skipped,
                large_hardlink_bytes=duplicate, seconds=round(time.monotonic()-started, 1),
                finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))


def list_drives_windows():
    drives = []
    for letter in string.ascii_uppercase:
        root = f"{letter}:\\"
        if os.name == "nt":
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(root) != 3:
                continue
        if os.path.exists(root):
            try:
                t, u, f = shutil.disk_usage(root)
                drives.append({"name": root, "total": human(t // 1024),
                               "used": human(u // 1024), "free": human(f // 1024)})
            except Exception:
                continue
    return drives


def system_info_windows():
    import platform
    info = {}
    ver_str = platform.release()
    build_str = platform.version()
    try:
        build_parts = build_str.split(".")
        build_num = int(build_parts[2]) if len(build_parts) >= 3 else 0
    except (ValueError, IndexError):
        build_num = 0
    if build_num >= 22000:
        ver_str = "11"
    info["os"] = platform.system() + " " + ver_str
    info["build"] = build_str
    info["arch"] = os.environ.get("PROCESSOR_ARCHITECTURE", platform.machine())
    info["user"] = os.environ.get("USERNAME", "")
    info["home"] = os.environ.get("USERPROFILE", HOME)
    sysdrive = os.environ.get("SystemDrive", "C:") + "\\"
    total, used, free = "?", "?", "?"
    try:
        t, u, f = shutil.disk_usage(sysdrive)
        total, used, free = human(t // 1024), human(u // 1024), human(f // 1024)
    except Exception:
        pass
    info["disk_total"], info["disk_used"], info["disk_free"] = total, used, free
    info["filesystem"] = "NTFS"
    info["purgeable"] = ""
    info["disk_name"] = sysdrive
    info["disks"] = list_drives_windows()
    return device_info.enrich(info)


def dir_size_bytes(path):
    """递归大小（os.scandir，跳过 symlink/无权限）。用于回收站等小范围精确统计。
    注意：必须用 st_file_attributes 的 REPARSE_POINT 判断 junction——Windows 的
    junction 对 Path.is_symlink() 返回 False，跟随它会循环虚增（pnpm store 实测
    幻增 61GB）。"""
    FILE_ATTRIBUTE_REPARSE_POINT = 0x400
    total = 0
    try:
        with os.scandir(path) as it:
            for e in it:
                try:
                    st = e.stat(follow_symlinks=False)
                    if getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT:
                        continue
                    if e.is_file(follow_symlinks=False):
                        total += st.st_size
                    elif e.is_dir(follow_symlinks=False):
                        total += dir_size_bytes(e.path)
                except (PermissionError, OSError):
                    continue
    except (PermissionError, OSError):
        pass
    return total


def running_apps(limit=50):
    """列出运行中且位于用户/程序目录的进程名（供报告 kill_processes 参考）。"""
    try:
        r = _sp.run(
            ["powershell", "-NoProfile", "-Command",
             "Get-Process | Where-Object { $_.Path -like '*Users*' -or "
             "$_.Path -like '*Program Files*' } | "
             "Select-Object -ExpandProperty ProcessName | Sort-Object -Unique"],
            capture_output=True, text=True, timeout=120)
        names = [n.strip() for n in r.stdout.splitlines() if n.strip()]
        return [{"name": n, "path": "", "size_kb": 0, "size_h": ""}
                for n in names[:limit]]
    except Exception:
        return []


def collect_temp_artifacts(tmpdir, drives):
    """本轮扫描留在临时目录的中间文件（只报告，不删除）。

    这些 CSV 是 Step 1.5 增量审计与 --reuse-csv 复扫的输入，不能在扫描后
    立即清掉；由 agent 在本轮分析结束、用户确认后按 SKILL.md Step 5 处理。
    """
    files = []
    for drive in drives:
        csv_path = os.path.join(tmpdir, "scan_%s.csv" % drive[0])
        for path in (csv_path, csv_path + ".wiz"):
            if not os.path.exists(path):
                continue
            try:
                size = os.path.getsize(path)
            except OSError:
                continue
            files.append({"path": path,
                          "size_kb": size // 1024,
                          "size_h": human(size // 1024)})
    total_kb = sum(f["size_kb"] for f in files)
    return {"dir": tmpdir, "files": files,
            "total_kb": total_kb, "total_h": human(total_kb),
            "rule": "Step 1.5 与复扫依赖这些 CSV；本轮分析结束、"
                    "用户确认不再复扫后再删除"}


def scan_windows(opts):
    source = opts.get("source", "auto")
    es = find_es() if source in ("auto", "everything") else None
    wz = find_wiztree() if source in ("auto", "wiztree") else None
    drives = opts.get("drives") or [d["name"] for d in list_drives_windows()]
    tmpdir = opts.get("tmpdir") or _tf.gettempdir()
    min_dir_mb = int(opts.get("min_dir_mb", 10))
    big_mb = int(opts.get("big_mb", 100))
    cache_mb = int(opts.get("cache_mb", 30))
    updater_mb = int(opts.get("updater_mb", 30))
    ver_mb = int(opts.get("ver_mb", 50))
    top = int(opts.get("top", 80))

    groups = {}
    coverage = {"method": "none", "source_requested": source,
                "es_path": es, "wiztree_path": wz, "drives": drives,
                "files_scanned": 0, "reused_csv": [],
                "drives_detail": [], "fallback_reasons": [],
                "denied_dirs": None, "errors": [], "partial": False,
                "caveats": [], "limited": False, "suspect": False,
                "wiztree_admin": bool(opts.get("wiztree_admin"))}
    used = set()
    reused_drives = []
    started = time.monotonic()
    for index, drive in enumerate(drives):
        if opts.get("progress"):
            estimate = (time.monotonic() - started) * (len(drives) - index) / index if index else None
            eta = f"预计导出阶段还需 {estimate:.0f} 秒" if estimate is not None else "正在估时"
            print(f"[扫描 {index+1}/{len(drives)}] {drive} {eta}", file=sys.stderr, flush=True)
        csv_path = os.path.join(tmpdir, "scan_%s.csv" % drive[0])
        detail = {"drive": drive, "source": None, "files": 0, "reused": False,
                  "denied": None, "status": "ok", "fallbacks": [], "errors": []}
        reuse = None
        if opts.get("reuse_csv"):
            ident = inventory.csv_identity(csv_path)
            max_age = float(opts.get("max_csv_age_hours", 24))
            if ident is None or ident["size_bytes"] <= 0:
                print("reuse-csv：%s 不存在或为空，重新导出" % csv_path, file=sys.stderr)
            elif ident["age_hours"] > max_age:
                print("reuse-csv：%s 已 %.1f 小时（上限 %.1f 小时），重新导出"
                      % (csv_path, ident["age_hours"], max_age), file=sys.stderr)
            else:
                reuse = ident
        if reuse:
            reused_drives.append(csv_path)  # 复用上次导出的清单，跳过重复导出
            detail["reused"] = True
            detail["source"] = "reused"
            detail["csv"] = reuse
            detail["data_captured_at"] = reuse["mtime"]
            print("reused existing csv: %s（数据时间 %s）" % (csv_path, reuse["mtime"]),
                  file=sys.stderr)
        else:
            picked = None
            for src in SOURCE_CHAIN[source]:
                if src == "everything":
                    if not es:
                        msg = "未找到 es.exe"
                        detail["fallbacks"].append({"source": "everything", "reason": msg})
                        if source == "everything":
                            print(msg + "：请安装 Everything，或设置 PATH", file=sys.stderr)
                        continue
                    if "everything" not in coverage:
                        coverage["everything"] = everything_ready(es, opts.get("start_everything", False))
                    ready = coverage["everything"]
                    info = es_export_csv(es, drive, csv_path) if ready["ok"] else ready
                    if info["ok"]:
                        picked = "everything"
                        detail["expected"] = info.get("expected")
                        detail["exported_rows"] = info["actual"]
                        if info.get("repaired"):
                            detail["repaired"] = info["repaired"]
                            counts = info["repaired"]
                            if counts.get("unresolved_sizes"):
                                missing = counts["unresolved_sizes"]
                                detail.update(partial=True, unknown_size_files=missing)
                                coverage["partial"] = True
                                coverage["caveats"].append(
                                    f"{drive[:2]} 另有 {missing} 个文件大小未知，仅统计已知字节")
                            msg = (f"{drive[:2]} 已用本机元数据核实 {counts.get('names', 0)} 条编码异常路径"
                                   f"和 {counts.get('sizes', 0)} 个未知文件大小")
                            coverage["caveats"].append(msg)
                            print(msg, file=sys.stderr, flush=True)
                        break
                    reason = info.get("error") or "导出失败"
                    # ES 存在但 Everything 没运行时，es.exe 会报 Error 8（IPC window not found）
                    print("Everything %s，%s 盘"
                          % (reason, drive), file=sys.stderr)
                    detail["fallbacks"].append({"source": "everything", "reason": reason})
                elif src == "wiztree":
                    if not wz:
                        msg = "未找到 WizTree（wiztree64.exe）"
                        detail["fallbacks"].append({"source": "wiztree", "reason": msg})
                        if source == "wiztree":
                            print(msg + "：请安装 WizTree，"
                                  "或设置环境变量 %s 指向 exe" % WIZTREE_ENV,
                                  file=sys.stderr)
                        continue
                    if wiztree_export_csv(wz, drive, csv_path,
                                          admin=bool(opts.get("wiztree_admin"))):
                        picked = "wiztree"
                        break
                    reason = "WizTree 导出失败或清单为空"
                    print("%s，%s 盘" % (reason, drive), file=sys.stderr)
                    detail["fallbacks"].append({"source": "wiztree", "reason": reason})
                else:
                    print("%s 盘回退全盘遍历（无可用索引工具），耗时较长" % drive,
                          file=sys.stderr)
                    wstats = walk_export_csv(drive, csv_path)
                    detail["denied"] = wstats["denied"]
                    detail["links_skipped"] = wstats.get("links_skipped")
                    detail["errors"] = list(wstats["errors"])
                    if wstats["files"] > 0:
                        picked = "walk"
                        break
                    reason = "全盘遍历没有产出文件"
                    print("%s，%s 盘" % (reason, drive), file=sys.stderr)
                    detail["fallbacks"].append({"source": "walk", "reason": reason})
            if not picked:
                print("%s 盘所有数据源均失败，跳过该盘" % drive, file=sys.stderr)
                detail["status"] = "failed"
                coverage["partial"] = True
                coverage["drives_detail"].append(detail)
                coverage["errors"].extend(detail["errors"])
                continue
            used.add(picked)
            detail["source"] = picked
            if picked == "everything":
                detail["caveats"] = ["导出行数已与索引计数比对；索引自身覆盖范围无法独立验证"]
                coverage["caveats"].append(
                    "%s Everything 索引覆盖范围无法独立验证" % drive)
            elif picked == "wiztree" and not opts.get("wiztree_admin"):
                detail["caveats"] = ["普通权限导出，WindowsApps 等受保护目录可能漏计"]
                detail["limited"] = True
                coverage["limited"] = True
                coverage["partial"] = True
                coverage["caveats"].append(
                    "%s WizTree 普通权限导出，受保护目录可能漏计" % drive)
        if opts.get("inventory_only") and detail.get("exported_rows"):
            # The live analyzer validates every CSV row, builds the tree and classifies in one pass.
            res = {"count": detail["exported_rows"]}
        else:
            res = combined_pass(csv_path, drive, min_dir_mb=min_dir_mb, big_mb=big_mb,
                                cache_mb=cache_mb, updater_mb=updater_mb,
                                ver_mb=ver_mb, top=top)
        if opts.get("progress"):
            print(f"[{drive} {detail['source']}] {res['count']:,} 个文件，清单 {os.path.getsize(csv_path)/2**20:.1f} MiB",
                  file=sys.stderr, flush=True)
        detail["files"] = res["count"] - (detail.get("unknown_size_files", 0)
                                          if opts.get("inventory_only") else 0)
        coverage["files_scanned"] += detail.get("exported_rows", res["count"])
        ident = inventory.csv_identity(csv_path)
        if ident:
            detail.setdefault("csv", ident)
            detail["csv"]["rows"] = detail.get("exported_rows", res["count"])
        if not detail.get("reused"):
            detail["data_captured_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        elif res["count"] == 0:
            # 复用的清单里没有该盘任何文件：清单与本盘不匹配，禁止当有效数据用
            detail["status"] = "failed"
            detail["errors"].append("复用的清单中没有该盘的任何文件，判定为与本盘不匹配")
            coverage["partial"] = True
            coverage["caveats"].append("%s 复用的清单与本盘不匹配（0 个文件），本盘未计入"
                                       % drive)
        coverage["errors"].extend(detail["errors"])
        if detail["denied"] or detail["errors"]:
            detail["partial"] = True
            coverage["partial"] = True
        if detail["fallbacks"]:
            pairs = "；".join("%s: %s" % (x["source"], x["reason"])
                             for x in detail["fallbacks"])
            coverage["fallback_reasons"].append("%s %s" % (drive, pairs))
        coverage["drives_detail"].append(detail)
        if opts.get("inventory_only"):
            continue
        g = groups.setdefault("drive_" + drive[0], {})
        g["root_depth2"] = res["dir2"]
        g["root_depth3"] = res["dir3"]
        g["big_files"] = res["big"]
        g["installers"] = res["installers"]
        g["cache_dirs"] = res["cache_dirs"]
        g["updater_dirs"] = res["updater_dirs"]
        g["version_dirs"] = res["version_dirs"]

    coverage["reused_csv"] = reused_drives
    coverage["reused"] = bool(reused_drives)
    coverage["fresh"] = not reused_drives
    if reused_drives:
        coverage["caveats"].append(
            "本轮复用了 %d 份旧清单（数据时间见 drives_detail[].data_captured_at），"
            "未重新导出；不得当作本轮新扫描结果" % len(reused_drives))
    # 文件数为 0 但磁盘明显已用：数据源多半没有真正覆盖，不能报 complete
    used_bytes = 0
    for drive in drives:
        try:
            used_bytes += shutil.disk_usage(drive).used
        except OSError:
            pass
    if coverage["files_scanned"] == 0 and used_bytes > 0:
        coverage["suspect"] = True
        coverage["partial"] = True
        coverage["caveats"].append(
            "扫描未产出任何文件，但磁盘已用 %.1f GB；结果不可信，请检查数据源"
            % (used_bytes / 2**30))
    coverage["caveats"] = list(dict.fromkeys(coverage["caveats"]))
    coverage["errors"] = coverage["errors"][:30]
    # complete 含义是「本轮真的扫全了」：复用旧清单一律不算 complete
    coverage["complete"] = not coverage["partial"] and not reused_drives
    coverage["method"] = "+".join(
        s for s in ("everything", "wiztree", "walk") if s in used) \
        or ("reused" if reused_drives else "none")
    coverage = contracts.coverage_facts(coverage)
    if "walk" in used and source == "auto":
        if not es and not wz:
            print("提示：未检测到 Everything / WizTree，已回退全盘遍历。"
                  "推荐先安装 Everything（免费、无需提权即可全盘覆盖、重复扫描秒级）。",
                  file=sys.stderr)
        elif es and not wz:
            print("提示：Everything 已安装但本次导出失败（常见原因：主程序未运行）。"
                  "启动 Everything 后重扫可提速 10 倍以上；也可安装 WizTree 作为备选。",
                  file=sys.stderr)
    if "wiztree" in used and not opts.get("wiztree_admin"):
        print("提示：WizTree 以普通权限导出，WindowsApps 等受保护目录可能漏计；"
              "需要完整覆盖请在提权终端加 --wiztree-admin 重扫。", file=sys.stderr)

    if opts.get("inventory_only"):
        artifacts = collect_temp_artifacts(tmpdir, drives)
        if opts.get("progress"):
            print(f"[清单] {artifacts['total_h']} · {tmpdir}", file=sys.stderr, flush=True)
        return system_info_windows(), groups, coverage, artifacts

    # 回收站（各盘）：合并大小
    recycle_items = []
    for drive in drives:
        rp = os.path.join(drive, "$Recycle.Bin")
        if os.path.exists(rp):
            kb = dir_size_bytes(rp) // 1024
            if kb >= 10240:
                recycle_items.append({"name": "$Recycle.Bin", "path": rp,
                                      "size_kb": kb, "size_h": human(kb)})
    groups["recycle_bin"] = recycle_items or []

    # 传统开发缓存固定列表（补充，用于快速发现；主数据仍是全盘聚合）
    profile = os.environ.get("USERPROFILE", HOME)
    local = os.environ.get("LOCALAPPDATA", os.path.join(profile, "AppData", "Local"))
    dev_paths = [
        os.path.join(profile, ".cache"), os.path.join(profile, ".npm"),
        os.path.join(profile, ".gradle"), os.path.join(profile, ".m2"),
        os.path.join(profile, ".cargo"), os.path.join(profile, ".rustup"),
        os.path.join(local, "ms-playwright"), os.path.join(local, "pip", "Cache"),
        os.path.join(local, "JetBrains"), os.path.join(local, "Yarn"),
        os.path.join(local, "pnpm"), os.path.join(local, "uv"),
        os.path.join(profile, ".vscode", "extensions"),
        os.path.join(profile, ".trae-cn", "extensions"),
        os.path.join(profile, ".cursor", "extensions"),
    ]
    dev = []
    for p in dev_paths:
        if not os.path.isdir(p):
            continue
        try:
            kb = dir_size_bytes(p) // 1024
        except (PermissionError, OSError):
            continue
        if kb >= 51200:
            dev.append({"name": os.path.basename(p.rstrip("\\/")) or p,
                        "path": p, "size_kb": kb, "size_h": human(kb)})
    dev.sort(key=lambda r: r["size_kb"], reverse=True)
    groups["dev_caches"] = dev
    groups["running_apps"] = running_apps()
    artifacts = collect_temp_artifacts(tmpdir, drives)
    if artifacts["files"]:
        print("临时清单：%s（合计 %s）。Step 1.5 与复扫依赖这些 CSV，"
              "本轮分析结束、用户确认不再复扫后再删除。"
              % (", ".join("%s %s" % (os.path.basename(f["path"]), f["size_h"])
                           for f in artifacts["files"]),
                 artifacts["total_h"]),
              file=sys.stderr)
    return system_info_windows(), groups, coverage, artifacts


def build_file_inventory(coverage):
    """把逐盘 CSV 身份汇总成顶层 file_inventory，供报告展示时间基准。

    每份清单带：路径 / 字节数 / mtime / 行数 / 是否复用 / 数据采集时间。
    """
    coverage = coverage or {}
    items = []
    for d in coverage.get("drives_detail") or []:
        c = d.get("csv")
        if not isinstance(c, dict):
            continue
        items.append(dict(c, drive=d.get("drive"), reused=bool(d.get("reused")),
                          data_captured_at=d.get("data_captured_at") or ""))
    return {
        "csv": items,
        "rows": sum(int(x.get("rows") or 0) for x in items) if items else 0,
        "reused": bool(coverage.get("reused")),
        "fresh": bool(coverage.get("fresh", True)),
        "note": "清单身份来自文件系统实测（大小 / mtime / 行数）；复用清单会标 reused",
    }


def main():
    started = time.time()
    scan_id = "%s-%s" % (time.strftime("%Y%m%d%H%M%S"), os.urandom(3).hex())
    started_at = time.strftime("%Y-%m-%d %H:%M:%S")
    if sys.platform == "darwin":
        ap = argparse.ArgumentParser(description="Read-only macOS storage scanner (du)")
        ap.add_argument("--out", help="write scan JSON to file instead of stdout")
        ap.add_argument("--deep", action="store_true")
        ap.add_argument("--local-evidence", action="store_true")
        ap.add_argument("--roots", nargs="+", help="指定 Mac 目录或挂载卷，递归读取文件元数据")
        ap.add_argument("--inventory-out", help="另存完整的已读文件清单 CSV，需指定 --roots")
        ap.add_argument("--top", type=int, help="每个指定目录最多列出的直接子项数，默认 40")
        ap.add_argument("--min-mb", type=int, help="指定目录的子项门槛，单位 MiB，默认 0")
        args = ap.parse_args()
        if args.roots:
            import mac_inventory
            import usage
            observer = usage.UsageAccumulator(args.local_evidence, local=True) if args.deep else None
            system = system_info_macos()
            try:
                if args.out and args.inventory_out and os.path.realpath(args.out) == os.path.realpath(args.inventory_out):
                    ap.error("JSON 和 CSV 需要不同的输出路径")
                groups, coverage, inspection = mac_inventory.collect(
                    args.roots, system, minimum=(args.min_mb or 0) * 2**20,
                    top=40 if args.top is None else args.top, inventory_out=args.inventory_out, observer=observer)
            except (OSError, ValueError) as exc:
                ap.error(str(exc))
        else:
            if any(v is not None for v in (args.inventory_out, args.min_mb, args.top)):
                ap.error("--inventory-out、--top、--min-mb 需要指定 --roots")
            system, groups, coverage = scan_macos()
        hierarchy = {
            "home": {"parent": None, "children": ["library", "downloads", "dev_caches"]},
            "library": {"parent": "home", "children": ["caches", "containers", "group_containers", "app_support"]},
            "caches": {"parent": "library", "children": []},
            "containers": {"parent": "library", "children": []},
            "group_containers": {"parent": "library", "children": []},
            "app_support": {"parent": "library", "children": []},
            "applications": {"parent": None, "children": []},
            "downloads": {"parent": "home", "children": []},
            "dev_caches": {"parent": "home", "children": [], "note": "与 home/其他组有路径重叠，分析时需去重"},
        }
        data = {
            "scan_id": scan_id,
            "scan_started_at": started_at,
            "scan_finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "system": system, "groups": groups, "_hierarchy": hierarchy,
            "coverage": coverage,
            "temp_artifacts": {"dir": _tf.gettempdir(), "files": [],
                               "total_kb": 0, "total_h": "0 KB",
                               "rule": "macOS 不生成 CSV；调用方保存的 scan JSON "
                                       "在本轮结束后按 SKILL.md Step 5 询问是否删除"},
            "file_inventory": {"csv": [], "rows": None, "reused": False,
                               "fresh": True, "note": "macOS 不生成 CSV 清单"},
            "scan_seconds": round(time.time() - started, 1),
        }
        if args.roots:
            data["_hierarchy"] = {}
            data["inspection"] = inspection
            if observer:
                try:
                    data["diagnostics"] = observer.finish(scan_id, coverage)
                except Exception:
                    data["diagnostics"] = None
            data["file_inventory"] = {"rows": coverage["files_scanned"], "csv": [],
                                      "note": "已逐文件汇总。报告无需重新读取导出的 CSV。"}
            if args.inventory_out:
                data["file_inventory"]["export"] = inventory.csv_identity(os.path.expanduser(args.inventory_out))
            data["temp_artifacts"] = {"files": [], "total_kb": 0, "total_h": "0 KB"}
        if args.out:
            statefile.save_json(args.out, data)
            print(f"scan written to {args.out}", file=sys.stderr)
        else:
            print(json.dumps(data, ensure_ascii=False, indent=2))
        return
    elif not sys.platform.startswith("win"):
        print(json.dumps({"error": "unsupported_platform", "platform": sys.platform,
                          "message": "scan.py supports macOS and Windows only."},
                         ensure_ascii=False))
        return

    # Windows CLI：scan.py [--drives C,D] [--source auto|everything|wiztree|walk]
    #              [--min-dir 10] [--big 100] [--cache 30] [--updater 30]
    #              [--ver 50] [--top 80] [--out FILE]
    ap = argparse.ArgumentParser(
        description="Read-only Windows storage scanner (Everything / WizTree / walk)")
    ap.add_argument("--drives", default="", help="comma list e.g. C,D (default: all fixed drives)")
    ap.add_argument("--start-everything", action="store_true", help="仅当 IPC 未就绪时启动同目录 Everything.exe")
    ap.add_argument("--progress", action="store_true", help="在标准错误流显示进度")
    ap.add_argument("--scratch-dir", help="在该目录下创建独立的清单工作区")
    ap.add_argument("--inventory-only", action="store_true", help="清单交给分析入口统一聚合")
    ap.add_argument("--source", choices=("auto", "everything", "wiztree", "walk"),
                    default="auto",
                    help="data source; auto = Everything -> WizTree -> walk")
    ap.add_argument("--no-everything", action="store_true",
                    help="等同于 --source walk（保留兼容）")
    ap.add_argument("--wiztree-admin", action="store_true", dest="wiztree_admin",
                    help="WizTree 以管理员模式导出（需已提权），走 MFT 且覆盖受保护目录")
    ap.add_argument("--reuse-csv", action="store_true", dest="reuse_csv",
                    help="reuse existing scan_<drive>.csv in temp dir instead of re-exporting")
    ap.add_argument("--max-csv-age", type=float, default=24.0, dest="max_csv_age_hours",
                    help="--reuse-csv 允许的最大清单年龄（小时），默认 24；超期自动重新导出")
    ap.add_argument("--min-dir", type=int, default=10, dest="min_dir_mb")
    ap.add_argument("--big", type=int, default=100, dest="big_mb")
    ap.add_argument("--cache", type=int, default=30, dest="cache_mb")
    ap.add_argument("--updater", type=int, default=30, dest="updater_mb")
    ap.add_argument("--ver", type=int, default=50, dest="ver_mb")
    ap.add_argument("--top", type=int, default=80)
    ap.add_argument("--out", default="", help="write JSON to file instead of stdout")
    args = ap.parse_args()
    opts = {"source": "walk" if args.no_everything else args.source,
            "min_dir_mb": args.min_dir_mb,
            "big_mb": args.big_mb, "cache_mb": args.cache_mb,
            "updater_mb": args.updater_mb, "ver_mb": args.ver_mb,
            "top": args.top, "tmpdir": None, "reuse_csv": args.reuse_csv,
            "max_csv_age_hours": args.max_csv_age_hours,
            "wiztree_admin": args.wiztree_admin}
    if args.scratch_dir:
        if args.reuse_csv:
            ap.error("--scratch-dir 使用独立新目录，不能复用旧清单")
        if not os.path.isdir(args.scratch_dir):
            ap.error("--scratch-dir 需要已存在的可写目录")
        opts["tmpdir"] = _tf.mkdtemp(prefix="sa-scan-", dir=args.scratch_dir)
    opts.update(start_everything=args.start_everything, progress=args.progress, inventory_only=args.inventory_only)
    if args.drives.strip():
        if not re.fullmatch(r"[A-Za-z](,[A-Za-z])*", args.drives):
            ap.error("--drives 需要逗号分隔的盘符")
        opts["drives"] = [d.strip() + ":\\" for d in args.drives.split(",") if d.strip()]
    # 同一份 scan_<盘>.csv 同时被两个扫描写会互相截断；用状态目录的跨进程锁串行化。
    try:
        with statefile.locked(os.path.join(STATE_DIR, "scan"), timeout=1.0):
            system, groups, coverage, artifacts = scan_windows(opts)
    except TimeoutError:
        print("另一个扫描正在进行（state/scan.lock 被占用），"
              "请等它结束或关闭对应进程后重试。", file=sys.stderr)
        sys.exit(2)
    hierarchy = {
        "drive_*": {"parent": None, "children": []},
        "recycle_bin": {"parent": None, "children": [], "note": "回收站，清空后释放空间"},
        "dev_caches": {"parent": None, "children": [], "note": "与 drive_* 聚合有重叠，分析时需去重"},
        "running_apps": {"parent": None, "children": [], "note": "供 kill_processes 参考"},
    }
    data = {
        "scan_id": scan_id,
        "scan_started_at": started_at,
        "scan_finished_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "system": system,
        "groups": groups,
        "coverage": coverage,
        "file_inventory": build_file_inventory(coverage),
        "temp_artifacts": artifacts,
        "_hierarchy": hierarchy,
        "scan_seconds": round(time.time() - started, 1),
    }
    coverage["measured_us"] = time.time_ns() // 1000
    coverage["scope"] = "windows_selected" if args.drives else "windows_all"
    coverage["top"] = args.top
    coverage["filters"] = [args.min_dir_mb, args.big_mb, args.cache_mb, args.updater_mb, args.ver_mb]
    blob = json.dumps(data, ensure_ascii=False, indent=2)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("scan written to %s (%d bytes)" % (args.out, len(blob)), file=sys.stderr)
    else:
        print(blob)


if __name__ == "__main__":
    main()
