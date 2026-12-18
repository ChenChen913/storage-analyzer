# -*- coding: utf-8 -*-
"""contracts.py —— 统一数据契约（storage-analyzer 0.4.0）

扫描、分析、报告、执行四个阶段以前各用各的口径：同一个「可释放空间」在 scan.py 是
KB、在报告里是 GB 字符串、在 server.py 里是估算值。这里给出**明确字段定义**的数据
对象，纯标准库（dataclasses），不引入依赖。

约定：
- 所有时间都是本地时间字符串 `YYYY-MM-DD HH:MM:SS`，并且必须写明它是什么时间
  （扫描时间 / 体检时间 / 探测时间 / 报告时间 / 执行时间 / 复扫时间）。
- 所有体积都是**字节**，展示格式由报告层负责。
- 任何无法确认的量必须标 `confidence="unknown"` 或 `is_estimate=True`，
  不允许把推测写成实测。
- 清理性质（green/yellow/red）与执行状态（likely_available/...）是两个独立维度，
  不许合并成一个枚举。
"""
from dataclasses import dataclass, field, asdict
import bisect
import ntpath
import posixpath
from pathlib import PurePosixPath, PureWindowsPath

# 维度 A：清理性质
NATURE = ("green", "yellow", "red")

# 维度 B：执行状态（与性质独立）
EXEC_STATUS = ("likely_available", "in_use", "permission_blocked",
               "pending_restart", "user_keep", "unknown")

CONFIDENCE = ("high", "medium", "low", "unknown")


def coverage_facts(coverage):
    """Preserve observed access failures without turning missing counters into zero."""
    cov = dict(coverage or {})
    if not cov:
        return cov
    details = [dict(row) for row in cov.get("drives_detail") or () if isinstance(row, dict)]
    observed = 0
    measured = bool(details)
    for row in details:
        count = row.get("denied")
        # Older exporters initialized every source to zero. Only walk counts errors.
        if (type(count) is not int or count < 0 or
                (count == 0 and row.get("source", cov.get("method")) != "walk")):
            row["denied"] = None
            measured = False
        else:
            observed += count
        if row.get("limited"):
            cov["limited"] = True
        if row.get("reused"):
            cov["reused"] = True
        if (row.get("partial") or row.get("errors") or
                row.get("status") in ("failed", "partial", "skipped")):
            cov["partial"] = True
    if details:
        cov["drives_detail"] = details
    total = cov.get("denied_dirs")
    if type(total) is int and total > 0:
        observed = max(observed, total)
    if not details:
        measured = cov.get("method") == "walk" and total == 0
    cov["denied_dirs"] = observed if observed or measured else None
    if observed or cov.get("errors") or cov.get("limited"):
        cov["partial"] = True
    if cov.get("partial") or cov.get("suspect") or cov.get("reused"):
        cov["complete"] = False
    return cov


def now_str():
    import time
    return time.strftime("%Y-%m-%d %H:%M:%S")


def _clean(d):
    """去掉 None 与空容器，便于 JSON 序列化与 diff。"""
    return {k: v for k, v in d.items() if v not in (None, "", [], {})}


@dataclass
class Measurement:
    """一个带出处的数值。报告里所有统计值都必须是这个形状。"""
    value: float
    unit: str = "bytes"
    measured_at: str = ""
    source: str = ""          # 数据来源：scan / probe / environment / registry / 用户输入
    scope: str = ""           # 统计范围：哪些盘、哪些目录、哪一轮
    confidence: str = "unknown"
    is_estimate: bool = True
    note: str = ""

    def to_dict(self):
        return _clean(asdict(self))

    @classmethod
    def from_dict(cls, d):
        d = dict(d or {})
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in d.items() if k in known})


