"""Read-only entry point. No server, cleanup command or model is started."""
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import re
import subprocess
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
    if data.get("schema_version", 1) != 1:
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


def live_scan(drives, roots=None, inventory_out=None, top=None, min_mb=None):
    cmd = [sys.executable, str(SCRIPTS / "scan.py")]
    if drives is not None:
        if sys.platform != "win32" or not re.fullmatch(r"[a-zA-Z](,[a-zA-Z])*", drives):
            raise ValueError("--drives 适用于 Windows，格式如 C,D")
        cmd += ["--drives", ",".join(dict.fromkeys(drives.upper().split(",")))]
    if roots:
        if sys.platform != "darwin":
            raise ValueError("--roots 目前用于 macOS 本机扫描")
        cmd.extend(["--roots", *roots])
        for flag, value in (("--inventory-out", inventory_out), ("--top", top), ("--min-mb", min_mb)):
            if value is not None:
                cmd.extend([flag, str(value)])
    proc = subprocess.run(cmd, capture_output=True, encoding="utf-8",
                          env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if proc.returncode:
        raise ValueError(proc.stderr.strip() or "扫描失败")
    scan = json.loads(proc.stdout)
    if scan.get("error"):
        raise ValueError(scan["message"])
    return scan


def checked_rows(entries, base, coverage, warnings, direct, sources):
    seen = set()
    total = 0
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
        for filename, size in inventory.iter_rows_counted(path, stats):
            if drive and not filename.casefold().startswith(drive.casefold()):
                raise ValueError(f"{key}.drive 与文件路径不一致")
            directory = inventory.parent_of(filename)
            if not directory:
                raise ValueError(f"{key} 请使用完整文件路径")
            direct[directory] = direct.get(directory, 0) + size
            rows += 1
            yield filename, size
        if not rows or desc.get("rows", rows) != rows:
            raise ValueError(f"{key}.rows 与有效行数 {rows} 不符，请重新扫描")
        if stats["malformed"]:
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
    if expected and sorted(d.casefold() for d in expected) != drives:
        raise ValueError("coverage.drives 与清单盘符不符，请核对多盘输入")
    if coverage.get("files_scanned", total) != total:
        raise ValueError("coverage.files_scanned 与清单合计不符，请核对多盘输入")
    coverage["files_scanned"] = total


def read_inventory(entries, base, coverage, warnings):
    direct, sources = {}, []
    rows = checked_rows(entries, base, coverage, warnings, direct, sources)
    inspection = inspector.summarize(rows, offline=True)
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


def draft(scan, base, warnings):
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
        sizes, sources, inspection = read_inventory(entries, base, coverage, warnings)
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
    if not sizes and coverage.get("scope") == "mac_summary":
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
    rows = []
    # Keep rule hits as well as the largest other leaf directories.
    parents = {inventory.parent_of(p) for p in sizes}
    other = 0
    for path, size in sorted(sizes.items(), key=lambda pair: (-pair[1], pair[0])):
        meta = items.get(path, {})
        kind = meta.get("kind", "directory")
        rule = rules.directory_rule(path) if kind == "directory" else ""
        if not rule and not selected:
            if path in parents or other >= 30:
                continue
            other += 1
        rows.append({
            "path": path, "name": meta.get("name") or inventory.base_of(path), "size_bytes": size,
            **({"kind": kind, "files": meta.get("files")} if meta else {}),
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
        "system": scan.get("system") or {}, "scan_seconds": scan.get("scan_seconds"),
        "coverage": coverage, "green": [], "red": [], "yellow": rows,
        **({"inspection": inspection, "inspection_time": report_model.now_str()} if inspection is not None else {}),
        "summary": {"overview": ("指定目录的直接子项，按逻辑大小排序。候选总量不等于可释放空间。"
                                 if selected else "规则命中目录及最多 30 个其他叶目录。所有条目均待人工复核。")},
    }, sources


def history_comparison(data, previous, reg):
    # An absent directory may be below a reporting threshold or outside scan scope.
    def scope(d):
        cov = contracts.coverage_facts(d.get("coverage"))
        if cov.get("scope") == "mac_roots":
            roots = cov.get("roots") or []
            if (not isinstance(roots, list) or not roots or cov.get("method") != "walk" or cov.get("errors")
                    or cov.get("denied_dirs") or cov.get("reused") or cov.get("suspect") or cov.get("limited")
                    or any(not isinstance(r, dict) or r.get("status") != "ok" or r.get("failed") or r.get("denied")
                           or r.get("mounts_skipped") or not r.get("path")
                           or r.get("device") is None or r.get("inode") is None for r in roots)):
                return None
            return ("mac_roots", cov.get("min_bytes"), cov.get("top"),
                    sorted((r["path"], r["device"], r["inode"]) for r in roots))
        if (cov.get("complete") is True and cov.get("drives") and cov.get("method")
                and not any(cov.get(k) for k in ("partial", "limited", "suspect", "reused",
                                                  "denied_dirs", "errors"))):
            return sorted(cov["drives"]), cov.get("method")
        return None

    current = scope(data)
    earlier = previous.get("scan_finished_at", "")
    later = data.get("scan_finished_at", "")
    ordered = bool(earlier and later and earlier < later)
    if current and current[0] == "mac_roots":
        before = (previous.get("coverage") or {}).get("measured_us")
        after = data["coverage"].get("measured_us")
        ordered = (bool(earlier and later and earlier <= later)
                   and type(before) is int and type(after) is int and before < after)
    comparable = bool(previous and current and current == scope(previous) and ordered)
    note = ("仅比较两轮都列出的同类型项目，未列出的项目不推断为已清理。" if comparable else
            "扫描范围、覆盖或时间不可直接比较，未推算增减。" if previous else "仅展示历史决定。")
    old = {contracts.path_key(i["path"]): i for t in report_model.SECTIONS
           for i in previous.get(t, [])} if comparable else {}
    known = {contracts.path_key(k): v for k, v in reg.get("dirs", {}).items()}
    rows = []
    for tier in report_model.SECTIONS:
        for item in data.get(tier, []):
            key = contracts.path_key(item["path"])
            entry, prior = known.get(key, {}), old.get(key, {})
            if prior and prior.get("kind") != item.get("kind"):
                prior = None
            if item.get("history") == "returned":
                item.pop("history")
            if entry.get("tier") == "keep":
                item.update(exec_status="user_keep", recommended_action="沿用用户保留决定")
            if not prior and not entry:
                continue
            then, now = prior.get("size_bytes"), item.get("size_bytes")
            delta = now - then if type(now) is int and type(then) is int else None
            returned = bool(comparable and now and then == 0 and any(
                sample["size"] > 0 and sample.get("at", "") < previous["scan_finished_at"]
                for sample in entry.get("history", []) if sample.get("at")))
            if returned:
                item["history"] = "returned"
            rows.append({"path": item["path"], "delta_bytes": delta, "before_bytes": then,
                         "after_bytes": now, "returned": returned,
                         "decision": entry.get("tier"), "note": entry.get("note", "")})
    rows.sort(key=lambda r: (r["delta_bytes"] is None, -(r["delta_bytes"] or 0), r["path"]))
    return {"comparable": comparable, "note": note, "rows": rows,
            "from": previous.get("scan_finished_at", ""), "to": data.get("scan_finished_at", "")}


def run(args):
    warnings, sources = [], []
    if args.command == "report":
        data = read_analysis(args.analysis)
        validate(data)
    else:
        base = Path.cwd()
        if args.local_device and not args.csv:
            raise ValueError("--local-device 仅用于本机导出的 --csv 清单")
        if args.csv:
            scan = {"file_inventory": {"csv": [{"path": p} for p in args.csv]},
                    "coverage": {"method": "csv", "partial": True}}
            if args.local_device:
                import device_info
                scan["system"] = device_info.enrich({})
        elif args.scan:
            scan = read_object(args.scan)
            base = Path(args.scan).resolve().parent
        else:
            scan = live_scan(args.drives, args.roots, args.inventory_out, args.top, args.min_mb)
        data, sources = draft(scan, base, warnings)
        validate(data)
    build_report.attach_inspection(data, args.inspection, sources)
    if args.previous or args.registry:
        previous = read_analysis(args.previous) if args.previous else {}
        if args.previous:
            validate(previous)
        reg = read_object(args.registry) if args.registry else {}
        if reg.get("version", 1) != 1:
            raise ValueError("registry.version 不支持，请保留原档案")
        data["comparison"] = history_comparison(data, previous, registry.normalize_reg(reg))
    probe = read_object(args.probe) if args.probe else None
    if probe is None and not (data.get("times") or {}).get("probe_assessed_at"):
        warnings.append("未提供探测，缺少证据的执行状态显示未知")
    data, notes = report_model.normalize(data, probe=probe)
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
    if args.with_json:
        statefile.save_json(files["analysis.json"], data)
        statefile.save_json(files["manifest.json"], {
            "version": 1, "scan_id": data.get("scan_id"), "inputs": vars(args),
            "sources": sources, "outputs": files, "warnings": data["notices"],
        })
    for warning in data["notices"]:
        print(warning, file=sys.stderr)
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
    report = sub.add_parser("report")
    report.add_argument("--analysis", required=True, help="第四版 HTML 或 analysis.json")
    for p in (analyze, report):
        build_report.add_options(p)
        p.add_argument("--out-dir")
        p.add_argument("--probe")
        p.add_argument("--with-json", action="store_true",
                       help="另存可编辑的 analysis.json 和来源清单 manifest.json")
        p.add_argument("--previous", help="上一轮第四版 HTML 或 analysis.json")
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
        run(args)
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
