"""Windows storage review. Names suggest investigation, never permission to delete."""
from collections import Counter, defaultdict
import re

import inventory
import safety

MIB = 2 ** 20
GIB = 2 ** 30
SYSTEM = {"windows", "recovery", "system volume information", "$recycle.bin",
          "boot", "efi", "config.msi", "windowsapps", "wpsystem"}
SHARED = SYSTEM | {"users", "program files", "program files (x86)", "programdata",
                   "apps", "programs", "appdata", "local", "roaming", "downloads",
                   "bin", "common files", "temp", "desktop", "documents"}
PROFILE_CACHE = re.compile(
    r"^[a-z]:\\users\\[^\\]+\\appdata\\(?:local\\(?:google\\chrome|microsoft\\edge|doubao)"
    r"\\user data\\(?:default|profile \d+)|roaming\\(?:douyin|bilibili|code))"
    r"\\(cache|code cache|gpucache|dawncache|grshadercache|shadercache)$")
CACHE_FILE = re.compile(
    r"(?:(?:cache_data|no_vary_search|js|wasm|webui_js)\\)?(?:index-dir\\)?"
    r"(?:index|the-real-index|data_[0-9]+|f_[0-9a-f]{6,}|[0-9a-f]{16}_[0-9s]+|snapshot\.baf|journal\.baj)")
PROTECT = {"indexeddb", "database", "databases", "local storage", "session storage", "extensions",
           "service worker", "sessions", "rollback_backup", "rollback", "backups", "xwechat_files",
           "wechat files", "models", "wsl", "docker", ".ssh", ".git", "node_modules", "venv", ".venv"}
PACKAGE = {"_cacache", "http-v2", "wheels", "cachedextensionvsixs", "nugetfallbackfolder",
           "extensions_crx_cache", "component_crx_cache", "crx_cache", "d3dscache", "glcache",
           "dxcache", "gpucache", "dawncache", "grshadercache", "shadercache", "cacheddata", "cache",
           "caches", "code cache", "jcef_cache", "cef_cache", "crashdumps", "minidump"}
MICRO = {"logs", "log", "temp", "tmp", "dumps", "crashpad", "crash reports"}
UPDATE = {"updates", "updates_v2", "updater", "autoupdate", "update", "upgrade_files"}
SENSITIVE = {"user_data", "database", "mixed", "session", "archive", "rollback_backup", "model"}
MANAGED = {
    r"windows\temp": "在 Windows 设置中的“系统 → 存储 → 临时文件”核对可处理的项目，保留下载内容。",
    r"windows\softwaredistribution\download": "先确认 Windows 更新已完成，再从系统存储设置检查更新清理。",
    r"program files\windowsapps": "在“已安装的应用”中按大小查看商店应用，卸载前核对应用资料。",
    r"programdata\nvidia corporation\downloader": "通过 NVIDIA 应用确认驱动已安装并核对下载记录，保留回退所需文件。",
    r"programdata\package cache": "安装器的修复与卸载依赖，请保留。",
    r"program files (x86)\google\googleupdater\crx_cache": "由 Google 更新器管理，应用及更新状态未核实前请保留。",
}


def amount(n):
    return f"{n / GIB:.2f} GiB" if n >= GIB else f"{n / MIB:.1f} MiB"


class Installations:
    """Match registered roots by longest whole prefix. Shared locations remain ambiguous."""
    def __init__(self, records=()):
        roots = defaultdict(dict)
        for row in records:
            raw = (row.get("install_path") or "").strip('" ').replace("/", "\\")
            name = (row.get("name") or "").strip()
            source = row.get("source")
            if not name or source not in ("registry", "icon") or not re.fullmatch(r"[A-Za-z]:\\[^:]+", raw):
                continue
            path = raw.rstrip("\\")
            parts = path.lower().split("\\")
            if (len(parts) < 2 or parts[1] in SYSTEM or parts[-1] in SHARED or any(p in (".", "..", "") for p in parts)
                    or (parts[1] == "users" and (len(parts) < 6 or parts[3] != "appdata"))
                    or safety.inventory_reason(path)):
                continue
            # Uninstall entries can append a version to the same product name.
            version = row.get("version")
            if version and name.endswith(" " + str(version)):
                name = re.sub(r"\s+(version|版本)$", "", name[:-len(str(version))].rstrip(), flags=re.I)
            roots[path.lower()][name] = (name, path, "安装登记" if source == "registry" else "程序图标目录")
        self.roots = {k: next(iter(v.values())) if len(v) == 1 else None for k, v in roots.items()}
        self.drives = {p[:2] for p in self.roots}

    def lookup(self, path):
        key = path.replace("/", "\\").lower()
        if key[:2] not in self.drives:
            return None
        while len(key) > 2:
            if key in self.roots:
                return self.roots[key]
            key = key.rpartition("\\")[0]
        return None


