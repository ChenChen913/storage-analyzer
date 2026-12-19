"""Optional local observation store. Only commit() creates files or identity mappings."""

from contextlib import closing, contextmanager
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid

import contracts
import scope

DAY = 86400_000_000
SCHEMA = (
    "CREATE TABLE runs(scan_id TEXT PRIMARY KEY, captured_us INTEGER, scope_key TEXT, "
    "ref TEXT UNIQUE, payload TEXT, digest TEXT, policy_version INTEGER, status TEXT)",
    "CREATE INDEX recent ON runs(scope_key, captured_us)",
    "CREATE TABLE samples(scan_id TEXT REFERENCES runs ON DELETE CASCADE, item_key TEXT, "
    "kind TEXT, role TEXT, observed TEXT, logical_bytes INTEGER, PRIMARY KEY(scan_id,item_key))",
    "CREATE TABLE post_checks(event_id TEXT, scope_key TEXT, item_key TEXT, event_us INTEGER, "
    "verified_us INTEGER, payload TEXT, PRIMARY KEY(event_id,scope_key,item_key))",
)
ORIGINS = (
    "CREATE TABLE origins.identities(native TEXT PRIMARY KEY, token TEXT UNIQUE)",
    "CREATE TABLE origins.refs(ref TEXT PRIMARY KEY, stamp TEXT, proof TEXT)",
)


def paths():
    root = Path(os.environ.get("STORAGE_ANALYZER_STATE") or Path(__file__).resolve().parents[1] / "state")
    local = Path(
        os.environ.get("STORAGE_ANALYZER_ORIGINS")
        or Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local/share") / "StorageAnalyzer"
    )
    return root / "observations.sqlite3", local / "origins.sqlite3"


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(encode(value).encode()).hexdigest()


@contextmanager
def connection(write=False):
    main, identities = paths()
    if not write and not (main.is_file() and identities.is_file()):
        yield None
        return
    if write:
        for p in (main, identities):
            p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    mode = "?mode=rwc" if write else "?mode=ro"
    with closing(sqlite3.connect(main.resolve().as_uri() + mode, uri=True, timeout=0.25)) as db, db:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("ATTACH DATABASE ? AS origins", (identities.resolve().as_uri() + mode,))
        if write:
            db.execute("BEGIN IMMEDIATE")
        for name, schema in (("main", SCHEMA), ("origins", ORIGINS)):
            version = db.execute(f"PRAGMA {name}.user_version").fetchone()[0]
            if not version and write:
                for sql in schema:
                    db.execute(sql)
                db.execute(f"PRAGMA {name}.user_version=1")
            elif version != 1:
                raise ValueError("观测库版本不支持")
        yield db


def resolve(db, data):
    ref = data.get("observation_ref")
    if db is None or not ref or data.get("redacted"):
        return None
    row = db.execute(
        "SELECT stamp,proof FROM origins.refs JOIN runs USING(ref) WHERE ref=? AND status='ok'", (ref,)
    ).fetchone()
    if row and row[0] == encode(scope.stamp(data)):
        return json.loads(row[1])


def identity(db, native, create=False):
    """Map native volume identifiers locally. No native identifier goes into a report."""
    if not native or not all(native.values()):
        return None

    def token(key):
        if db is not None:
            row = db.execute("SELECT token FROM origins.identities WHERE native=?", (key,)).fetchone()
            if row:
                return row[0]
        if create:
            value = uuid.uuid4().hex
            db.execute("INSERT INTO origins.identities VALUES(?,?)", (key, value))
            return value

    host = token("host")
    volumes = {drive: token("volume:" + raw) for drive, raw in native.items()}
    if host and all(volumes.values()):
        return dict(host=host, volumes=volumes)


def scope_key(data, proof):
    return digest([proof, scope.description(data)[0]])


def compact(data):
    report = {k: data[k] for k in ("scan_id", "scan_finished_at", "coverage", "observation_ref") if k in data}
    device = data.get("system", {}).get("device") or {}
    report["system"] = {"device": {k: device.get(k) for k in ("model", "platform")}}
    report["system"]["volumes"] = [
        {k: v.get(k) for k in ("mount", "total_bytes", "free_bytes")}
        for v in data.get("system", {}).get("volumes", []) if isinstance(v, dict)
    ]
    internal = [contracts.path_key(str(p.absolute().parent)) for p in paths()]

    def trackable(row):
        key = contracts.path_key(row["path"])
        return not any(key[: len(root)] == root or root[: len(key)] == key for root in internal)

    left = 5000
    for tier in contracts.NATURE:
        report[tier] = [
            {k: row[k] for k in ("path", "size_bytes", "kind", "role", "object_id") if k in row}
            for row in data.get(tier, [])[:left]
            if trackable(row)
        ]
        left -= len(report[tier])
    return report


