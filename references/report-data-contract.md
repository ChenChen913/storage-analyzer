# 报告数据契约

## 格式与兼容

- 统一入口将 `analysis.json` 标为 `schema_version: 1`。未标版本的旧报告可按 v1 导入，目录条目至少应有 `name` 和 `path`，缺少系统信息时填 `system: {}`。导入不改写原件。旧报告若已重复计算父子目录，须重新复扫才能恢复验证状态。
- `manifest.json`、`registry.json` 和 `audit_state.json` 各使用独立的 `version: 1`。档案及审计状态保留无版本旧格式的读取能力。读到未知版本应保留原件并使用相应版本的工具。升级前应保留一份状态目录副本，恢复时先停止写入，校验副本可读再切回。
- `analyze --scan` 的 CSV 路径相对于扫描 JSON 解析。核对现有的大小、修改时间、行数和盘符记录。`--csv` 单独导入无法证实整盘覆盖。普通全盘清单的 `--previous` 要求同一数据源、相同盘符范围、完整覆盖和递增的扫描时间，否则只展示历史决定。仅凭清单中缺少某项无法推断它已清理。
- Mac 默认摘要使用 `coverage.scope=mac_summary`，`targets` 记录筛选条件和读取状态。指定根目录使用 `mac_roots` 与 `method=walk`。两者均为部分覆盖。后者在 `roots` 保存目录身份、读取计数和截断状态，明细的 `kind` 为 `file` 或 `directory`。仅同范围、同身份、同门槛、无读取失败或跨卷跳过且 `measured_us` 递增时，对两次都列出的同类型路径计算增减。
- 第四版的 `redacted=true` 表示分享副本。名称和路径为临时编号，设备、备注、时间、历史及操作信息已移除。使用原始报告核对账本和跨轮对比。
- 静态报告中 `comparison.rows` 按字节增量降序排列。再次增长表示历史样本曾大于零，上一轮实测为零，本轮又大于零。`--registry` 必须带有与当前来源、卷和范围匹配的 `scope_key`，无标识的旧档案保留原件，不能套用决定。`registry` 中的 `unobserved` 表示未观测到，可能与阈值或扫描范围有关。


`scripts/report_model.py` 负责把 Agent 写的 analysis JSON 归一成报告可用的结构。第四版 `assets/report_v4.html` 与经典版 `assets/report_template.html` 共用归一化数据。`--template` 选择显示方式，不改变分级或权限。

## 设备、磁盘与空间构成

| 字段 | 来源与回退 |
|---|---|
| `system.device` | 可选对象。`vendor`、`model`、`code`、`chip`、`os`、`version`、`build`、`feature`、`platform`、`distro`、`arch` 和 `source` 描述扫描设备。缺失时使用已有的 `system` 字段 |
| `system.disks[]`、`system.volumes[]` | 卷名 `name`、挂载位置 `mount`、`filesystem` 和 `total_bytes`、`used_bytes`、`free_bytes`。兼容 `total`、`used`、`free` 容量文本及早期 `disk_*` 字段。按挂载位置合并，`storage_group` 可标记共享容量 |
| `coverage.drives_detail[]` | 各卷的数据来源、读取状态、文件数和权限限制。设备上的卷可以多于此次扫描的卷 |
| `inspection` | `inspector.py all` 的 `result`。按需使用 `types.types`、`big.files`、`apps.apps`、`userdata.dirs` 和 `caches.dirs`。外部数据也可提供 `stale_files.files` 和 `duplicates.groups`。这些视图可能重叠，不加入候选总量 |
| `inspection_time`、`inspection_warnings` | 清单汇总时间与警告。缺失时不使用其他阶段的时间替代 |

离线 HTML 的导入功能读取包含 `ledger` 的归一化 `analysis.json`。原始扫描请先用 `analyze --scan`，旧版分析可用 `report --analysis` 重建。HTML 保存整份报告，CSV 只导出当前筛选结果。

