---
name: storage-analyzer
description: >
  Windows / macOS 存储分析助手（自动识别系统，扫描阶段全程只读）。扫描整机磁盘占用，找出
  占空间大户，把每一项分成 🟢可自动清理 / 🟡需人工判断 / 🔴谨慎清理 三级并给出
  可执行处置方案，默认生成第四版交互报告，支持按磁盘、清理分级及状态筛选，并可
  通过本地服务的「文件操作」打开经典版（永久删除默认关闭，需用户逐路径授权）。0.4.0 起还会做
  扫描前环境体检、清理候选的执行状态探测（占用/权限/待重启）、清理前后复扫验证，
  以及按变化幅度自适应调整强度的跨轮审计。务必在以下场景
  使用：用户说"存储分析""磁盘满了""C盘/硬盘满了""空间不够""清理空间"
  "清理磁盘""占空间""哪些东西占地方""帮我看看存储""看一下电脑存储/空间"
  "存储空间""电脑空间不够""内存满了/不够/不足""看下内存/存储"（中文口语里
  "内存"常指存储空间）"storage analysis""disk cleanup""清缓存""磁盘清理"；
  或用户抱怨电脑没空间、想知道什么东西吃硬盘、想要清理建议、想知道"空间为什么一直涨"时。
  注意：若用户明确
  指运行内存/RAM（如"哪个进程吃内存""内存占用高"想看任务管理器），那是 RAM
  不是存储，不属于本 skill。
---

# Storage Analyzer

对 Windows（主）/ macOS（次）做一次只读存储分析，产出交互式 HTML 报告。流程：环境体检 → 扫描 → 增量审计 → 分析分级 → 执行状态探测 → 生成网页 → 清理与复扫验证 → 收尾。

## 深度分析和历史边界

用 `analyze --detail deep` 复用本轮文件流。Mac 摘要缺少逐文件数据，仅建议用户明确指定 `--roots`。离线清单不补读本机文件。显式 `--local-evidence` 限本机深度扫描，禁止读取会话、回滚副本、认证或源码正文。持久存储优先保留。迁移使用 `--plan-migration` 生成静态条件，多个源卷用 `--focus-volume` 指定，不执行文件操作。

历史默认关闭。连续观察从首轮启用 `--history-mode record`，下一轮 `read` 只查不写。Mac 所选根可有独立记录，必须核对本机来源映射、设备与根身份、时间、筛选和完整性。裸 CSV、旧报告、复用清单与脱敏副本不能建立基线。全固定盘档案只适用于匹配来源、完整、新鲜且获准记录的 Windows 工作流。

## 报告入口

优先使用仓库自带的第四版交互报告。`storage_analyzer.py`、`scripts/build_report.py` 和 `scripts/server.py` 都默认使用 `assets/report_v4.html`。交付正式生成的网页，禁止把示例数据、预览设备或手写替代页面混入结果。用户希望沿用旧版时，加 `--template classic` 使用保留的 `assets/report_template.html`。

## Windows 实机入口

全盘排查优先用 `python storage_analyzer.py analyze --live --detail deep --local-evidence --check-status --progress`。需要独立检查遗漏时加 `--reconcile`，在“磁盘空间去向”比较卷已用、清单逻辑量和直读量。核对系统管理区域、直读拒绝访问次数和各卷清单行数。登录信息、会话、回退副本、运行环境和安装目录不得按缓存清理。新的自动分级只供复核，没有处置授权。

用户要求启动 Everything 时加 `--start-everything`，只在 IPC 失联时尝试启动同目录主程序，不安装服务或修改配置。失败时说明退出码、原因与实际使用的数据源。

系统盘紧张时用 `--scratch-dir` 指向空闲较多的现有目录。只需要最终单网页、不需要复用 CSV 时可用 `--ephemeral`，命令退出时释放它自己新建的临时工作区。该模式不清理既有临时文件，不与 `--with-json` 混用。需复用的清单仍按 Step 5 收尾。

用户启用历史后，首轮 `--history-mode record`，后续 `--incremental --history-mode read` 或 `record`。每轮重新计量，仅跳过大小未变的非绿灯目录的占用复核，跳过项状态未知。没有可信基线时完整复核，绝不从旧 HTML 的两个余量值推算清理效果。

## 只读草稿入口

可用 `python storage_analyzer.py analyze --scan 扫描.json` 读取本轮 JSON 及关联清单，或用 `--csv` 导入已有清单。Windows 可指定 `--drives C,D`。可选 `--previous`、`--registry`、`--probe` 分别传入上一轮分析、历史档案和本轮探测。生成的黄灯草稿只用于复核，未授予处置权限。补充用途、依据与建议后用 `python storage_analyzer.py report --analysis 分析.json` 重新渲染。扫描范围或时间不可比时不得推断清理成功。

## 按需阅读（渐进式披露）

主文件只保留流程骨架和硬性规则。遇到下表场景再加载对应文件，不要一次性全读。

