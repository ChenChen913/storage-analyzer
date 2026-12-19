"""Read-only entry point. No server, cleanup command or model is started."""
import argparse
import tempfile
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sqlite3
import ntpath
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import sys
import uuid

SCRIPTS = Path(__file__).resolve().parent / "scripts"
sys.path.insert(0, str(SCRIPTS))

import build_report
from build_report import read_json as read_object
import contracts
import inspector
import inventory
import registry
import report_model
import rules
import statefile
import scope
import observations
import usage
import device_info
import growth
import migration
import triage
import time

TIME = "%Y-%m-%d %H:%M:%S"


def read_analysis(path):
    """Read the data block of a standalone V4 report without rendering its HTML."""
    path = Path(path)
    if path.suffix.lower() not in (".html", ".htm"):
        return read_object(path)
    text = path.read_text(encoding="utf-8-sig")
    _, marker, tail = text.partition('<script id="analysis" type="application/json">')
    payload, end, _ = tail.partition("</script>")
    if not marker or not end:
        raise ValueError("请提供第四版 HTML 报告或 analysis.json")
    data = json.loads(payload)
    if not isinstance(data, dict):
        raise ValueError("报告数据应为 JSON 对象")
    return data


def validate(data):
    """Validate editable analysis before rendering. Accept unversioned legacy input."""
    if type(data.get("schema_version", 1)) is not int or data.get("schema_version", 1) != 1:
        raise ValueError("schema_version 不支持，请使用匹配版本，原文件未修改")
    if not isinstance(data.get("system"), dict):
        raise ValueError("system 应为对象，缺少系统信息时请填 {}")
    if not isinstance(data.get("coverage", {}), dict):
        raise ValueError("coverage 应为对象")
    if not isinstance(data.get("notices", []), list):
        raise ValueError("notices 应为数组")
    for tier in report_model.SECTIONS:
        items = data.get(tier, [])
        if not isinstance(items, list):
            raise ValueError(f"{tier} 应为数组")
        for i, item in enumerate(items):
            key = f"{tier}[{i}]"
            if not isinstance(item, dict):
                raise ValueError(f"{key} 应为对象")
            for field in ("path", "name"):
                if not isinstance(item.get(field), str) or not item[field].strip():
                    raise ValueError(f"{key}.{field} 请填写非空文本")
            if item.get("size_bytes") is not None and (
                    type(item["size_bytes"]) is not int or item["size_bytes"] < 0):
                raise ValueError(f"{key}.size_bytes 请填写非负整数字节数")
            if item.get("scan_id") and item["scan_id"] != data.get("scan_id"):
                raise ValueError(f"{key}.scan_id 与本轮不符，请使用同一轮数据")


def live_scan(drives, roots=None, inventory_out=None, top=None, min_mb=None, *, deep=False, evidence=False,
              start_everything=False, scratch_dir=None, show_progress=False):
    cmd = [sys.executable, str(SCRIPTS / "scan.py")]
    if drives is not None:
        if sys.platform != "win32" or not re.fullmatch(r"[a-zA-Z](,[a-zA-Z])*", drives):
            raise ValueError("--drives 适用于 Windows，格式如 C,D")
        cmd += ["--drives", ",".join(dict.fromkeys(drives.upper().split(",")))]
    if roots:
        if sys.platform != "darwin":
            raise ValueError("--roots 目前用于 macOS 本机扫描")
        cmd.extend(["--roots", *roots])
        if deep:
            cmd.append("--deep")
        if evidence:
            cmd.append("--local-evidence")
        for flag, value in (("--inventory-out", inventory_out), ("--top", top), ("--min-mb", min_mb)):
            if value is not None:
                cmd.extend([flag, str(value)])
    if sys.platform == "win32" and deep:
        cmd.append("--inventory-only")
    if start_everything:
        cmd.append("--start-everything")
    if scratch_dir:
        cmd.extend(("--scratch-dir", str(scratch_dir)))
    if show_progress and sys.platform == "win32":
        cmd.append("--progress")
    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=None if show_progress else subprocess.PIPE,
                          encoding="utf-8",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if proc.returncode:
        raise ValueError((proc.stderr or "").strip() or "扫描失败")
    scan = json.loads(proc.stdout)
    if scan.get("error"):
        raise ValueError(scan["message"])
    return scan


def checked_rows(entries, base, coverage, warnings, direct, sources, observer=None):
    # SQLite manages a private, disk-backed temporary index and unlinks it on close.
    with closing(sqlite3.connect("")) as db:
        db.execute("CREATE TABLE seen(key TEXT PRIMARY KEY, spelling TEXT, size INTEGER, source INTEGER) WITHOUT ROWID")
        yield from _checked(entries, base, coverage, warnings, direct, sources, observer, db)