def volume_changes(data, proof):
    """Only use committed runs for the same machine, volumes, source and policy."""
    key = scope_key(data, proof)
    now = data["coverage"]["measured_us"]
    current = {scope.volume_key(v["mount"]): v for v in data["system"].get("volumes", []) if v.get("mount")}
    series = {m: [] for m in current}
    with connection() as db:
        if db is None:
            return []
        for ts, raw in db.execute(
            "SELECT captured_us,payload FROM runs WHERE scope_key=? AND status='ok' "
            "AND captured_us BETWEEN ? AND ? ORDER BY captured_us", (key, now - 30 * DAY, now - 1)
        ):
            prior = json.loads(raw)
            for v in prior["system"].get("volumes", []):
                if not v.get("mount"):
                    continue
                m = scope.volume_key(v["mount"])
                if m in current and v.get("total_bytes") == current[m].get("total_bytes"):
                    free = v.get("free_bytes")
                    if type(free) is int and free >= 0:
                        series[m].append(dict(at=prior.get("scan_finished_at", ""), free_bytes=free))
    rows = []
    for mount, samples in series.items():
        free = current[mount].get("free_bytes")
        if samples and type(free) is int and free >= 0:
            rows.append(dict(mount=mount, samples=samples, free_delta_bytes=free-samples[-1]["free_bytes"],
                             window_delta_bytes=free-samples[0]["free_bytes"]))
    return rows


def sample_rows(data):
    for tier in contracts.NATURE:
        for item in data.get(tier, []):
            n = item.get("size_bytes")
            yield (
                digest(contracts.path_key(item["path"])),
                item.get("kind", "directory"),
                "",
                ("incomplete" if n is None else "present" if n else "measured_zero"),
                n,
            )
    diag = data.get("diagnostics") or {}
    roots = {s["id"]: s.get("root") or s.get("mount") for s in diag.get("scopes", [])}
    for app in diag.get("apps", []):
        if app["app_id"] == "Storage Analyzer":
            continue
        for part in [app, *app["parts"]]:
            role = part.get("role", "total")
            key = [
                roots[app["scope_id"]],
                app["app_id"],
                app.get("instance_key"),
                role,
                part.get("profile_key"),
                part.get("route"),
            ]
            n = part["bytes"]
            if n is None and part.get("bytes_decimal"):
                n = int(part["bytes_decimal"])
            yield digest(key), "app", role, ("present" if n else "measured_zero"), n


def read(data, previous=None, native=None):
    """Resolve an explicit pair or the last committed same-scope run, with no writes."""
    proofs, series, checks = {}, {}, []
    with connection() as db:
        proof = identity(db, native) if native else resolve(db, data)
        if proof:
            proofs[data["scan_id"]] = proof
            key = scope_key(data, proof)
            if native and previous is None:
                row = db.execute(
                    "SELECT payload FROM runs WHERE scope_key=? AND status='ok' "
                    "ORDER BY captured_us DESC LIMIT 1",
                    (key,),
                ).fetchone()
                if row:
                    previous = json.loads(row[0])
            if native or previous:
                until = (previous or {}).get("coverage", {}).get("measured_us", 0)
                for item, ts, n, kind in db.execute(
                    "SELECT item_key,captured_us,logical_bytes,kind FROM samples JOIN runs USING(scan_id) "
                    "WHERE scope_key=? AND status='ok' AND kind='app' AND observed IN ('present','measured_zero') "
                    "AND captured_us<=? ORDER BY captured_us",
                    (key, until),
                ):
                    series.setdefault(item, []).append(dict(ts=ts / 1e6, size=n, kind=kind))
                checks = (
                    [
                        json.loads(row[0])
                        for row in db.execute(
                            "SELECT payload FROM post_checks WHERE scope_key=? AND event_us<? ORDER BY event_us",
                            (key, data["coverage"]["measured_us"]),
                        )
                    ]
                    if native
                    else []
                )
        if previous:
            old = resolve(db, previous)
            if old:
                proofs[previous["scan_id"]] = old
    return previous or {}, proofs, series, checks


