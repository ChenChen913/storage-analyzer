# -*- coding: utf-8 -*-
"""safety.py —— 统一安全执行层（storage-analyzer 0.4.0）

server.py（网页）与 act.py（命令行）共用同一套判断与删除实现，保证「所有实际删除
都经过同一个安全执行机制」。职责：

1. 路径风险分级：系统目录、用户核心数据、应用数据库、登录态、凭据与源码仓库
   一律 L3 拒绝（rm 与 trash 都拒绝），只允许给人工操作建议。
2. 路径形态校验：UNC、网络盘、光驱、``\\\\?\\`` 前缀、盘符根、用户根一律拒绝。
3. 安全删除：永不递归 reparse point（junction / 符号链接），逐项记录失败，
   不使用 shutil.rmtree（它对内层链接的行为随 Python 版本变化）。
4. 身份快照：执行前复核对象类型与身份，缓解 TOCTOU / 路径替换。
5. 授权（grant）：永久删除必须绑定报告指纹 + 精确路径 + 有效期 + 单次使用，
   只存在于服务进程内存，服务重启即失效。

设计约束：纯标准库；非 Windows 平台可导入（Windows 专有判断自动降级）。
"""
import functools
import hashlib
import json
import os
import secrets
import stat
import sys
import threading
import time

IS_WIN = sys.platform.startswith("win")
FILE_ATTRIBUTE_REPARSE_POINT = 0x400

# ---------------------------------------------------------------------------
# 词法规范化（不解析链接）
# ---------------------------------------------------------------------------


@functools.lru_cache(maxsize=8192)
def _win_long_path(p):
    """Windows：把已存在路径里的 8.3 短名展开成长名；失败返回 None。

    GetLongPathNameW 只转换目录项名称，不解析 junction / 符号链接，
    所以不会把「报告里的链接」变成「链接指向的目标」。"""
    try:
        import ctypes
        from ctypes import wintypes
        fn = ctypes.WinDLL("kernel32", use_last_error=True).GetLongPathNameW
        fn.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        fn.restype = wintypes.DWORD
        buf = ctypes.create_unicode_buffer(32768)
        if fn(p, buf, len(buf)):
            return buf.value
    except Exception:
        pass
    return None


def raw_norm(p):
    """报告路径的词法规范形式：统一绝对路径、8.3 短名与大小写，不解析链接。

    白名单与授权都按这个形式匹配，避免「报告列了链接，却连带放行链接指向的目标」。
    不存在的尾部保留原名，只把最近的可解析前缀展开成长名。"""
    p = os.path.abspath(os.path.expanduser(str(p)))
    if IS_WIN:
        tail = []
        cur = p
        while True:
            long_path = _win_long_path(cur)
            if long_path:
                p = os.path.join(long_path, *reversed(tail)) if tail else long_path
                break
            name = os.path.basename(cur)
            parent = os.path.dirname(cur)
            if not name or parent == cur:
                break
            tail.append(name)
            cur = parent
    return os.path.normcase(p)


def _split(p):
    """-> (盘符/根, [段...])；段不含分隔符。"""
    p = os.path.abspath(os.path.expanduser(str(p)))
    drive, rest = os.path.splitdrive(p)
    parts = [x for x in rest.replace("/", os.sep).split(os.sep) if x]
    return drive, parts


# ---------------------------------------------------------------------------
# 路径形态
# ---------------------------------------------------------------------------


def is_unc(p):
    """UNC（\\\\server\\share）或设备路径（\\\\.\\、\\\\?\\）前缀。"""
    if not IS_WIN:
        return False
    s = str(p).replace("/", "\\")
    return s.startswith("\\\\")


def is_extended_prefix(p):
    """``\\\\?\\`` / ``\\\\.\\`` 前缀可以绕过常规规范化，一律不认。"""
    if not IS_WIN:
        return False
    s = str(p).replace("/", "\\").lower()
    return s.startswith("\\\\?\\") or s.startswith("\\\\.\\")


def drive_type(p):
    """返回 fixed / removable / remote / cdrom / ramdisk / unknown。

    非 Windows 或调用失败返回 unknown（不因为探测失败就放行危险操作，
    但也不因为探测失败就拒绝——形态判断另有 UNC 与盘符根兜底）。"""
    if not IS_WIN:
        return "unknown"
    try:
        import ctypes
        root = os.path.splitdrive(os.path.abspath(p))[0] + "\\"
        code = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
        return {0: "unknown", 1: "unknown", 2: "removable", 3: "fixed",
                4: "remote", 5: "cdrom", 6: "ramdisk"}.get(code, "unknown")
    except Exception:
        return "unknown"