def _checked(entries, base, coverage, warnings, direct, sources, observer, db):
    seen = set()
    total = 0
    started = time.monotonic()
    log = getattr(observer, "progress", None)
    expected = sum(d.get("rows", 0) for d in entries if isinstance(d, dict) and type(d.get("rows")) is int)
    for i, desc in enumerate(entries):
        key = f"file_inventory.csv[{i}]"
        if not isinstance(desc, dict) or not desc.get("path"):
            raise ValueError(f"{key}.path 请填写清单文件名")
        path = (base / desc["path"]).resolve()
        if path in seen:
            raise ValueError(f"{key}.path 重复，不能重复导入")
        seen.add(path)
        ident = inventory.csv_identity(path)
        if not ident or not ident["size_bytes"]:
            raise ValueError(f"{key}.path 不存在或为空，请重新导出")
        for field in ("mtime", "size_bytes"):
            if field in desc and desc[field] != ident[field]:
                raise ValueError(f"{key}.{field} 不匹配，清单已改变，请重新导出")
        if ident["age_hours"] > 24:
            warnings.append(f"{path.name} 已超过 24 小时，仅供历史参考")
        drive = desc.get("drive", "")
        if not isinstance(drive, str):
            raise ValueError(f"{key}.drive 应为盘符文本")
        stats, rows = {}, 0
        if observer:
            observer.mount = drive
        for filename, size, status in inventory.iter_measurements(path, stats):
            if status == "malformed":
                continue
            rows += 1
            if log and rows % 250000 == 0:
                done = total + rows
                eta = (time.monotonic() - started) * max(0, expected - done) / done
                detail = f" / {expected:,}，聚合约余 {eta:.0f} 秒" if expected else ""
                log(f"[分析 {drive}] 已核对 {done:,}{detail}")
            posix = filename.startswith("/") and not filename.startswith("//")
            if not posix and not ntpath.isabs(filename):
                raise ValueError(f"{key} 请使用完整文件路径")
            if drive and scope.volume_key(ntpath.splitdrive(filename)[0]) != scope.volume_key(drive):
                raise ValueError(f"{key}.drive 与文件路径不一致")
            normalized = filename if posix else ntpath.normpath(filename).casefold()
            if not db.execute("INSERT OR IGNORE INTO seen VALUES(?,?,?,?)",
                              (normalized, filename, size, i)).rowcount:
                spelling, old, index = db.execute("SELECT spelling,size,source FROM seen WHERE key=?",
                                                   (normalized,)).fetchone()
                coverage["duplicates"] = coverage.get("duplicates", 0) + 1
                if old != size or spelling != filename or index != i:
                    coverage.update(complete=False, partial=True, overlap_unknown=True)
                    coverage["size_conflicts"] = coverage.get("size_conflicts", 0) + 1
                continue
            directory = inventory.parent_of(filename)
            if status != "known":
                coverage.setdefault("_unknown_dirs", set()).update(inventory.ancestors(directory))
                if observer:
                    observer.known = False
                    observer.add(filename, 0, *inventory.classify_row(filename, {}, getattr(observer, "installations", None)))
                    observer.known = True
                continue
            if not directory:
                raise ValueError(f"{key} 请使用完整文件路径")
            direct[directory] = direct.get(directory, 0) + size
            yield filename, size
        if not rows or desc.get("rows", rows) != rows:
            raise ValueError(f"{key}.rows 与有效行数 {rows} 不符，请重新扫描")
        if stats["unknown_size_files"]:
            coverage["unknown_size_files"] = coverage.get("unknown_size_files", 0) + stats["unknown_size_files"]
            coverage.update(complete=False, partial=True)
            warnings.append(f"{path.name} 有 {stats['unknown_size_files']} 个文件长度未知，仅显示已知小计")
        if stats["malformed"]:
            coverage["malformed"] = coverage.get("malformed", 0) + stats["malformed"]
            warnings.append(f"{path.name} 跳过 {stats['malformed']} 行无效记录")
            coverage.update(complete=False, partial=True)
        latest = inventory.csv_identity(path)
        if not latest or any(latest[k] != ident[k] for k in ("mtime", "size_bytes")):
            raise ValueError(f"{key} 读取期间发生变化，请重试")
        sources.append(dict(ident, rows=rows, drive=drive))
        total += rows
    drives = sorted(d["drive"].casefold() for d in sources if d["drive"])
    expected = coverage.get("drives", [])
    if not isinstance(expected, list) or any(not isinstance(d, str) for d in expected):
        raise ValueError("coverage.drives 应为盘符数组")
    if len(drives) != len(set(drives)):
        raise ValueError("同一盘符不能重复导入")
    failed_drives = {d["drive"].casefold() for d in coverage.get("drives_detail", [])
                     if d.get("status") in ("failed", "skipped") and d.get("drive")}
    if failed_drives:
        coverage.update(complete=False, partial=True)
        expected = [d for d in expected if d.casefold() not in failed_drives]
    if expected and sorted(d.casefold() for d in expected) != drives:
        raise ValueError("coverage.drives 与清单盘符不符，请核对多盘输入")
    if coverage.get("files_scanned", total) != total:
        raise ValueError("coverage.files_scanned 与清单合计不符，请核对多盘输入")
    coverage["files_scanned"] = total - coverage.get("duplicates", 0) - coverage.get("unknown_size_files", 0)
    if "_unknown_dirs" in coverage:
        coverage["_unknown_dirs"] = sorted(coverage["_unknown_dirs"])
    if coverage.get("duplicates"):
        warnings.append(f"已跳过 {coverage['duplicates']} 条重复路径记录")
    if coverage.get("size_conflicts"):
        warnings.append("存在跨清单重叠、大小写歧义或大小冲突，仅保留首次读数，不能精确统计")