@dataclass
class ScanResult:
    scan_id: str = ""
    scan_started_at: str = ""
    scan_finished_at: str = ""
    system_info: dict = field(default_factory=dict)
    disk_info: list = field(default_factory=list)
    file_inventory: dict = field(default_factory=dict)   # {csv:[...], rows, reused}
    coverage: dict = field(default_factory=dict)
    source: str = ""
    warnings: list = field(default_factory=list)
    errors: list = field(default_factory=list)

    def to_dict(self):
        return _clean(asdict(self))

    def validate(self):
        return _missing(self, ("scan_id", "scan_started_at", "scan_finished_at"))


@dataclass
class EnvironmentSnapshot:
    captured_at: str = ""
    os_info: dict = field(default_factory=dict)
    update_status: str = "unknown"        # idle / working / unknown
    reboot_status: str = "unknown"        # none / pending / unknown
    active_installers: list = field(default_factory=list)
    relevant_processes: list = field(default_factory=list)
    disk_pressure: dict = field(default_factory=dict)
    permission_status: str = "unknown"    # admin / standard / unknown
    confidence: str = "unknown"
    warnings: list = field(default_factory=list)
    checks: list = field(default_factory=list)   # 每项检测的时间与结果

    def to_dict(self):
        return _clean(asdict(self))


@dataclass
class ExecutionAssessment:
    """对单个候选目录的执行状态评估。只是风险评估，不是保证。"""
    assessed_at: str = ""
    target_path: str = ""
    cleanup_suitability: str = "unknown"   # 清理性质维度
    availability_status: str = "unknown"   # 执行状态维度
    blocking_processes: list = field(default_factory=list)
    permission_status: str = "unknown"
    reboot_requirement: str = "unknown"     # none / required / recommended / unknown
    confidence: str = "unknown"
    caveats: list = field(default_factory=list)

    def to_dict(self):
        return _clean(asdict(self))

    def validate(self):
        errs = _missing(self, ("assessed_at", "target_path"))
        if self.availability_status not in EXEC_STATUS:
            errs.append("availability_status 非法：%s" % self.availability_status)
        if self.cleanup_suitability not in NATURE + ("unknown",):
            errs.append("cleanup_suitability 非法：%s" % self.cleanup_suitability)
        return errs


@dataclass
class AnalysisResult:
    scan_id: str = ""
    directory_profiles: list = field(default_factory=list)
    file_type_profiles: dict = field(default_factory=dict)
    application_profiles: dict = field(default_factory=dict)
    rule_matches: dict = field(default_factory=dict)
    historical_findings: dict = field(default_factory=dict)
    risk_classification: dict = field(default_factory=dict)

    def to_dict(self):
        return _clean(asdict(self))


@dataclass
class ActionPlan:
    action_id: str = ""
    scan_id: str = ""
    target_paths: list = field(default_factory=list)
    action_type: str = "trash"            # trash / rm / open / manual
    risk_level: str = "medium"            # none / medium / high
    estimated_release: dict = field(default_factory=dict)   # Measurement
    authorization: dict = field(default_factory=dict)       # grant / mode / user
    expiration: str = ""
    execution_status: str = "planned"     # planned / authorized / executed / rejected

    def to_dict(self):
        return _clean(asdict(self))


@dataclass
class CleanupResult:
    action_id: str = ""
    executed_at: str = ""
    attempted_paths: list = field(default_factory=list)
    successful_paths: list = field(default_factory=list)
    failed_paths: list = field(default_factory=list)
    actual_released_bytes: int = 0
    errors: list = field(default_factory=list)
    verification_status: str = "unverified"   # unverified / verified_by_rescan / failed

    def to_dict(self):
        return _clean(asdict(self))


def _missing(obj, names):
    return ["缺少必填字段：%s" % n for n in names if not getattr(obj, n, None)]


# ---------------------------------------------------------------------------
# 空间账本：互斥分桶
# ---------------------------------------------------------------------------


@dataclass
class SpaceItem:
    path: str
    nature: str                # green / yellow / red
    exec_status: str           # EXEC_STATUS 之一
    bytes: int
    measured_at: str = ""
    source: str = ""
    confidence: str = "unknown"
    is_estimate: bool = True