| 场景 | 文件 |
|------|------|
| 确认命令、数据源选择、扫描降级、后台执行、批量 drilldown | [scan-workflow.md](references/scan-workflow.md) |
| 环境体检与执行状态探测（占用/权限/待重启语义） | [environment-and-probe.md](references/environment-and-probe.md) |
| 四级权限、授权、路径安全、审计日志、服务生命周期 | [security-model.md](references/security-model.md) |
| 报告数据契约：双维度、空间账本、时间基准、前后对比 | [report-data-contract.md](references/report-data-contract.md) |
| 跑增量审计四件套（rules / orphan / apps / registry）+ 自适应审计 | [incremental-audit.md](references/incremental-audit.md) |
| 空间为什么一直涨（增长监测与主动建议） | [growth-monitoring.md](references/growth-monitoring.md) |
| TopN 分析、三级分类、清理后复扫对比 | [analysis-guide.md](references/analysis-guide.md) |
| 写 analysis JSON、启动报告服务、静态报告、渲染排障 | [reporting-guide.md](references/reporting-guide.md) |
| 浏览器 / 微信 / QQLive 缓存逐目录判定、登录态核对 | [safe-cache-paths-windows.md](references/safe-cache-paths-windows.md) |
| Windows 命令报错、删除失败、权限、跨盘搬迁 | [pitfalls-windows.md](references/pitfalls-windows.md) |
| 用户要求“再全面深扫一遍 / 感觉漏东西” | [deep-scan.md](references/deep-scan.md) |
| 数据源覆盖与速度对比、Everything / WizTree 部署 | [data-source-comparison.md](references/data-source-comparison.md)、[everything-integration.md](references/everything-integration.md) |
| 系统存储布局、非系统盘、历史案例 | [windows.md](references/windows.md)、[macos.md](references/macos.md)、[non-system-drive-analysis.md](references/non-system-drive-analysis.md)、[lessons-learned-windows.md](references/lessons-learned-windows.md) |

## 铁律