def read_inventory(entries, base, coverage, warnings, observer=None):
    direct, sources = {}, []
    rows = checked_rows(entries, base, coverage, warnings, direct, sources, observer)
    inspection = inspector.summarize(rows, offline=True, observer=observer)
    return inventory.build_tree(direct), sources, inspection


def scan_groups(groups):
    """macOS du and older JSON exports without file inventories."""
    sizes = {}
    for group in groups.values():
        lists = group.values() if isinstance(group, dict) else [group]
        for rows in lists:
            if not isinstance(rows, list):
                continue
            for item in rows:
                if (isinstance(item, dict) and item.get("path") and not item.get("denied")
                        and type(item.get("size_kb")) is int):
                    sizes[item["path"]] = item["size_kb"] * 1024
    return sizes


def draft(scan, base, warnings, *, deep=False, evidence=False, local=False, review=False,
          registry_names=False, log=None):
    for field in ("coverage", "file_inventory", "groups"):
        if field in scan and not isinstance(scan[field], dict):
            raise ValueError(f"{field} 应为对象，请检查扫描文件")
    coverage = dict(scan.get("coverage") or {})
    entries = (scan.get("file_inventory") or {}).get("csv") or []
    if not isinstance(entries, list):
        raise ValueError("file_inventory.csv 应为数组")
    selected = coverage.get("scope") == "mac_roots"
    items = {}
    inspection = None
    observer = None
    if selected:
        roots = coverage.get("roots")
        if not isinstance(roots, list) or not roots or not all(isinstance(r, dict) for r in roots):
            raise ValueError("指定目录扫描缺少有效的根目录记录")
        if entries or not isinstance(scan.get("inspection"), dict):
            raise ValueError("指定目录扫描缺少文件汇总，或混入其他清单")
        inspection = scan["inspection"]
        sources = []
        coverage.update(complete=False, partial=True)
        for rows in scan.get("groups", {}).values():
            if not isinstance(rows, list):
                raise ValueError("指定目录扫描 groups 格式有误")
            for item in rows:
                if not isinstance(item, dict) or item.get("kind") not in ("file", "directory"):
                    raise ValueError("指定目录扫描子项类型有误")
                if (not isinstance(item.get("path"), str) or not item["path"]
                        or item["path"] in items or type(item.get("size_bytes")) is not int):
                    raise ValueError("指定目录扫描子项缺少路径、路径重复或大小有误")
                items[item["path"]] = item
        sizes = {p: item["size_bytes"] for p, item in items.items()}
        warnings.extend(coverage.get("errors") or [])
        if not sizes:
            warnings.append("没有符合门槛的可读子项，请核对扫描范围、权限及筛选门槛")
        if any(r.get("truncated") for r in coverage.get("roots", [])):
            warnings.append("只列出各扫描根目录中最大的若干子项，文件统计包含所有已读记录")
    elif entries:
        if deep:
            mounts = [v["mount"] for v in (scan.get("system") or {}).get("volumes", []) if v.get("mount")]
            observer = usage.UsageAccumulator(evidence, mounts, local=local)
            observer.progress = log
            if review:
                observer.review = triage.Review()
                observer.installations = triage.Installations()
            if isinstance(scan.get("version_evidence"), list):
                observer.version_facts = usage.versions.indexed_facts(scan["version_evidence"])
            if (evidence or (local and review and registry_names)) and sys.platform == "win32":
                try:
                    import apps
                    records = apps.collect_registry_apps()
                    if review:
                        observer.installations = triage.Installations(records)
                    if evidence:
                        observer.installed = {contracts.path_key(app["install_path"]): app.get("version")
                                              for app in records
                                              if app.get("install_path") and app.get("source") == "registry"}
                except Exception:
                    warnings.append("安装信息读取失败，请在应用内核对版本")
        sizes, sources, inspection = read_inventory(entries, base, coverage, warnings, observer)
    else:
        sizes, sources = scan_groups(scan.get("groups", {})), []
        coverage.update(complete=False, partial=True)
        if coverage.get("method") == "du":
            items = {i["path"]: i for group in scan.get("groups", {}).values() if isinstance(group, list)
                     for i in group if isinstance(i, dict) and i.get("path") and i.get("kind")}
            errors = [e for e in coverage.get("errors") or [] if isinstance(e, str)]
            if not sizes and errors:
                raise ValueError("没有可用的扫描结果。" + "。".join(errors[:3]))
            warnings.extend(errors)
        warnings.append("仅含分组摘要，没有完整文件清单")
    unknown_dirs = set(coverage.pop("_unknown_dirs", []))
    if not sizes and coverage.get("unknown_size_files"):
        warnings.append("清单没有已知长度的文件，无法生成目录排行")
    elif not sizes and coverage.get("scope") == "mac_summary":
        warnings.append("指定位置没有超过大小门槛的可读项目，可用 --roots 逐文件统计")
    elif not sizes and not selected:
        raise ValueError("没有可用目录，请核对 file_inventory.csv 或 groups")
    when = scan.get("scan_finished_at", "")
    if when and (datetime.now() - datetime.strptime(when, TIME)).total_seconds() > 86400:
        warnings.append("扫描已超过 24 小时，仅供历史参考")
    if not when:
        warnings.append("缺少扫描结束时间，不能确认数据时效")
    if (not coverage.get("complete") or any(coverage.get(k) for k in
            ("partial", "limited", "suspect", "reused", "denied_dirs", "errors"))):
        coverage["complete"] = False
        warnings.append("扫描覆盖受限或未知，未读取区域无法量化")
    scan_id = scan.get("scan_id") or uuid.uuid4().hex
    diagnostics = None
    if deep:
        try:
            diagnostics = observer.finish(scan_id, coverage) if observer else scan.get("diagnostics")
            if not diagnostics:
                warnings.append("缺少逐文件流，无法细分用途。Mac 请明确选择 --roots 重新采集")
            else:
                usage.trim(diagnostics)
                if diagnostics.get("evidence_incomplete"):
                    warnings.append("部分版本元数据不可用或超出读取预算，请在应用内复核")
        except Exception:
            diagnostics = None
            warnings.append("用途分析未完成，请核对清单后重试深度分析")
    if review and observer is not None and not observer.failed and diagnostics:
        coverage["rule_set"] = "windows-review-1"
        data = dict(schema_version=1, generated_at=report_model.now_str(), scan_id=scan_id,
                    scan_started_at=scan.get("scan_started_at", ""), scan_finished_at=when,
                    system=scan.get("system") or {}, scan_seconds=scan.get("scan_seconds"),
                    coverage=coverage, green=[], yellow=[], red=[], notices=[],
                    diagnostics=diagnostics, inspection=inspection, inspection_time=report_model.now_str())
        triage.summarize(data, sizes, observer.review, observer.installations, unknown_dirs)
        return data, sources
    rows = []
    # Keep rule hits as well as the largest other leaf directories.
    parents = {inventory.parent_of(p) for p in sizes}
    other = 0
    for path, size in sorted(sizes.items(), key=lambda pair: (-pair[1], pair[0])):
        if path in unknown_dirs:
            continue
        meta = items.get(path, {})
        kind = meta.get("kind", "directory")
        rule = rules.directory_rule(path) if kind == "directory" else ""
        if not rule and not selected:
            if path in parents or other >= 30:
                continue
            other += 1
        rows.append({
            "path": path, "name": meta.get("name") or inventory.base_of(path), "size_bytes": size,
            **({"kind": kind, "files": meta.get("files"), "object_id": meta.get("object_id")} if meta else {}),
            "size": f"{size / 2**20:.2f} MB", "source": "macOS 文件清单" if selected else "CSV" if sources else "scan.groups",
            "scan_id": scan_id, "measured_at": when, "is_estimate": not coverage["complete"],
            "content_profile": ("普通文件" if kind == "file" else
                                "目录规则 " + rule if rule else "目录，未命中明确规则"),
            "why_manual": "名称无法证明内容可再生", "disposal": "请先核对用途与备份",
            "risk": "此草稿不授予操作权限",
        })
    return {
        "schema_version": 1, "generated_at": report_model.now_str(), "scan_id": scan_id,
        "scan_started_at": scan.get("scan_started_at", ""), "scan_finished_at": when,
        **({"diagnostics": diagnostics} if diagnostics else {}),
        "system": scan.get("system") or {}, "scan_seconds": scan.get("scan_seconds"),
        "coverage": coverage, "green": [], "red": [], "yellow": rows,
        **({"inspection": inspection, "inspection_time": report_model.now_str()} if inspection is not None else {}),
        "summary": {"overview": ("指定目录的直接子项，按逻辑大小排序。候选总量不等于可释放空间。"
                                 if selected else "规则命中目录及最多 30 个其他叶目录。所有条目均待人工复核。")},
    }, sources


