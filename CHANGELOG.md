# 变更记录

## 未发布 · 系统盘占用、历史与迁移规划

- 新增 `--detail deep` 逐卷应用用途、AI 工具、版本证据与代表目录。未知文件长度、数据库、站点数据和回滚副本单独处理。V4 支持下钻，经典模板保留原账本。
- 跨轮比较须核对本机映射，单轮默认不写历史。`--history-mode record` 仅用于本机新采集。全固定盘审计与目录档案须显式传入本轮已记录的 `--scan analysis.json`。旧导出仍可阅读。
- 修复类型变化与保留决定同时出现时报告中断、父子重复计算和清理前样本被当成复扫基线的问题。新事件与复扫可按路径关联。
- 支持目标可用容量和只读迁移条件。新增本机观测库的大小查询与独立清除。详见[验证记录及限制](references/next-validation.md)。

## 未发布 · 第四版交互报告与只读工作流

- macOS 新增 `--roots`、`--top`、`--min-mb`、`--inventory-out`，支持指定目录和挂载卷、逐文件汇总及同范围增减对比。清单支持带引号和换行的文件名。默认摘要减少重复测量和 `du` 调用。
- 第四版在容量旁说明范围，区分文件、目录和未扫描卷。「导出脱敏副本」生成仅含编号和统计信息的独立 HTML。
- Finder 拒绝、取消或超时时停止，不再回退到直接移动。已在授权的 Mac 上验证临时文件移入和恢复。
- 修复 Mac 扫描忽略 `--out`、读取失败仍采用部分小计、系统卷名固定、带空格的进程路径解析错误等问题。增加[实机验证与后续计划](references/macos-review.md)。
- 离线清单分类不再依赖当前工作目录。修复在 Mac 上识别 Windows 插件下载包和多版本目录的规则。

- Skill、命令行、独立生成器及服务首页默认使用第四版。`--template classic` 保留经典版。本地服务的「文件操作」进入 `/classic`，导出的 HTML 独立只读。
- 增加设备与系统版本识别、离线矢量图标、按卷查看、三色分区、排行分页与明细筛选。清单汇总随 CSV 一次读取生成，也支持 `--inspection`。跨设备查看保留来源信息。
- 修正重新生成报告时旧探测状态覆盖新结果的问题。保留用户明确的保留决定，拒绝混用不同轮次的扫描编号。

- 复扫和账本按覆盖范围去重。父子顺序不再改变候选总量，跨分级、状态或大小冲突的候选需人工复核。相同历史输入的合计可能因此降低或提高。
- 无证据与实测零值分别展示。旧版复扫若缺少明细或合计不符，将取消验证标记。`compare` 未验证或测量失败返回非零退出码。
- `storage_analyzer.py analyze` 和 `report` 默认只生成一份交互 HTML。使用 `--with-json` 另存可编辑分析和来源清单。第四版网页支持本地导入，命令行可直接用上轮 HTML 对比或重建。保留独立脚本及显式启动的交互服务。
- 修正桌面进程触发的更新误判，补充应用目录识别。未归属文件单列汇总。区分未统计和实测零次拒绝访问，分卷显示读取范围与跳过的链接。
- 有复扫证据时，首页单独显示原路径逻辑大小减少、占用估算减少、所测卷可用空间净变化及核对路径数。
- 两轮对比、历史决定与再次增长提示。扫描范围变化时暂停推算，档案中未观测到的路径不再自动标记已删除。
- 新增搜索、分级和状态筛选、组内排序与筛选小计。扩展合成基准，按目录数量和深度记录耗时、峰值与完整性。
- 格式、兼容和已知限制见[数据契约](references/report-data-contract.md)与[平台验证](references/validation.md)。Linux 仅支持离线分析，macOS 首次授权弹窗仍待验证。

## 0.4.1（2026-12-11）

修正「空间账本权限不足=0」与「扫描有未读取盲区」被混为一谈的问题。

### 修复