## 两个维度，不许合并

| 维度 | 取值 | 由谁决定 |
|---|---|---|
| 清理性质 `tier` | `green` / `yellow` / `red` | Agent 分析结论 |
| 执行状态 `exec_status` | `likely_available` / `in_use` / `permission_blocked` / `pending_restart` / `user_keep` / `unknown` | `probe.py` 实测，缺省 `unknown` |

一个 🟢 项可以是 `in_use`（现在删不了），一个 🟡 项也可以是 `likely_available`。报告分两处展示，统计也分开算。

## 单项字段（归一化后）

| 字段 | 说明 |
|---|---|
| `size_bytes` | 字节数，来自 `size_bytes` 或从 `size` / `size_estimate` 解析；解析失败为 `null`，该条不计入账本 |
| `is_estimate` | 是否估算值 |
| `source` | 数据来源，默认「analysis JSON（size_bytes）」或「analysis JSON（字符串估算）」 |
| `confidence` | `high` / `medium` / `low` / `unknown` |
| `measured_at` | 该项测量时间，缺省为空字符串（不拿报告生成时间顶替） |
| `exec_status` | 执行状态，缺省取探测结果，再缺省 `unknown` |
| `exec_confidence` | 执行状态可信度 |
| `permission_status` | `ok` / `blocked` / `unknown` |
| `blocking_processes` | 占用进程列表（名字 / PID / 路径） |
| `needs_close_app` | 是否需要先退出应用 |
| `needs_reboot` | 是否要重启后才释放 |
| `exec_caveats` | 执行相关注意事项（最多 5 条） |
| `recommended_action` | 建议动作（由性质 + 执行状态推导） |

缺字段只归一成 `unknown` 并写进报告的口径提示，**不允许 Agent 口头补数字**。

## 空间账本 `data.ledger`

```json
{
  "scope": "本轮清理候选（绿+黄）",
  "measured_at": "...",
  "buckets": {"likely_available": 0, "in_use": 0, "permission_blocked": 0,
               "pending_restart": 0, "user_keep": 0, "unknown": 0},
  "candidate_total": 0,
  "by_nature": {"green": {...}, "yellow": {...}, "red": {...}},
  "not_recommended_total": {...},
  "coverage": {
    "status": "complete | limited | partial | suspect | reused | unknown",
    "complete": true, "partial": false, "limited": false,
    "method": "wiztree", "files_scanned": 0, "drives": ["C:\\"],
    "denied_dirs": null, "wiztree_admin": true,
    "caveats": [], "measured_at": "...", "note": "..."
  },
  "items": 0,
  "errors": [],
  "note": "..."
}
```

- 先按路径组件分组。同一范围无冲突时只计最外层，保留子项明细。名称前缀相同的兄弟目录互不覆盖。冲突项标 `ledger_status=pending`，其他条目分别标 `counted` 或 `covered`。`pending_count` 只含待核对的绿黄项。只有实际入账项进入筛选小计。绿黄合计等于候选总量。
- `denied_dirs` 和分卷 `denied` 记录实际遇到的拒绝访问次数。没有计数能力的数据源填 `null`，仅在目录遍历确实统计到零次时填 `0`。多数据源的正数只统计已记录的拒绝，不能推算未读字节数。`links_skipped` 单独记录跳过的链接。
- 六个执行状态桶**互斥**，之和等于 `candidate_total`；`SpaceLedger.check_exclusive()` 会校验，冲突写进 `errors` 与报告提示。
- `red` 不进候选账本，单独放 `not_recommended_total`，注明「不计入候选可释放空间」。
- `coverage` 是**扫描覆盖**，不是候选桶。`status != complete` 时，未读取区域只能写「未知」，不能写 0，也不计入候选可释放。`permission_blocked` 只表示候选路径本身权限不足，不能拿来解释整盘盲区。
- `complete=true` 只表示目录可读、没有拒绝目录，**不表示 CSV 逻辑字节等于磁盘已用**；WinSxS 等硬链接会让清单总量偏高，不能把 `disk_used − CSV 总量` 当精确盲区字节。
- `wiztree_admin` 为 `null` 表示旧扫描或非 WizTree 数据源；为 `false` 表示普通权限，覆盖可能受限。
- `by_nature` 里的每个数字都是 `Measurement` 形状（值 / 单位 / 时间 / 来源 / 范围 / 可信度 / 是否估算）。
- 总览进度条画的是「未执行候选」，**不是已释放空间**，按钮下方有说明文字。