class Review:
    """Collect file evidence during the normal inventory pass, without opening any file."""
    def __init__(self):
        self.checked = {}
        self.profiles = defaultdict(Counter)
        self.unsafe = set()
        self.files = Counter()
        self.root_files = {}

    def add(self, path, size, directory, category):
        if len(directory) == 2 and size >= 100 * MIB:
            self.root_files[path] = size
        if directory not in self.checked:
            parts = directory.lower().split("\\")
            root = None
            if len(parts) > 2 and parts[1] not in SYSTEM:
                for i, part in enumerate(parts[2:], 2):
                    if part in PROTECT:
                        break
                    if part in PACKAGE or part in MICRO or part in UPDATE or part.endswith("-updater"):
                        root = "\\".join(directory.split("\\")[:i+1])
                        break
            self.checked[directory] = root
        root = self.checked[directory]
        if not root:
            return
        self.files[root] += 1
        self.profiles[root][category[0]] += size
        if root not in self.unsafe:
            rel = path[len(root)+1:].lower()
            if category[0] in SENSITIVE or not CACHE_FILE.fullmatch(rel):
                self.unsafe.add(root)


def _rank(sizes, roots):
    return sorted(roots, key=lambda p: (-sizes[p], p.lower()))


def _member(parts, selected):
    return any(parts[:n] in selected for n in range(1, len(parts)+1))


def _advice(role, base):
    if role == "cache":
        return "已核对缓存位置和全部清单文件的相对路径。", "退出相关应用。优先用内置功能清理缓存。保留账号、历史和站点数据。", "首次打开可能需要重新下载资源。"
    if role == "update":
        return "安装或更新暂存目录，尚未证明是过期副本。", "对照已安装版本和包版本。确认更新已结束。只在存在可用副本时处理重复下载。", "可能中断安装或回退。"
    if role == "logs":
        return "日志、转储或临时工作区可能仍有写入。", "先保存工作并退出应用。保留近期排障记录。使用应用设置或系统临时文件工具逐项复核。", "可能含恢复文件或进行中的任务。"
    if role == "review":
        return "缓存或下载目录，未能证明所有内容均可重建。", "先确认应用和缓存用途。核对离线内容及登录信息。仅使用应用的存储管理选项。", "目录可能包含持久数据。"
    if role == "archive":
        return "用户资料或导出作品，归档价值需本人确认。", "先核对源文件和最新版本。将已完成资料复制到空间足够的目标。验证备份可读后再考虑移除原件。", "可能是唯一副本。"
    if role == "install":
        return "与安装登记或程序目录匹配，包含运行依赖。", "核对使用频率和依赖，备份设置后通过系统应用管理卸载或迁移。", "手删目录可能损坏软件。"
    if base in ("wsl", "docker", "models", "ms-playwright"):
        return "虚拟磁盘、模型或运行环境。", "用对应工具确认引用和导出备份，再通过应用提供的方式迁移。", "可能影响本地环境和模型。"
    return "应用资料、项目、会话或受保护目录。", "保留原件，先在应用中核实用途、备份和迁移选项。", "无法证明可重新生成。"


