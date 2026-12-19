#!/usr/bin/env python3
r"""Serve the storage report with a guarded action API (Windows + macOS).

Starts on 127.0.0.1 + a random port + a random per-session token, serves the
read-only V4 report at /v4, the original controls at /classic, and POST /action (trash / rm / open) and
POST /grant (explicit per-path authorization for permanent delete).

Usage:
    Windows: python scripts\server.py %TEMP%\analysis.json
             python scripts\server.py %TEMP%\analysis.json --allow-rm
    macOS:   python3 scripts/server.py /tmp/analysis.json

PERMISSION MODEL (0.4.0) — read before changing:
- L0 read-only      : default for scanning; `--read-only` refuses every deletion.
- L1 recycle bin    : default. Only paths listed in this report's allowlist.
- L2 permanent rm   : OFF by default. Needs `--allow-rm` AND a grant created from
                      the page: bound to this report's fingerprint + the exact
                      paths + a TTL + single use. Grants live in process memory,
                      so restarting the service invalidates them.
- L3 never          : system directories, user documents, app databases, login
                      state, credentials and source repositories are refused for
                      both rm and trash (see safety.protected_reason).
- Allowlist: only the exact paths listed in this report's `trash_paths` are
  accepted for rm/trash. Membership is matched on the report path itself
  (lexically normalized), NOT on its resolved target, so a listed link never
  grants permission to delete what it points to.
- Every request must also stay under an allowed root (default: $HOME + Program
  Files). For a junction / symlink, the link's own location is checked, because
  only the link is removed; its target does not need to be under the root.
- UNC / network / CD-ROM paths, drive roots, user roots and `\\?\` prefixes are
  refused. Path safety never relies on realpath or string prefixes alone.
- Deletion never recurses into a reparse point; the object identity is
  snapshotted at validation and re-verified right before the delete.
- A failed recycle-bin operation is never downgraded to a permanent delete.
- Bound to 127.0.0.1 only; every POST requires the session token; Host header
  must be 127.0.0.1 (blocks DNS-rebinding from a malicious page).
- Every action (including rejections and their reasons) is appended to
  state/audit.jsonl.
"""
import argparse
import json
import os
import secrets
import subprocess
import sys
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import build_report
from report_util import json_for_script
import safety
import statefile

HERE = os.path.dirname(os.path.abspath(__file__))
TEMPLATE = build_report.TEMPLATES["classic"]
STATE_DIR = os.environ.get("STORAGE_ANALYZER_STATE") or os.path.join(HERE, "..", "state")
AUDIT_FILE = os.path.join(STATE_DIR, "audit.jsonl")
SERVER_FILE = os.path.join(STATE_DIR, "server.json")
HOME = os.path.realpath(os.path.expanduser("~"))
TOKEN = secrets.token_urlsafe(24)
SESSION_ID = secrets.token_urlsafe(8)
CONFIRM_PHRASE = "永久删除"

DATA = {}
TPL = ""
RM_ALLOW = set()
TRASH_ALLOW = set()
OPEN_ALLOW = set()
ALLOW_RM = False
READ_ONLY = False
REPORT_FP = ""
GRANTS = None
GRANT_TTL = 600.0
ROOTS = [HOME]


# ---------------------------------------------------------------------------
# 兼容旧调用的小工具（实现已统一到 safety.py）
# ---------------------------------------------------------------------------


def expand(p):
    return os.path.realpath(os.path.expanduser(p))


def raw_norm(p):
    return safety.raw_norm(p)


def is_reparse_point(path):
    return safety.is_reparse_point(path)


def remove_link(path):
    safety.remove_link(path)


def hard_delete(path):
    """兼容旧调用：走 safety.delete_path（不递归链接），失败抛 OSError。"""
    acc = safety.delete_path(path)
    if not acc["ok"]:
        raise OSError(acc["error"] or "删除失败")
    return acc