def commit(data, native, checks=()):
    if (
        scope.description(data)[1]
        or not native
        or data.get("redacted")
        or not data.get("scan_id")
        or type(data["coverage"].get("measured_us")) is not int
        or data["coverage"]["measured_us"] <= 0
    ):
        raise ValueError("来源证据不足")
    snap = compact(data)
    ts = data["coverage"]["measured_us"]
    sid, ref = data["scan_id"], data["observation_ref"]
    samples = list(sample_rows(dict(snap, diagnostics=data.get("diagnostics"))))
    with connection(True) as db:
        proof = identity(db, native, create=True)
        if not proof or sorted(proof["volumes"]) != scope.description(data)[0]["drives"]:
            raise ValueError("卷身份缺失")
        key = scope_key(data, proof)
        fingerprint = digest([key, snap, samples, checks])
        prior = db.execute("SELECT digest FROM runs WHERE scan_id=?", (sid,)).fetchone()
        if prior:
            if fingerprint != prior[0]:
                raise ValueError("同一轮观测内容冲突")
            return
        latest = db.execute("SELECT MAX(captured_us) FROM runs WHERE scope_key=?", (key,)).fetchone()[0]
        if latest is not None and ts <= latest:
            raise ValueError("观测时刻未递增")
        db.execute("INSERT INTO origins.refs VALUES(?,?,?)", (ref, encode(scope.stamp(data)), encode(proof)))
        db.execute(
            "INSERT INTO runs VALUES(?,?,?,?,?,?,1,'ok')", (sid, ts, key, ref, encode(snap), fingerprint)
        )
        db.executemany("INSERT INTO samples VALUES(?,?,?,?,?,?)", ((sid, *row) for row in samples))
        for check in checks:
            db.execute(
                "INSERT OR IGNORE INTO post_checks VALUES(?,?,?,?,?,?)",
                (
                    check["event_id"],
                    key,
                    digest(contracts.path_key(check["path"])),
                    check["event_us"],
                    check.get("verified_us"),
                    encode(check),
                ),
            )
        db.execute("DELETE FROM post_checks WHERE event_us < ?", (ts - 90 * DAY,))
        days, boundary = set(), False
        rows = db.execute(
            "SELECT scan_id,captured_us FROM runs WHERE scope_key=? ORDER BY captured_us DESC", (key,)
        ).fetchall()
        for i, (old, t) in enumerate(rows):
            day = t // DAY
            if i >= 24 and (boundary or day in days and t >= ts - 30 * DAY):
                db.execute(
                    "DELETE FROM origins.refs WHERE ref IN (SELECT ref FROM runs WHERE scan_id=?)", (old,)
                )
                db.execute("DELETE FROM runs WHERE scan_id=?", (old,))
            days.add(day)
            boundary |= t < ts - 30 * DAY


def clear():
    with connection(True) as db:
        db.execute("DELETE FROM origins.refs WHERE ref IN (SELECT ref FROM runs)")
        db.execute("DELETE FROM runs")
        db.execute("DELETE FROM post_checks")


def event_checks(ba, previous, proof, events, measured_us):
    if (
        not ba
        or ba.get("verification_status") != "verified_by_rescan"
        or not proof
        or not previous.get("scan_id")
        or previous["scan_id"] != ba.get("scan_id")
    ):
        return []
    key = scope_key(previous, proof)
    cov = previous["coverage"]
    times = (cov.get("measured_us"), ba.get("taken_us"), ba.get("verified_us"), measured_us)
    if (
        not ba.get("scope_key")
        or ba["scope_key"] not in (previous.get("observation_ref"), key)
        or any(type(t) is not int for t in times)
        or not 0 < times[0] <= times[1] <= times[2] < times[3]
    ):
        return []
    units = [r["path"] for r in cov["roots"]] if cov.get("scope") == "mac_roots" else cov["drives"]
    roots = [contracts.path_key(d + "\\" if d.endswith(":") else d) for d in units]
    checks = []
    for item in ba["items"]:
        path = contracts.path_key(item["path"])
        event = events.get(path)
        if (
            not any(root and path[: len(root)] == root for root in roots)
            or not event
            or not event.get("event_id")
            or item.get("event_id") != event["event_id"]
            or event.get("scan_id") != previous["scan_id"]
            or not event.get("scope_key")
            or event["scope_key"] not in (key, previous.get("observation_ref"))
            or type(event.get("event_us")) is not int
            or not ba["taken_us"] <= event["event_us"] <= ba["verified_us"]
        ):
            continue
        checks.append(
            dict(
                item,
                event_us=event["event_us"],
                mode=event["mode"],
                at=event.get("at"),
                scope_key=key,
                taken_us=ba["taken_us"],
                verified_us=ba["verified_us"],
                verification_status="verified_by_rescan",
            )
        )
    return checks