def history_comparison(data, previous, reg, proofs=None):
    result = scope.compare(previous, data, proofs)
    comparable = result["status"] == "comparable"
    note = ("仅比较两轮都列出的同类型项目，未列出的项目不推断为已清理。" if comparable else
            scope.REASONS[result["reasons"][0]] + "，未推算增减。")
    old = {contracts.path_key(i["path"]): i for t in report_model.SECTIONS
           for i in previous.get(t, [])} if comparable else {}
    proof = (proofs or {}).get(data.get("scan_id"))
    known = {}
    if reg.get("dirs"):
        if (proof and (comparable or not previous)
                and reg.get("scope_key") == observations.scope_key(data, proof)):
            known = {contracts.path_key(k): v for k, v in reg["dirs"].items()}
        else:
            note += " 档案来源缺失或不符，未套用历史决定。"
    rows = []
    for tier in report_model.SECTIONS:
        for item in data.get(tier, []):
            key = contracts.path_key(item["path"])
            entry, prior = known.get(key, {}), old.get(key)
            if item.get("history") == "returned":
                item.pop("history")
            if entry.get("tier") == "keep":
                item.update(exec_status="user_keep", recommended_action="沿用用户保留决定")
            if not prior and not entry:
                continue
            delta, reason = scope.item_change(prior, item)
            now = item.get("size_bytes")
            then = prior["size_bytes"] if delta is not None else None
            returned = bool(now and then == 0 and any(
                sample["size"] > 0 and sample.get("at", "") < previous.get("scan_finished_at", "")
                for sample in entry.get("history", []) if sample.get("at")))
            if returned:
                item["history"] = "returned"
            rows.append(dict(path=item["path"], delta_bytes=delta, before_bytes=then, reason=reason,
                             after_bytes=now, returned=returned, decision=entry.get("tier"),
                             note=entry.get("note", "")))
    rows.sort(key=lambda r: (r["delta_bytes"] is None, -(r["delta_bytes"] or 0), r["path"]))
    return {**result, "comparable": comparable, "note": note, "rows": rows,
            "from": previous.get("scan_finished_at", ""), "to": data.get("scan_finished_at", "")}