def _within_roots(path, roots):
    """path 是否等于某个根或位于其下；根自身带尾分隔符时不再重复拼接。

    根按 realpath 展开：macOS 的 /var 是指向 /private/var 的链接，
    临时目录若不展开，合法子路径会被判成越界。"""
    p = raw_norm(path)
    for b in roots:
        base = raw_norm(expand(b))
        prefix = base if base.endswith(os.sep) else base + os.sep
        if p == base or p.startswith(prefix):
            return True
    return False


# ---------------------------------------------------------------------------
# 校验 / 审计
# ---------------------------------------------------------------------------


def validate_target(p, allow, mode, roots=None):
    """返回 None 表示允许，否则返回拒绝原因。

    顺序：白名单（按报告原始路径）→ 形态与高危保护（safety）→ 允许根。
    链接只看自身位置，不要求目标在根目录内，因为执行时只删链接本身。"""
    roots = ROOTS if roots is None else roots
    if not os.path.isabs(os.path.expanduser(str(p))):
        return "必须使用绝对路径"
    raw = os.path.abspath(os.path.expanduser(p))
    raw_c = raw_norm(raw)
    allow_c = {raw_norm(a) for a in allow}
    if raw_c not in allow_c:
        return "路径不在白名单"
    if mode in ("rm", "trash"):
        reason = safety.check_path_safety(raw)
        if reason:
            return reason
    if mode in ("rm", "trash") and is_reparse_point(raw):
        # 只校验链接自身的位置，不跟随链接目标；但父目录要展开，
        # 否则 macOS 上 /var/... 与根目录的 /private/var/... 对不上。
        loc = os.path.join(expand(os.path.dirname(raw)), os.path.basename(raw))
        if not _within_roots(loc, roots):
            return "路径越界"
        return None
    rp = expand(raw)
    if not _within_roots(rp, roots):
        return "路径越界"
    return None