- `report_model.py` 新增 `ledger.coverage`：单独记录扫描覆盖状态（`complete` / `limited` / `partial` / `suspect` / `reused` / `unknown`）、数据源、已读文件数、`wiztree_admin`、`denied_dirs` 与 `caveats`。未读取区域写「未知」，绝不写 0，也不计入候选可释放。
- 报告模板在空间账本内新增「扫描覆盖」提示条：`permission_blocked` 改名为「候选路径权限不足」，明确它只代表候选路径本身权限不足，不代表整盘盲区。
- `scan.py` 的 `coverage` 新增 `wiztree_admin`，报告可区分普通权限与管理员/MFT 模式。
- 文档补充口径：`disk_used − CSV 总量`不能当精确盲区字节数（hardlink 会让清单总量大于磁盘已用）；扫描覆盖与候选账本必须分开。
- 报告会在「清理后实际释放」旁注明：移入回收站（L1）不等于磁盘空间已释放，清空回收站后才真正增加可用空间。
- 新增 3 项覆盖状态测试；本机 204 项通过、6 项按环境跳过。

## 0.4.0（2026-12-10）

从「能扫盘、能出清理候选」升级到「环境感知 + 可信分析 + 安全执行 + 结果验证 + 跨轮学习」。这是一次**行为不兼容变更**：永久删除重新默认关闭，`act.py` 不再提供 `rm`，旧命令里的 `--allow-rm` 含义从「默认开」变成「显式开」。

### 安全（重写）