def prepare_history(data, args, warnings, mode, native):
    previous = read_analysis(args.previous) if args.previous else None
    if previous is not None:
        if previous.get("redacted"):
            raise ValueError("脱敏副本不能用于 --previous，请选择本机原始报告")
        validate(previous)
    reg = registry.normalize_reg(read_object(args.registry) if args.registry else {})
    checks = []
    try:
        previous, proofs, series, stored = observations.read(data, previous, native)
        comparison = history_comparison(data, previous, reg, proofs)
        data["comparison"] = comparison
        if not comparison["comparable"]:
            warnings.append(comparison["note"])
        if native or data.get("diagnostics"):
            diag = data.setdefault("diagnostics", usage.empty(data["scan_id"]))
            diag["growth"] = dict(status=comparison["status"], reasons=comparison["reasons"], rows=[])
            if comparison["comparable"]:
                proof = proofs[data["scan_id"]]
                comparison["volumes"] = observations.volume_changes(data, proof)
                events = growth.load_cleanup_events(str(observations.paths()[0].parent / "audit.jsonl")) if native else {}
                if native and args.post_check:
                    ba = report_model.normalize_before_after(dict(before_after=read_object(args.post_check)), warnings)
                    checks = observations.event_checks(ba, previous, proof, events, data["coverage"]["measured_us"])
                    if checks and len(checks) == len(ba["items"]):
                        data["before_after"] = ba
                    elif checks:
                        warnings.append("复扫中仅部分路径匹配本轮来源和成功事件，未引用整批复扫合计")
                    else:
                        warnings.append("复扫未匹配本机基线和逐项成功事件，未建立回长基线")
                observations.trends(data, previous, series, stored + checks, events, proof)
        if mode == "record" and native:
            data["observation_ref"] = uuid.uuid4().hex
    except (OSError, sqlite3.Error, TypeError, ValueError, KeyError, OverflowError):
        data.pop("comparison", None)
        warnings.append("历史库或复扫记录不可用，保留原件。请核对版本、锁和来源后重试，本轮仅展示占用")
    return checks