def summarize(data, sizes, evidence, installations, unknown=()):
    """Rank disjoint operating targets separately from the per-volume accounting."""
    coverage = data["coverage"]
    inconsistent = any(coverage.get(k) for k in ("duplicates", "malformed", "unknown_size_files",
                                                  "size_conflicts", "suspect", "reused", "partial"))
    details = coverage.get("drives_detail", [])
    isolated = (coverage.get("unknown_size_files", 0) > 0 and
                sum(r.get("unknown_size_files", 0) for r in details) == coverage["unknown_size_files"]
                and not any(coverage.get(k) for k in ("duplicates", "malformed", "size_conflicts",
                                                      "suspect", "reused", "limited", "errors")))
    unaffected = {r["drive"][:2].lower() for r in details
                  if isolated and r.get("drive") and r.get("source") == "everything"
                  and r.get("status") == "ok" and not r.get("partial") and not r.get("unknown_size_files")}
    options = []
    ranks, volumes, breakdown = [], [], defaultdict(list)
    managed = defaultdict(list)
    times = {v["drive"][:2].lower(): v.get("data_captured_at") for v in coverage.get("drives_detail", [])}
    drive_roots = sorted(d for d in sizes if re.fullmatch(r"[A-Za-z]:", d))
    children = defaultdict(list)
    unknown = set(unknown)
    for path, n in sizes.items():
        if ((n < 8 * MIB and path not in evidence.files) or n <= 0
                or path in unknown or not re.match(r"^[A-Za-z]:\\", path)):
            continue
        parts = path.lower().split("\\")
        base = parts[-1]
        tip = MANAGED.get(path[3:].lower())
        if tip:
            managed[parts[0]].append(dict(path=path, bytes=n, advice=tip))
        if len(parts) == 2:
            children[parts[0]].append(path)
        if n >= 200 * MIB and (
            len(parts) == 4 and parts[1] == "users" and base != "appdata"
            or len(parts) == 6 and parts[1] == "users" and parts[3] == "appdata"
            or len(parts) == 3 and parts[1] in ("programdata", "program files", "program files (x86)", "windows")
            or len(parts) == 3 and parts[1] not in SYSTEM | SHARED
        ):
            breakdown[parts[0]].append(path)
        if parts[1] in SYSTEM or any(x in parts for x in (".git", "$recycle.bin")):
            continue
        role = None
        app, _ = inventory.owner(path)
        reg = installations.roots.get(path.lower())
        if path in evidence.files:
            if (PROFILE_CACHE.fullmatch(path.lower()) and path not in evidence.unsafe
                    and (not inconsistent or parts[0] in unaffected)
                    and not safety.inventory_reason(path) and not any(x in ("", ".", "..") for x in parts)):
                role = "cache"
            elif base in UPDATE or base.endswith("-updater") or base in ("extensions_crx_cache", "crx_cache"):
                role = "update"
            elif base in MICRO:
                role = "logs"
            else:
                role = "review"
            if (any(p in PROTECT for p in parts[:-1]) or safety.inventory_reason(path)
                    or "\\appdata\\" not in path.lower() and base in MICRO | {"cache", "caches"}
                    or any(r in SENSITIVE for r in evidence.profiles[path])):
                role = "protected"
        elif n >= 250 * MIB:
            if (len(parts) == 4 and parts[1] == "users" and base in ("downloads", "desktop", "videos")
                    or parts[-2:] == [".codex", "visualizations"]):
                role = "archive"
            elif base in ("windowsapps", "common files", "package cache"):
                role = "protected"
            elif reg:
                role = "install"
            elif base in PROTECT or (len(parts) == 4 and parts[1] == "users" and base.startswith(".")):
                role = "protected"
            elif len(parts) == 6 and parts[1] == "users" and parts[3] == "appdata" and base != "programs":
                role = "protected"
            elif len(parts) == 3 and parts[1] in ("program files", "program files (x86)"):
                role = "install"
        if not role or role == "protected" and n < 100 * MIB:
            continue
        priority = 0 if role == "cache" else 2 if role in ("install", "protected") else 1
        options.append((priority, -n, path, role, reg[0] if reg else app))
    # Select action leaves before bulky containers. Do not count a parent in a different tier.
    chosen, parents = set(), set()
    limits = Counter()
    substantial = {p[:2].lower() for _, neg, p, _, _ in options if -neg >= 8 * MIB}
    for _, neg, path, role, app in sorted(options):
        parts = tuple(path.lower().split("\\"))
        if parts[0] in substantial and -neg < 8 * MIB:
            continue
        tier = "green" if role == "cache" else "red" if role in ("install", "protected") else "yellow"
        key = (parts[0], tier)
        if limits[key] >= {"green": 40, "red": 24, "yellow": 30}[tier]:
            continue
        if parts in parents or _member(parts, chosen):
            continue
        chosen.add(parts)
        parents.update(parts[:i] for i in range(1, len(parts)))
        limits[key] += 1
        base = inventory.base_of(path)
        why, action, risk = _advice(role, base.lower())
        if not app and base.lower() in MICRO | PACKAGE | UPDATE:
            app = inventory.base_of(inventory.parent_of(path))
        label = f"{app} · {base}" if app and app.lower() != base.lower() else base
        row = dict(path=path, name=label, kind="directory", size_bytes=-neg, role=role,
                   source="本轮清单按路径汇总", scan_id=data["scan_id"],
                   measured_at=times.get(parts[0]) or data["scan_finished_at"], is_estimate=True,
                   confidence="medium", content_profile=why, risk=risk)
        if path in evidence.files:
            row.update(files=evidence.files[path], content_profile=f"{evidence.files[path]:,} 个文件。{why}")
        if tier == "green":
            row.update(recommended_action=action, auto_reclaim="使用后会再次生成。")
        elif tier == "yellow":
            row.update(why_manual=why, disposal=action)
        else:
            row.update(why_keep=why, indirect_release=action)
        data[tier].append(row)
    for drive in drive_roots:
        v = next((v for v in data["system"].get("volumes", []) if v["mount"][:2].lower() == drive.lower()), {})
        top = _rank(sizes, children[drive.lower()])
        summary = dict(mount=drive, observed_bytes=sizes[drive], used_bytes=v.get("used_bytes"),
                       free_bytes=v.get("free_bytes"), groups=[], locations=[], system=[],
                       managed=sorted(managed[drive.lower()], key=lambda row: -row["bytes"]))
        for p in top[:12]:
            summary["groups"].append(dict(path=p, bytes=sizes[p]))
        for p in top:
            if inventory.base_of(p).lower() in SYSTEM and sizes[p] >= 100 * MIB:
                summary["system"].append(dict(path=p, bytes=sizes[p]))
            if inventory.base_of(p).lower() in SYSTEM or sizes[p] >= GIB:
                ranks.append(dict(path=p, bytes=sizes[p], note="系统管理，请勿手删" if p.lower().split("\\")[1] in SYSTEM else "一级目录合计"))
        for p in _rank(sizes, breakdown[drive.lower()])[:40]:
            summary["locations"].append(dict(path=p, bytes=sizes[p]))
        for p, n in evidence.root_files.items():
            if p[:2].lower() == drive.lower() and p.lower().endswith(".sys"):
                summary["system"].append(dict(path=p, bytes=n))
        volumes.append(summary)
    ranks.extend(dict(path=p, bytes=n, note="卷根目录大文件，系统文件请勿手删") for p,n in evidence.root_files.items())
    data["top5"] = sorted(ranks, key=lambda r: -r["bytes"])[:80]
    data["storage_review"] = {"volumes": volumes, "matched_installations": sum(
        bool(installations.roots.get(p.lower())) for p in sizes if p[:2].lower() in installations.drives),
        "considered": len(options), "listed": len(chosen)}
    data["summary"] = dict(
        overview=[f"按用途筛选 {len(options):,} 个目录，分级展示 {len(chosen)} 个互不包含的重点目录。"
                  "仅依据路径和文件元数据分析，未授予删除权限。"],
        priority=["先检查缓存与过期更新下载，再核对可归档的作品。应用、模型及用户资料请在对应工具中管理。"],
        long_term=["目录逻辑量受硬链接、压缩和索引覆盖影响。卷已用量与清单之差无法直接推算垃圾大小。"])
    for vol in volumes:
        mount = vol["mount"]
        by_role = Counter()
        for row in data["yellow"]:
            if row["path"][:2].lower() == mount.lower():
                by_role[row["role"]] += row["size_bytes"]
        labels = {"archive": "个人资料及作品", "logs": "日志与临时目录",
                  "update": "更新相关目录", "review": "其他缓存线索"}
        if by_role:
            groups = [labels[k] + " " + amount(n) for k, n in by_role.most_common()]
            data["summary"]["priority"].append(mount + " 黄灯包含" + "、".join(groups) + "。各项均需复核。")


