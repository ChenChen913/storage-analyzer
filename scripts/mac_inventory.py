"""Selected macOS directory inventories. All measurements are per-path logical bytes."""
from contextlib import nullcontext
import bisect
import csv
import os
from pathlib import Path
import stat
import shutil
import sys
import time

import inspector


def _identity(meta):
    return meta.st_dev, meta.st_ino


def _parents(path):
    # APFS can resolve differently cased or Unicode-normalized names to one
    # directory. Compare filesystem identities without folding case on other volumes.
    return {_identity(parent.stat()) for parent in path.parents}


def _roots(paths):
    roots = []
    selected, ancestors = set(), set()
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_symlink() or not path.is_dir():
            raise ValueError(f"请选择可访问的真实目录，不能使用文件或符号链接：{path}")
        path = path.resolve(strict=True)
        info = path.stat()
        identity = _identity(info)
        if identity in selected:
            continue
        parents = _parents(path)
        if identity in ancestors or not selected.isdisjoint(parents):
            raise ValueError("扫描根目录不能相互包含，请只选上级目录或分别扫描")
        selected.add(identity)
        ancestors.update(parents)
        roots.append((path, info))
    if not roots:
        raise ValueError("需要至少一个目录")
    return roots


def _volume(path, system):
    mounts = [v["mount"] for v in system.get("volumes", []) if v.get("mount")]
    mount = max((m for m in mounts if path == m or path.startswith(m.rstrip("/") + "/")),
                key=len, default="/")
    if mount != "/" or sys.platform != "darwin":
        return mount
    # Users may attach a disk image to a custom mount outside /Volumes.
    current = Path(path)
    while current.parent != current and not os.path.ismount(current):
        current = current.parent
    if current.parent != current:
        mount = str(current)
        volume = dict(name=current.name, mount=mount, kind="挂载卷")
        try:
            total, used, free = shutil.disk_usage(mount)
            volume.update(total_bytes=total, used_bytes=used, free_bytes=free)
        except OSError:
            pass
        system.setdefault("volumes", []).append(volume)
    return mount


def _walk(root, device, stats, top, minimum, observer=None):
    """One traversal, no link following. Exclude incomplete subtrees from ranked sizes."""
    pending = [(root, None)]
    # Keep only ranked direct files and active directory counters, even when
    # the root has hundreds of thousands of files.
    directories = []
    ranked = []
    stats["eligible"] = 0

    def offer(item):
        if item.get("incomplete") or item["size_bytes"] < minimum:
            return
        stats["eligible"] += 1
        key = (-item["size_bytes"], item["path"])
        if len(ranked) < top or key < ranked[-1][0]:
            bisect.insort(ranked, (key, item))
            if len(ranked) > top:
                ranked.pop()

    while pending:
        folder, owner = pending.pop()
        try:
            with os.scandir(folder) as entries:
                for entry in entries:
                    try:
                        # Windows DirEntry.stat() reports st_dev=0, which would
                        # make ordinary children look like nested mounts.
                        meta = os.stat(entry.path, follow_symlinks=False)
                        if stat.S_ISLNK(meta.st_mode):
                            stats["links_skipped"] += 1
                            continue
                        if meta.st_dev != device:
                            stats["mounts_skipped"] += 1
                            if owner is not None:
                                owner["incomplete"] = True
                            continue
                        is_dir = stat.S_ISDIR(meta.st_mode)
                        if not is_dir and not stat.S_ISREG(meta.st_mode):
                            continue
                        current = owner
                        if current is None:
                            current = {"path": entry.path, "name": entry.name,
                                       "kind": "directory" if is_dir else "file",
                                       "size_bytes": 0, "files": 0, "object_id": str(meta.st_ino)}
                            if is_dir:
                                directories.append(current)
                        if is_dir:
                            pending.append((entry.path, current))
                            continue
                        current["files"] += 1
                        current["size_bytes"] += meta.st_size
                        if owner is None:
                            offer(current)
                        stats["files"] += 1
                        stats["logical_bytes"] += meta.st_size
                        if observer:
                            observer.meta = meta
                        yield entry.path, meta.st_size
                    except OSError as exc:
                        _failure(stats, owner, exc)
        except OSError as exc:
            _failure(stats, owner, exc)
    for child in directories:
        offer(child)
    stats["truncated"] = stats["eligible"] > top
    stats["status"] = "partial" if stats["denied"] or stats["failed"] or stats["mounts_skipped"] else "ok"
    stats["items"] = [item for _, item in ranked]


def _failure(stats, owner, exc):
    stats["denied" if isinstance(exc, PermissionError) else "failed"] += 1
    if owner is not None:
        owner["incomplete"] = True


def collect(paths, system, *, minimum=0, top=40, inventory_out=None, observer=None):
    """Stream each regular file into the inspector and an optional new CSV."""
    if minimum < 0 or top < 1:
        raise ValueError("--min-mb 不能为负，--top 必须大于零")
    roots = _roots(paths)
    if inventory_out:
        output = Path(inventory_out).expanduser()
        output = output.parent.resolve(strict=True) / output.name
        parents = _parents(output)
        if any(_identity(meta) in parents for _, meta in roots):
            raise ValueError("请把 --inventory-out 放在扫描范围以外")
        stream = open(output, "x", encoding="utf-8", newline="",
                      opener=lambda path, flags: os.open(path, flags, 0o600))
    else:
        stream = nullcontext()
    targets = []
    with stream as handle:
        writer = csv.writer(handle, quoting=csv.QUOTE_NONNUMERIC) if handle else None

        def rows():
            for root, meta in roots:
                stats = dict(path=str(root), drive=_volume(str(root), system),
                             device=str(meta.st_dev), inode=str(meta.st_ino), files=0, logical_bytes=0,
                             denied=0, failed=0, links_skipped=0, mounts_skipped=0)
                targets.append(stats)
                if observer:
                    observer.root, observer.mount = str(root), stats["drive"]
                    observer.unit(observer.mount, observer.root)
                for path, size in _walk(str(root), meta.st_dev, stats, top, minimum, observer):
                    if writer:
                        writer.writerow((path, size))
                    yield path, size

        inspection = inspector.summarize(rows(), offline=True, observer=observer)

    groups = {str(i): t.pop("items") for i, t in enumerate(targets)}
    details = []
    for drive in sorted({t["drive"] for t in targets}):
        parts = [t for t in targets if t["drive"] == drive]
        details.append(dict(drive=drive, source="walk", status="partial", partial=True,
                            files=sum(t["files"] for t in parts),
                            denied=sum(t["denied"] for t in parts),
                            links_skipped=sum(t["links_skipped"] for t in parts)))
    denied = sum(t["denied"] for t in targets)
    failed = sum(t["failed"] for t in targets)
    errors = [f"权限拒绝 {denied} 次，其他读取失败 {failed} 次。不完整的子树已排除，停止增长对比。"] if denied or failed else []
    note = ("仅统计所选范围内的普通文件，按路径计算逻辑字节。跳过符号链接和嵌套挂载点。"
            "硬链接可重复计入，稀疏文件的实际占用可能更低。")
    coverage = dict(method="walk", scope="mac_roots", roots=targets, top=top,
                    min_bytes=minimum, measured_us=time.time_ns() // 1000, partial=True, complete=False,
                    drives=[x["drive"] for x in details], drives_detail=details,
                    files_scanned=sum(t["files"] for t in targets),
                    denied_dirs=denied, errors=errors, caveats=[note, *errors])
    return groups, coverage, inspection
