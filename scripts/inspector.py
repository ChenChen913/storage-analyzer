#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""inspect.py —— 深度分析工具（storage-analyzer 0.4.0）

把「目录下钻 / 目录大小核算 / 文件类型画像 / 文件数量 / 权限拒绝 / 用户数据识别 /
缓存识别 / 大文件 / 应用画像 / 子目录风险」收敛成一个工具，输出稳定 JSON。

两种数据访问模式严格分开：
- **Inventory**（默认，必须给 --csv）：只读已有清单，不碰文件系统。
- **Live Probe**（`--live`）：对目标路径做实时校验（是否存在、类型是否变化、
  是否链接）。只做只读检查，不删除任何东西。

约束：
- 每个子命令都是独立小函数，不塞进一个巨型函数。
- 有最大深度 / 数量上限 / 超时，触顶会写进 warnings，不静默截断。
- 个别文件访问失败只计数，不让整个分析崩掉。
- 输出结构固定：tool / command / generated_at / mode / inputs / limits /
  stats / result / warnings。

用法：
    python scripts/inspect.py all       --csv scan_C.csv [scan_D.csv] [--out FILE]
    python scripts/inspect.py tree      --csv ... --path "C:\\dir" [--depth 2] [--limit 50]
    python scripts/inspect.py types     --csv ... [--top 25]
    python scripts/inspect.py big       --csv ... [--min-mb 100] [--limit 50]
    python scripts/inspect.py apps      --csv ... [--min-mb 100]
    python scripts/inspect.py userdata  --csv ...
    python scripts/inspect.py caches    --csv ...
    python scripts/inspect.py risk      --csv ... --path "C:\\dir" [--depth 2]
    python scripts/inspect.py denied    --scan storage_scan.json
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import contracts  # noqa: E402
import inventory  # noqa: E402
import safety  # noqa: E402

try:
    import rules as _rules  # 复用规则引擎的缓存基名表，避免两套口径
except Exception:  # pragma: no cover
    _rules = None

SAFE_CACHE_BASENAMES = getattr(_rules, "SAFE_CACHE_BASENAMES", {
    "code cache", "gpucache", "shadercache", "grshadercache", "dawncache",
    "component_crx_cache", "extensions_crx_cache", "crashdumps", "imagecache",
    "jcef_cache", "icon-cache", "compile-cache", "cef_cache", "webview2cache",
    "cacheddata", "cachedextensionvsixs", "cachestorage", "sharedclientcache",
    "shared dictionary",
})

DEFAULT_TIMEOUT = 300.0


class Budget:
    """超时 + 计数：所有子命令共用。"""

    def __init__(self, timeout=DEFAULT_TIMEOUT):
        self.started = time.time()
        self.timeout = timeout
        self.rows = 0
        self.errors = 0
        self.malformed = 0
        self.unknown_size_files = 0
        self.warnings = []
        self.truncated = False

    def expired(self):
        return self.timeout and (time.time() - self.started) > self.timeout

    def check(self, what=""):
        if self.expired():
            if not self.truncated:
                self.warnings.append("分析超时（%.0fs），结果已截断%s"
                                     % (self.timeout, ("：" + what) if what else ""))
            self.truncated = True
            return True
        return False

    def stats(self):
        return {
            "rows": self.rows,
            "errors": self.errors,
            "malformed_rows": self.malformed,
            "unknown_size_files": self.unknown_size_files,
            "elapsed_ms": int((time.time() - self.started) * 1000),
            "truncated": self.truncated,
        }


def _rows(csvs, budget):
    """流式读所有 CSV，统计行数与畸形行。"""
    for p in csvs:
        if not os.path.exists(p):
            budget.warnings.append("CSV 不存在，跳过：%s" % p)
            continue
        stats = {"malformed": 0}
        for path, size, status in inventory.iter_measurements(p, stats):
            if status != "known":
                if status == "invalid_size":
                    budget.unknown_size_files += 1
                continue
            budget.rows += 1
            if budget.check("读取 %s" % os.path.basename(p)):
                budget.malformed += stats["malformed"]
                return
            yield path, size
        budget.malformed += stats["malformed"]


def _identity(csvs):
    out = []
    for p in csvs:
        ident = inventory.csv_identity(p)
        if ident:
            out.append(ident)
    return out