def is_reparse_point(path):
    """Windows junction / 符号链接 / 其他 reparse point；macOS 符号链接同样为 True。"""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return _is_reparse_stat(st)


def _is_reparse_stat(st):
    attrs = getattr(st, "st_file_attributes", 0)
    if attrs & FILE_ATTRIBUTE_REPARSE_POINT:
        return True
    return stat.S_ISLNK(st.st_mode)


# ---------------------------------------------------------------------------
# 高危路径保护（L3）
# ---------------------------------------------------------------------------

# 盘符下一级的系统目录名（整棵子树拒绝）
SYSTEM_ROOT_NAMES = {
    "windows", "system32", "syswow64", "winsxs", "$recycle.bin",
    "system volume information", "recovery", "boot", "efi", "perflogs",
}
# Program Files 下的系统级子树
PROGRAM_FILES_NAMES = {"program files", "program files (x86)"}
PROGRAM_FILES_BLOCKED_CHILDREN = {"windowsapps", "common files", "modifiablewindowsapps"}

# 用户根下的个人数据目录（整棵子树拒绝：文档/照片/视频/下载等一律人工处理）
USER_DATA_DIRS = {
    "desktop", "documents", "pictures", "videos", "music", "downloads",
    "favorites", "contacts", "saved games", "links", "searches",
    "documents and settings", "onedrive",
}

# 任意层级出现即拒绝的目录段（应用核心数据 / 凭据 / 源码仓库）
BLOCKED_SEGMENTS = {
    ".git", ".svn", ".hg",
    ".ssh", ".gnupg", ".aws", ".azure", ".kube", ".gcloud", ".docker",
    "xplugin", "applet", "micromsg",
}

# 浏览器 / 应用登录态与用户资料（文件名精确匹配，大小写不敏感）
BLOCKED_FILE_NAMES = {
    "cookies", "cookies-journal", "login data", "login data-journal",
    "web data", "web data-journal", "bookmarks", "bookmarks.bak",
    "history", "history-journal", "preferences", "local state",
    ".npmrc", ".netrc", ".git-credentials", "credentials", "id_rsa",
    "id_ed25519", ".env",
}

# 应用数据根目录本身（只拒根本身，缓存子路径仍可按报告白名单处理）
BLOCKED_APP_ROOTS = {
    ("tencent", "xwechat"), ("tencent", "wechat"), ("tencent", "qq"),
    ("tencent", "qqlive"), ("microsoft", "edge"), ("google", "chrome"),
}

# 这些名字做目录段时太常见，只有在浏览器 User Data 下才拒绝
BROWSER_ONLY_SEGMENTS = {"extensions", "local storage", "indexeddb",
                         "session storage", "sessions"}


def _lower_parts(parts):
    return [p.lower() for p in parts]


def _home():
    """当前用户主目录；抽成函数便于测试替换。"""
    return os.path.abspath(os.path.expanduser("~"))


# POSIX（macOS / Linux）系统目录：项目以 Windows 为主，但 server.py 也在 macOS 上跑，
# 同一套 L3 保护必须成立，否则「未复验的 macOS 分支」会变成最危险的那条路。
POSIX_SYSTEM_ROOTS = {
    "system", "library", "applications", "usr", "bin", "sbin", "etc", "var",
    "private", "dev", "cores", "opt",
}
# 这些根下面装的是用户目录 / 外接卷：只拒根本身与其下一级，更深的路径按 home 规则判
POSIX_CONTAINER_ROOTS = {"users", "home", "volumes"}
POSIX_USER_DIRS = {"documents", "downloads", "desktop", "pictures", "movies",
                   "music", "public", "sites"}