## 时间基准 `data.times`

七类时间各记各的，缺就是空字符串：

| 字段 | 来源 |
|---|---|
| `scan_id` / `scan_started_at` / `scan_finished_at` | `scan.py` 输出 |
| `env_captured_at` | `environment.py` 的 `captured_at` |
| `probe_assessed_at` | `probe.py` 的 `assessed_at` |
| `report_generated_at` | analysis JSON 的 `generated_at`，缺省当前时间 |
| `cleanup_executed_at` | 清理动作时间 |
| `rescan_at` | 复扫时间 |

原则：实时值（探测、体检）不冒充扫描时的历史值；旧报告与新扫描不混用。

## 清理前后对比 `data.before_after`

| 状态 | 证据要求 | 展示 |
|---|---|---|
| `unverified` | 缺少快照或目标 | 未验证 |
| `failed` | 快照错误、路径没有基线、测量失败、明细与合计矛盾 | 验证失败并显示诊断 |
| `verified_by_rescan` | 有效快照与同批路径的复扫明细 | 显示测量值，包括实测零值 |

仅在验证成功时提供 `actual_released_bytes`。它是独立统计根的逻辑大小正差之和。`items[].counted=false` 表示该明细已由上级覆盖。`actual_released_allocated_bytes` 表示占用估算减少，旧基线缺少占用时为 `null`。`disk_free_delta_bytes` 表示 `drive` 所指卷的可用空间净变化，允许负值和零，未测为 `null`。移入回收站后原路径变小，卷空间可能没有变化。

`verify.py compare` 成功时退出码为 0，未验证或失败时输出诊断并返回 1，缺文件或参数错误返回 2。仅使用 `--paths` 选中的子集进行统计。重新导入结果时，归一化层会核对明细完整性与独立路径逻辑大小正差。

## 生成方式

```bash
# 只归一化，检查字段是否齐全
python scripts/report_model.py "%TEMP%\storage_analysis.json" --scan "%TEMP%\storage_scan.json" --env "%TEMP%\storage_env.json" --probe "%TEMP%\probe.json" --out "%TEMP%\normalized.json"

# 第四版离线和服务报告
python scripts/build_report.py analysis.json report.html --scan scan.json --inspection inspect.json
python scripts/server.py analysis.json --scan scan.json --inspection inspect.json

# 经典版仍可单独生成
python scripts/build_report.py analysis.json classic.html --template classic
```

## 常见口径错误

| 错误 | 后果 | 正确做法 |
|---|---|---|
| 「可释放」= 绿+黄总和 | 高估，黄灯本来就要人工判断 | 分开说：候选总量 / 当前可尝试执行 / 需重启后 |
| 把估算写成实测 | 用户按实测预期，清理后落差大 | `is_estimate=true`，报告自动标注 |
| 拿旧扫描配新报告 | 时间基准混乱 | `--scan` 用本轮 `scan.py` 输出 |
| 未复扫就说「已释放 3.2 GB」 | 无法验证 | 说「已移入回收站 / 已删除」，释放量等复扫 |
| 红档算进候选 | 诱导删除不该删的东西 | 红档单列，不进 `candidate_total` |
| 把扫描盲区写成 `permission_blocked=0` | 用户误以为全盘已读，实际有未读取区域 | 单列 `ledger.coverage`；未读取区域写「未知」，不写 0 |
| 用 disk_used − CSV 总量当盲区字节 | hardlink、系统文件会让差额不可靠 | 只报覆盖状态与数据源，不伪造盲区字节 |