def _native_absolute(path):
    # 外来路径不能按当前工作目录展开，即使请求了 --live。
    return os.path.isabs(path) and (not safety.IS_WIN or bool(os.path.splitdrive(path)[0]))


def _live_check(path):
    """Live Probe：只读校验路径当前状态。"""
    if not _native_absolute(path):
        return {"path": path, "exists": None, "error": "需要本机绝对路径"}
    try:
        st = os.lstat(path)
    except OSError as e:
        return {"path": path, "exists": False, "error": str(e)}
    import stat as _stat
    return {
        "path": path,
        "exists": True,
        "is_dir": _stat.S_ISDIR(st.st_mode),
        "is_link": safety.is_reparse_point(path),
        "size_bytes": st.st_size,
        "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
    }


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# 单次遍历累加器：一次读盘同时产出类型 / 大文件 / 用户数据 / 缓存四类结果
# ---------------------------------------------------------------------------

_MISS = object()


class _Acc:
    """所有维度共用一次 CSV 遍历，避免百万级清单被重复读 4-5 遍。"""

    def __init__(self, top=25, min_mb=100.0, limit=50, *, offline=True):
        self.offline = offline
        self.top = top
        self.limit = limit
        self.min_bytes = int(min_mb * 2 ** 20)
        self.types = {}
        self.big = []
        self.userdata = {}
        self.caches = {}
        # 百万级清单逐文件调 protected_reason 会做十几次 isdir；这里按目录缓存
        self._repo_cache = {}
        self._prot = {}
        self._cat = {}

    def _prot_cache(self, p):
        """按目录缓存高危判断：同目录下成千上万个文件不必各查一遍 .git 祖先。"""
        d = inventory.parent_of(p)
        hit = self._prot.get(d, _MISS)
        if hit is not _MISS:
            return hit
        reason = (safety.protected_reason(p, repo_cache=self._repo_cache)
                  if _native_absolute(p) else None)
        self._prot[d] = reason
        return reason

    def _cat_cache(self, p):
        return inventory.classify_row(p, self._cat)[3]

    def add(self, p, sz, category=None):
        ext = inventory.ext_of(p)
        st = self.types.get(ext)
        if st is None:
            st = self.types[ext] = {"count": 0, "bytes": 0, "max_path": "",
                                    "max_size": 0, "dirs": {}}
        st["count"] += 1
        st["bytes"] += sz
        if sz > st["max_size"]:
            st["max_size"], st["max_path"] = sz, p
        d = inventory.parent_of(p)
        st["dirs"][d] = st["dirs"].get(d, 0) + sz

        if sz >= self.min_bytes:
            self.big.append((sz, p))
            if len(self.big) > self.limit * 4:
                self.big.sort(key=lambda x: -x[0])
                del self.big[self.limit:]

        # 用户数据：受保护的用户目录，或高可信度的用户数据扩展名
        reason = None if self.offline else self._prot_cache(p)
        kind = None
        if reason and ("个人数据" in reason or "用户配置" in reason):
            kind = "protected_user_dir"
        else:
            # 清单可能来自另一平台（Windows 导出在 macOS/Linux 分析），
            # 保护判定按本机文件系统，分类提示按路径形态，两者都不缺。
            uda = inventory.user_data_dir_name(p)
            if uda:
                kind = "protected_user_dir"
                reason = "用户个人数据目录（%s），按路径形态判定，只能人工处理" % uda
            else:
                hint = inventory.classify_ext(ext)
                if hint["kind"] == "user_data" and hint["confidence"] == "high":
                    kind = "user_data_ext"
        if kind:
            ent = self.userdata.setdefault(d, {"path": d, "bytes": 0, "files": 0,
                                               "kinds": set(), "reason": reason or ""})
            ent["bytes"] += sz
            ent["files"] += 1
            ent["kinds"].add(kind)

        # 缓存：目录基名命中安全缓存表，或路径分类为 cache
        base = inventory.base_of(d).lower()
        category = category or self._cat_cache(p)
        if category[0] in inventory.PROTECTED_ROLES or kind == "protected_user_dir":
            return
        if base in SAFE_CACHE_BASENAMES:
            ck, ev, cf = "safe_cache_basename", "目录基名 %s" % base, "medium"
        else:
            cat, evidence, conf = category
            if cat != "cache":
                ck = None
            else:
                ck, ev, cf = "cache_path", evidence, conf
        if ck:
            ent = self.caches.setdefault(d, {"path": d, "bytes": 0, "files": 0,
                                             "kind": ck, "evidence": ev,
                                             "confidence": cf})
            ent["bytes"] += sz
            ent["files"] += 1

    def feed(self, rows):
        """把累加器接成生成器：app_profile 等外部消费者遍历时顺带完成累加。"""
        for p, sz in rows:
            self.add(p, sz)
            yield p, sz

    # ---- 结果 ----
    def types_result(self):
        out = []
        for ext, st in self.types.items():
            top_dirs = sorted(st["dirs"].items(), key=lambda x: -x[1])[:3]
            out.append({
                "ext": ext, "count": st["count"], "bytes": st["bytes"],
                "max_file": {"path": st["max_path"], "bytes": st["max_size"]},
                "top_dirs": [{"path": d, "bytes": b} for d, b in top_dirs],
                "hint": inventory.classify_ext(ext),
            })
        out.sort(key=lambda x: -x["bytes"])
        return {
            "total_files": sum(x["count"] for x in out),
            "total_bytes": sum(x["bytes"] for x in out),
            "types": out[:self.top],
            "truncated": len(out) > self.top,
            "note": "扩展名不能代表文件性质：hint 只是提示，清理决策必须回到目录与内容",
        }

    def big_result(self):
        self.big.sort(key=lambda x: -x[0])
        return {
            "min_bytes": self.min_bytes,
            "count": len(self.big),
            "files": [{"path": p, "bytes": s,
                       "hint": inventory.classify_ext(inventory.ext_of(p))}
                      for s, p in self.big[:self.limit]],
            "truncated": len(self.big) > self.limit,
        }

    def userdata_result(self):
        out = []
        for ent in self.userdata.values():
            ent["kinds"] = sorted(ent["kinds"])
            out.append(ent)
        out.sort(key=lambda x: -x["bytes"])
        return {
            "count": len(out),
            "total_bytes": sum(x["bytes"] for x in out),
            "dirs": out[:self.limit],
            "truncated": len(out) > self.limit,
            "note": "这些目录属于 L3（禁止自动删除），只能给人工操作建议",
        }

    def caches_result(self):
        out = sorted(self.caches.values(), key=lambda x: -x["bytes"])
        return {
            "count": len(out),
            "total_bytes": sum(x["bytes"] for x in out),
            "dirs": out[:self.limit],
            "truncated": len(out) > self.limit,
            "note": "命中缓存特征不等于可以删：仍需按 safe-cache-paths 逐目录判定，"
                    "登录态与用户资料一律不碰",
        }