def audit(entry):
    """追加一条操作记录；审计失败不影响主流程，但会打印到 stderr。

    多个浏览器标签可能并发提交，追加写必须持锁，否则 jsonl 会出现半行。
    """
    entry = dict(entry)
    entry["ts"] = time.strftime("%Y-%m-%d %H:%M:%S")
    if entry.get("path") and entry.get("status") in ("deleted", "trashed"):
        entry.update(event_id=os.urandom(16).hex(), event_us=time.time_ns() // 1000)
        if DATA.get("scan_id") and DATA.get("observation_ref"):
            entry.update(scan_id=DATA["scan_id"], scope_key=DATA["observation_ref"])
    entry.setdefault("session", SESSION_ID)
    entry.setdefault("report_fp", REPORT_FP)
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with statefile.locked(AUDIT_FILE):
            with open(AUDIT_FILE, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except (OSError, TimeoutError) as e:
        print("审计日志写入失败：%s" % e, file=sys.stderr)


def build_allowlists(data):
    """三套白名单，权限从严到宽：

      rm    = 仅绿灯 trash_paths（可直接删的纯缓存）
      trash = 绿灯 + 黄灯 trash_paths（黄灯只准移回收站/废纸篓，不准直接删）
      open  = trash 全集 + 黄灯 path + 红灯 app_paths（仅"在文件管理器打开"）

    一律按报告里的原始路径入表：若某条是链接，只放行链接本身，不放行其目标。
    """
    rm_allow, trash_allow, open_allow = set(), set(), set()
    if data.get("redacted"):
        return rm_allow, trash_allow, open_allow
    for it in data.get("green", []) or []:
        for p in (it.get("trash_paths") or []):
            rp = raw_norm(p)
            rm_allow.add(rp)
            trash_allow.add(rp)
            open_allow.add(rp)
    for it in data.get("yellow", []) or []:
        for p in (it.get("trash_paths") or []):
            rp = raw_norm(p)
            trash_allow.add(rp)
            open_allow.add(rp)
        if it.get("path"):
            rp = raw_norm(it["path"])
            if os.path.exists(expand(it["path"])):
                open_allow.add(rp)
    # 红灯只允许"打开"（应用本体在 /Applications，删除让用户在访达里自己卸）
    for it in data.get("red", []) or []:
        for p in (it.get("app_paths") or []):
            rp = raw_norm(p)
            if os.path.exists(expand(p)):
                open_allow.add(rp)
    return rm_allow, trash_allow, open_allow


def load(src, scan_path="", env_path="", probe_path="", inspection_path=""):
    global REPORT_FP
    data = build_report.read_json(src)
    data = build_report.prepare_data(data, scan_path, env_path, probe_path, inspection_path)
    with open(TEMPLATE, encoding="utf-8") as f:
        tpl = f.read()
    rm_allow, trash_allow, open_allow = build_allowlists(data)
    REPORT_FP = safety.report_fingerprint(data)
    return data, tpl, rm_allow, trash_allow, open_allow


# ---------------------------------------------------------------------------
# 回收站 / 打开
# ---------------------------------------------------------------------------


def move_to_trash(path):
    if sys.platform == "darwin":
        _trash_macos(path)
    elif sys.platform.startswith("win"):
        _trash_windows(path)
    else:
        raise OSError("移到废纸篓仅支持 macOS / Windows")
    if os.path.lexists(path):
        raise OSError("移到回收站后源路径仍然存在")


def _trash_macos(path):
    # Resolve the parent only. Pass the filename as data, including spaces and
    # non-ASCII characters. Finder must act on the item itself, even for links.
    script = """
on run argv
    set parentFolder to POSIX file (item 1 of argv) as alias
    set itemName to item 2 of argv
    tell application "Finder" to delete item itemName of folder parentFolder
end run
"""
    try:
        result = subprocess.run(["/usr/bin/osascript", "-e", script, *os.path.split(path)],
                                capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired as exc:
        raise OSError("访达响应超时，请核对原路径和废纸篓后再操作") from exc
    if result.returncode:
        detail = result.stderr.strip()
        if "(-1743)" in detail:
            raise OSError("未获得控制访达的自动化权限，已停止操作")
        if "(-128)" in detail:
            raise OSError("访达操作已取消")
        raise OSError(detail or "访达未能移入废纸篓")


def _trash_windows(path):
    # Send to Recycle Bin via SHFileOperationW with FOF_ALLOWUNDO (stdlib ctypes).
    # FOF_NOCONFIRMATION + FOF_SILENT + FOF_NOERRORUI keeps it headless.
    # Never falls back to a permanent delete when the Recycle Bin is unavailable.
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]

    FO_DELETE = 3
    FOF_ALLOWUNDO = 0x0040
    FOF_NOCONFIRMATION = 0x0010
    FOF_SILENT = 0x0004
    FOF_NOERRORUI = 0x0400
    op = SHFILEOPSTRUCTW()
    op.wFunc = FO_DELETE
    op.pFrom = os.path.abspath(path) + "\x00\x00"  # double-null terminated list
    op.fFlags = FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI
    rc = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op))
    if rc != 0:
        raise OSError("SHFileOperation failed (code %d)" % rc)
    if op.fAnyOperationsAborted:
        raise OSError("回收站操作被系统取消")


def open_in_file_manager(path):
    # 非破坏性：在访达 / 资源管理器里打开该位置，方便用户自己审查删除
    target = path if os.path.isdir(path) else os.path.dirname(path)
    if sys.platform == "darwin":
        # .app 是 bundle，对它用 open 会"启动应用"而非显示；必须用 open -R 在访达里选中。
        if target.rstrip("/").endswith(".app"):
            r = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r.returncode != 0:
                raise OSError((r.stderr or "open -R 失败").strip())
            return
        # 普通文件夹：先试直接打开看内容；沙盒容器（如微信）open 会报 -10814，
        # 退回 open -R 在父目录里选中它。两者都失败才算错。
        r = subprocess.run(["open", target], capture_output=True, text=True)
        if r.returncode != 0:
            r2 = subprocess.run(["open", "-R", target], capture_output=True, text=True)
            if r2.returncode != 0:
                raise OSError((r.stderr or r2.stderr or "open 失败").strip())
    elif sys.platform.startswith("win"):
        subprocess.run(["explorer", target])  # explorer 退出码不可靠，不据此判成败
    else:
        raise OSError("打开文件夹仅支持 macOS / Windows")