def describe(data, scan, ephemeral):
    report = data["storage_review"]
    notes = data["notices"]
    artifacts = scan.get("temp_artifacts", {}).get("files", [])
    if artifacts:
        report["inventory_bytes"] = sum(i["size_kb"] for i in artifacts) * 1024
        report["temporary"] = ephemeral
        status = "仅本次分析期间使用" if ephemeral else "仍保留供复核"
        notes.append(f"本次清单约 {amount(report['inventory_bytes'])}，{status}。卷余量采自导出完成时。")
    for detail in data["coverage"].get("drives_detail", []):
        for fail in detail.get("fallbacks", []):
            notes.append(f"{detail['drive'][:2]} {fail['source']} {fail['reason']}，改用 {detail.get('source') or '其他来源失败'}。")
    if report["matched_installations"]:
        data["summary"]["overview"].append(
            f"安装登记有 {report['matched_installations']} 个目录与本轮清单吻合。"
            "程序目录与用户资料分开统计，未归属应用的文件仍纳入总量。")
    for vol in report["volumes"]:
        if vol.get("direct"):
            direct = vol["direct"]
            links = direct.get("large_hardlink_bytes", 0)
            if links:
                vol["hardlink_note"] = (
                    "直读中，至少 1 MiB 的文件存在 " + amount(links)
                    + " 重复硬链接路径计量。移除其中一条路径不保证释放数据块。")
            data["summary"]["overview"].append(
                f"{vol['mount']} 文件系统直读 {direct['files']:,} 个文件，"
                f"遇到 {direct['denied']} 次访问拒绝，跳过 {direct['links_skipped']:,} 个重解析点或链接。"
                "直读与索引采集时刻和访问权限不同。")
        lead = vol["locations"][:3]
        if lead:
            data["summary"]["overview"].append(
                vol["mount"] + " 大目录包括 " + "、".join(
                    inventory.base_of(r["path"]) + " " + amount(r["bytes"]) for r in lead) + "。")