def _common_tail(p, parts, low, repo_cache=None, check_repo=True):
    """与平台无关的尾部判断：凭据/源码段、登录态文件、浏览器用户数据、.git 祖先。

    repo_cache：批量分类时传入的 dict，用来缓存「某目录是否在源码仓库内」。
    高危判断本身有 12 次 isdir 系统调用，百万级清单逐文件调用会把性能拖垮；
    传 None（删除前的安全检查）时**不缓存**，每次都按当前文件系统状态判。
    check_repo=False：只做纯词法判断，用于分析「来自另一台机器、本机不存在」的清单路径。"""
    for seg in low:
        if seg in BLOCKED_SEGMENTS:
            return "受保护目录段（%s）：凭据、源码仓库或应用核心数据" % seg
    base = low[-1] if low else ""
    if base in BLOCKED_FILE_NAMES:
        return "登录态/用户资料文件不允许删除（%s）" % parts[-1]
    if "user data" in low:
        for seg in low:
            if seg in BROWSER_ONLY_SEGMENTS:
                return "浏览器用户数据不允许删除（%s）" % seg
    if not check_repo:
        return None
    cur = os.path.dirname(p)
    for _ in range(12):
        if not cur or cur == os.path.dirname(cur):
            break
        key = cur if repo_cache is None else os.path.normcase(cur)
        if repo_cache is not None and key in repo_cache:
            hit = repo_cache[key]
            if hit:
                return "位于源码仓库内（%s），不允许自动删除" % hit
            cur = os.path.dirname(cur)
            continue
        git = os.path.join(cur, ".git")
        hit = git if os.path.isdir(git) else None
        if repo_cache is not None:
            repo_cache[key] = hit
        if hit:
            return "位于源码仓库内（%s），不允许自动删除" % hit
        cur = os.path.dirname(cur)
    return None


def _protected_posix(p, parts, low, check_repo=True):
    if not parts:
        return "根目录不允许删除"

    # macOS 的临时目录在 /var/folders/...（realpath 后是 /private/var/...），
    # 这两个前缀都在系统目录表里；不豁免会导致所有临时文件都无法操作。
    # 只跳过「系统目录」这一条，凭据段、用户数据、源码仓库判断照旧。
    try:
        import tempfile
        tmp_lex = raw_norm(tempfile.gettempdir())
        tmp_real = raw_norm(os.path.realpath(tmp_lex))
    except Exception:
        tmp_lex = tmp_real = ""
    p_lex, p_real = raw_norm(p), raw_norm(os.path.realpath(p))
    lex_hit = bool(tmp_lex) and (p_lex == tmp_lex or p_lex.startswith(tmp_lex + os.sep))
    real_hit = bool(tmp_real) and (p_real == tmp_real or p_real.startswith(tmp_real + os.sep))
    in_temp = lex_hit or real_hit
    if in_temp and (p_lex == tmp_lex or p_real == tmp_real):
        return "临时目录根本身不允许删除（只允许删其中的具体子项）"

    if not in_temp and low[0] in POSIX_SYSTEM_ROOTS:
        return "系统目录不允许删除（/%s）" % parts[0]
    if low[0] in POSIX_CONTAINER_ROOTS:
        if len(low) == 1:
            return "用户/卷目录根不允许删除（/%s）" % parts[0]
        if len(low) == 2:
            return "用户/卷根目录不允许删除（%s）" % parts[1]
    home = _home()
    hp, hh = raw_norm(p), raw_norm(home)
    if hp == hh:
        return "用户配置根目录不允许删除"
    if hp.startswith(hh + os.sep):
        rel = [x for x in os.path.relpath(p, home).split(os.sep) if x]
        low_rel = [x.lower() for x in rel]
        if low_rel:
            if low_rel[0] == "library" and len(low_rel) == 1:
                return "Library 根目录不允许删除"
            if low_rel[0] in POSIX_USER_DIRS:
                return "用户个人数据目录不允许自动删除（%s），请人工处理" % rel[0]
    return _common_tail(p, parts, low, check_repo=check_repo)


