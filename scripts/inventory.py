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
import glob
import os
import re
import sys
import time

# ---------------------------------------------------------------------------
# 路径父子关系（不依赖运行平台，Windows 风格 CSV 在 Linux 上也能正确建树）
# ---------------------------------------------------------------------------


def sep_of(d):
    return "\\" if "\\" in d else ("/" if "/" in d else os.sep)


def split_parts(d):
    return [x for x in d.replace("/", "\\").split("\\") if x]


def parent_of(d):
    """父目录；到顶层（盘符 / 单段）返回 ""。

    百万级清单里这是最热的函数，用 rfind 走快路径（不再 split_parts）：
    纯字符串操作，单次约 0.3µs，比原来的分段解析快一个数量级。"""
    i = d.rfind("\\")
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


def _parse_line(line):
    """单行 -> (路径, 大小)；畸形行返回 None。"""
    line = line.rstrip("\r\n")
    if not line:
        return None
    try:
        if line.startswith('"'):
            idx = line.rfind('",')
            if idx < 0:
                return None
            p = line[1:idx].replace('""', '"')
            sz = int(line[idx + 2:])
        else:
            p, sz = line.rsplit(",", 1)
            sz = int(sz)
        if sz < 0 or sz >= 2 ** 63:
            sz = 0  # 占位/未知大小，不参与统计
        return p, sz
    except (ValueError, IndexError):
        return None


def iter_rows(csv_path):
    """流式解析 `'"路径",大小'` CSV。

    - utf-8-sig：Everything 导出的 CSV 常带 BOM，按固定列偏移截取路径时 BOM 会顶掉
      开头的引号，导致同一个目录被拆成两个键（实战表现为同组缓存被拆散、漏删）。
    - 清洗 2**64-1（Everything 未知大小占位）、负值、畸形行。
    - 引号内 `""` 还原成 `"`（Windows 路径本身不含引号，但导出器会转义）。
    """
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            row = _parse_line(line)
            if row is not None:
                yield row


def iter_rows_counted(csv_path, stats):
    """同 iter_rows，但把畸形行数记进 stats['malformed']（供 inspect 做错误统计）。"""
    stats.setdefault("malformed", 0)
    with open(csv_path, "r", encoding="utf-8-sig", errors="replace") as f:
        for line in f:
            row = _parse_line(line)
            if row is None:
                if line.strip():
                    stats["malformed"] += 1
                continue
            yield row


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
    ("npm", ["\\npm-cache\\", "\\.npm\\"]),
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
    r"\\(?:appdata\\(?:local(?:\\programs)?|roaming|locallow)|program files(?: \(x86\))?"
    r"|library\\(?:application support|caches)|\.config|\.cache|\.local\\share)"
    r"\\([^\\]+)(?:\\|$)")
_APP_NAMES = {
    "code": "VSCode", "code - insiders": "VSCode", "google-chrome": "Chrome",
    "microsoft-edge": "Edge", "microsoft edge": "Edge", "com.google.chrome": "Chrome",
    "doubao": "豆包", "douyin": "抖音", "bilibili": "哔哩哔哩",
    "obsidian": "Obsidian", "workbuddy": "WorkBuddy", "ollama": "Ollama",
    "orca": "Orca", "orca-updater": "Orca", "qoder": "Qoder", "qoder cn": "Qoder",
    "qoder ide": "Qoder", "nvidia": "NVIDIA", "nvidia corporation": "NVIDIA",
    "wsl": "WSL", "dingtalk": "钉钉", "zotero": "Zotero",
}

INSTALL_MARKERS = ("\\program files\\", "\\program files (x86)\\",
                   "\\appdata\\local\\programs\\", "\\windowsapps\\")

