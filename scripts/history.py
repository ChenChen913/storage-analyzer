# -*- coding: utf-8 -*-
"""history.py —— 报告增量标注（storage-analyzer v3 组件）

把 registry.py diff 写出的 state/last_diff.json 和 state/registry.json 应用到
分析 JSON：给每项标注「新发现 / 删后复发」，并补上最后活动时间。
仅在显式传入本机同范围档案时调用。服务和独立生成器默认不读取本地历史。

用法（由调用方 import）：
  import history
  stats = history.annotate(data, reg_path=reg, diff_path=diff)
"""
import os
import json
import contracts
import time

def _norm(p):
    return contracts.path_key(str(p))


def _load(path):
    if path and os.path.exists(path):
        with open(path, encoding="utf-8-sig") as f:
            return json.load(f)
    return {}


def _ancestor(path, keys):
    """path 本身或它的祖先目录是否在 keys 里（keys 已按长度降序）"""
    for k in keys:
        if k and path[:len(k)] == k:
            return k
    return None


def annotate(data, reg_path=None, diff_path=None):
    import observations
    if data.get("redacted") or not (reg_path or diff_path):
        return None
    with observations.connection() as db:
        proof = observations.resolve(db, data)
    if not proof:
        return None
    key = observations.scope_key(data, proof)
    reg = _load(reg_path)
    diff = _load(diff_path)
    if ((reg_path and reg.get("scope_key") != key)
            or (diff_path and (diff.get("scope_key") != key or diff.get("scan_id") != data["scan_id"]))):
        return None
    dirs = {_norm(k): v for k, v in (reg.get("dirs") or {}).items()}
    dir_keys = sorted(dirs, key=len, reverse=True)
    new_keys = sorted({_norm(x) for x in diff.get("new", [])}, key=len, reverse=True)
    res_keys = sorted({_norm(x) for x in diff.get("resurrected", [])}, key=len, reverse=True)
    stats = {"new": 0, "resurrected": 0, "activity": 0, "known": 0}
    now = time.time()

    for section in ("top5", "green", "yellow", "red"):
        for it in data.get(section) or []:
            if not isinstance(it, dict):
                continue
            p = it.get("path")
            if not p:
                continue
            np = _norm(p)
            if _ancestor(np, res_keys):
                it["history"] = "resurrected"
                stats["resurrected"] += 1
            elif _ancestor(np, new_keys):
                it["history"] = "new"
                stats["new"] += 1
            else:
                it.pop("history", None)

            k = _ancestor(np, dir_keys)
            if k:
                stats["known"] += 1
                m = dirs[k].get("mtime") or 0
                if m:
                    it["last_active"] = time.strftime("%Y-%m-%d", time.localtime(m))
                    it["days_idle"] = max(0, round((now - m) / 86400))
                    stats["activity"] += 1
                    continue
            it.pop("last_active", None)
            it.pop("days_idle", None)
    return stats
