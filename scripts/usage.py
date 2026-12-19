"""One-pass exclusive byte accounting. Directory samples are direct contributions only."""

from collections import Counter, defaultdict
import json
import re
import time

import ai_profiles
import contracts
import inventory
import scope
import version_evidence as versions

ROUTES = dict(
    cache="review",
    logs="review",
    crash_dump="review",
    runtime="app_managed",
    install="app_managed",
    model="plan_only",
    update_payload="inspect",
    unknown="inspect",
    mixed="app_managed",
)
PROFILE = re.compile(r"(?:default|profile \d+)", re.I)


def empty(scan_id):
    return dict(
        version=1,
        policy_version=1,
        scan_id=scan_id,
        scopes=[],
        apps=[],
        versions=[],
        ai=[],
        growth=dict(status="insufficient", reasons=["no_previous"], rows=[]),
        migration=dict(status="unavailable", reasons=["no_independent_target"], plans=[]),
    )


class UsageAccumulator:
    def __init__(self, local_evidence=False, mounts=(), *, local=False):
        self.internal = ()
        if local:
            import observations

            self.internal = tuple(
                contracts.path_key(str(path.absolute().parent)) for path in observations.paths()
            )
        self.mounts = sorted(mounts, key=len, reverse=True)
        self.groups, self.directories, self.links, self.units = {}, {}, {}, {}
        self.root, self.mount, self.meta, self.known = "", "", None, True
        self.measured = time.time_ns() // 1000
        self.reader = versions.Metadata() if local_evidence else None
        self.evidence = defaultdict(set)
        self.blocks, self.manifests = defaultdict(dict), defaultdict(list)
        self.versions = Counter()
        self.failed = False
        self.installed = {}
        self.installations = None
        self.review = None
        self.version_facts = {}
        self.active_profiles = set()
        self.bundle_info = {}
        self.pending = set()

    def unit(self, mount, root):
        key = (mount, root)
        if key not in self.units:
            self.units[key] = dict(
                id="s%d" % (len(self.units) + 1),
                mount=mount,
                root=root,
                metric="logical_path",
                rule_set="usage-1",
                files=0,
                observed_bytes=0,
                identified_bytes=0,
                unassigned_bytes=0,
                unknown_size_files=0,
                allocated_estimate_bytes=None,
                allocated_files=0,
                duplicate_link_bytes=0,
                link_paths=0,
                incomplete_links=0,
            )
        return self.units[key]

    def context(self, d, name, root):
        parts = inventory.split_parts(d)
        mount = self.mount or (parts[0].upper() if parts and parts[0].endswith(":") else "/")
        if self.mounts and not self.root:
            path = contracts.path_key(d)
            for m in self.mounts:
                key = contracts.path_key(m)
                if path[: len(key)] == key:
                    mount = m
                    break
        unit = self.unit(scope.volume_key(mount), self.root)
        rel = [v.lower() for v in inventory.split_parts(d[len(root) :])]
        profile = next((v for v in rel if PROFILE.fullmatch(v)), "")
        session = ""
        if name == "WorkBuddy" and rel[:2] == ["workspace", "sessions"] and len(rel) > 2:
            session = rel[2]
        elif (
            name in ("Codex", "Claude")
            and len(rel) > 1
            and rel[0] in ("projects", "sessions", "archived_sessions")
        ):
            session = "/".join(rel[1:])
        protected = bool(
            inventory.user_data_dir_name(d)
            or any(v in rel for v in (".git", "projects", "windows", "system", "private", "repositories"))
        )
        internal = False
        if self.internal:
            key = contracts.path_key(d)
            internal = any(key[: len(base)] == base for base in self.internal)
        return unit, rel, profile, session, protected, internal

    def add(self, path, size, d, name, root, category):
        if self.review is not None and self.known:
            self.review.add(path, size, d, category)
        if self.failed:
            return
        try:
            self._add(path, size, d, name, root, category)
        except Exception:
            # A diagnostic adapter must never invalidate the underlying inventory.
            self.failed = True

    def _add(self, path, size, d, name, root, category):
        if d not in self.directories:
            self.directories[d] = self.context(d, name, root)
        unit, rel, profile, session, protected, internal = self.directories[d]
        if internal:
            name, root, profile, category = (
                "Storage Analyzer",
                "",
                "",
                ("analyzer_state", "分析状态目录", "high"),
            )
        sid = unit["id"]
        role = {"other": "unknown", "update_residue": "update_payload"}.get(category[0], category[0])
        app = name or "unknown_app"
        filename = path[len(d) + 1 :]
        if not name and "projects" in rel and role == "unknown":
            role = "project"
        if name == "Ollama" and role == "model" and "partial" in filename:
            role = "update_payload"
        route = "protect" if protected else ROUTES.get(role, "protect")
        if not name and route == "review":
            route = "inspect"
        key = sid, app, root, profile, role, route
        part = self.groups.get(key)
        if part is None:
            part = self.groups[key] = dict(
                bytes=0,
                files=0,
                unknown_size_files=0,
                dirs=Counter(),
                ages=Counter(),
                sessions=set(),
                rule=category[1],
            )
        if self.known:
            unit["observed_bytes"] += size
            unit["identified_bytes" if name else "unassigned_bytes"] += size
            unit["files"] += 1
            part["bytes"] += size
            part["files"] += 1
            part["dirs"][d] += size
        else:
            unit["unknown_size_files"] += 1
            part["unknown_size_files"] += 1
        if not self.known:
            return
        if self.meta is not None:
            st = self.meta
            if hasattr(st, "st_blocks"):
                unit["allocated_estimate_bytes"] = (
                    unit["allocated_estimate_bytes"] or 0
                ) + st.st_blocks * 512
                unit["allocated_files"] += 1
                unit["allocation_source"] = "st_blocks"
            if st.st_nlink > 1 and st.st_ino:
                ident = st.st_dev, st.st_ino
                if ident in self.links:
                    unit["duplicate_link_bytes"] += size
                link = self.links.setdefault(ident, [st.st_nlink, 0, unit])
                link[1] += 1
                unit["link_paths"] += 1
        if internal or (not name and role != "update_payload"):
            return
        if name in ai_profiles.ADAPTERS:
            if session:
                part["sessions"].add(session)
            age = ai_profiles.age_bucket(self.measured, self.meta.st_mtime_ns // 1000 if self.meta else None)
            part["ages"][age] += size
        if role in ("session", "archive", "rollback_backup", "user_data", "database"):
            return
        instance = sid, app, root
        if self.reader and self.known:
            kind, value = versions.collect_metadata(self.reader, app, root, path, rel + [filename.lower()])
            if kind == "manifest":
                self.manifests[instance].append(value)
            elif kind == "bundle" and value and all(isinstance(v, str) for v in value):
                self.bundle_info[instance] = value
                self.evidence[instance, "bundle"].add(value[1])
            elif value:
                self.evidence[instance, kind].update(value)
                if kind == "extensions":
                    # Referenced VS Code extensions may live in a different per-user root.
                    home = contracts.path_key(root)[:3]
                    self.active_profiles.update((home, key) for key in value)
            if (
                name == "Ollama"
                and rel == ["models", "blobs"]
                and re.fullmatch("sha256-[a-f0-9]{64}", filename)
            ):
                self.blocks[instance][filename] = size
        found = versions.candidate(rel, role)
        if role == "update_payload":
            partial = filename.lower().endswith((".part", ".crdownload", ".partial"))
            kind = (
                "update"
                if partial or any(v in rel for v in ("updates", "update", "autoupdate"))
                else "download"
            )
            match = re.search(r"(?<![\d.])(\d+\.\d+\.\d+(?:-rc\.\d+)?)(?=\.[a-z]+$)", filename, re.I)
            found = ("payload", match[1] if match else "", kind)
            if partial:
                self.pending.add((instance, profile, found))
        if found and ((instance, profile, found) in self.versions or len(self.versions) < 5000):
            self.versions[instance, profile, found] += size

    def finish(self, scan_id, coverage):
        if self.failed:
            raise ValueError("用途分析未完成")
        diag = empty(scan_id)
        for expected, count, unit in self.links.values():
            unit["incomplete_links"] += int(expected != count)
        roots = {r["path"]: r for r in coverage.get("roots") or []}
        details = {
            scope.volume_key(d["drive"]): d for d in coverage.get("drives_detail") or [] if d.get("drive")
        }
        volumes, instances, profiles = {}, {}, {}
        for (mount, root), unit in self.units.items():
            detail = details.get(mount, {})
            stats = roots.get(root, {})
            complete = (
                not unit["unknown_size_files"]
                and not coverage.get("malformed")
                and not coverage.get("size_conflicts")
                and not coverage.get("overlap_unknown")
                and (stats.get("status") == "ok" if root else not detail.get("partial"))
            )
            unit.update(
                volume_ref=volumes.setdefault(mount, "v%d" % (len(volumes) + 1)),
                measured_us=coverage.get("measured_us"),
                truncated=bool(stats.get("truncated")),
                aggregation_complete=complete,
                quality="ok" if complete and (root or coverage.get("complete")) else "partial",
                mode=coverage.get("scope") or ("windows_inventory" if mount.endswith(":") else "inventory"),
                source=detail.get("source") or coverage.get("method", "csv"),
                unread=stats.get("failed", 0) + stats.get("denied", 0) if root else detail.get("denied"),
            )
            diag["scopes"].append(unit)
        for i, ((sid, name, root, profile, role, route), group) in enumerate(self.groups.items(), 1):
            instance = sid, name, root
            if instance not in instances:
                instances[instance] = dict(
                    scope_id=sid,
                    app_id=name,
                    instance_ref="i%d" % (len(instances) + 1),
                    instance_key=root,
                    bytes=0,
                    files=0,
                    unknown_size_files=0,
                    parts=[],
                )
            app = instances[instance]
            for k in ("bytes", "files", "unknown_size_files"):
                app[k] += group[k]
            dirs = group["dirs"]
            representatives = (
                dirs.most_common(5 if self.review else 50)
                if role not in ("session", "archive", "rollback_backup") else []
            )
            ref = profiles.setdefault((instance, profile), "f%d" % (len(profiles) + 1))
            part = dict(
                id="p%d" % i,
                role=role,
                route=route,
                profile_ref=ref,
                profile_key=profile,
                bytes=group["bytes"],
                files=group["files"],
                unknown_size_files=group["unknown_size_files"],
                rule=group["rule"],
                confidence="medium" if name != "unknown_app" else "unknown",
                known_subtotal=bool(group["unknown_size_files"]),
                directories=[dict(path=d, bytes=n) for d, n in representatives],
                other_count=len(dirs) - len(representatives),
                other_bytes=group["bytes"] - sum(n for d, n in representatives),
            )
            app["parts"].append(part)
            if name in ai_profiles.ADAPTERS:
                diag["ai"].append(
                    dict(
                        part_ref=part["id"],
                        adapter_id=name,
                        revision=1,
                        ages=dict(group["ages"]),
                        sessions=len(group["sessions"]),
                    )
                )
                if role == "model" and self.manifests[instance]:
                    diag["ai"][-1]["models"] = ai_profiles.model_usage(
                        self.blocks[instance],
                        self.manifests[instance],
                        not self.reader.incomplete and coverage.get("complete"),
                    )
        diag["apps"] = sorted(instances.values(), key=lambda a: -a["bytes"])
        for instance, bundle in self.bundle_info.items():
            self.versions[instance, "", ("bundle", bundle[1], "installed")] = instances[instance]["bytes"]
        for (instance, profile, (component, version, kind)), n in self.versions.items():
            sid, name, root = instance
            ext = component + "-" + version
            registered = self.installed.get(contracts.path_key(root))
            active = (
                (contracts.path_key(root)[:3], ext) in self.active_profiles
                if kind == "extension"
                else kind == "installed"
                and bool(version and (registered == version or version in self.evidence[instance, "bundle"]))
            )
            record = self.version_facts.get((root, profile, component, version, kind), {})
            facts = versions.merge_facts(
                record,
                active=active,
                obsolete=ext in self.evidence[instance, "obsolete"],
                pending=(instance, profile, (component, version, kind)) in self.pending,
            )
            if not versions.version_key(version) or kind in ("update", "download"):
                facts["evidence_incomplete"] = True
            diag["versions"].append(
                dict(
                    instance_ref=instances[instance]["instance_ref"],
                    component=component,
                    channel="insiders" if "insiders" in root.lower() else "unknown",
                    architecture="unknown",
                    profile_scope=profiles.get((instance, profile)),
                    kind=kind,
                    version=version,
                    bytes=n,
                    status=versions.decide(facts),
                    evidence=facts,
                    missing=["references", "rollback", "update_status"]
                    if facts["evidence_incomplete"]
                    else [],
                )
            )
        diag["versions"].sort(
            key=lambda v: (v["instance_ref"], v["component"], versions.version_key(v["version"]) or ())
        )
        if self.reader:
            diag["evidence_incomplete"] = self.reader.incomplete
        if len(self.versions) >= 5000:
            diag["versions_truncated"] = True
        return diag


def trim(diag):
    if len(json.dumps(diag, ensure_ascii=False).encode()) > 2 * 2**20:
        diag["truncation"] = "代表目录明细超过 2 MiB，仅保留合计"
        for app in diag["apps"]:
            for p in app["parts"]:
                p["other_count"] += len(p["directories"])
                p.update(directories=[], other_bytes=p["bytes"])