# ---------------------------------------------------------------------------
# 统一执行入口（HTTP 与 act.py 共用）
# ---------------------------------------------------------------------------

RISK = {"rm": "high", "trash": "medium", "open": "none"}
MAX_PATHS = 5000


def create_grant(paths):
    """为永久删除创建逐路径授权。返回 (grant_id, error)。"""
    if READ_ONLY:
        return None, "当前为只读模式（--read-only），不接受任何删除"
    if not ALLOW_RM:
        return None, "永久删除未启用（默认关闭）：需要 --allow-rm 才开放逐路径授权"
    if GRANTS is None:
        return None, "授权存储不可用"
    bad = []
    for p in paths:
        err = validate_target(p, RM_ALLOW, "rm")
        if err:
            bad.append("%s：%s" % (p, err))
    if bad:
        return None, "；".join(bad[:5])
    gid = GRANTS.create(paths)
    audit({"mode": "rm", "action": "grant", "grant": gid,
           "count": len(paths), "paths": list(paths)[:50], "ok": True,
           "ttl": GRANT_TTL})
    return gid, ""


def execute_action(mode, paths, grant=None):
    """执行一批动作，返回 (http_code, payload)。HTTP 与 act.py 共用同一实现。"""
    allow = {"rm": RM_ALLOW, "trash": TRASH_ALLOW, "open": OPEN_ALLOW}.get(mode)
    if allow is None:
        return 400, {"ok": False, "error": "未知操作"}
    if READ_ONLY and mode in ("rm", "trash"):
        return 403, {"ok": False, "error": "只读模式（--read-only）：不接受任何删除"}
    if mode == "rm" and not ALLOW_RM:
        return 403, {"ok": False, "error": "永久删除默认关闭：需要 --allow-rm 启动，"
                                          "并在网页上逐路径授权后才可执行"}
    if (not isinstance(paths, list) or not paths
            or not all(isinstance(p, str) for p in paths)):
        return 400, {"ok": False, "error": "paths 必须是非空字符串数组"}
    if len(paths) > MAX_PATHS:
        return 400, {"ok": False, "error": "单次路径数量过多"}

    # 先整体校验，再执行：任何一条不合法都不会造成半批删除。
    prepared = []
    for p in paths:
        raw = os.path.abspath(os.path.expanduser(p))
        err = validate_target(raw, allow, mode)
        if err:
            audit({"mode": mode, "path": p, "ok": False, "status": "rejected",
                   "error": err})
            return 403, {"ok": False, "error": "%s：%s" % (err, p)}
        if mode == "rm":
            # claim = 检查 + 占用（同一把锁），并发下同一授权只有一个请求能通过
            gerr = (GRANTS.claim(grant, raw, REPORT_FP) if GRANTS is not None
                    else "授权存储不可用")
            if gerr:
                audit({"mode": mode, "path": p, "ok": False, "status": "rejected",
                       "error": gerr, "grant": grant})
                return 403, {"ok": False, "error": "%s：%s" % (gerr, p)}
        prepared.append((p, raw, expand(raw), safety.snapshot(raw)))

    results = []
    for p, raw, rp, snap in prepared:
        target = raw if is_reparse_point(raw) else rp
        if mode in ("rm", "trash") and not os.path.lexists(raw):
            results.append({"path": p, "ok": True, "status": "missing"})
            audit({"mode": mode, "path": p, "ok": True, "status": "missing",
                   "grant": grant if mode == "rm" else None})
            continue
        try:
            if mode == "open":
                open_in_file_manager(target)
                status = "opened"
                extra = {}
            elif mode == "trash":
                if snap is None or not safety.verify_snapshot(raw, snap):
                    raise OSError("路径在执行前发生变化（类型或身份改变），已拒绝执行")
                move_to_trash(target)
                status = "trashed"
                extra = {}
            else:
                if snap is None or not safety.verify_snapshot(raw, snap):
                    raise OSError("路径在执行前发生变化（类型或身份改变），已拒绝执行")
                acc = safety.delete_path(target)
                if not acc["ok"]:
                    raise OSError(acc["error"] or "删除失败")
                if acc["failures"]:
                    raise OSError("部分子项删除失败：%d 项（%s）"
                                  % (len(acc["failures"]), acc["failures"][0]["error"]))
                status = "deleted"
                extra = {"removed_bytes": acc["removed_bytes"],
                         "files_removed": acc["files_removed"],
                         "links_removed": acc["links_removed"]}
            if mode in ("rm", "trash") and os.path.lexists(raw):
                raise OSError("操作后源路径仍然存在")
            results.append(dict({"path": p, "ok": True, "status": status}, **extra))
            audit(dict({"mode": mode, "path": p, "ok": True, "status": status,
                        "grant": grant if mode == "rm" else None}, **extra))
        except Exception as e:
            results.append({"path": p, "ok": False, "status": "failed",
                            "error": str(e)})
            audit({"mode": mode, "path": p, "ok": False, "status": "failed",
                   "error": str(e), "grant": grant if mode == "rm" else None})

    failed = [r for r in results if not r["ok"]]
    # 批量汇总单独记一条，便于聊天记录之外的复盘：谁在什么时候动了多少路径
    audit({"mode": mode, "action": "batch", "risk": RISK[mode],
           "count": len(results), "ok_count": len(results) - len(failed),
           "failed": len(failed),
           "failed_paths": [r["path"] for r in failed]})
    return 200, {
        "ok": not failed,
        "done": [r["path"] for r in results if r["ok"]],
        "failed": len(failed),
        "results": results,
    }