- 新增 `scripts/safety.py`：路径形态校验（绝对路径 / UNC / 网络盘 / 光驱 / `\\?\` / 盘符根 / 用户根 / 临时目录根）、L3 高危保护（系统目录、Program Files 系统组件、ProgramData、个人数据目录、AppData 各级根、浏览器登录态、微信/QQ 应用数据根、凭据目录、含 `.git` 祖先的仓库）、`snapshot` / `verify_snapshot` 执行前复核、`remove_link` 不递归 reparse point、`delete_path`、`report_fingerprint`、`GrantStore`。
- 重写 `scripts/server.py`：四级权限 L0/L1/L2/L3；`--allow-rm` 默认 `False`，`--no-allow-rm` 保留兼容；新增 `--read-only`、`--grant-ttl`（默认 600 秒）、`--status`、`--scan` / `--env` / `--probe`；`POST /grant` 需输入确认短语「永久删除」；`/action` 的 `rm` 必须携带 grant；`execute_action()` 统一执行入口；`state/server.json` 记录会话；旧报告 / 旧授权一律 403。
- 新增 `scripts/act.py`：命令行唯一执行入口，只支持 `trash` / `open`，`rm` 直接拒绝。
- `GrantStore` 改为线程安全：`create` / `check` / `consume` / `purge_expired` 加锁，新增原子 `claim()`（检查与占用同一把锁）。`server.execute_action()` 改用 `claim()`，并发请求下同一 grant、同一路径只有一个能通过，单次授权不可重放；补两线程竞争测试。
- 报告注入防御：`report_util.json_for_script()` 转义 `</`（防文件名里的 `</script>` 提前闭合脚本）与 U+2028/U+2029；补注入测试。新增 Host 头测试（`Host` 非 `127.0.0.1` / `localhost` 一律 403，防 DNS rebinding）。
- `tests/test_safety.py`：路径保护、快照、grant、CLI 拒绝 rm 等用例。
- 修复 `statefile.save_json()` 的 `os.replace` 无重试问题（Windows 偶发 `WinError 5`），改为 `_replace_with_retry`。

### 可信扫描（重写与收敛）

- 新增 `scripts/inventory.py`：CSV 解析、目录树、`parent_of` / `ancestors`、文件类型画像、应用与类别画像统一到这里；`rules.py` / `registry.py` / `apps.py` / `orphan.py` / `scan.py` 不再各复制一份。
- `scan.py` 增加 `scan_id`、`scan_started_at` / `scan_finished_at`、`file_inventory`（CSV 路径 / 字节 / mtime / 行数）；`--reuse-csv` 现在校验存在性、非空、身份与年龄（`--max-csv-age`，默认 24 小时）、盘符匹配；复用后 `coverage.complete=false` 并写 `reused` / `fresh`。
- `drilldown.py` 重写：Live / Inventory 双模式，清单模式 `--depth` 真正生效（总量只按一级条目计算，避免父子重复计数），Windows junction 用 `reparse point` 判定（原 `is_symlink()` 漏判）。
- 新增 `scripts/contracts.py`：`Measurement` / `ScanResult` / `EnvironmentSnapshot` / `ExecutionAssessment` / `AnalysisResult` / `ActionPlan` / `CleanupResult` 与互斥 `SpaceLedger`。
- 新增 `scripts/environment.py`：只读环境体检，每项超时，`update_status` / `reboot_status` 用 `unknown` 表达不确定；`PendingFileRenameOperations` 只算弱证据。
- 新增 `scripts/probe.py`：Restart Manager 探测占用、采样上限 200 文件 / 2 层、写测试可关、探测失败一律 `unknown`、只给关闭建议不杀进程。
- 新增 `scripts/inspector.py`：单次遍历出类型 / 大文件 / 应用 / 用户数据 / 缓存 / 目录下钻 / 风险分级。
- 跨平台分析修正：`verify.measure_path` 补 `stat.S_ISLNK` 判定（原实现只认 Windows reparse point，POSIX 上会把符号链接当目录跟随）；`inventory.user_data_dir_name()` 按路径形态识别用户数据目录，Windows 清单在 macOS/Linux 上分析也能正确归类（保护判定仍以本机文件系统为准）；`inspector risk` 对「本机不存在的清单路径」不再用本机 `.git` 祖先判高危（`protected_reason(check_repo=False)`），避免分析别机清单时结果随运行目录漂移。
- macOS 实机路径修正：`/var/folders` 临时目录豁免「系统目录」拦截（原来 `/var`、`/private` 一刀切，导致 macOS 上所有临时路径被拒）；允许根与链接位置改用 realpath 比较（`/var` → `/private/var`）；白名单仍按报告词法路径匹配；`.github/workflows/tests.yml` 增加 `macos-latest`，三平台 192 项测试全绿。
- `SpaceLedger` 按规范化路径去重：同一路径同时出现在绿灯与黄灯只计一次，重复项写入 `errors` 并在报告里提示，避免候选总量虚增；父子目录重叠也只计一次（父路径已计入时子路径跳过，反之亦然；`C:\a` 与 `C:\ab` 这类同前缀兄弟不误判）。
- `probe.assess()` 采样后统计硬链接（`st_nlink > 1`）、压缩（0x800）、稀疏（0x200）文件，并在 caveat 中提示「逻辑大小可能大于实际可释放空间」。
- `verify` 区分逻辑大小与磁盘占用：`measure_path()` 新增 `allocated_bytes`（POSIX 用 `st_blocks × 512`；Windows 对压缩/稀疏文件用 `GetCompressedFileSizeW`），`snapshot()` 记录 `total_allocated_bytes`，`compare()` 输出 `actual_released_allocated_bytes`。报告「清理后实际释放」在两者不同时追加「按磁盘占用约 X」。新增超过 260 字符长路径测量用例。
- `report_model` 的空间账本 `measured_at` 改用扫描结束时间（`times.scan_finished_at`），没有扫描时间才退回报告生成时间并标注 `time_note`。

### 报告与历史

- 新增 `scripts/report_model.py`：归一化每项（`size_bytes` / `is_estimate` / `source` / `confidence` / `measured_at` / `exec_status` / `exec_confidence` / `permission_status` / `blocking_processes` / `needs_close_app` / `needs_reboot` / `exec_caveats` / `recommended_action`）、互斥空间账本、七类时间、未验证则移除 `actual_released_bytes`。
- `build_report.py` 与 `server.py` 接入 `report_model`，新增 `--scan` / `--env` / `--probe`。
- `assets/report_template.html`：新增空间账本、时间基准、执行状态徽标、清理前后对比区块；总览进度条改为「未执行候选」，并加说明「不是已释放空间」；新增「清理后实际释放」。
- 新增 `scripts/verify.py`：`snapshot` / `compare`，真实遍历文件系统重新测量，`verification_status=verified_by_rescan|failed`。
- 新增 `scripts/audit.py`：`light` / `standard` / `full` 三档自适应审计，多信号判据，`--force` 覆盖，`plan` / `commit` 子命令。
- 新增 `scripts/growth.py`：增长、清理后复发、缓存回流、长期异常、应用增长与五类建议；样本不足只写 `warning`。
- `registry.py`：`baseline` 追加大小样本（`HISTORY_KEEP=24`，同尺寸每天最多一条）。

### 性能

- `safety._win_long_path` 加 `lru_cache(maxsize=8192)`；`protected_reason` 支持按目录缓存 `.git` 祖先检测（删除前检查不传缓存，保持实时判断）。
- `inventory.parent_of` 改 `rfind` 快路径；`app_profile` 按目录缓存 `app_of` / `category_of`；`app_of` / `category_of` 修「目录无尾分隔符导致标记漏判」。
- `inspector._Acc` 按目录缓存高危判断与分类。
- 实测（合成清单，见 `docs_bench.md`）：10 万行聚合 395 s → 0.62 s，100 万行 5.21 s，300 万行 16.01 s；目录树峰值内存约 0.1 MB。

### 测试

- 91 → 201 项通过，6 项按环境跳过（Windows-only / `SA_REAL_RECYCLE=1` / 缺 node / 符号链接权限）。
- 真实回收站用例 `test_real_recycle_bin_mixed_batch` 在本机 Windows 11 实跑通过（普通文件、中文+空格、空目录、非空目录、只读文件批量入回收站），默认仍跳过以免污染用户回收站。
- 新增 `tests/test_analysis.py`、`test_report.py`、`test_audit_growth.py`、`test_verify.py`、`tests/render_smoke.cjs`（原 `.js` 因上层 `package.json` 的 `"type": "module"` 无法 require，改 `.cjs`）、`tests/bench.py`。

### 文档

- 新增 `references/security-model.md`、`environment-and-probe.md`、`report-data-contract.md`、`growth-monitoring.md`。
- 更新 `SKILL.md`（0.4.0 流程、铁律、输出契约、平台状态）、`README.md`、`README_EN.md`、`references/reporting-guide.md`、`incremental-audit.md`、`scan-workflow.md`、`facts.md`。
- `docs_bench.md` 记录三轮基准结果。

## 0.3.1（2026-11-12）

移除敏感目录黑名单。允许根目录内的路径不再有「拒绝删除」的特例，家目录根、`AppData` 各层、`System32`、`WindowsApps` 都能删。

### 实现

- `server.py`：删掉 `sensitive_paths()` 整个函数，以及 `validate_target()` 里的 `拒绝操作敏感目录` 分支；顺带清掉只为它存在的 `import string`。
- 不再特殊拒绝：家目录根、盘符根、`AppData`（Local/Roaming/LocalLow）、Desktop/Documents/Downloads/Pictures/Videos/Music、`ProgramData`、`Program Files`（含 `WindowsApps`）、`Windows`/`System32`/`SysWOW64`/`WinSxS`、`System Volume Information`、`TEMP`。
- **仍然保留**：token + Host 校验、按报告原始路径匹配的 allowlist、越界检查（路径仍须落在允许根目录内）、junction / 符号链接只删链接本身、逐项审计。
- **仍然生效的边界**：盘符根这类路径受「允许根目录」约束——默认根只有 `%USERPROFILE%` 与 `Program Files`，要动别的盘或根级路径仍需 `--allow-root`。

### 文档与测试

- SKILL.md（三灯限权、安全模型、排障表）、README（设计要点、路径护栏、测试覆盖表）、`references/reporting-guide.md`、NOTICE 同步新语义。
- `test_sensitive_home_rejected` 改为 `test_home_root_allowed_when_listed`：断言白名单内的家目录根现在被放行。
- FIXPLAN 中 A2 / 3.3 的 denylist 决策标注为已被本版推翻。

## 0.3.0（2026-11-12）

删除策略反转：从「只能由用户在网页上点、永久删除默认关闭」改为「Agent 可直接执行、永久删除默认开启」。这是一次**行为不兼容变更**，旧版的安全假设不再成立。

### 铁律（SKILL.md）

- 扫描阶段仍然全程只读，但删掉了「绝对禁止 del / rd / rmdir / 清空回收站」的禁令。
- 新增「清理可以由 Agent 直接执行，且默认允许永久删除」：网页按钮、`/action` 接口、Agent 直接跑命令三者等价，默认**不进回收站**。
- 新增「回收站可以清空」，允许 `Clear-RecycleBin` 立即释放空间。
- 「即使用户在对话里说"帮我删"，也引导他在网页上逐项确认」这条作废。

### 实现

- `server.py`：`ALLOW_RM` 默认改为 `True`；新增 `--no-allow-rm` 关闭；`--allow-rm` 保留为兼容参数。参数解析抽成 `build_parser()`，便于测试。
- 关闭永久删除时的 403 文案改为提示用 `--no-allow-rm`。
- 启动横幅区分「已启用（默认）」与「已关闭（--no-allow-rm）」。
- 报告模板在 `--no-allow-rm` 下的说明文案同步。
- **保持不变**：敏感目录 denylist（**0.3.1 已整体移除**，见下）、allowlist 按报告原始路径匹配、越界检查、token + Host 校验、junction 只删链接本身、逐项审计。
- 黄灯仍然「只能移回收站」，红灯仍然只能「打开目录」。

### 文档与测试

- README、SKILL.md（安全模型与排障表）、`references/analysis-guide.md`、`references/reporting-guide.md` 同步新语义。
- `test_rm_disabled_by_default` 改为 `test_rm_can_be_disabled_with_flag`（显式关闭时仍应 403）；新增 `test_cli_rm_default_on_with_opt_out` 覆盖命令行默认值与 `--no-allow-rm`；模板断言改为检查 `--no-allow-rm`。
- FIXPLAN 中 A1 / 3.2 两条决策标注为已被本版推翻，保留为历史快照。

## 0.2.1（2026-10-24）

路径安全复核修复，重点是两处 allowlist / 根目录判断与链接语义。

### 路径护栏

- 修复允许根带尾分隔符时的前缀判断：`--allow-root "D:\"` 不再把 `D:\Cache` 误判为越界，同时仍拒绝 `D:\Cache2`。
- allowlist 改为按报告里的原始路径匹配，不再按 realpath 后的目标匹配；报告列出的链接只授权链接本身，不会连带授权它指向的目录。
- 链接自身位置必须在允许根内，目标不受根目录限制；仍只删除链接，不递归目标。
- 悬空链接改用 `lexists` 判断存在性，删除后复核同样使用 `lexists`，不再误报 missing。
- 路径比较统一展开 8.3 短名（`GetLongPathNameW`，只换目录项名称、不解析链接），短名临时目录与长名用户目录可以互认，不会再误判“不在白名单 / 路径越界”。