# 分类规则：按顺序匹配，先命中先算。证据 = 命中的标记。
CATEGORY_RULES = [
    ("cache", ["\\code cache\\", "\\gpucache\\", "\\shadercache\\", "\\grshadercache\\",
               "\\dawncache\\", "\\service worker\\", "\\cacheddata\\", "\\blob_storage\\",
               "\\cache\\", "\\caches\\", "\\crashdumps\\", "\\shadercache\\",
               "\\webview2cache\\", "\\jcef_cache\\", "\\imagecache\\"]),
    ("logs", ["\\logs\\", "\\log\\", "\\crash reports\\"]),
    ("update_residue", ["\\update\\", "\\updates\\", "\\autoupdate\\", "\\auto-updater\\",
                        "\\squirrel\\", "\\installer\\", "\\setup\\", "\\patch\\",
                        "\\upgrade_files\\"]),
    ("downloads", ["\\downloads\\", "\\download\\"]),
    ("database", ["\\indexeddb\\", "\\local storage\\", "\\session storage\\",
                  "\\leveldb\\"]),
    ("user_data", ["\\user data\\", "\\users\\", "\\documents\\", "\\media\\",
                   "\\attachments\\", "\\msg\\", "\\profile\\"]),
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


def app_of(path):
    """路径 -> (应用名, 证据, 可信度)。识别不出返回 (None, "", "unknown")。"""
    low = path.lower().replace("/", "\\")
    root = _APP_ROOT.search(low)
    if root and root[1] in _APP_NAMES:
        return _APP_NAMES[root[1]], "应用目录 " + root[0].strip("\\"), "high"
    match_low = _with_sep(low)
    for name, markers in APP_MARKERS:
        m, i = _match_marker(match_low, markers)
        if m:
            evidence = "路径包含标记 %s（位置 %d）" % (m.strip("\\/"), i)
            conf = "high" if any(v in low[:i] for v in
                                 ("appdata", "program files", "users", "home")) else "medium"
            return name, evidence, conf
    return None, "", "unknown"


def category_of(path):
    """路径 -> (类别, 证据, 可信度)。"""
    low = path.lower().replace("/", "\\")
    for cat, markers in CATEGORY_RULES:
        m, i = _match_marker(_with_sep(low), markers)
        if m:
            return cat, "路径包含 %s" % m.strip("\\/"), "medium"
    ext = ext_of(path)
    if ext in DB_EXTS:
        return "database", "扩展名 %s" % ext, "unknown"
    return "other", "无匹配规则", "unknown"


def app_profile(rows, min_bytes=0, limit=40):
    """按应用组织空间：安装 / 缓存 / 日志 / 下载 / 用户数据 / 数据库 / 更新残留 / 其他。

    每个桶都带证据与可信度；识别不出应用的文件统一进 unknown_app，不硬塞给某个应用。

    性能：app_of / category_of 都是路径前缀判断，同一目录下成千上万个文件结论相同，
    所以按目录缓存（百万级清单从 ~10µs/行降到 ~2µs/行）。
    """
    apps = {}
    app_cache, cat_cache = {}, {}
    for p, sz in rows:
        d = parent_of(p)
        hit = app_cache.get(d)
        if hit is None:
            hit = app_cache[d] = app_of(d)
        name, ev, conf = hit
        key = name or "unknown_app"
        ent = apps.get(key)
        if ent is None:
            ent = apps[key] = {"app": key, "identified": bool(name),
                               "evidence": ev, "confidence": conf,
                               "bytes": 0, "files": 0, "categories": {}}
        ent["bytes"] += sz
        ent["files"] += 1
        chit = cat_cache.get(d)
        if chit is None:
            chit = cat_cache[d] = category_of(d)
        cat, cev, cconf = chit
        if cat == "other":
            ext = ext_of(p)
            if ext in DB_EXTS:
                cat, cev, cconf = "database", "扩展名 %s" % ext, "unknown"
        low = p.lower()
        if any(m in low for m in INSTALL_MARKERS):
            cat, cev, cconf = "install", "位于安装目录", "high"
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