def _windows_tree_reason(parts, low):
    """Windows 目录结构规则。不得读取本机文件系统。"""
    # 1) 盘符根 / UNC 根
    if not parts:
        return "盘符根目录不允许删除"
    if len(low) == 1 and low[0] == "users":
        return "用户目录根不允许删除"

    # 2) 系统目录（盘符下一级）
    if low[0] in SYSTEM_ROOT_NAMES:
        return "系统目录不允许删除（%s）" % parts[0]

    # 3) Program Files 系统子树与根
    if low[0] in PROGRAM_FILES_NAMES:
        if len(low) == 1:
            return "应用安装根目录不允许删除（%s）" % parts[0]
        if low[1] in PROGRAM_FILES_BLOCKED_CHILDREN:
            return "系统/共享组件目录不允许删除（%s）" % parts[1]

    # 4) 用户根与个人数据目录
    if low[0] == "users" and len(low) >= 2:
        if len(low) == 2:
            return "用户配置根目录不允许删除（%s）" % parts[1]
        if low[2] == "appdata":
            if len(low) == 3:
                return "AppData 根目录不允许删除"
            if len(low) == 4 and low[3] in ("local", "roaming", "locallow"):
                return "AppData\\%s 根目录不允许删除" % parts[3]
        if low[2] in USER_DATA_DIRS or low[2].startswith("onedrive"):
            return "用户个人数据目录不允许自动删除（%s），请人工在文件管理器处理" % parts[2]

    # 5) ProgramData 根与 Microsoft 子树
    if low[0] == "programdata":
        if len(low) == 1:
            return "ProgramData 根目录不允许删除"
        if low[1] == "microsoft":
            return "系统配置数据目录不允许删除（ProgramData\\Microsoft）"

    # 5b) AppData 下的 Windows 系统配置
    if "appdata" in low:
        i = low.index("appdata")
        if "windows" in low[i + 1:]:
            return "AppData 下的 Windows 系统配置目录不允许删除"

    return None


def inventory_reason(path):
    """离线清单的风险提示。只看来源路径，不能替代执行前的本机检查。"""
    from pathlib import PurePosixPath, PureWindowsPath

    windows = not path.startswith("/") or path.startswith("//")
    source = (PureWindowsPath if windows else PurePosixPath)(path)
    parts = source.parts[1:] if source.anchor else source.parts
    low = _lower_parts(parts)
    if windows:
        reason = _windows_tree_reason(parts, low)
        if reason:
            return reason
        if tuple(low[-2:]) in BLOCKED_APP_ROOTS:
            return "应用数据根目录不允许删除"
    elif not parts or low[0] in POSIX_SYSTEM_ROOTS:
        return "系统目录不允许删除"
    elif low[0] in POSIX_CONTAINER_ROOTS and len(low) <= 2:
        return "用户或卷根目录不允许删除"
    elif low[0] in ("users", "home") and low[2:] == ["library"]:
        return "Library 根目录不允许删除"
    return _common_tail(path, parts, low, check_repo=False)


def protected_reason(path, repo_cache=None, check_repo=True):
    """返回拒绝原因；None 表示不在高危保护范围内。

    判断依据是「实际路径 + 所属应用 + 规则风险」，目录名只是其中一项：
    盘符下一级系统目录、Program Files 系统子树、用户个人数据目录、应用核心数据
    段、登录态文件名、凭据与源码仓库（向上找 .git）分别独立判断。

    repo_cache：只用于批量分类（inspect / growth）。删除前的检查一律不传，
    保证每次都按当前文件系统状态判断。"""
    p = os.path.abspath(os.path.expanduser(str(path)))
    drive, parts = _split(p)
    low = _lower_parts(parts)

    if not IS_WIN:
        return _protected_posix(p, parts, low, check_repo=check_repo)

    reason = _windows_tree_reason(parts, low)
    if reason:
        return reason

    # 5c) 临时目录根本身（扫描中间产物也落在这里）
    try:
        import tempfile
        if raw_norm(p) == raw_norm(tempfile.gettempdir()):
            return "临时目录根本身不允许删除（只允许删其中的具体子项）"
    except Exception:
        pass

    # 6) 应用数据根目录本身
    if len(low) >= 2 and (low[-2], low[-1]) in BLOCKED_APP_ROOTS:
        return "应用数据根目录不允许删除（%s\\%s）" % (parts[-2], parts[-1])

    # 7) 与平台无关的尾部判断
    tail = _common_tail(p, parts, low, repo_cache, check_repo=check_repo)
    if tail:
        return tail

    # 8) 非标准用户目录位置：按实际 home 再判一次（profile 不在 C:\Users 时）
    home = _home()
    hp, hh = raw_norm(p), raw_norm(home)
    if hp == hh:
        return "用户配置根目录不允许删除"
    if hp.startswith(hh + os.sep):
        rel = [x for x in os.path.relpath(p, home).split(os.sep) if x]
        low_rel = [x.lower() for x in rel]
        if low_rel:
            first = low_rel[0]
            if first == "appdata":
                if len(low_rel) == 1:
                    return "AppData 根目录不允许删除"
                if len(low_rel) == 2 and low_rel[1] in ("local", "roaming", "locallow"):
                    return "AppData\\%s 根目录不允许删除" % rel[1]
            if first in USER_DATA_DIRS or first.startswith("onedrive"):
                return "用户个人数据目录不允许自动删除（%s），请人工在文件管理器处理" % rel[0]
    return None