def probe_review(data, incremental, log):
    """Only refresh states from the live inventory. Never copy an earlier availability."""
    import environment
    import probe

    comparison = data.get("comparison") or {}
    skip = set()
    if incremental and comparison.get("comparable"):
        skip = {row["path"] for row in comparison["rows"] if row.get("delta_bytes") == 0}
    tiers = {row["path"]: tier for tier in report_model.SECTIONS for row in data[tier]
             if tier == "green" or row["path"] not in skip}
    skipped = sum(len(data[t]) for t in report_model.SECTIONS) - len(tiers)
    log(f"[探测] 检查 {len(tiers)} 项，跳过 {skipped} 项")
    env = environment.snapshot(drives=data["coverage"]["drives"])
    assessments = probe.assess_many(list(tiers), nature_map=tiers, env=env, max_files=96,
                                    max_depth=3, do_write_probe=False)
    if incremental:
        data["incremental"] = dict(comparable=bool(comparison.get("comparable")),
                                   checked=len(assessments), skipped=skipped)
        data["notices"].append(
            f"增量复核保留本轮全盘计量，新探测 {len(assessments)} 项。"
            f"{skipped} 项非绿灯目录大小未变，未沿用旧占用状态。" if comparison.get("comparable")
            else "缺少同范围的有效观测，本轮对全部入选目录重新探测。")
    return env, dict(scan_id=data["scan_id"], assessed_at=report_model.now_str(), assessments=assessments)


def progress(message):
    print(message, file=sys.stderr, flush=True)