### 测试

- 新增 7 项回归测试，覆盖盘符根、链接目标扩张、根外链接、链接只删自身、悬空链接、load 白名单来源、8.3 短名与长名等价；共 42 项。

## 0.2.0（2026-10-24）

第二轮可靠性加固，重点是把“宣称完整覆盖”“失败悄悄吞掉”“测试污染用户环境”这三类问题堵住。

### 扫描可信度

- `coverage` 新增 `caveats`、`limited`、`suspect`：Everything 索引覆盖无法独立验证时给出提示；WizTree 普通权限导出直接判 `partial=true`、`limited=true`，不再宣称完整覆盖。
- 扫描文件数为 0 但磁盘已用时判 `suspect=true`，报告页显示「结果可疑」，避免基于空结果出清理建议。
- `scan.py` 入口增加 `state/scan.lock` 跨进程锁，两个扫描不再同时写同一份 `scan_<盘符>.csv`；拿不到锁 1 秒后退出码 2。

### 删除与审计

- `audit.jsonl` 追加写加跨进程锁，多标签并发提交不会写坏行。
- 批量动作结束后追加一条 `action=batch` 汇总，含 `count` / `ok_count` / `failed` / `risk`，便于事后复盘。
- 回收站失败与取消新增 mock 测试，确认失败逐项返回、不降级为永久删除。