def cmd_types(csvs, budget, top=25, **_):
    acc = _Acc(top=top)
    for p, sz in _rows(csvs, budget):
        acc.add(p, sz)
    return acc.types_result()


def cmd_big(csvs, budget, min_mb=100.0, limit=50, **_):
    acc = _Acc(min_mb=min_mb, limit=limit)
    for p, sz in _rows(csvs, budget):
        acc.add(p, sz)
    return acc.big_result()


def cmd_userdata(csvs, budget, limit=200, live=False, **_):
    acc = _Acc(limit=limit, offline=not live)
    for p, sz in _rows(csvs, budget):
        acc.add(p, sz)
    return acc.userdata_result()


def cmd_caches(csvs, budget, limit=200, **_):
    acc = _Acc(limit=limit)
    for p, sz in _rows(csvs, budget):
        acc.add(p, sz)
    return acc.caches_result()


def cmd_apps(csvs, budget, min_mb=100.0, **_):
    return inventory.app_profile(_rows(csvs, budget),
                                 min_bytes=int(min_mb * 2 ** 20))


def _tree(csvs, budget):
    """读清单 -> (全树, 直接大小)。tree / risk 需要完整目录树，其余命令不需要。"""
    direct = {}
    for p, sz in _rows(csvs, budget):
        d = inventory.parent_of(p)
        direct[d] = direct.get(d, 0) + sz
    if not direct:
        return {}, {}
    return inventory.build_tree(direct), direct


