# -*- coding: utf-8 -*-
"""inventory.py —— Inventory 模式的唯一数据访问层（storage-analyzer 0.4.0）

两种数据访问模式必须分清，不能混用：

- **Inventory 模式**（本模块）：只读已有 CSV 清单，在内存里建目录树、做聚合、
  下钻、画像。快、可复现，但数据是「导出那一刻」的。
- **Live Probe 模式**（probe.py / environment.py）：读真实文件系统——权限、占用、
  路径类型是否变化、文件是否还在。慢，但是「现在」的。

改造前 rules / registry / apps / orphan 各自复制了一份 CSV 解析与建树代码
（4 份 load_csv + 3 份 build_tree），口径容易漂移，百万级清单被重复遍历 4-5 次。
本模块把解析、建树、路径父子关系收敛成一份实现，四个模块改为调用这里。

CSV 格式：`"路径",大小`（Everything / WizTree / walk 导出统一格式，无表头）。
"""
import csv
import glob
import os
import re
import sys
import time

# ---------------------------------------------------------------------------
# 路径父子关系（不依赖运行平台，Windows 风格 CSV 在 Linux 上也能正确建树）
# ---------------------------------------------------------------------------


def sep_of(d):
    return "/" if d.startswith("/") else "\\" if "\\" in d else ("/" if "/" in d else os.sep)


def split_parts(d):
    return [x for x in d.replace("/", "\\").split("\\") if x]


def parent_of(d):
    """父目录；到顶层（盘符 / 单段）返回 ""。

    百万级清单里这是最热的函数，用 rfind 走快路径（不再 split_parts）：
    纯字符串操作，单次约 0.3µs，比原来的分段解析快一个数量级。"""
    i = -1 if d.startswith("/") else d.rfind("\\")
    j = d.rfind("/")
    if j > i:
        i = j
    if i <= 0:
        return ""
    head = d[:i]
    # "C:\\a" 的父节点是盘符根 "C:"；但 "C:" 自己是顶层
    if len(head) == 2 and head[1] == ":":
        return head
    return head


def ancestors(d):
    """自身 + 所有祖先（从近到远）。"""
    out = []
    cur = d
    guard = 0
    while cur and guard < 64:
        out.append(cur)
        nxt = parent_of(cur)
        if nxt == cur:
            break
        cur = nxt
        guard += 1
    return out


def base_of(p):
    sep = sep_of(p)
    return p.rsplit(sep, 1)[-1] if sep in p else p


# 用户个人数据目录名（与运行平台无关：Windows CSV 在 macOS/Linux 上也能识别）
USER_DATA_DIR_NAMES = {
    "desktop", "documents", "pictures", "videos", "music", "downloads",
    "favorites", "contacts", "saved games", "links", "searches",
    "documents and settings", "onedrive", "movies", "public", "sites",
}


def user_data_dir_name(d):
    """按路径形态判断是否位于「用户个人数据目录」，返回该目录名或 None。

    只看字符串，不碰文件系统；用于跨平台分析导出的清单（inspector / growth）。
    保护判定仍由 safety.protected_reason 对实际路径负责，这里只做分类提示。"""
    parts = [x.lower() for x in split_parts(d)]
    if not parts:
        return None
    # Windows: ...\Users\<name>\Documents\...
    if "users" in parts:
        i = len(parts) - 1 - parts[::-1].index("users")
        if len(parts) > i + 2:
            name = parts[i + 2]
            if name in USER_DATA_DIR_NAMES or name.startswith("onedrive"):
                return name
    # POSIX: /home/<name>/Documents 或 /Users/<name>/Documents
    if parts[0] in ("home", "users") and len(parts) >= 3:
        name = parts[2]
        if name in USER_DATA_DIR_NAMES:
            return name
    return None


# ---------------------------------------------------------------------------
# CSV 读取
# ---------------------------------------------------------------------------


def iter_rows(csv_path):
    """按 CSV 记录读取，保留带逗号、双引号、回车或换行的文件名。"""
    yield from iter_rows_counted(csv_path, {})


def iter_rows_counted(csv_path, stats):
    for path, size, status in iter_measurements(csv_path, stats):
        if status != "malformed":
            yield path, size if size is not None else 0