## 可选的诊断图与本机观测

顶层 `schema_version=1` 不变。`diagnostics.version=1` 且 `scan_id` 必须与顶层一致。旧报告可没有该对象。未知版本、非法分项、重复或悬空引用使增强视图降级，保留基础账本。诊断中不接受文件动作。

| 字段 | 约定 |
|---|---|
| `scopes[]` | 每卷或每个 Mac 选定根一个 `id`。记 `volume_ref`、`mount`、`metric=logical_path`、`quality`、`aggregation_complete`、`truncated`、`measured_us`、文件数和字节数。`observed_bytes = identified_bytes + unassigned_bytes`。有分配块信息时将 `allocated_estimate_bytes` 和覆盖文件数单列 |
| `apps[]` | `scope_id`、`app_id`、`instance_ref`、`bytes`、`files` 与互斥 `parts[]`。分项 `id`、`profile_ref`、`role`、`route`、已知小计、代表目录及其余条数和字节数。受保护分项不生成处置路径 |
| `versions[]` 和 `ai[]` | 分别引用 `instance_ref` 和 `part_ref`。版本状态可为 protected、active、conflict、pending、rollback、obsolete_review、unconfirmed。引用未核全则保留。工具会话按组计数，正文不参与分析 |
| `growth` | 本轮与同范围基线差值、实际观察跨度、日均和 `post_event_observations`。两轮都可比的分项才参与对账。未观测不补零 |
| `target` 和 `migration` | 按源卷计算 `gap_bytes`。计划引用 `source_refs`，另列目标、逻辑量、预算、峰值与阻塞原因。未知用 `null`。不并入账本，也不承诺净收益 |

文件长度为 0 是有效测量。负数和 ≥2⁶³ 的长度仅计入 `unknown_size_files`。字节数和计数用非负整数，净变化可带符号。诊断数值超过 JavaScript 安全整数时，使用同名字段加 `_decimal` 的十进制字符串，原数值置空。

### 版本证据

`analyze --scan ... --detail deep` 可接收清单中的 `version_evidence[]`。按 `install_root`、`profile`、`component`、`version`、`kind` 精确匹配，重复记录不采信。`profiles` 是逐配置档引用布尔值数组，拒读填 `null`。只有明确的 `obsolete`、`replacement`、`references_complete` 加上完整的 `running`、`launcher`、`dependency`、`pending`、`reboot`、`repair`、`rollback` 等反证检查，才能给出待复核。外部材料不能授权文件操作。

### 历史与隐私

每次成功的 `record` 生成随机 `observation_ref`。`coverage.measured_us` 是采集时的 UTC 微秒数。Windows 核对逐盘来源，Mac 另核对根路径、设备号、inode 与门槛。旧数据不补造身份。`STORAGE_ANALYZER_STATE` 管理分析状态。`observations.sqlite3` 只保留最近 24 个观察点、近 30 天每日末次及一个边界点，复扫锚点保留 90 天。每轮最多记录 5,000 个报告目录，应用分项在代表目录截断前计算。

`origins.sqlite3` 存放在本机用户的 `StorageAnalyzer` 数据目录，Windows 位于 LocalAppData，其他平台默认位于 `~/.local/share`。测试可用 `STORAGE_ANALYZER_ORIGINS` 隔离。原生卷标识只在本机映射库中保留。移走原始 HTML 不会同时转移身份。停止记录用 `--history-mode off`，无需删除旧库。遇到锁冲突或损坏时保留原件、输出提示。`history --clear` 清除当前库的观测与关联记录，不清除审计日志、用户标记或原报告。

分享副本从空对象按白名单构建，仅保留编号、分级、状态与精确统计。原始 HTML、CSV、SQLite 和可编辑 JSON 含私人信息，请勿提交或外传。