- **扫描阶段全程只读。** 扫描中只能跑扫描/统计/列目录/读元信息，不改文件、不改权限。清理动作不属于扫描阶段，按下面几条铁律执行。
- **删除只有一个入口。** 所有实际文件删除都必须经过 `server.py`（网页）与 `act.py`（命令行）共用的同一套安全执行层（`scripts/safety.py`）。Agent **禁止**自己跑 `del` / `rd` / `rmdir` / `rm -rf` / `Remove-Item` / `shutil.rmtree` / `os.remove` 去删用户文件；`act.py` 只提供「移回收站」与「打开目录」，**不提供永久删除**。报告 `commands` 字段里的命令是给用户自己复制执行的，不是给 Agent 执行的。
- **权限四级（0.4.0）。** L0 只读（扫描与分析，`server.py --read-only`）→ L1 移回收站/废纸篓（**默认**）→ L2 永久删除（**默认关闭**；需 `--allow-rm` 启动，且每次都要在网页上逐路径授权：授权绑定本报告指纹 + 精确路径 + 有效期 + 单次有效，服务重启即失效）→ L3 永不自动删除（只给人工操作建议）。默认启动是 L1，不得为了「省事」默认开 L2。
- **高危路径一律 L3。** 即使报告里列过，`trash` 与 `rm` 也拒绝：Windows 系统目录、Program Files 系统组件与安装根、ProgramData、用户根与个人数据目录（文档/下载/桌面/图片/视频/音乐/OneDrive）、AppData 各级根、浏览器登录态与用户资料、微信/QQ 应用数据根、`.ssh`/`.gnupg`/`.aws`/`.kube`/`.docker` 等凭据目录、任何含 `.git` 祖先的源码仓库。UNC、网络盘、光驱、`\\?\` 前缀、盘符根同样拒绝。只能把这些项写成「请人工在文件管理器处理」。
- **回收站不代清空。** 不允许 Agent 执行 `Clear-RecycleBin -Force` 或 `rm -rf ~/.Trash/*`。需要立刻释放空间时，把命令写进报告，由用户自己执行。
- **回收站失败不降级。** 移回收站失败时文件保持原样并逐项报错，绝不自动改用永久删除；删除前会复核对象身份，执行前被替换或正在写入的对象直接拒绝。
- **探测不等于安全（0.4.0）。** `probe.py` 给出的 `likely_available` 只表示「现在可以尝试执行」，**不是**「保证能删」。没检测到占用不代表一定能删；探测失败一律 `unknown`，不得当成安全状态；不结束任何用户进程（只给「请先退出哪个应用」的建议）。
- **两个维度不许合并（0.4.0）。** 清理性质（green / yellow / red）与执行状态（likely_available / in_use / permission_blocked / pending_restart / user_keep / unknown）是两回事。报告必须分开写，空间统计必须按执行状态互斥分桶，红档不计入「候选可释放」。
- **扫描覆盖 ≠ 候选账本（0.4.1）。** `permission_blocked` 只表示候选路径本身权限不足，**不表示整盘读取盲区**；未读取区域是 `unknown`（未知），绝不能填 0，也不能计入候选可释放。报告必须单独展示 `ledger.coverage`：完整覆盖、覆盖受限、盲区未知、数据源与已读文件数。没有管理员权限时不得宣称「全盘完整覆盖」，也不得把 disk_used 与 CSV 总量的差额当成精确盲区字节数。
- **统计必须能追溯（0.4.0）。** 每个空间数字都要说清：数值、单位、测量时间、数据来源、统计范围、可信度、是否估算。禁止把旧扫描数据混进本轮结果还标成同一轮；禁止把推测写成实测。
- **复扫必须区分三种变化。** 分开报告原路径逻辑大小减少、原路径磁盘占用估算减少和所测卷可用空间净变化。仅以 `verified_by_rescan` 展示路径减少数字。回收站、硬链接及其他并发写入都可能造成差异。
- **每次扫描都是新一轮（0.4.0）。** `--reuse-csv` 只省导出这一步：复用清单会校验身份（大小/mtime）与年龄（默认 24 小时，`--max-csv-age` 调整），且 `coverage.complete` 强制为 `false`、标 `reused`。禁止用旧 CSV 冒充新扫描，禁止把复用的清单当成「本轮完整覆盖」。
- **扫描中间产物必须收尾清理。** `scan.py` 会在 `%TEMP%` 生成 `scan_<盘符>.csv`（单盘 100-250MB，多盘可达 1GB+），还可能留下 `.wiz` 残留。这些文件是 Step 1.5 和 `--reuse-csv` 复扫的必需输入，**扫描后到报告交付前不得删除**；本轮分析彻底结束、用户确认不再复扫后，必须主动询问是否删除（流程见 Step 5）。只删自己命名的 `scan_*.csv` / `scan_*.csv.wiz`，`%TEMP%` 下其他文件一律不碰——清理它们也必须走 `act.py`/`server.py` 或先向用户确认。
- **浏览器 / 应用缓存只删纯缓存。** 登录态文件（`Cookies`、`Login Data`、`Web Data`、`Bookmarks`、`Extensions`、`Preferences`、`History`）一条都不能丢；逐子目录判定见 [safe-cache-paths-windows.md](references/safe-cache-paths-windows.md)。
- **估算标注清楚。** 涉及“可释放空间”一律说明是估算值。
- **路径、命令保留原文不翻译。**
- **数据按[报告契约](references/report-data-contract.md)填写。** `green`、`yellow`、`red` 是顶层数组。保留本轮 `system.device`、`system.disks`、`system.volumes` 和 `coverage`。缺失型号、容量或历史时标明未知，不用查看报告的电脑信息补齐。
- **默认只交付一份第四版交互网页。** 将摘要、清理建议、重复文件证据和复扫结论合并进同一个 HTML。核对设备、时间、卷列表、三色分区及明细。扫描 CSV、临时 JSON 和审计状态留在工作区，不另交付清单、截图、Markdown 或第二份网页。用户明确要求时才额外导出。需要文件操作时按需启动本地服务，操作页沿用同一份分析。
- **已清理项不再展示。** 用户授权清理后重新生成报告时，已清理的绿灯项直接从 JSON 移除。🟡/🔴 不受此限（它们代表“决策”而非“可执行操作”）。例外：用户明确说“把清理过的也列出来看看”。

以下三条依赖 Windows 清单，不适用于 macOS 原生分组摘要。

- **跨轮记忆。** 默认关闭。只有已获准记录状态、本机来源匹配且全部固定盘新鲜完整时，才使用 Windows 档案。指定盘、复用、部分失败、Mac、离线导入、重渲染与分享副本一律跳过 Step 1.5。
- **成套清理由规则引擎兜底（v3）。** 清理候选必须先跑 `rules.py` 拿成组结果，agent 只做复核定性。禁止按文件名模式手工挑文件——实战教训：手工按文件名模式挑了少数压缩包，同目录同类文件整批漏网，下一轮成了“新发现”。
- **审查顺序由应用登记表驱动（v3）。** 每轮先跑 `apps.py build`，把「未审查应用清单」排在 TopN 之前；看完一个应用立刻 `apps.py mark` 写回。

## 执行流程

### Step 0 确认 Python 命令

Windows 依次尝试 `python --version`、`py -3 --version`、`python3 --version`，记住可用的那个，后续命令用它替换。三者都失败时提示用户先安装 Python 3（https://www.python.org/downloads/windows/，勾选“Add Python to PATH”）。macOS 先运行 `python3 --version` 确认可用。

### Step 0.5 环境体检（0.4.0，只读，几十秒）

全盘扫描前先采一次轻量环境状态，避免在「系统正在更新 / 待重启 / 安装器在跑」时误判候选：

```bash
# Windows
python scripts/environment.py --drives C,D --out "%TEMP%\storage_env.json"
# macOS，后续步骤沿用同一个 run_dir
run_dir=$(mktemp -d)
python3 scripts/environment.py --out "$run_dir/storage_env.json"
```

- 只读：不启停服务、不改注册表、不结束进程；每项检测有超时，单项失败不阻止扫描。
- 状态只有三种：`idle` / `working` / `unknown`。**没有更新进程在跑 ≠ 没在更新**，这种时候就是 `unknown`，不许当 `idle`。
- `reboot_status` 只有强证据（CBS / WindowsUpdate 标志）才判 `pending`；`PendingFileRenameOperations` 单条只算弱证据，结果是 `unknown`。
- 体检失败或 `confidence` 低时，后续执行状态探测的可信度会跟着降级——这是设计，不是 bug。语义细则见 [environment-and-probe.md](references/environment-and-probe.md)。

### Step 1 扫描（只读）

Windows 数据源自动降级：**Everything → WizTree → walk**，三者导出都归一成同一份 `"路径",大小` CSV，后续聚合完全一致。

- **已装哪个就用哪个。** `--source auto` 自动优先 Everything、其次 WizTree。
- **两个都没装：推荐先装 Everything**（免费、普通权限就能全盘覆盖、重复扫描秒级）。只装 WizTree 时普通权限会漏 WindowsApps 等目录，精确统计需在提权终端加 `--wiztree-admin`。
- **都没有又暂时不装：** 回退 walk，百万文件级要几十分钟，只适合应急。

```bash
# Windows：全部固定盘一次分析
python scripts/scan.py --out "%TEMP%\storage_scan.json"
# macOS
python3 scripts/scan.py --out "$run_dir/storage_scan.json"
```

**macOS** 默认摘要为 `coverage.method=du`。用户指定目录或挂载卷时可用 `python3 scripts/scan.py --roots ~/Downloads --out "$run_dir/storage_scan.json"`，把示例路径换成用户指定的目录。此时 `method=walk`、`scope=mac_roots`，按逻辑大小汇总，检查每个根的读取和截断状态。两种方式都应为 `partial=true`、`complete=false`。说明只统计指定位置，并列出 `coverage.errors`。没有全盘 CSV，跳过依赖全盘清单的规则、应用登记和增量审计，直接进入 Step 2。具体分级见 [macOS 指南](references/macos.md)。

**Windows** 必须确认输出里有 `coverage`（`method` = everything / wiztree / walk，混用形如 `everything+walk`；含 `es_path` / `wiztree_path` / `drives` / `files_scanned` / `partial` / `complete` / `caveats` / `limited` / `suspect` / `reused` / `fresh`），以及 `scan_id` / `scan_started_at` / `scan_finished_at` / `file_inventory`（CSV 身份：路径、字节数、mtime、行数）。以下三种情况必须在对话摘要里如实说明，不得宣称“全盘完整覆盖”：

- `caveats` 非空：说明数据源有已知盲区（Everything 索引无法独立验证、WizTree 普通权限漏受保护目录）。
- `partial=true` 或 `limited=true`：说明有目录未读取或覆盖受限，给出重扫建议（提权 `--wiztree-admin` 或装 Everything）。
- `suspect=true`：文件数为 0 但磁盘已用，结果不可信，必须换数据源重扫，不得据此生成清理建议。

全盘清单 + 大文件 TopN 是“不遗漏”的最低保障，只基于固定目标列表的分析视为不完整。

指定盘 / 调整阈值 / 强制数据源 / 并行 drilldown / git-bash 后台失败时的 `execute_code` 兜底，见 [scan-workflow.md](references/scan-workflow.md)。扫描耗时：Everything 约 18 秒/盘，walk 数分钟到数十分钟。

**复用清单的边界（0.4.0）**：`--reuse-csv` 只跳过导出。清单超过 `--max-csv-age` 小时（默认 24）视为过期，直接拒绝；与本轮盘符不匹配（0 个文件）判该盘 `failed`；复用后 `coverage.complete=false` 且标 `reused`。要「完整覆盖」的结论就必须真扫一遍。

### Step 1.5 可选的 Windows 全固定盘增量审计

仅在用户允许本机历史记录、需要全盘审计且覆盖完整时使用下列步骤。第一步选择 `python storage_analyzer.py analyze --live --detail deep --history-mode record --with-json --out-dir "%TEMP%\sa-round"` 生成本轮原始分析，使用新目录，避免重复扫描。下列 `--scan` 指向该目录中的 `analysis.json`。先做 `audit plan` 与 `registry diff`，再完成复核、报告、基线和审计提交。旧档案无来源时保留原件，使用独立状态目录建立基线。

按本轮覆盖与既有记录选审计强度。

```bash
python scripts/audit.py plan --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --scan "%TEMP%\sa-round\analysis.json" --out "%TEMP%\audit_plan.json"
```

- `light` 轻量复核：3 天内、清单变化 ≤5%、48 小时无清理、无新应用、新增大目录 ≤3、未定性 ≤20。复用已有定性结果，只查异常增长、清理后复发、清单是否变化。
- `standard` 标准增量：日常默认。新目录（≥100MB）、显著增长、删后复发、未定性、应用/规则变化。
- `full` 完整审计：距上次完整审计 >30 天、变化率 ≥40%、出现 3 个以上新应用、覆盖不完整、档案损坏、或用户主动要求（`--force full`）。
- 判据**不只看时间**；`audit_plan.json` 里会写清「为什么选这一档」。
- 本轮结束跑 `python scripts/audit.py commit --mode <mode> --csv ... --scan ...` 固化状态。

四件套与深度分析：

```bash
python scripts/rules.py --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --out "%TEMP%\rules_hits.json"
python scripts/orphan.py --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --min-mb 50 --out "%TEMP%\orphans.json"
python scripts/apps.py build --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"
python scripts/inspector.py all --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --out "%TEMP%\inspect.json"
python scripts/registry.py diff --scan "%TEMP%\sa-round\analysis.json" --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"
```

- `inspector.py` 是 0.4.0 的深度分析入口：**单次遍历**五六秒钟（百万行）同时产出文件类型画像、大文件、应用画像、用户数据目录、缓存目录；`tree` / `risk` 子命令做目录下钻与子目录风险分级。只读清单，不重复递归磁盘。
- **不要用 PowerShell 的 `>` 重定向 JSON。** 它会写出 UTF-8 BOM，后续 `json.load` 直接报错。`scan.py` / `rules.py` / `orphan.py` / `inspector.py` / `audit.py` 一律用 `--out`。

- **分析顺序**：未审查应用清单 > diff 增量 > orphans > rules 命中组 > 全量 TopN 兜底。
- 每个定性目录立刻 `registry.py mark <路径> <green|yellow|red|keep> "<理由>"`；每个看完的应用立刻 `apps.py mark <key> --note "<结论>"`。
- 首轮标明无基线。完成审查与报告后才用本轮同一份 `--scan` 和全部 `--csv` 运行 `registry.py baseline` 和 `audit.py commit`。
- **多盘 CSV 必须全传**，只传 C 盘不能更新全盘基线。macOS 指定目录清单覆盖有限，跳过这一步 Windows 增量审计。
- 完整说明与输出字段见 [incremental-audit.md](references/incremental-audit.md)。

### Step 2 分析与分级

先按 `system.os` 读 [windows.md](references/windows.md) 或 [macos.md](references/macos.md)。Windows 清单按下列各项分析。macOS 使用 `groups` 与 `_hierarchy` 核对范围和父子重叠，跳过第 1、2 项的 CSV 操作。保留内容复核和登录态保护，不凭名称把开发工具根目录或整组缓存判绿。

1. **建全量目录树**：用 CSV 在内存中构建完整目录树，≥15MB 节点无阈值展开；禁止只依赖 scan.py 的 TopN。
2. **总账核对**：CSV 总量 vs `shutil.disk_usage` 实占 vs 目录树加总，三方必须对平；差额解释不了就是漏项。
3. **定性先看内容**：禁止凭目录名推断用途；`recordings/photos/docs` 默认视为用户数据进黄灯。
4. **先保护持久数据。** Cookies、登录信息、数据库及侧文件、IndexedDB、Local Storage 和 Session Storage 保留。Service Worker、CacheStorage 与 blob_storage 可能影响离线访问，禁止整树清理。单独核实 Code Cache 与 GPUCache。
5. **清理后复扫**。Windows 重新导出 CSV。macOS 按 Step 3.5 用 `verify.py` 对比目标路径，系统卷参数用 `--drive /`。
6. **登录态逐文件快照核对**：删前后对比 `Network\Cookies` / `Login Data` / `Web Data` / `Bookmarks`。
7. **执行状态探测（0.4.0）**：候选清单确定后、写报告前，跑一次 `probe.py`，把「能不能动」和「该不该清」分开：

```bash
# Windows
python scripts/probe.py --paths "<候选1>" "<候选2>" --env "%TEMP%\storage_env.json" --out "%TEMP%\probe.json"
# macOS
python3 scripts/probe.py --paths "<候选1>" "<候选2>" --env "$run_dir/storage_env.json" --out "$run_dir/probe.json"
```

- Windows 用 Restart Manager 查占用进程，采样文件数有上限（大目录不会卡死）；`--no-write-probe` 可以跳过尝试写测试。
- 结果只有 `likely_available` / `in_use` / `permission_blocked` / `pending_restart` / `user_keep` / `unknown` 六种；**探测失败、超时、异常一律 `unknown`**，不要猜成可用。
- `in_use` 只给「请先退出 XX」的建议，**不杀进程**；`pending_restart` 说明要重启后才真正释放，别在报告里算成已释放。
- 探测结果绑定到路径（祖先目录的探测结果会匹配到子项）；换机器、换时间、重启后都要重测。

三级分类是清理决策清单，不是全盘点。没有“要不要动它”决策的项（正常应用、系统本身、海量小文件）不进三灯，归磁盘条的蓝色“系统及其他”。

性质（三灯）与执行状态是**两个维度**：一个 🟢 项可能因为文件被占用只能「稍后再清」，一个 🟡 项也可能其实随时可移。报告里两者分开呈现，空间账本按执行状态互斥分桶，红档单列且不计入候选。

- 🟢 **可自动清理**：纯缓存、临时文件、安装包残留、明确可再生且不影响功能、不丢用户数据。每项给预估释放空间、需关闭的进程、可复制命令。
- 🟡 **需人工判断**：含用户数据或有判断成本（下载的视频/文档、大型应用数据、聊天记录、node_modules）。给内容画像 + 至少 3 句处置路径 + 风险提示；有核实过的安全子路径时给 `trash_paths`，网页只允许“移到回收站”，绝不给直接删除。
- 🔴 **谨慎清理**：想动但不建议手删的项（重复安装的应用、想卸载的大应用、运行中应用的核心数据）。写清“为什么不建议手删” + 具体卸载步骤；应用项给 `app_paths` 供打开安装目录。红灯不给删除/卸载按钮。系统文件（WinSxS、pagefile.sys、hiberfil.sys）绝不单独列红卡。

🟢 候选必须用 `drilldown.py` 深入 2-3 层，把纯缓存和用户数据分开，逐目录判定读 [safe-cache-paths-windows.md](references/safe-cache-paths-windows.md)。`size` / `size_estimate` 写成“约 14 GB”即可，不要再加“（估算）”。分析细节、清理命令写法、清理后前后对比脚本见 [analysis-guide.md](references/analysis-guide.md)。

### Step 3 生成第四版交互报告

在临时目录准备一份供生成器读取的分析 JSON。独立生成器和服务重渲染均不自动读取本机档案。需要配对时由统一入口显式传入 `--previous`。统一入口默认只写 `report.html`，后续 `--previous` 和 `report --analysis` 可直接读取第四版 HTML。只有需要手工编辑或保存来源清单时才使用 `--with-json`。

**每个候选必须带证据（0.4.0）**：`size_bytes`（或 `size_estimate`）、`source`（数据源）、`confidence`（high/medium/low/unknown）、`measured_at`、`exec_status` 与 `exec_confidence`。缺字段会被 `report_model.py` 归一到 `unknown` 并计入报告里的「口径提示」，不许口头补数字。

Windows 在 cmd 中运行以下命令。使用 Step 1.5 生成的 `inspect.json` 展示文件类型、大文件、应用、个人资料和缓存。仅传本轮实际生成的输入，缺少可选文件时省略对应选项。

```cmd
python scripts/build_report.py "%TEMP%\storage_analysis.json" report.html --scan "%TEMP%\storage_scan.json" --env "%TEMP%\storage_env.json" --probe "%TEMP%\probe.json" --inspection "%TEMP%\inspect.json"
```

macOS 可用 `python3 scripts/build_report.py "$run_dir/storage_analysis.json" report.html --scan "$run_dir/storage_scan.json" --env "$run_dir/storage_env.json" --probe "$run_dir/probe.json"`。使用 `du` 汇总时无需提供 CSV 分析结果。Linux 支持离线导入，在确认 CSV 来自当前电脑时才使用 `analyze --csv 清单.csv --local-device`。

需要操作时将上述 `build_report.py` 换成 `server.py` 并省略输出文件名，保留同一轮输入。第四版「导出报告」保存完整数据，CSV 导出仅包含筛选结果。提醒用户检查设备信息和个人路径后再分享。

本地服务根路径展示第四版，`/v4` 和 `/classic` 可随时切换。需要处置的绿灯项只填写已核实的绝对 `trash_paths`，缺少依据时保持只读。默认允许根为用户主目录和 Windows 的 Program Files，确需额外目录时仅加具体的 `--allow-root`。处理前按 Step 3.5 记录基线。

`server.py` 起在 127.0.0.1 + 随机端口 + 随机 token，自动打开浏览器。安全模型（0.4.0，细则见 [security-model.md](references/security-model.md)）：

- **默认 L1**：只允许把报告 `trash_paths` 里的路径移回收站/废纸篓；`--read-only` 降为 L0（只保留“打开目录”）。
- **L2 永久删除默认关闭**。`--allow-rm` 只是“允许授权”，真正删除还要在网页上输入确认短语 → `POST /grant` 取逐路径授权（绑定本报告指纹、精确路径、有效期、单次有效；进程内存态，重启即失效）→ `POST /action` 携带 `grant`。授权不覆盖的路径、过期、复用、换了报告的授权一律 403。
- **授权过期**：`--grant-ttl` 默认 600 秒；过期需重新在网页输入短语。授权不跨报告、不跨服务重启、不跨进程。
- **白名单按报告原始路径匹配**（词法规范化 + 8.3 短名展开，不解析链接）：报告列出的链接只授权链接本身，不授权它指向的目标，链接自身位置须在允许根内。
- **高危路径即使在白名单里也拒绝**（见铁律）；UNC / 网络盘 / 光驱 / `\\?\` 前缀 / 盘符根 / 用户根拒绝；路径安全不只靠 realpath 或字符串前缀。
- **删除不递归 reparse point**（junction / 符号链接只删链接本身），执行前复核对象身份（dev/ino/类型/大小/时间），被替换或类型变化直接拒绝；批量逐项返回结果，部分失败不影响其他项，也绝不降级为更危险的方式。
- 所有请求做 token（`compare_digest`）+ Host 校验；每个动作（含拒绝与原因）追加写入 `state/audit.jsonl`，记录 session / report_fp / grant。
- **服务生命周期**：`state/server.json` 记录 pid / 端口 / 会话；`python scripts/server.py --status` 可查上一次服务是否还活着、端口、报告与启动参数。服务退出后网页按钮与全部授权立即失效；旧报告的按钮不会对新扫描生效。
- **命令行要动手**只能用 `python scripts/act.py --report <json> --mode trash|open --paths ... --yes`（同一套校验与审计，不提供永久删除）。

### Step 3.5 清理后复扫验证（0.4.0）

**顺序很重要：报告交付后、用户点删除前，先对 `trash_paths` 取基线**；用户清理完再复测对比。两次用同一把尺子。

```bash
# 清理前：记录待清理路径的基线（只读，必须在用户动手之前）
python scripts/verify.py snapshot --paths "<路径1>" "<路径2>" --drive C: --out "%TEMP%\before.json"

# 清理后：重新测量并对比
python scripts/verify.py compare --before "%TEMP%\before.json" --out "%TEMP%\after.json"
```

- 重新测量走文件系统真实遍历（`os.scandir`，不跟随链接），不是从旧清单推算。
- 结果 `verification_status` 有 `verified_by_rescan`、`unverified`（缺少基线或目标）与 `failed`（测量或输入错误）；**未验证就不许在报告里写「实际释放」**，`report_model.py` 会自动把未验证的 `actual_released_bytes` 移除并写 `actual_released_note`。
- 对比项包括：逐项是否真的消失、残留路径、删后复发、磁盘可用空间变化（同一次测量口径）。
- 用户已经先删了、没取基线 → 如实标「未验证」，不要用「扫描前后 disk_used 相减」冒充实际释放。

第四版与经典版切换、设备与多盘数据、空间账本、时间基准及排障见 [reporting-guide.md](references/reporting-guide.md) 与 [report-data-contract.md](references/report-data-contract.md)。

### Step 4 对话里给摘要

报告生成后，在对话里用一段话给结论先行的摘要：总可释放估算（说明是估算）、最该先清的 2-3 项、风险最高的一项、以及哪些项因为被占用或需重启暂时动不了。细节让用户看网页。

### Step 4.5 长期增长（Windows 清单，用户问「为什么空间一直涨」时才跑）

```bash
python scripts/growth.py --csv "%TEMP%\scan_C.csv" --days 30 --min-mb 100 --out "%TEMP%\growth.json"
```

- 需要至少 2 次有记录的样本才能算增长速率；样本不足时 `growth.json` 只写 `warning`，**不许编造「每月涨 X GB」**。
- 能识别：持续增长目录、清理后复发（缓存/日志回流）、应用体积增长、下载目录大文件堆积，每类建议都带 `evidence` 与 `confidence`。
- 清理事件来自 `state/audit.jsonl`，只认成功的 `rm` / `trash`，跳过汇总行。
- 阈值与解读见 [growth-monitoring.md](references/growth-monitoring.md)。

### Step 5 收尾：处理扫描中间产物（每轮必做）

扫描后不能立刻删 `scan_<盘符>.csv`——Step 1.5 和复扫都依赖它。删除时机：

1. 报告已交付、用户确认不再重出报告、也没有“清理后再复扫对比”的计划 → 默认删除点，主动询问。
2. 用户还要复扫或做前后对比 → 保留到复扫结束再提醒。
3. 用户事先授权“不用问，直接删” → 到默认删除点直接删；否则每次先问。

提醒时说真实体量，例如：“本轮扫描在 `%TEMP%` 留下了 scan_C.csv、scan_D.csv，合计约 420 MB，现在已经不需要了。要我删掉吗？如果打算清理后再扫一遍做对比，可以先留着，等复扫完我再提醒你删。”

- 删除前读扫描 JSON 的 `temp_artifacts`，按实际大小汇报，不要凭印象估。
- 只删精确匹配 `%TEMP%\scan_<盘符>.csv` 和 `scan_<盘符>.csv.wiz` 的文件；`%TEMP%` 下其他文件一律不碰。
- **保留策略（0.4.0）**：留下的 CSV 默认 24 小时后就不能再被 `--reuse-csv` 复用（`--max-csv-age` 生效）。要么在窗口内复扫，要么重扫——不要拿一周前的 CSV 说「今天的结果」。
- 删除后按复扫证据说明路径和卷变化；保留则告知位置、总体量、可复用截止时间和下次删除时机。
- `%TEMP%` 里还有 `probe_*` / `verify_*` 之类临时 JSON 时，一并按同样规则询问。
- macOS 默认不生成 CSV。本轮结束后询问如何处置扫描和体检 JSON 以及可选的文件清单。

## 输出契约与异常处理

脚本对 Agent 的输出约定（排障先看这里）：

| 场景 | 表现 | 处理 |
|------|------|------|
| Mac 目标目录扫描 | `coverage.method=du`，始终部分覆盖 | 记录扫描范围与读取失败，跳过 CSV 审计 |
| Windows 全盘扫描 | stdout 或 `--out` 的 JSON，`coverage.complete=true` | 进入 Step 1.5 |
| Windows 覆盖受限 | `coverage.partial` / `limited=true` + `caveats` | 摘要如实说明，建议提权重扫或换 Everything |
| 结果可疑 | `coverage.suspect=true`，文件数为 0 | 换数据源重扫，禁止据此出清理建议 |
| 已有扫描在跑 | stderr 提示 `state/scan.lock` 被占用，退出码 2 | 等前一个扫描结束，不要并行硬跑 |
| Everything 失败 | `fallback_reasons` 有记录，自动降级 WizTree / walk | 向用户说明原因，不得静默忽略 |
| 某盘全部数据源失败 | `drives_detail[].status=failed`，`partial=true` | 报告里标注该盘未扫描，不得当作 0 字节 |
| `rules.py` / `orphan.py` 缺 CSV | stderr 提示“CSV 不存在，跳过” | 检查路径；orphan 多盘必须全传 |
| `scan.py --reuse-csv` 拒绝 | CSV 不存在 / 为空 / 超过 `--max-csv-age` / 盘符不匹配 | 重新导出，或用 `--max-csv-age` 显式放宽后接受 `coverage.complete=false` |
| 复用清单 | `coverage.reused` 有值、`complete=false` | 摘要里说明「本轮为复用清单」，不得当作新扫描 |
| `environment.py` 某项失败 | 该项 `unknown` + `error`，其余照常 | 不影响扫描；执行状态可信度降级，摘要里说明 |
| `probe.py` 超时 / 异常 | `exec_status=unknown`，`error` 有原因 | 不要猜；按「无法确认」呈现，让用户在网页上试或人工确认 |
| `inspector.py` 截断 | `truncated=true` + `rows` / `warnings` | 说明只分析了前 N 行，别把部分结果当全量 |
| `audit.py plan` 选档 | `mode` + `reasons` | 按档执行；用户明确要求全量时 `--force full` |
| `audit.py` 档案损坏 | `signals.registry_corrupt=true` → 强制 `full` | 先备份再重建，别静默覆盖 |
| `verify.py` 未验证 | `unverified` 或 `failed` | 说明缺少基线或测量失败，不给出减少量 |
| `server.py` 403 | token / Host / 白名单 / 越界 / 高危路径 / 永久删除未启用 / 授权缺失、过期、已用、报告不匹配 | 不要绕过；高危路径只给人工建议；授权问题按提示在网页上重新授权 |
| `server.py` 400 | 未知 mode、paths 非法 | 修正 analysis JSON 后重启 |
| `server.py --status` | 显示上次服务的 pid / 端口 / 是否存活 | 进程已退出就重启服务，旧授权一起失效 |
| 回收站失败 | 200 + `ok=false` + 逐项 `error` | 文件保持原样，如实报告；绝不降级为 rm |

- `audit.jsonl` 每行一条 JSON；每个动作逐项记录，批量结束再追加一条 `action=batch` 汇总（`count` / `ok_count` / `failed` / `risk`）。追加写持跨进程锁，多标签并发不会写坏。
- 报告的“扫描可信度”区块直接来自 `coverage`；只有 `caveats` 为空且 `complete=true` 才可以在摘要里说“完整覆盖”。

## 依赖与运行前提

- 全部脚本是 **Python 3 标准库**，零第三方依赖（不用 pip install）。
- **Windows**：默认没装 Python，需先安装 Python 3；命令用 `python` 或 `py -3`（不是 `python3`）。**macOS** 上先确认 `python3` 可用，扫描使用 `du` 和 `diskutil`。
- 本 skill 是 **agent 驱动**：扫描出数据后由 agent 做分级分析，不是双击即用的独立 App。
- 自测：`python -m unittest discover -s tests -v`（按平台和权限跳过部分用例）。真实回收站用例默认跳过（避免污染用户回收站），只有设置 `SA_REAL_RECYCLE=1` 才执行；报告模板冒烟测试需要本机有 `node`，没有就跳过。
- 性能实测（合成清单，`python tests/bench.py --rows 100000,1000000,3000000`）：10 万行聚合 0.62 s、100 万行 5.21 s、300 万行 16.0 s；树构建 0.26 / 2.68 / 8.22 s；固定 552 个树节点时峰值约 0.1 MB，目录数量增加会提高内存占用。

## 平台状态

- **Windows**：本仓库维护者实测（Windows 11 + Python 3.11/3.12 + PowerShell 7）。`scan.py` 已实测 Everything、WizTree、walk 三种数据源与增量审计；`server.py` 报告渲染正常，回收站删除已实测普通文件、中文与空格文件名、空目录、非空目录、只读文件与批量逐项结果，用户取消、文件被占用、超长路径、网络盘未覆盖。0.4.0 的 `environment.py` / `probe.py` / `verify.py` / `audit.py` / `growth.py` 已在本机跑通，Restart Manager 与待重启判定**只在 Windows 11 单机验证过**，不同版本行为可能差异。
- **macOS** 已做[实机只读扫描与 WebKit 验证](references/macos-review.md)。Finder 已实测临时文件移入与恢复，首次授权弹窗待验。`--roots` 可导出已读文件清单。Windows Restart Manager、系统更新和待重启检测不适用，缺乏证据时状态为 `unknown`。
- **Linux**：不支持，`scan.py` 显式返回 `unsupported_platform`。
- 详细踩坑见 [lessons-learned-windows.md](references/lessons-learned-windows.md)，历史案例见 [win11-case-study-20260603.md](references/win11-case-study-20260603.md)、[win11-cleanup-case-20260618.md](references/win11-cleanup-case-20260618.md)、[win11-optimization-case-20260715.md](references/win11-optimization-case-20260715.md)。