# ---------------------------------------------------------------------------
# 服务生命周期（存活检查 / 异常退出可恢复）
# ---------------------------------------------------------------------------


def pid_alive(pid):
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if sys.platform.startswith("win"):
        try:
            import ctypes
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            h = ctypes.windll.kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
            if not h:
                return False
            ctypes.windll.kernel32.CloseHandle(h)
            return True
        except Exception:
            return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_session(port):
    try:
        statefile.save_json(SERVER_FILE, {
            "pid": os.getpid(), "port": port, "session": SESSION_ID,
            "report_fp": REPORT_FP, "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "allow_rm": ALLOW_RM, "read_only": READ_ONLY,
            "grant_ttl": GRANT_TTL, "state": "running",
        })
    except OSError as e:
        print("会话记录写入失败：%s" % e, file=sys.stderr)


def clear_session():
    try:
        if os.path.exists(SERVER_FILE):
            with open(SERVER_FILE, encoding="utf-8") as f:
                cur = json.load(f)
            if cur.get("session") == SESSION_ID:
                os.remove(SERVER_FILE)
    except (OSError, ValueError):
        pass


def session_status():
    """返回上一次服务会话的状态描述（不启动服务）。"""
    if not os.path.exists(SERVER_FILE):
        return {"state": "none", "detail": "没有服务会话记录（state/server.json 不存在）"}
    try:
        with open(SERVER_FILE, encoding="utf-8") as f:
            cur = json.load(f)
    except (OSError, ValueError) as e:
        return {"state": "unknown", "detail": "会话记录损坏：%s" % e}
    alive = pid_alive(cur.get("pid"))
    cur["alive"] = alive
    cur["state"] = "running" if alive else "stale"
    cur["url"] = "http://127.0.0.1:%s/" % cur.get("port")
    cur["detail"] = ("服务仍在运行（授权有效）" if alive
                     else "服务已退出：网页按钮与全部授权均已失效，需重新启动")
    return cur


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype="application/json"):
        b = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        home = self.path in ("/", "/index.html")
        if self.path == "/v4" or (home and getattr(self.server, "report_template", "v4") == "v4"):
            self._send(200, build_report.static_html(DATA, service=True), "text/html; charset=utf-8")
        elif home or self.path == "/classic":
            blob = json_for_script(DATA)
            cfg = json.dumps({"token": TOKEN, "endpoint": "/action",
                              "grant_endpoint": "/grant",
                              "allow_rm": bool(ALLOW_RM) and not READ_ONLY,
                              "read_only": bool(READ_ONLY),
                              "confirm_phrase": CONFIRM_PHRASE,
                              "grant_ttl": GRANT_TTL,
                              "report_fp": REPORT_FP})
            html = TPL.replace("__DELETE_CONFIG__", cfg).replace("__REPORT_DATA__", blob)
            self._send(200, html, "text/html; charset=utf-8")
        elif self.path == "/status":
            self._send(200, json.dumps(session_status(), ensure_ascii=False))
        else:
            self._send(404, "not found", "text/plain")

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0) or 0)
        try:
            return json.loads(self.rfile.read(n) or b"{}"), ""
        except Exception:
            return None, "请求格式错误"

    def _guard(self):
        """DNS-rebinding guard + token。返回 (req, error_code, error_msg)。"""
        host = (self.headers.get("Host") or "").split(":")[0]
        if host not in ("127.0.0.1", "localhost"):
            return None, 403, "host 不被允许"
        req, err = self._read_json()
        if err:
            return None, 400, err
        token = req.get("token")
        if not isinstance(token, str) or not secrets.compare_digest(token, TOKEN):
            return None, 403, "token 校验失败"
        return req, 0, ""

    def do_POST(self):
        if self.path not in ("/action", "/grant"):
            self._send(404, json.dumps({"ok": False, "error": "not found"}))
            return
        req, code, msg = self._guard()
        if req is None:
            self._send(code, json.dumps({"ok": False, "error": msg}, ensure_ascii=False))
            return

        if self.path == "/grant":
            paths = req.get("paths") or []
            if (not isinstance(paths, list) or not paths
                    or not all(isinstance(p, str) for p in paths)
                    or len(paths) > MAX_PATHS):
                self._send(400, json.dumps({"ok": False,
                                           "error": "paths 必须是非空字符串数组"},
                                          ensure_ascii=False))
                return
            if req.get("confirm") != CONFIRM_PHRASE:
                self._send(403, json.dumps({
                    "ok": False,
                    "error": "授权必须由用户显式确认：请在页面上输入「%s」" % CONFIRM_PHRASE,
                }, ensure_ascii=False))
                return
            gid, err = create_grant(paths)
            if err:
                self._send(403, json.dumps({"ok": False, "error": err},
                                           ensure_ascii=False))
                return
            self._send(200, json.dumps({
                "ok": True, "grant": gid, "ttl": GRANT_TTL,
                "paths": paths,
                "note": "授权仅对上述路径有效、单次有效、%d 秒后过期；服务重启即失效"
                        % int(GRANT_TTL),
            }, ensure_ascii=False))
            return

        code, payload = execute_action(req.get("mode"), req.get("paths") or [],
                                       grant=req.get("grant"))
        self._send(code, json.dumps(payload, ensure_ascii=False))