def iter_measurements(csv_path, stats=None):
    """同时统计无效记录。Windows 导出的清单可带 BOM，空白行不算错误。"""
    if stats is None:
        stats = {}
    stats.setdefault("malformed", 0)
    stats.setdefault("unknown_size_files", 0)
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace", newline="") as f:
        reader = csv.reader(f, strict=True)
        while True:
            try:
                fields = next(reader)
                if not fields or (len(fields) == 1 and not fields[0].strip()):
                    continue
                if len(fields) < 2:
                    raise ValueError("missing size")
                # Some legacy producers did not quote paths containing commas.
                path = fields[0] if len(fields) == 2 else ",".join(fields[:-1])
                if not path or "\x00" in path or "\ufffd" in path:
                    raise ValueError("invalid path")
                size = int(fields[-1])
            except StopIteration:
                return
            except (ValueError, csv.Error):
                stats["malformed"] += 1
                yield None, None, "malformed"
                continue
            if 0 <= size < 2 ** 63:
                yield path, size, "known"
            else:
                stats["unknown_size_files"] += 1
                yield path, None, "invalid_size"


def resolve_csvs(arg_csv):
    """--csv 可传多个；缺省自动发现 TEMP 下的 scan_*.csv，避免单盘误判。"""
    if arg_csv:
        return list(arg_csv)
    temp = os.environ.get("TEMP") or os.environ.get("TMP") or "."
    found = sorted(glob.glob(os.path.join(temp, "scan_*.csv")))
    return found or [os.path.join(temp, "scan_C.csv")]


