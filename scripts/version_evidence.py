"""Conservative version review. No launcher, installer or content is executed."""

import json
import os
from pathlib import Path
import plistlib
import re
import stat
import time

VERSION = re.compile(r"(?:v|app-)?(\d{1,6}(?:\.\d{1,6}){1,3})(?:-(alpha|beta|rc)\.(\d{1,5}))?", re.I)
EXT = re.compile(r"([a-z0-9._-]+\.[a-z0-9._-]+)-(\d+\.\d+\.\d+(?:-rc\.\d+)?)", re.I)
MAX_FILE = 2**20


def version_key(value):
    m = VERSION.fullmatch(value)
    if not m or int(m[1].split(".")[0]) >= 1900:
        return None
    nums = tuple(map(int, m[1].split(".")))
    return (
        nums
        + (0,) * (4 - len(nums))
        + ({"alpha": 0, "beta": 1, "rc": 2, "": 3}[(m[2] or "").lower()], int(m[3] or 0))
    )


def decide(e):
    """Positive references veto retirement, even if a newer version exists."""
    if any(e.get(k) for k in ("keep", "system", "protected", "only_valid")):
        return "protected"
    refs = e.get("profiles", [])
    if any(e.get(k) for k in ("running", "launcher", "dependency", "active")) or any(refs):
        return "conflict" if e.get("obsolete") else "active"
    if e.get("pending") or e.get("reboot"):
        return "pending"
    if e.get("rollback") or e.get("repair"):
        return "rollback"
    if (
        e.get("obsolete")
        and e.get("replacement")
        and e.get("references_complete") is True
        and all(r is False for r in refs)
        and not e.get("evidence_incomplete")
    ):
        return "obsolete_review"
    return "unconfirmed"


class Metadata:
    """Only opened on explicit request, for matching files seen in the fresh source stream."""

    def __init__(self):
        self.count = self.total = 0
        self.deadline = time.monotonic() + 10
        self.incomplete = False

    @staticmethod
    def signature(st):
        if (
            stat.S_ISLNK(st.st_mode)
            or getattr(st, "st_file_attributes", 0) & 0x541400
            or st.st_nlink != 1
            or not stat.S_ISREG(st.st_mode)
        ):
            raise ValueError
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    def read(self, path, kind):
        try:
            p = Path(path)
            if (
                self.count >= 200
                or self.total >= 16 * MAX_FILE
                or time.monotonic() > self.deadline
                or not p.is_absolute()
                or ".." in p.parts
            ):
                raise ValueError
            self.count += 1
            for parent in reversed(p.parents):
                st = parent.lstat()
                if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x541400:
                    raise ValueError
            before = self.signature(p.lstat())
            if before[2] > min(MAX_FILE, 16 * MAX_FILE - self.total):
                raise ValueError
            with open(
                p, "rb", opener=lambda path, flags: os.open(path, flags | getattr(os, "O_NOFOLLOW", 0))
            ) as f:
                if self.signature(os.fstat(f.fileno())) != before:
                    raise ValueError
                blob = f.read(before[2])
                self.total += len(blob)
                if len(blob) != before[2] or self.signature(os.fstat(f.fileno())) != before:
                    raise ValueError
            if self.signature(p.lstat()) != before or time.monotonic() > self.deadline:
                raise ValueError
            if kind == "bundle":
                obj = plistlib.loads(blob)
                return tuple(
                    obj[k] for k in ("CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleVersion")
                )
            obj = json.loads(blob)
            if kind == "manifest":
                refs = [x["digest"] for x in [obj["config"], *obj["layers"]]]
                if not refs or not all(re.fullmatch("sha256:[a-f0-9]{64}", v) for v in refs):
                    raise ValueError
                return {v.replace(":", "-") for v in refs}
            if kind == "obsolete" and isinstance(obj, dict) and all(type(v) is bool for v in obj.values()):
                return {k.lower() for k, v in obj.items() if v}
            if kind == "extensions" and isinstance(obj, list):
                return {(item["identifier"]["id"] + "-" + item["version"]).lower() for item in obj}
            raise ValueError
        except Exception:
            self.incomplete = True
            return None


def collect_metadata(reader, app, root, path, rel):
    """Exact product-relative allowlist. Do not follow references found inside metadata."""
    if app == "Ollama" and len(rel) == 6 and rel[:2] == ["models", "manifests"]:
        return "manifest", reader.read(path, "manifest")
    if app == "VSCode":
        if rel == ["extensions", ".obsolete"]:
            return "obsolete", reader.read(path, "obsolete")
        if rel in (["extensions", "extensions.json"], ["user", "extensions.json"]) or (
            len(rel) == 4 and rel[:2] == ["user", "profiles"] and rel[-1] == "extensions.json"
        ):
            return "extensions", reader.read(path, "extensions")
    if root.endswith(".app") and rel == ["contents", "info.plist"]:
        return "bundle", reader.read(path, "bundle")
    return None, None


def candidate(parts, role):
    for i, part in enumerate(parts):
        ext = EXT.fullmatch(part) if i and parts[i - 1] == "extensions" else None
        if ext:
            return ext[1], ext[2], "extension"
        if VERSION.fullmatch(part) or (part.startswith(("app-", "v")) and part[1:2].isdigit()):
            return "application", part, "installed"
    if role == "update_payload":
        return "payload", "", "download"
    return None


def merge_facts(record, **observed):
    """Merge only structured signals. A missing or unreadable profile vetoes retirement."""
    flags = (
        "keep",
        "system",
        "protected",
        "only_valid",
        "running",
        "launcher",
        "dependency",
        "active",
        "obsolete",
        "pending",
        "reboot",
        "rollback",
        "repair",
        "replacement",
    )
    facts = {k: True for k in flags if record.get(k) is True or observed.get(k)}
    profiles = record.get("profiles", [])
    if not isinstance(profiles, list) or any(type(v) is not bool and v is not None for v in profiles):
        profiles = [None]
    facts["profiles"] = profiles
    facts["references_complete"] = record.get("references_complete") is True
    facts["evidence_incomplete"] = (
        not facts["references_complete"]
        or None in profiles
        or bool(record.get("evidence_incomplete"))
        or (record.get("kind") == "extension" and not profiles)
        or any(
            type(record.get(k)) is not bool
            for k in ("running", "launcher", "dependency", "pending", "reboot", "repair", "rollback")
        )
    )
    return facts


def indexed_facts(rows):
    result = {}
    ambiguous = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        fields = ("install_root", "profile", "component", "version", "kind")
        if any(not isinstance(row.get(k), str) for k in fields):
            continue
        key = tuple(row[k] for k in fields)
        if key in result:
            ambiguous.add(key)
        result[key] = row
    return {key: value for key, value in result.items() if key not in ambiguous}