def build_parser():
    ap = argparse.ArgumentParser(description="存储分析报告服务")
    ap.add_argument("src", nargs="?", default="", help="analysis JSON")
    ap.add_argument("--allow-rm", dest="allow_rm", action="store_true", default=False,
                    help="开放 L2 永久删除（默认关闭）；仍需在网页上逐路径授权")
    ap.add_argument("--no-allow-rm", dest="allow_rm", action="store_false",
                    help="显式关闭永久删除（默认即关闭，保留兼容）")
    ap.add_argument("--read-only", action="store_true",
                    help="L0 只读：拒绝一切删除，只保留打开目录")
    ap.add_argument("--grant-ttl", type=float, default=600.0,
                    help="永久删除授权有效期（秒），默认 600")
    ap.add_argument("--allow-root", action="append", default=[], metavar="PATH",
                    help="额外允许的根目录，可重复；用于放行非 HOME 盘的绿灯项")
    ap.add_argument("--no-browser", action="store_true", help="启动后不自动打开浏览器")
    ap.add_argument("--port", type=int, default=0, help="监听端口，默认随机")
    ap.add_argument("--status", action="store_true",
                    help="只打印上一次服务会话状态后退出，不启动服务")
    ap.add_argument("--scan", default="", help="扫描 JSON（源设备、磁盘、覆盖范围与时间）")
    ap.add_argument("--env", default="", help="environment.py 的 JSON（体检时间与状态）")
    ap.add_argument("--probe", default="", help="probe.py 的 JSON（执行状态探测结果）")
    build_report.add_options(ap)
    return ap