def csv_identity(path):
    """CSV 身份：路径 + 字节数 + mtime + 年龄。复用旧清单前必须核对。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {
        "path": os.path.abspath(path),
        "size_bytes": st.st_size,
        "mtime": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(st.st_mtime)),
        "age_hours": round((time.time() - st.st_mtime) / 3600.0, 2),
    }


def load_rows(paths, quiet=False):
    """读多个 CSV -> ([(路径, 大小)], 实际读取数)。缺失文件只告警不中断。"""
    rows = []
    used = 0
    for p in paths:
        if not os.path.exists(p):
            if not quiet:
                print("CSV 不存在，跳过: %s" % p, file=sys.stderr)
            continue
        used += 1
        rows.extend(iter_rows(p))
    return rows, used


def rows_to_direct(rows):
    """文件清单 -> {目录: 直接文件字节}。"""
    direct = {}
    for p, sz in rows:
        d = parent_of(p)
        direct[d] = direct.get(d, 0) + sz
    return direct


def build_tree(direct):
    """直接文件大小 -> 全树大小（先补齐祖先，再按路径长度降序传播）。"""
    tree = dict(direct)
    for d in list(direct):
        for a in ancestors(d):
            tree.setdefault(a, 0)
    for d in sorted(tree, key=len, reverse=True):
        if tree[d] == 0 and d not in direct:
            continue
        parent = parent_of(d)
        if parent and parent in tree and parent != d:
            tree[parent] += tree[d]
    return tree


def load_direct(paths, quiet=False):
    direct, used = {}, 0
    for p in paths:
        if not os.path.exists(p):
            if not quiet:
                print("CSV 不存在，跳过: %s" % p, file=sys.stderr)
            continue
        used += 1
        for d, sz in rows_to_direct(iter_rows(p)).items():
            direct[d] = direct.get(d, 0) + sz
    return direct, used


def load_tree(paths, quiet=False):
    """多盘 CSV -> (全树, 直接大小, 实际读取数)。"""
    direct, used = load_direct(paths, quiet=quiet)
    return build_tree(direct), direct, used


def children_index(tree):
    """{父目录: [子目录...]}，下钻用，避免每次全表扫描。"""
    idx = {}
    for d in tree:
        p = parent_of(d)
        if p and p != d:
            idx.setdefault(p, []).append(d)
    return idx


def dir_children(tree, index, path, min_bytes=0, limit=200):
    """某个目录的直接子目录（按大小降序）。"""
    kids = index.get(path) or []
    out = [(d, tree.get(d, 0)) for d in kids if tree.get(d, 0) >= min_bytes]
    out.sort(key=lambda x: -x[1])
    return out[:limit]


# ---------------------------------------------------------------------------
# 文件类型画像
# ---------------------------------------------------------------------------

# 扩展名 -> (性质提示, 可信度, 说明)。只是提示，不参与清理决策：
# 扩展名不能代表文件性质，.db 可能是缓存也可能是核心库，.log 可能能删也可能是
# 唯一的诊断记录。决策必须回到「哪个目录、哪个应用、什么内容」。
EXT_HINTS = {
    ".tmp": ("cache_like", "medium", "临时文件，通常可再生"),
    ".temp": ("cache_like", "medium", "临时文件，通常可再生"),
    ".cache": ("cache_like", "medium", "缓存文件"),
    ".crx": ("cache_like", "medium", "扩展安装包缓存"),
    ".dmp": ("diagnostic", "medium", "崩溃转储，删了不影响功能"),
    ".log": ("ambiguous", "unknown", "日志：可能是纯运行日志，也可能是唯一诊断记录"),
    ".db": ("ambiguous", "unknown", "数据库：可能是缓存，也可能是应用核心数据"),
    ".sqlite": ("ambiguous", "unknown", "数据库：可能是缓存，也可能是应用核心数据"),
    ".sqlite3": ("ambiguous", "unknown", "数据库：可能是缓存，也可能是应用核心数据"),
    ".pak": ("app_resource", "medium", "应用资源包，删除会导致应用缺资源"),
    ".dll": ("app_binary", "high", "程序组件"),
    ".exe": ("app_binary", "high", "可执行文件"),
    ".sys": ("system", "high", "系统组件"),
    ".docx": ("user_data", "high", "用户文档"),
    ".xlsx": ("user_data", "high", "用户表格"),
    ".pptx": ("user_data", "high", "用户演示文稿"),
    ".pdf": ("user_data", "high", "用户文档"),
    ".txt": ("user_data", "medium", "文本，可能是用户笔记也可能是配置"),
    ".jpg": ("user_data", "high", "用户照片"),
    ".jpeg": ("user_data", "high", "用户照片"),
    ".png": ("user_data", "medium", "图片，可能是截图也可能是素材"),
    ".mp4": ("user_data", "high", "用户视频"),
    ".mkv": ("user_data", "high", "用户视频"),
    ".mp3": ("user_data", "high", "用户音频"),
    ".zip": ("archive", "medium", "压缩包：可能是安装包、备份，也可能是用户归档"),
    ".7z": ("archive", "medium", "压缩包"),
    ".rar": ("archive", "medium", "压缩包"),
    ".iso": ("archive", "medium", "镜像文件"),
}


def ext_of(path):
    base = base_of(path)
    i = base.rfind(".")
    if i <= 0:
        return "(无扩展名)"
    return base[i:].lower()


def classify_ext(ext):
    """-> {"kind", "confidence", "note"}；未知扩展名一律 unknown。"""
    kind, conf, note = EXT_HINTS.get(ext, ("unknown", "unknown",
                                           "扩展名不足以判断性质"))
    return {"kind": kind, "confidence": conf, "note": note}


def file_type_profile(rows, top_n=25, max_dirs=3):
    """按扩展名统计：数量 / 总大小 / 最大文件 / 主要分布目录 / 性质提示。

    事实部分（数量、大小、最大文件、分布目录）来自清单实测；
    性质部分只是提示，带可信度，不参与清理决策。
    """
    stats = {}
    for p, sz in rows:
        ext = ext_of(p)
        st = stats.get(ext)
        if st is None:
            st = stats[ext] = {"count": 0, "bytes": 0, "max_path": "",
                               "max_size": 0, "dirs": {}}
        st["count"] += 1
        st["bytes"] += sz
        if sz > st["max_size"]:
            st["max_size"] = sz
            st["max_path"] = p
        d = parent_of(p)
        st["dirs"][d] = st["dirs"].get(d, 0) + sz
    out = []
    for ext, st in stats.items():
        top_dirs = sorted(st["dirs"].items(), key=lambda x: -x[1])[:max_dirs]
        out.append({
            "ext": ext,
            "count": st["count"],
            "bytes": st["bytes"],
            "max_file": {"path": st["max_path"], "bytes": st["max_size"]},
            "top_dirs": [{"path": d, "bytes": b} for d, b in top_dirs],
            "hint": classify_ext(ext),
        })
    out.sort(key=lambda x: -x["bytes"])
    return {
        "total_files": sum(x["count"] for x in out),
        "total_bytes": sum(x["bytes"] for x in out),
        "types": out[:top_n],
        "truncated": len(out) > top_n,
        "note": "扩展名不能代表文件性质：性质字段只是提示，清理决策必须回到目录与内容",
    }


# ---------------------------------------------------------------------------
# 应用级存储画像
# ---------------------------------------------------------------------------

# 路径标记 -> 应用名。命中即给出证据（命中的标记 + 所在前缀），不保证覆盖所有应用。
APP_MARKERS = [
    ("Chrome", ["\\google\\chrome\\", "/google/chrome/"]),
    ("Edge", ["\\microsoft\\edge\\", "/microsoft/edge/"]),
    ("Firefox", ["\\mozilla\\firefox\\", "/mozilla/firefox/"]),
    ("WeChat", ["\\tencent\\xwechat\\", "\\tencent\\wechat\\", "\\wechat files\\",
                "\\weixin\\"]),
    ("QQ", ["\\tencent\\qq\\", "\\tencent files\\"]),
    ("VSCode", ["\\microsoft vs code\\", "\\visual studio code\\", "\\.vscode\\"]),
    ("Cursor", ["\\cursor\\"]),
    ("Trae", ["\\trae\\", "\\trae-cn\\"]),
    ("JetBrains", ["\\jetbrains\\"]),
    ("Docker", ["\\.docker\\", "\\docker\\"]),
    ("npm", ["\\npm-cache\\", "\\.npm\\", "\\npm\\node_modules\\"]),
    ("Python", ["\\python\\"]),
    ("Hermes", ["\\hermes\\"]),
    ("pnpm", ["\\pnpm\\", "\\.pnpm-store\\", "\\pnpm-cache\\"]),
    ("pip", ["\\pip\\cache\\", "\\.cache\\pip\\"]),
    ("Gradle", ["\\.gradle\\"]),
    ("Maven", ["\\.m2\\"]),
    ("Cargo", ["\\.cargo\\", "\\.rustup\\"]),
    ("Playwright", ["\\ms-playwright\\"]),
    ("Qoder", ["\\.qoder-versions\\", "\\.qoder\\"]),
    ("Ollama", ["\\.ollama\\", "\\ollama\\models\\"]),
    ("Steam", ["\\steam\\"]),
    ("Adobe", ["\\adobe\\"]),
    ("Office", ["\\microsoft office\\", "\\microsoft\\office\\"]),
]

# Only recognize ambiguous product names directly under a known data/install
# root. A project called "code" or a video folder called "douyin" is not evidence.
_APP_ROOT = re.compile(
    r"^(?:[a-z]:)?\\(?:(?:users|home)\\[^\\]+\\)?"
    r"(?:(?:appdata\\(?:local(?:\\programs)?|roaming|locallow)|program files(?: \(x86\))?"
    r"|applications|apps|library\\(?:application support|caches|logs|containers)|\.config|\.cache|\.local\\share)\\)"
    r"([^\\]+)(?:\\|$)")
_HOME_ROOT = re.compile(r"^(?:[a-z]:)?\\(?:users|home)\\[^\\]+\\(\.[^\\]+)(?:\\|$)")
_APP_NAMES = {
    "visual studio code": "VSCode", "visual studio code - insiders": "VSCode",
    "code": "VSCode", "code - insiders": "VSCode", "google-chrome": "Chrome",
    "microsoft-edge": "Edge", "microsoft edge": "Edge", "com.google.chrome": "Chrome",
    "doubao": "豆包", "douyin": "抖音", "bilibili": "哔哩哔哩",
    "obsidian": "Obsidian", "workbuddy": "WorkBuddy", "ollama": "Ollama",
    "orca": "Orca", "orca-updater": "Orca", "qoder": "Qoder", "qoder cn": "Qoder",
    "qoder ide": "Qoder", "nvidia": "NVIDIA", "nvidia corporation": "NVIDIA",
    "claude": "Claude", "codex": "Codex", "com.anthropic.claudefordesktop": "Claude",
    "wsl": "WSL", "dingtalk": "钉钉", "zotero": "Zotero",
}

INSTALL_MARKERS = ("\\program files\\", "\\program files (x86)\\",
                   "\\appdata\\local\\programs\\", "\\windowsapps\\")

# 分类规则：按顺序匹配，先命中先算。证据 = 命中的标记。
CATEGORY_RULES = [
    ("database", ["\\indexeddb\\", "\\local storage\\", "\\session storage\\",
                  "\\leveldb\\", "\\database\\", "\\databases\\"]),
    ("user_data", ["\\local extension settings\\", "\\sync extension settings\\", "\\attachments\\",
                   "\\extension state\\", "\\documents\\", "\\media\\", "\\msg\\"]),
    ("mixed", ["\\service worker\\", "\\blob_storage\\", "\\cachestorage\\"]),
    ("runtime", ["\\extensions\\", "\\node_modules\\", "\\.venv\\", "\\venv\\"]),
    ("update_residue", ["\\update\\", "\\updates\\", "\\autoupdate\\", "\\auto-updater\\",
                        "\\squirrel\\", "\\installer\\", "\\setup\\", "\\patch\\", "\\upgrade_files\\"]),
    ("logs", ["\\logs\\", "\\log\\"]),
    ("crash_dump", ["\\crashdumps\\", "\\crash reports\\", "\\crashpad\\"]),
    ("cache", ["\\code cache\\", "\\gpucache\\", "\\shadercache\\", "\\grshadercache\\",
               "\\dawncache\\", "\\cacheddata\\", "\\cache\\", "\\caches\\",
               "\\webview2cache\\", "\\jcef_cache\\", "\\imagecache\\"]),
    ("downloads", ["\\downloads\\", "\\download\\"]),
]

DB_EXTS = {".db", ".sqlite", ".sqlite3", ".sdf", ".edb"}


def _match_marker(low, markers):
    for m in markers:
        i = low.find(m)
        if i >= 0:
            return m, i
    return None, -1


def _with_sep(low):
    """标记表都写成 `\\xxx\\`（前后都带分隔符）。目录路径本身没有尾分隔符时，
    末尾的那一段会被漏判（如 `...\\Roaming\\npm-cache` 识别不出 npm），
    所以匹配前先补一个分隔符。"""
    return low if low.endswith(("\\", "/")) else low + "\\"


def owner(path):
    if path.startswith("/") and "\\" in path:
        # A backslash is a valid filename character on POSIX, never a directory separator.
        return None, 0
    low = path.lower().replace("/", "\\")
    home = _HOME_ROOT.match(low)
    root = _APP_ROOT.match(low)
    if "\\xwechat_files" in low:
        chat = re.match(r"^[a-z]:\\(?:[^\\]+\\){0,3}xwechat_files(?=\\|$)", low)
        if chat:
            return "WeChat", chat.end()
    if home and home[1] in (".claude", ".codex", ".ollama", ".workbuddy", ".workbuddy-ai", ".vscode"):
        product = {".workbuddy": "WorkBuddy", ".workbuddy-ai": "WorkBuddy",
                   ".vscode": "VSCode"}.get(home[1], home[1][1:].title())
        return product, home.end(1)
    if root:
        product = root[1].removesuffix(".app")
        if product in _APP_NAMES:
            return _APP_NAMES[product], root.end(1)
    if not (root or home):
        return None, 0
    start = (root or home).start(1) - 1
    tail = _with_sep(low[start:])
    if tail.startswith("\\.cache\\"):
        start += len("\\.cache")
        tail = _with_sep(low[start:])
    for name, markers in APP_MARKERS:
        for marker in markers:
            if tail.startswith(marker):
                return name, start + len(marker) - 1
    return None, 0


def app_of(path):
    name, end = owner(path)
    if name:
        return name, "应用目录 " + base_of(path[:end]), "high"
    return None, "", "unknown"


PROTECTED_ROLES = frozenset({
    "mixed", "database", "user_data", "rollback_backup", "session", "archive", "runtime", "model",
})


_PRIVATE = {"cookies", "login data", "preferences", "secure preferences", "bookmarks",
            "history", "web data", "local state", "auth.json", "credentials.json", ".env"}


def file_category(name, fallback):
    if fallback[0] in ("session", "archive", "rollback_backup"):
        return fallback
    if name in _PRIVATE or name.removesuffix("-journal") in _PRIVATE:
        return "user_data", "账号或设置", "high"
    if name.endswith((".db", ".sqlite", ".sqlite3", ".sdf", ".edb", "-wal", "-shm", "-journal")):
        return "database", "数据库或侧文件", "high"
    if fallback[0] in ("other", "cache", "install", "downloads"):
        if fallback[0] == "downloads" and name.endswith((".exe", ".msix", ".appx")):
            return "update_residue", "独立下载包", "medium"
        if name.endswith((".msi", ".pkg", ".dmg", ".crdownload", ".part")):
            return "update_residue", "安装或下载载荷", "medium"
        if name.endswith((".log", ".dmp")):
            return ("logs" if name.endswith(".log") else "crash_dump"), "日志或转储", "medium"
    return fallback


def directory_category(path, app, end):
    low = _with_sep(path.lower().replace("/", "\\"))
    if app == "WeChat" and "\\xwechat_files\\" in low:
        return "user_data", "微信用户资料", "high"
    if app == "Ollama" and "\\updates_v2\\" in low:
        return "update_residue", "更新暂存目录", "medium"
    if app in ("Codex", "Claude", "Ollama", "WorkBuddy", "Playwright"):
        import ai_profiles
        role = ai_profiles.match(app, low[end:].strip("\\").split("\\"))
        if role:
            return role, "工具目录结构", "medium"
    if re.search(r"\\appdata\\local\\temp\\scoped_dir[0-9_.-]+\\crx_install\\", low):
        return "extension_staging", "临时扩展安装结构，来源待核实", "medium"
    for cat, markers in CATEGORY_RULES:
        marker, i = _match_marker(low, markers)
        if marker:
            return cat, "路径包含 " + marker.strip("\\/"), "medium"
    if any(m in low for m in INSTALL_MARKERS):
        return "install", "位于安装目录", "high"
    return "other", "无匹配规则", "unknown"


def category_of(path):
    return file_category(base_of(path).lower(), directory_category(path, *owner(path)))


def classify_row(path, cache, installations=None):
    directory = parent_of(path)
    info = cache.get(directory)
    if info is None:
        app, end = owner(directory)
        match = installations.lookup(directory) if installations else None
        if match and (not app or len(match[1]) > end):
            app, root, source = match
            category = directory_category(directory, app, len(root))
            if category[0] in ("other", "install"):
                category = ("install", source, "medium")
            info = app, root, category
        else:
            info = app, directory[:end], directory_category(directory, app, end)
        cache[directory] = info
    app, root, coarse = info
    name = path[len(directory)+1:].lower()
    category = file_category(name, coarse)
    if app in ("Claude", "Codex") and name == "history.jsonl":
        category = "session", "历史记录", "high"
    return directory, app, root, category


def app_profile(rows, min_bytes=0, limit=40, *, inspector=None, observer=None):
    """按应用组织空间：安装 / 缓存 / 日志 / 下载 / 用户数据 / 数据库 / 更新残留 / 其他。

    每个桶都带证据与可信度；识别不出应用的文件统一进 unknown_app，不硬塞给某个应用。

    性能：app_of / category_of 都是路径前缀判断，同一目录下成千上万个文件结论相同，
    所以按目录缓存（百万级清单从 ~10µs/行降到 ~2µs/行）。
    """
    apps = {}
    cache = {}
    installations = getattr(observer, "installations", None)
    for p, sz in rows:
        d, name, root, category = classify_row(p, cache, installations)
        if inspector is not None:
            inspector.add(p, sz, category)
        if observer is not None:
            observer.add(p, sz, d, name, root, category)
        key = name or "unknown_app"
        ent = apps.get(key)
        if ent is None:
            ent = apps[key] = {"app": key, "identified": bool(name),
                               "evidence": "应用目录 " + base_of(root) if root else "",
                               "confidence": "high" if name else "unknown",
                               "bytes": 0, "files": 0, "categories": {}}
        ent["bytes"] += sz
        ent["files"] += 1
        cat, cev, cconf = category
        c = ent["categories"].get(cat)
        if c is None:
            c = ent["categories"][cat] = {"bytes": 0, "files": 0,
                                          "evidence": cev, "confidence": cconf}
        c["bytes"] += sz
        c["files"] += 1
    unattributed = apps.get("unknown_app", {})
    identified_bytes = sum(entry["bytes"] for entry in apps.values() if entry["identified"])
    out = []
    for ent in apps.values():
        if ent["bytes"] < min_bytes:
            continue
        ent["categories"] = dict(sorted(ent["categories"].items(),
                                        key=lambda kv: -kv[1]["bytes"]))
        out.append(ent)
    out.sort(key=lambda x: (not x["identified"], -x["bytes"]))
    return {
        "apps": out[:limit],
        "identified_bytes": identified_bytes,
        "unassigned_bytes": unattributed.get("bytes", 0),
        "unassigned_files": unattributed.get("files", 0),
        "truncated": len(out) > limit,
        "note": "应用归属按路径标记识别，可能漏判或误判；unknown_app 不代表无主，"
                "只代表没有可靠标记。类别同样只是提示，清理决策必须回到内容与规则。",
    }