def path_key(path):
    """Use component boundaries even when reading Windows reports on POSIX."""
    if not path:
        return ()
    if path.startswith("/") and not path.startswith("//"):
        return PurePosixPath(posixpath.normpath(path)).parts
    return tuple(part.casefold() for part in PureWindowsPath(ntpath.normpath(path)).parts)


class SpaceLedger:
    """把候选按执行状态分成互斥的桶，保证不重复计数。

    不变式：六个执行状态桶之和 == 候选总量。任何一项被算进两个桶都算错误。
    「当前可尝试执行」不等于「保证释放」——它只表示现在可以试。
    """

    BUCKETS = EXEC_STATUS

    def __init__(self, scope="", source=""):
        self.items = []
        self.scope = scope
        self.source = source
        self.errors = []
        self._paths = set()
        self._sorted = []

    @staticmethod
    def _key(path):
        return path_key(path)

    def _overlaps(self, key):
        for i in range(1, len(key)):
            if key[:i] in self._paths:
                return key[:i]
        i = bisect.bisect_left(self._sorted, key)
        if i < len(self._sorted) and self._sorted[i][:len(key)] == key:
            return self._sorted[i]
        return ()

    def add(self, item):
        if item.exec_status not in self.BUCKETS:
            self.errors.append("%s：非法执行状态 %s" % (item.path, item.exec_status))
            return False
        if item.nature not in NATURE:
            self.errors.append("%s：非法清理性质 %s" % (item.path, item.nature))
            return False
        key = self._key(item.path)
        if key and key in self._paths:
            # 同一路径在报告里出现两次（例如绿灯与黄灯各列一次）会导致重复计数，
            # 这里直接跳过并记错，宁可少算也不虚增「可释放空间」。
            self.errors.append("%s：路径重复出现，已跳过重复项" % item.path)
            return False
        if key:
            other = self._overlaps(key)
            if other:
                # 父子目录同时入账也会重复计数；保留先入账的一项，另一项跳过。
                # 「少算」只会让报告更保守，不会把别人的文件算成可释放。
                self.errors.append("%s：与已计入路径 %s 存在父子重叠，已跳过以免重复计数"
                                   % (item.path, other))
                return False
            self._paths.add(key)
            bisect.insort(self._sorted, key)
        self.items.append(item)
        return True

    def totals(self, measured_at=""):
        """-> {bucket: Measurement}，外加 candidate_total。"""
        sums = {b: 0 for b in self.BUCKETS}
        for it in self.items:
            sums[it.exec_status] += it.bytes
        out = {}
        for b, v in sums.items():
            out[b] = Measurement(
                value=v, unit="bytes", measured_at=measured_at or now_str(),
                source=self.source or "analysis JSON",
                scope=self.scope or "本轮清理候选",
                confidence="medium" if self.items else "unknown",
                is_estimate=True,
                note=("当前可以尝试执行，但不保证释放" if b == "likely_available" else ""),
            ).to_dict()
        out["candidate_total"] = Measurement(
            value=sum(sums.values()), unit="bytes",
            measured_at=measured_at or now_str(),
            source=self.source or "analysis JSON",
            scope=self.scope or "本轮清理候选",
            confidence="medium" if self.items else "unknown",
            is_estimate=True,
        ).to_dict()
        return out

    def check_exclusive(self):
        """验证互斥：六个桶之和必须等于候选总量。"""
        totals = self.totals()
        bucket_sum = sum(totals[b]["value"] for b in self.BUCKETS)
        total = totals["candidate_total"]["value"]
        errs = list(self.errors)
        if bucket_sum != total:
            errs.append("分桶之和 %d != 候选总量 %d（存在重复计数）" % (bucket_sum, total))
        if len(self.items) != len({id(i) for i in self.items}):
            errs.append("同一项被重复加入账本")
        return errs


def validate_dict(d, required):
    """给外部 JSON 用的轻量校验：返回缺失字段列表。"""
    d = d or {}
    return ["缺少必填字段：%s" % k for k in required if not d.get(k)]
