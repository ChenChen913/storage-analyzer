"""Fix lossy rows in fresh, local Everything exports using directory metadata only."""
from collections import Counter
import csv
import ntpath
import os
from pathlib import Path
import stat

BAD = "\ufffd"
LIMIT = 2048


def exported_name(name):
    # Some Windows ES builds encode the two UTF-16 halves as two replacement characters.
    return "".join(BAD * 2 if ord(c) > 0xffff else c for c in name)


def recover(path, size, drive, listings):
    """Return the single matching file. A tie, denied access or link invalidates the export."""
    if not path.lower().startswith(drive.lower()) or not ntpath.isabs(path):
        raise ValueError("Unexpected volume")
    tail = path[len(drive):]
    parts = tail.split("\\")
    if (not tail or len(parts) > 128 or any(
            not part or part in (".", "..") or part.endswith((" ", ".")) or
            ":" in part or "/" in part or "\x00" in part for part in parts)):
        raise ValueError("Invalid relative path")
    parents = [Path(drive)]
    for index, part in enumerate(parts):
        hits = []
        final = index == len(parts)-1
        for parent in parents:
            if BAD in part:
                key = parent, part
                if key not in listings:
                    matches = []
                    with os.scandir(parent) as it:
                        for entry in it:
                            if exported_name(entry.name) == part:
                                matches.append(parent / entry.name)
                                if len(matches) > 256:
                                    raise ValueError("Too many candidates")
                    listings[key] = matches
                candidates = listings[key]
            else:
                candidates = [parent / part]
            for p in candidates:
                try:
                    st = p.lstat()
                except FileNotFoundError:
                    continue
                if stat.S_ISLNK(st.st_mode) or getattr(st, "st_file_attributes", 0) & 0x400:
                    raise ValueError("Reparse point")
                if final:
                    if stat.S_ISREG(st.st_mode) and (size is None or size == st.st_size):
                        hits.append((p, st.st_size))
                elif stat.S_ISDIR(st.st_mode):
                    hits.append(p)
                if len(hits) > 256:
                    raise ValueError("Too many candidates")
        parents = hits
    if len(parents) != 1 or BAD in str(parents[0][0]):
        raise ValueError("Ambiguous or missing name")
    return parents[0]


def inspect_export(source, drive):
    """Count physical rows and patch only a new temporary export, never an imported CSV."""
    rows, fixes = 0, {}
    stats = Counter()
    listings = {}
    with open(source, "rb") as handle:
        for rows, line in enumerate(handle, 1):
            if b"\xef\xbf\xbd" not in line and not line.rstrip().endswith((b",18446744073709551615", b",-1")):
                continue
            if len(fixes) + stats["unresolved_sizes"] >= LIMIT:
                raise ValueError("Too many incomplete records")
            path, field = next(csv.reader([line.decode("utf-8-sig")], strict=True))
            size = int(field)
            if not 0 <= size < 2**63:
                size = None
            try:
                actual, length = recover(path, size, drive, listings)
            except (ValueError, OSError):
                # Keep the original sentinel for the inventory reader. It records an
                # incomplete subtree and never treats the missing length as zero.
                if (size is None and BAD not in path and path.lower().startswith(drive.lower())
                        and ntpath.normpath(path) == path and ":" not in path[len(drive):]):
                    stats["unresolved_sizes"] += 1
                    continue
                raise
            if size is None:
                stats["sizes"] += 1
            if BAD in path:
                stats["names"] += 1
            fixes[rows] = ('"' + str(actual).replace('"', '""') + '",' + str(length) + '\r\n').encode("utf-8")
    if fixes:
        repaired = str(source) + ".fixed"
        with open(source, "rb") as src, open(repaired, "xb") as dst:
            for index, line in enumerate(src, 1):
                dst.write(fixes.get(index, line))
        os.replace(repaired, source)
    return rows, dict(stats)