def run(args):
    warnings, sources, checks = [], [], []
    log = progress if getattr(args, "progress", False) else lambda message: None
    if args.command == "history":
        if args.clear:
            observations.clear()
        path = observations.paths()[0]
        print("观测库大小", path.stat().st_size if path.exists() else 0, "B")
        return
    mode = args.history_mode or ("read" if args.previous or args.registry else "off")
    if args.no_history:
        if args.history_mode not in ("off", None):
            raise ValueError("--no-history 与 --history-mode 冲突")
        mode = "off"
    if mode == "off" and (args.previous or args.registry):
        raise ValueError("历史已关闭，不能同时使用 --previous 或 --registry")
    live = args.command == "analyze" and not (args.csv or args.scan)
    if mode == "record" and not live:
        raise ValueError("--history-mode record 仅支持本机新鲜完整扫描")
    native = None
    if args.command == "report":
        data = read_analysis(args.analysis)
        validate(data)
    else:
        if (args.start_everything or args.scratch_dir or args.check_status or args.incremental or args.ephemeral
                or args.reconcile) and (
                not live or sys.platform != "win32"):
            raise ValueError("Everything、临时工作区和状态探测选项仅支持 Windows 本机扫描")
        if args.incremental and mode == "off":
            raise ValueError("--incremental 需要 --history-mode read 或 record")
        if (args.check_status or args.incremental) and args.probe:
            raise ValueError("本轮实时探测不能与外部 --probe 混用")
        deep = (args.detail == "deep" or args.check_status or args.incremental or args.plan_migration
                or args.reconcile or bool(args.focus_volume or args.target_free_gib is not None))
        if args.local_evidence and (not live or args.detail != "deep"):
            raise ValueError("--local-evidence 需要本机新鲜扫描和 --detail deep")
        if args.post_check and mode != "record":
            raise ValueError("--post-check 需要 --history-mode record")
        if args.destination and not args.plan_migration:
            raise ValueError("--destination 需要 --plan-migration")
        base = Path.cwd()
        if args.local_device and not args.csv:
            raise ValueError("--local-device 仅用于本机导出的 --csv 清单")
        if args.csv:
            scan = {"file_inventory": {"csv": [{"path": p} for p in args.csv]},
                    "coverage": {"method": "csv", "partial": True}}
            if args.local_device:
                scan["system"] = device_info.enrich({})
        elif args.scan:
            scan = read_object(args.scan)
            base = Path(args.scan).resolve().parent
        else:
            scan = live_scan(args.drives, args.roots, args.inventory_out, args.top, args.min_mb,
                             deep=deep, evidence=args.local_evidence, start_everything=args.start_everything,
                             scratch_dir=args.scratch_dir, show_progress=args.progress)
        if not all(isinstance(scan.get(k, {}), dict) for k in ("system", "coverage", "file_inventory")):
            raise ValueError("扫描 system、coverage 和 file_inventory 应为对象")
        context = dict(live=live, deep=deep, all_fixed=live and not args.drives and not args.roots)
        if scan.get("redacted"):
            raise ValueError("请选择本机原始报告，脱敏副本不能用作扫描来源")
        caps = scope.capabilities(scan, context)
        if args.local_evidence and not caps["evidence"]:
            warnings.append("本轮覆盖受限，不补读产品文件或推断版本状态。安装登记仅用于匹配已读目录。")
        log("[分析] 核对文件、归属和重复路径")
        with ThreadPoolExecutor(max_workers=2) as pool:
            tasks = {}
            if args.reconcile:
                import scan as scanner
                tasks = {d[:2]: pool.submit(scanner.direct_totals, d, log)
                         for d in scan["coverage"]["drives"] if re.fullmatch(r"[A-Z]:\\", d)}
                log("[直读] 校验各卷目录，跳过重解析点")
            data, sources = draft(scan, base, warnings, deep=deep,
                                  evidence=args.local_evidence and caps["evidence"], local=live,
                                  registry_names=args.local_evidence and scan["coverage"].get("fresh") is True
                                  and not scan["coverage"].get("reused"),
                                  review=deep and live and sys.platform == "win32", log=log if args.progress else None)
            for volume in data.get("storage_review", {}).get("volumes", []):
                if volume["mount"] in tasks:
                    volume["direct"] = tasks[volume["mount"]].result()
        if data.get("storage_review"):
            triage.describe(data, scan, args.ephemeral)
        caps = scope.capabilities(dict(scan, coverage=data["coverage"]), context)
        if mode == "record" and not caps["record"]:
            if data["coverage"].get("reused") or not caps["deep"]:
                raise ValueError("记录需要新鲜、完整且可核对的卷或指定根，请改用 --history-mode off")
            warnings.append("本轮范围或读取不完整，已停止历史比较和记录，保留已读结果")
            mode = "off"
        if live and mode != "off" and caps["record"]:
            native = device_info.native_volumes(data["coverage"]["drives"])
            if not native:
                warnings.append("无法取得本机卷身份，未写入历史，按单轮展示")
        if mode == "record" and sum(len(data[t]) for t in report_model.SECTIONS) > 5000:
            warnings.append("本轮历史最多记录 5,000 个目录，未入库项不推算变化")
        if args.plan_migration or args.focus_volume or args.target_free_gib is not None:
            data.setdefault("diagnostics", usage.empty(data["scan_id"]))
            try:
                if args.plan_migration and caps["migration"]:
                    device_info.planning_metadata(data["system"].get("volumes", []), data["coverage"]["measured_us"])
                migration.build(data, args, caps["migration"], time.time_ns() // 1000)
            except (OSError, KeyError, TypeError, OverflowError):
                warnings.append("迁移规划未完成，请重新核对卷信息与目标容量")
        validate(data)
    if data.get("redacted") and (mode != "off" or args.inspection or args.probe):
        raise ValueError("请选择本机原始报告，脱敏副本不能关联历史或补充信息")
    build_report.attach_inspection(data, args.inspection, sources)
    if mode != "off":
        if "diagnostics" in data:
            import diagnostics
            diagnostics.normalize(data, warnings)
        checks = prepare_history(data, args, warnings, mode, native)
    if args.command == "analyze" and mode != "record":
        data["history_mode"] = mode
    env = None
    probe = read_object(args.probe) if args.probe else None
    if live and (args.check_status or args.incremental) and data.get("storage_review"):
        env, probe = probe_review(data, args.incremental, log)
    if probe is None and not (data.get("times") or {}).get("probe_assessed_at"):
        warnings.append("未提供探测，缺少证据的执行状态显示未知")
    log("[报告] 核对分级、历史与空间合计")
    if live:
        data["generated_at"] = report_model.now_str()
    data, notes = report_model.normalize(data, env=env, probe=probe)
    warnings.extend(notes)
    data["notices"] = list(dict.fromkeys(data.get("notices", []) + warnings))
    default = Path(os.environ.get("STORAGE_ANALYZER_STATE") or "state") / "reports" / uuid.uuid4().hex[:12]
    out = Path(args.out_dir or default).resolve()
    out.mkdir(parents=True, exist_ok=True)
    outputs = ["report.html"]
    if args.with_json:
        outputs.extend(("analysis.json", "manifest.json"))
    files = {name: str(out / name) for name in outputs}
    if any(Path(path).exists() for path in files.values()):
        raise ValueError("输出文件已存在，请指定新的 --out-dir 以保留历史")
    html = build_report.static_html(data, args.template)
    with open(files["report.html"], "x", encoding="utf-8") as f:
        f.write(html)
        f.flush()
        if mode == "record" and data.get("observation_ref"):
            try:
                observations.commit(data, native, checks)
            except (sqlite3.Error, ValueError, OSError, OverflowError, TypeError, KeyError):
                data.pop("observation_ref", None)
                data["notices"].insert(0, "本轮未写入历史，请核对观测库、版本和采集时间。既有记录未改动")
                f.seek(0)
                f.write(build_report.static_html(data, args.template))
                f.truncate()
    if args.with_json:
        statefile.save_json(files["analysis.json"], data)
        statefile.save_json(files["manifest.json"], {
            "version": 1, "scan_id": data.get("scan_id"), "inputs": vars(args),
            "sources": sources, "outputs": files, "warnings": data["notices"],
        })
    for warning in data["notices"]:
        print(warning, file=sys.stderr)
    log("[完成] 已写入本机 HTML 报告")
    print(files["report.html"])


def main():
    parser = argparse.ArgumentParser(description="只读分析和静态报告")
    sub = parser.add_subparsers(dest="command", required=True)
    analyze = sub.add_parser("analyze")
    source = analyze.add_mutually_exclusive_group()
    source.add_argument("--drives", help="Windows 盘符，如 C,D")
    source.add_argument("--live", action="store_true", help="调用平台默认扫描")
    source.add_argument("--scan", help="已有扫描 JSON")
    source.add_argument("--csv", nargs="+", help="无表头清单，覆盖标记为未知")
    analyze.add_argument("--roots", nargs="+", metavar="PATH", help="macOS 指定目录或挂载卷，可多选")
    analyze.add_argument("--inventory-out", help="另存指定目录下已读文件的 CSV")
    analyze.add_argument("--top", type=int, help="每个指定目录列出的最大子项数，默认 40")
    analyze.add_argument("--min-mb", type=int, help="指定目录的子项门槛，单位 MiB，默认 0")
    analyze.add_argument("--local-device", action="store_true",
                         help="仅当 CSV 来自本机时，采集当前设备与存储卷信息")
    analyze.add_argument("--detail", choices=("standard", "deep"), default="standard")
    analyze.add_argument("--local-evidence", action="store_true", help="限本机深度采集，读取白名单元数据")
    analyze.add_argument("--progress", action="store_true", help="分阶段进度和预计剩余时间")
    analyze.add_argument("--start-everything", action="store_true", help="无 IPC 时尝试启动 Everything")
    analyze.add_argument("--check-status", action="store_true", help="对本机重点目录只读探测占用")
    analyze.add_argument("--reconcile", action="store_true", help="直读各卷文件元数据，独立对账并记录拒绝访问次数")
    analyze.add_argument("--incremental", action="store_true", help="同范围全量计量，仅重查新增、变更和绿灯项")
    analyze.add_argument("--scratch-dir", help="在指定目录下创建独立的扫描清单工作区")
    analyze.add_argument("--ephemeral", action="store_true", help="仅在分析期间保留本次独立工作区的清单")
    analyze.add_argument("--post-check", help="与上轮原始记录匹配的 verify compare JSON")
    analyze.add_argument("--focus-volume")
    analyze.add_argument("--target-free-gib")
    analyze.add_argument("--plan-migration", action="store_true", help="只生成静态建议")
    analyze.add_argument("--destination", action="append")
    history = sub.add_parser("history", help="查看本机观测库大小")
    history.add_argument("--clear", action="store_true", help="清除新增观测及其映射，保留原档案")
    report = sub.add_parser("report")
    report.add_argument("--analysis", required=True, help="第四版 HTML 或 analysis.json")
    for p in (analyze, report):
        build_report.add_options(p)
        p.add_argument("--out-dir")
        p.add_argument("--probe")
        p.add_argument("--with-json", action="store_true",
                       help="另存可编辑的 analysis.json 和来源清单 manifest.json")
        p.add_argument("--history-mode", choices=("off", "read", "record") if p is analyze else ("off", "read"),
                       help="默认关闭，显式历史输入只读。连续观察请在本机选择 record")
        p.add_argument("--no-history", action="store_true")
        p.add_argument("--previous", help="上一轮原始 V4 或 JSON，需本机来源记录才能比较")
        p.add_argument("--registry", help="只读目录档案")
    try:
        args = parser.parse_args()
        if args.command == "analyze":
            if args.roots and (args.csv or args.scan or args.drives is not None):
                parser.error("--roots 仅用于本机扫描")
            if not args.roots and not (args.csv or args.scan or args.drives is not None or args.live):
                parser.error("请指定 --live、--roots、--drives、--csv 或 --scan")
            if not args.roots and any(x is not None for x in (args.inventory_out, args.min_mb, args.top)):
                parser.error("--inventory-out、--top、--min-mb 需要指定 --roots")
        if getattr(args, "ephemeral", False):
            if args.with_json or args.csv or args.scan or sys.platform != "win32":
                parser.error("--ephemeral 仅用于 Windows 本机单网页分析，保留来源清单时请省略")
            with tempfile.TemporaryDirectory(dir=args.scratch_dir, prefix="sa-live-") as folder:
                args.scratch_dir = folder
                run(args)
        else:
            run(args)
    except (AttributeError, KeyError, IndexError):
        parser.error("输入字段格式有误，请检查扫描文件和清单")
    except (OSError, ValueError, TypeError, sqlite3.Error, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