def main():
    parser = build_parser()
    args = parser.parse_args()

    global DATA, TPL, RM_ALLOW, TRASH_ALLOW, OPEN_ALLOW, ALLOW_RM, READ_ONLY
    global ROOTS, GRANTS, GRANT_TTL, REPORT_FP

    if args.status:
        print(json.dumps(session_status(), ensure_ascii=False, indent=1))
        return

    if not args.src:
        print("需要 analysis JSON 路径（或用 --status 查看上一次服务状态）",
              file=sys.stderr)
        sys.exit(2)

    try:
        DATA, TPL, RM_ALLOW, TRASH_ALLOW, OPEN_ALLOW = load(
            args.src, args.scan, args.env, args.probe, args.inspection)
    except (OSError, ValueError, TypeError) as exc:
        parser.error(str(exc))
    ALLOW_RM = bool(args.allow_rm)
    READ_ONLY = bool(args.read_only)
    GRANT_TTL = float(args.grant_ttl)
    GRANTS = safety.GrantStore(REPORT_FP, ttl=GRANT_TTL)

    roots = [HOME]
    if sys.platform.startswith("win"):
        roots.append(os.environ.get("ProgramFiles", r"C:\Program Files"))
        roots.append(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    else:
        roots.append("/Applications")
    for p in args.allow_root:
        rp = os.path.realpath(os.path.expanduser(p))
        if not os.path.isdir(rp):
            print("警告：--allow-root 不是有效目录，已忽略：%s" % p, file=sys.stderr)
            continue
        roots.append(rp)
    ROOTS = list(dict.fromkeys(roots))

    srv = ThreadingHTTPServer(("127.0.0.1", args.port), Handler)
    srv.report_template = args.template
    port = srv.server_address[1]
    url = "http://127.0.0.1:%d/" % port
    trash_word = "回收站" if sys.platform.startswith("win") else "废纸篓"
    print("报告服务已启动：" + url)
    print("交互报告 " + url + "v4 | 经典版文件操作 " + url + "classic")
    if READ_ONLY:
        print("权限级别：L0 只读（--read-only）。不接受任何删除。")
    else:
        print("权限级别：L1 移%s（默认）。" % trash_word)
        if ALLOW_RM:
            print("权限级别：L2 永久删除已开放（--allow-rm）：每次删除都必须在网页上"
                  "逐路径授权，授权 %d 秒内有效、单次有效、服务重启即失效。"
                  % int(GRANT_TTL))
        else:
            print("永久删除：关闭（默认）。需要时加 --allow-rm 启动并在网页逐路径授权。")
    print("L3 永不删除：系统目录、用户文档/下载/桌面、应用数据库、登录态、凭据与源码仓库。")
    print("允许的根目录：" + " | ".join(ROOTS))
    print("用完按 Ctrl+C 停止服务（服务关掉后按钮与授权立即失效）")
    sys.stdout.flush()
    write_session(port)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止服务。")
    finally:
        clear_session()
        srv.server_close()


if __name__ == "__main__":
    main()