def _rel_depth(base, child):
    return len(inventory.split_parts(child)) - len(inventory.split_parts(base))


def _descendants(tree, idx, base, depth, min_bytes=0, limit=50):
    """base 之下的子孙目录（最多 depth 层），按大小降序。tree / risk 共用。"""
    out, level = [], [base]
    for _ in range(max(1, depth)):
        nxt = []
        for d in level:
            for child, csz in inventory.dir_children(tree, idx, d,
                                                      min_bytes=min_bytes, limit=limit):
                out.append((child, csz))
                nxt.append(child)
        if not nxt:
            break
        level = nxt
    out.sort(key=lambda x: -x[1])
    return out


def cmd_tree(csvs, budget, path="", depth=1, limit=50, min_mb=0.0, live=False):
    tree, direct = _tree(csvs, budget)
    if not tree:
        return {"error": "no_data", "note": "CSV 没有可用行"}
    if not path:
        top = sorted(tree.items(), key=lambda x: -x[1])[:limit]
        return {"mode": "root", "dirs": [{"path": d, "bytes": s} for d, s in top],
                "truncated": len(tree) > limit}
    base = path.rstrip("\\/")
    idx = inventory.children_index(tree)
    kids = _descendants(tree, idx, base, depth,
                        min_bytes=int(min_mb * 2 ** 20), limit=limit)
    out = [{"path": c, "bytes": s, "depth": _rel_depth(base, c)} for c, s in kids]
    result = {
        "path": base,
        "subtree_bytes": tree.get(base, 0),
        "direct_files_bytes": direct.get(base, 0),
        "children": out[:limit],
        "truncated": len(out) > limit,
        "depth": depth,
    }
    if live:
        result["live_check"] = _live_check(base)
    return result


def cmd_risk(csvs, budget, path, depth=2, limit=50, live=False):
    """子目录风险分析：逐个子目录（可到 depth 层）给出风险级别与依据。"""
    tree, direct = _tree(csvs, budget)
    if not tree:
        return {"error": "no_data"}
    base = path.rstrip("\\/")
    idx = inventory.children_index(tree)
    kids = _descendants(tree, idx, base, depth, limit=limit)
    out = []
    for child, sz in kids:
        local = live and _native_absolute(child)
        reason = safety.protected_reason(child) if local else safety.inventory_reason(child)
        if not reason:
            uda = inventory.user_data_dir_name(child)
            if uda:
                reason = "用户个人数据目录（%s），按路径形态判定，只能人工处理" % uda
        cat, evidence, conf = inventory.category_of(child)
        base_name = inventory.base_of(child).lower()
        if reason:
            level, why = "high", [reason]
        elif cat in inventory.PROTECTED_ROLES:
            level, why = "high", ["路径分类为 %s，需保留或通过应用管理，依据为 %s" % (cat, evidence)]
        elif base_name in SAFE_CACHE_BASENAMES:
            level, why = "low", ["目录基名命中安全缓存表"]
        elif cat == "cache":
            level, why = "medium", ["路径分类为 cache：%s" % evidence]
        else:
            level, why = "unknown", ["无可靠判据，需要看内容"]
        out.append({
            "path": child, "bytes": sz, "risk": level, "reasons": why,
            "category": cat, "evidence": evidence, "confidence": conf,
            "depth": _rel_depth(base, child),
            "is_link": safety.is_reparse_point(child) if local else None,
        })
    result = {"path": base, "children": out, "truncated": len(kids) > limit,
              "depth": depth,
              "note": "风险级别只是排序依据；L3 目录（protected_reason 命中）"
                      "即使在报告里列出也会被服务端拒绝"}
    if live:
        result["live_check"] = _live_check(base)
    return result


def cmd_denied(scan_json, budget):
    """权限拒绝统计：来自 scan.py 的 coverage，不重新扫盘。"""
    with open(scan_json, encoding="utf-8") as f:
        data = json.load(f)
    cov = contracts.coverage_facts(data.get("coverage"))
    detail = cov.get("drives_detail") or []
    return {
        "scan_id": data.get("scan_id", ""),
        "denied_dirs": cov.get("denied_dirs"),
        "per_drive": [{"drive": d.get("drive"), "denied": d.get("denied"),
                       "links_skipped": d.get("links_skipped"),
                       "status": d.get("status"), "errors": d.get("errors", [])[:5]}
                      for d in detail],
        "partial": cov.get("partial"),
        "complete": cov.get("complete"),
        "reused": cov.get("reused"),
        "caveats": cov.get("caveats", []),
        "note": "权限拒绝数来自扫描阶段记录；本命令不重新访问磁盘",
    }