def trends(data, previous, series, checks, events, proof):
    import growth

    diag = data["diagnostics"]
    rows, post = [], []
    key = scope_key(data, proof)
    ts = data["coverage"]["measured_us"] / 1e6
    before_ts = previous["coverage"]["measured_us"] / 1e6
    current = iter(sample_rows(data))
    anchors = {contracts.path_key(check["path"]): check for check in checks}
    for tier in contracts.NATURE:
        for item in data.get(tier, []):
            item_id, kind, _, _, n = next(current)
            path = item["path"]
            k = contracts.path_key(path)
            event = events.get(k)
            check = anchors.pop(k, None)
            if not check and not event:
                continue
            if check and (not event or event.get("event_id") == check["event_id"]):
                event = check
            ent = dict(scope_key=key, history=[dict(ts=ts, size=n, object_id=item.get("object_id"))])
            result = growth.post_event(path, ent, event)
            if result:
                post.append(result)
    for k, check in anchors.items():
        if k not in events or events[k].get("event_id") == check["event_id"]:
            post.append(
                dict(
                    path=check["path"],
                    status="waiting",
                    current_bytes=None,
                    after_bytes=check["after_bytes"],
                    event_id=check["event_id"],
                )
            )
    for app in diag.get("apps", []):
        if app["app_id"] == "Storage Analyzer":
            continue
        total, changes = None, []
        for part in [app, *app["parts"]]:
            item_id, kind, role, _, n = next(current)
            hist = series.get(item_id, [])
            if not hist or hist[-1]["ts"] != before_ts or hist[-1]["kind"] != kind:
                continue
            entry = dict(history=hist + [dict(ts=ts, size=n)])
            change = growth.growth_of(entry)
            if change and role == "total":
                total = dict(
                    change,
                    instance_ref=app["instance_ref"],
                    app_id=app["app_id"],
                    scope_id=app["scope_id"],
                    window=growth.growth_of(entry, 30),
                )
            elif change:
                changes.append(dict(change, part_ref=part["id"]))
        if total:
            total.update(parts=changes, decomposition_complete=False)
            if (
                len(changes) == len(app["parts"])
                and sum(c["from_bytes"] for c in changes) == total["from_bytes"]
            ):
                total.update(
                    gross_growth=sum(max(0, c["delta_bytes"]) for c in changes),
                    gross_reduction=sum(max(0, -c["delta_bytes"]) for c in changes),
                    net=total["delta_bytes"],
                    decomposition_complete=True,
                )
            rows.append(total)
    diag["growth"] = dict(status="comparable", reasons=[], rows=rows, post_event_observations=post)


def archive_scope(report_path, csvs):
    """Gate the legacy Windows audit/registry CLI on a recorded all-fixed-volume analysis."""
    import device_info
    import inventory
    import time

    if not report_path or os.name != "nt":
        raise ValueError("全盘档案需要本机 Windows 完整记录的 --scan analysis.json")
    with open(report_path, encoding="utf-8-sig") as f:
        data = json.load(f)
    with connection() as db:
        recorded = resolve(db, data)
        if not recorded:
            raise ValueError("缺少本机来源记录，不能使用全盘档案")
        drives = data["coverage"]["drives"]
        local = identity(db, device_info.native_volumes(drives))
    caps = scope.capabilities(
        data, dict(live=True, all_fixed=True, write_state=True, matched_origin=recorded == local)
    )
    if data["coverage"].get("duplicates"):
        raise ValueError("全盘档案需要无重复路径的原始清单，请重新采集")
    if not caps["registry"] or not 0 <= time.time_ns() // 1000 - data["coverage"]["measured_us"] <= DAY:
        raise ValueError("当前来源、采集时间或覆盖不符合全盘档案条件")
    files = [d.get("csv") for d in data["coverage"]["drives_detail"]]

    def signature(row):
        if not row:
            raise ValueError("缺少原始清单")
        return os.path.normcase(row["path"]), row["mtime"], row["size_bytes"]

    if sorted(signature(r) for r in files) != sorted(signature(inventory.csv_identity(p)) for p in csvs):
        raise ValueError("请使用本轮全部固定盘的原始清单")
    return scope_key(data, recorded), data["scan_id"], data["coverage"]["measured_us"]
