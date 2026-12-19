"""Validate the optional diagnostic graph independently of the candidate ledger."""

import math
import re

SAFE = 2**53 - 1


def number(row, key):
    n = row.get(key)
    if n is None and key + "_decimal" in row:
        n = int(row[key + "_decimal"])
    if type(n) is not int or n < 0:
        raise ValueError(key)
    return n


def check_numbers(obj):
    if isinstance(obj, list):
        for item in obj:
            check_numbers(item)
    elif isinstance(obj, dict):
        for key, n in list(obj.items()):
            if key.endswith("_decimal") and (
                not isinstance(n, str)
                or not re.fullmatch("-?[0-9]{1,80}", n)
                or obj.get(key[:-8]) is not None
            ):
                raise ValueError("decimal")
            if key in ("trash_paths", "commands", "kill_processes", "app_paths"):
                raise ValueError("action")
            if isinstance(n, float) and not math.isfinite(n):
                raise ValueError("number")
            if n is not None and (
                key in ("bytes", "files", "other_count", "gross_growth", "gross_reduction")
                or key.endswith(("_bytes", "_files"))
            ):
                if type(n) is not int or (
                    n < 0 and key not in ("delta_bytes", "post_delta_bytes", "since_before_bytes")
                ):
                    raise ValueError(key)
            if type(n) is int and abs(n) > SAFE:
                obj[key + "_decimal"] = str(n)
                obj[key] = None
            elif isinstance(n, (dict, list)):
                check_numbers(n)


def check(data):
    diag = data["diagnostics"]
    if (
        type(diag["version"]) is not int
        or diag["version"] != 1
        or not data.get("scan_id")
        or diag["scan_id"] != data["scan_id"]
    ):
        raise ValueError("version")
    check_numbers(diag)
    scopes, instances, parts = {}, set(), {}
    if not isinstance(diag.get("apps"), list) or not isinstance(diag.get("scopes"), list):
        raise ValueError("collections")
    for s in diag["scopes"]:
        if (
            not s["id"]
            or s["id"] in scopes
            or s["metric"] != "logical_path"
            or s.get("quality", "unknown") not in ("ok", "partial", "unknown", "failed")
        ):
            raise ValueError("scope")
        scopes[s["id"]] = []
        if "identified_bytes" in s and number(s, "identified_bytes") + number(
            s, "unassigned_bytes"
        ) != number(s, "observed_bytes"):
            raise ValueError("unassigned")
    for app in diag["apps"]:
        scopes[app["scope_id"]].append(app)
        if (
            not isinstance(app.get("app_id"), str)
            or not isinstance(app.get("parts"), list)
            or not app["instance_ref"]
            or app["instance_ref"] in instances
            or app.get("metric", "logical_path") != "logical_path"
        ):
            raise ValueError("instance")
        instances.add(app["instance_ref"])
        for p in app["parts"]:
            if (
                not p["id"]
                or p["id"] in parts
                or p.get("metric", "logical_path") != "logical_path"
                or p["route"] not in ("inspect", "review", "protect", "app_managed", "plan_only")
            ):
                raise ValueError("part")
            parts[p["id"]] = app["instance_ref"]
            if "directories" in p and (
                sum(number(d, "bytes") for d in p["directories"]) + number(p, "other_bytes")
                != number(p, "bytes")
            ):
                raise ValueError("representatives")
        for field in ("bytes", "files"):
            if sum(number(p, field) for p in app["parts"]) != number(app, field):
                raise ValueError("app total")
    for s in diag["scopes"]:
        unassigned = sum(number(a, "bytes") for a in scopes[s["id"]] if a["app_id"] == "unknown_app")
        if "unassigned_bytes" in s and number(s, "unassigned_bytes") != unassigned:
            raise ValueError("owner")
        for key, field in (("observed_bytes", "bytes"), ("files", "files")):
            n = sum(number(a, field) for a in scopes[s["id"]])
            if n > number(s, key) or (s.get("aggregation_complete") is True and n != number(s, key)):
                raise ValueError("scope total")
    for row in diag.get("ai", []):
        if row["part_ref"] not in parts:
            raise ValueError("ai")
    for row in diag.get("versions", []) + diag.get("growth", {}).get("rows", []):
        if row["instance_ref"] not in instances or any(
            parts.get(p["part_ref"]) != row["instance_ref"] for p in row.get("parts", [])
        ):
            raise ValueError("instance")
    for row in diag.get("migration", {}).get("plans", []):
        if not row["source_refs"] or not set(row["source_refs"]) <= parts.keys():
            raise ValueError("plan")


def normalize(data, warnings):
    if "diagnostics" not in data:
        return
    try:
        check(data)
    except (ValueError, KeyError, AttributeError, TypeError, OverflowError, RecursionError):
        data.pop("diagnostics", None)
        warnings.append("诊断版本、引用或分项合计无效，已隐藏增强视图。请核对原始清单和报告版本")