### 前端

- 批量与单项操作失败时，逐条列出失败路径与原因，不再只显示第一条错误。
- 扫描可信度区块展示 `caveats`，并标注「覆盖受限」「结果可疑」。

### 脚本接口

- `rules.py`、`orphan.py` 新增 `--out`，直接写 UTF-8 无 BOM 文件，规避 PowerShell `>` 的 BOM 问题。
- `orphan.py --csv` 支持多个 CSV，多盘环境可一次全传；`orphan.py` 在非 Windows 平台可导入，注册表证据标记为不可用。

### 测试与工程

- 真实回收站用例改为 `SA_REAL_RECYCLE=1` 才执行，默认跳过，避免污染用户回收站。
- 新增 HTTP 负向测试：缺 token、非法 mode、GET `/action`、`..` 穿越、非白名单路径。
- 新增 GitHub Actions：Ubuntu + Windows 矩阵跑语法检查与默认测试。
- 测试总数 35 项（默认执行 34 项，1 项真实回收站用例按需开启）。

### 文档

- README 增加 FAQ、测试隔离说明、Everything 索引覆盖限制、WizTree 普通权限覆盖说明。
- SKILL.md 增加「输出契约与异常处理」章节，明确各脚本失败时的表现与处理方式。
- 增量审计参考文档的命令示例统一改为 `--out`，并强调多盘 CSV 必须全传。