def check_path_safety(path):
    """形态 + 高危保护的统一入口。返回拒绝原因或 None。"""
    p = str(path)
    if not os.path.isabs(os.path.expanduser(p)):
        return "必须使用绝对路径"
    if is_extended_prefix(p):
        return "不接受 \\\\?\\ / \\\\.\\ 扩展路径前缀"
    if is_unc(p):
        return "UNC / 网络路径不允许操作"
    if IS_WIN:
        dt = drive_type(p)
        if dt in ("remote", "cdrom", "ramdisk"):
            return "网络盘/光驱/内存盘不允许操作（%s）" % dt
    try:
        import tempfile
        if raw_norm(p) == raw_norm(tempfile.gettempdir()):
            return "临时目录根本身不允许删除（只允许删其中的具体子项）"
    except Exception:
        pass
    reason = protected_reason(p)
    if reason:
        return reason
    return None


# ---------------------------------------------------------------------------
# 身份快照（缓解 TOCTOU / 路径替换）
# ---------------------------------------------------------------------------


def snapshot(path):
    """记录对象身份，供执行前复核。不存在返回 None。"""
    try:
        st = os.lstat(path)
    except OSError:
        return None
    return {
        "dev": st.st_dev,
        "ino": st.st_ino,
        "is_dir": stat.S_ISDIR(st.st_mode),
        "reparse": _is_reparse_stat(st),
        "size": st.st_size,
        "mtime_ns": st.st_mtime_ns,
        "nlink": getattr(st, "st_nlink", 1),
    }


def verify_snapshot(path, snap):
    """执行前复核。

    目录只复核 (dev, ino, 类型, reparse)：缓存目录正在写入时 mtime 会变，
    用 mtime 卡目录会把「正在写的缓存」一律拒掉，过于保守。
    文件复核到 size/mtime：被替换或正在写入的文件不该删。"""
    cur = snapshot(path)
    if cur is None or snap is None:
        return False
    if (cur["dev"], cur["ino"], cur["is_dir"], cur["reparse"]) != \
            (snap["dev"], snap["ino"], snap["is_dir"], snap["reparse"]):
        return False
    if not cur["is_dir"] and not cur["reparse"]:
        if (cur["size"], cur["mtime_ns"]) != (snap["size"], snap["mtime_ns"]):
            return False
    return True


# ---------------------------------------------------------------------------
# 安全删除
# ---------------------------------------------------------------------------


def remove_link(path, st=None):
    """只删除链接本身：目录链接用 rmdir，文件链接用 unlink。"""
    if st is None:
        try:
            st = os.lstat(path)
        except OSError:
            st = None
    is_dir = bool(st and stat.S_ISDIR(st.st_mode))
    if is_dir:
        try:
            os.rmdir(path)
            return
        except OSError:
            pass
    os.unlink(path)


def _delete_one(path, acc, deadline):
    st = os.lstat(path)  # 不跟随链接
    if _is_reparse_stat(st):
        remove_link(path, st)
        acc["links_removed"] += 1
        return
    if stat.S_ISDIR(st.st_mode):
        try:
            with os.scandir(path) as it:
                entries = [e.path for e in it]
        except OSError as ex:
            acc["failures"].append({"path": path, "error": "列目录失败：%s" % ex})
            raise
        for child in entries:
            if deadline and time.time() > deadline:
                raise TimeoutError("删除超时：%s" % path)
            try:
                # 每次都重新 lstat：列目录之后被换成链接的子项不会被递归进去
                _delete_one(child, acc, deadline)
            except OSError as ex:
                acc["failures"].append({"path": child, "error": str(ex)})
        os.rmdir(path)
        return
    size = st.st_size
    os.unlink(path)
    acc["removed_bytes"] += size
    acc["files_removed"] += 1