def cmd_all(csvs, budget, top=25, min_mb=100.0, limit=50, live=False):
    """单次遍历同时产出五类结果（app_profile 复用同一条行流）。"""
    return summarize(_rows(csvs, budget), top, min_mb, limit, offline=not live)


def summarize(rows, top=25, min_mb=100.0, limit=50, *, offline=True, observer=None):
    """Consume a row stream once. Offline imports must not probe source paths."""
    acc = _Acc(top=top, min_mb=min_mb, limit=limit, offline=offline)
    apps = inventory.app_profile(rows, inspector=acc, observer=observer,
                                 min_bytes=int(min_mb * 2 ** 20))
    return {
        "types": acc.types_result(),
        "big": acc.big_result(),
        "apps": apps,
        "userdata": acc.userdata_result(),
        "caches": acc.caches_result(),
        "note": "本命令只遍历清单一次，不重复读盘；各维度口径见各自字段",
    }


COMMANDS = {
    "types": lambda a, b: cmd_types(a.csv, b, top=a.top),
    "big": lambda a, b: cmd_big(a.csv, b, min_mb=a.min_mb, limit=a.limit),
    "apps": lambda a, b: cmd_apps(a.csv, b, min_mb=a.min_mb),
    "userdata": lambda a, b: cmd_userdata(a.csv, b, limit=a.limit, live=a.live),
    "caches": lambda a, b: cmd_caches(a.csv, b, limit=a.limit),
    "tree": lambda a, b: cmd_tree(a.csv, b, path=a.path, depth=a.depth,
                                  limit=a.limit, min_mb=a.min_mb, live=a.live),
    "risk": lambda a, b: cmd_risk(a.csv, b, path=a.path, depth=a.depth,
                                  limit=a.limit, live=a.live),
    "all": lambda a, b: cmd_all(a.csv, b, top=a.top, min_mb=a.min_mb,
                                limit=a.limit, live=a.live),
}


def main():
    ap = argparse.ArgumentParser(description="深度分析工具（Inventory + 可选 Live Probe）")
    ap.add_argument("command", choices=sorted(COMMANDS) + ["denied"])
    ap.add_argument("--csv", nargs="*", default=[])
    ap.add_argument("--scan", default="", help="scan.py 的 JSON（denied 子命令用）")
    ap.add_argument("--path", default="", help="tree / risk 的目标目录")
    ap.add_argument("--depth", type=int, default=1)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--top", type=int, default=25)
    ap.add_argument("--min-mb", type=float, default=100.0)
    ap.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    ap.add_argument("--live", action="store_true", help="对目标路径做只读实时校验")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    budget = Budget(timeout=args.timeout)
    if args.command == "denied":
        if not args.scan:
            print("denied 需要 --scan <scan.json>", file=sys.stderr)
            return 2
        result = cmd_denied(args.scan, budget)
        mode, inputs = "inventory", {"scan": args.scan}
    else:
        csvs = inventory.resolve_csvs(args.csv or None)
        if args.command in ("tree", "risk") and not args.path:
            print("%s 需要 --path" % args.command, file=sys.stderr)
            return 2
        mode = "inventory+live" if args.live else "inventory"
        inputs = {"csv": csvs, "csv_identity": _identity(csvs)}
        result = COMMANDS[args.command](args, budget)

    payload = {
        "tool": "inspect",
        "command": args.command,
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "mode": mode,
        "inputs": inputs,
        "limits": {"depth": args.depth, "limit": args.limit, "top": args.top,
                   "min_mb": args.min_mb, "timeout_sec": args.timeout},
        "stats": budget.stats(),
        "result": result,
        "warnings": budget.warnings,
    }
    blob = json.dumps(payload, ensure_ascii=False, indent=1)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(blob)
        print("inspect written to %s" % args.out, file=sys.stderr)
    else:
        print(blob)
    return 0


if __name__ == "__main__":
    sys.exit(main())