def delete_path(path, timeout=0):
    """删除文件 / 目录 / 链接，返回统计与逐项失败。

    - 永不递归 reparse point：junction、符号链接、挂载点只删链接本身。
    - 单个子项失败不中断整批，失败逐项记录。
    - removed_bytes 是「逻辑字节」，不是磁盘实际释放量；实际释放以清理后复扫
      或 shutil.disk_usage 差值为准。
    """
    acc = {"removed_bytes": 0, "files_removed": 0, "links_removed": 0,
           "failures": []}
    deadline = time.time() + timeout if timeout else 0
    try:
        _delete_one(path, acc, deadline)
        acc["ok"] = True
        acc["error"] = ""
    except TimeoutError as ex:
        acc["ok"] = False
        acc["error"] = str(ex)
    except OSError as ex:
        acc["ok"] = False
        acc["error"] = str(ex)
        acc["failures"].append({"path": path, "error": str(ex)})
    return acc


# ---------------------------------------------------------------------------
# 报告指纹与授权
# ---------------------------------------------------------------------------


def report_fingerprint(data):
    """报告指纹：白名单路径 + 生成时间 + 磁盘已用。

    换一份报告（新一轮扫描）指纹就变，旧授权自动失效。"""
    paths = []
    for sec in ("green", "yellow"):
        for it in (data or {}).get(sec) or []:
            if not isinstance(it, dict):
                continue
            for p in (it.get("trash_paths") or []):
                paths.append(raw_norm(p))
    payload = {
        "generated_at": (data or {}).get("generated_at", ""),
        "paths": sorted(set(paths)),
        "disk_used": ((data or {}).get("system") or {}).get("disk_used", ""),
    }
    blob = json.dumps(payload, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


class GrantStore:
    """永久删除授权：绑定报告指纹 + 精确路径 + 有效期 + 单次使用。

    只存在内存里，服务进程退出/重启后全部作废（满足「服务重启后旧授权失效」）。
    """

    def __init__(self, report_fp, ttl=600.0, clock=time.time):
        self.report_fp = report_fp
        self.ttl = float(ttl)
        self._clock = clock
        self._grants = {}
        self._lock = threading.RLock()

    def create(self, paths):
        norm = {raw_norm(p) for p in paths}
        gid = secrets.token_urlsafe(16)
        now = self._clock()
        with self._lock:
            self._grants[gid] = {"paths": norm, "created_at": now,
                                 "expires_at": now + self.ttl, "used": set()}
            self.purge_expired()
        return gid

    def info(self, gid):
        with self._lock:
            g = self._grants.get(gid)
            if not g:
                return None
            return {"expires_at": g["expires_at"], "paths": sorted(g["paths"]),
                    "used": sorted(g["used"])}

    def _check_locked(self, gid, path, report_fp=None):
        g = self._grants.get(gid)
        if not g:
            return "授权不存在或已失效（服务重启后旧授权作废）"
        if report_fp is not None and report_fp != self.report_fp:
            return "授权与当前报告不匹配（报告已更新）"
        if self._clock() > g["expires_at"]:
            return "授权已过期"
        np = raw_norm(path)
        if np not in g["paths"]:
            return "授权未覆盖该路径（授权必须逐路径绑定）"
        if np in g["used"]:
            return "授权已被使用（单次有效）"
        return None

    def check(self, gid, path, report_fp=None):
        """返回拒绝原因或 None。只读，不占用授权。"""
        with self._lock:
            return self._check_locked(gid, path, report_fp)

    def claim(self, gid, path, report_fp=None):
        """原子地「检查并占用」：并发请求里只有一个能拿到 None。

        检查与标记必须在同一把锁里完成；先 check 再 consume 会让两个线程
        同时通过，等于把单次授权变成可重放。"""
        with self._lock:
            err = self._check_locked(gid, path, report_fp)
            if err:
                return err
            self._grants[gid]["used"].add(raw_norm(path))
            return None

    def consume(self, gid, path):
        with self._lock:
            g = self._grants.get(gid)
            if g:
                g["used"].add(raw_norm(path))

    def purge_expired(self):
        with self._lock:
            now = self._clock()
            for gid in [k for k, v in self._grants.items() if now > v["expires_at"]]:
                self._grants.pop(gid, None)
