<h1 align="center">storage-analyzer</h1>

<p align="center">
  <b>简体中文</b> | <a href="./README_EN.md">English</a>
  <br><br>
  <a href="https://github.com/ChenChen913/storage-analyzer/actions/workflows/tests.yml"><img src="https://github.com/ChenChen913/storage-analyzer/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>

Windows / macOS 存储分析工具和 AI Agent Skill。扫描只读，默认生成离线报告。需要处置时单独启动本地服务，永久删除默认关闭。

[性能基准](docs_bench.md) · [验证记录](references/validation.md) · [改进规格](SPEC.md) · Python 标准库

## Windows 全盘排查

在仓库根目录运行。报告只读，独立清单随本次命令结束自动回收，最终网页保存在本地。

```powershell
python storage_analyzer.py analyze --live --detail deep --local-evidence --check-status --reconcile --progress --ephemeral
```

- 在用户要求启动本机 Everything 时加 `--start-everything`。已在运行的实例直接复用。连接失败会记录原因，按顺序尝试 WizTree 和目录遍历。索引计数只能校验导出，无法证明没有排除项。
- `--local-evidence` 使用安装登记和限定元数据匹配自定义路径。`--check-status` 只读抽查占用。分级目录彼此不重叠，绿灯没有自动删除权限。黄灯显示待核实的目录总量。
- `--reconcile` 额外直读各盘目录，可能耗时数分钟。网页分开列出卷用量、清单逻辑量和直读量。权限、硬链接、压缩、时间差和文件系统元数据都会影响这些数字。
- C 盘紧张时可加 `--scratch-dir D:\Temp`，目标须已存在。若需保留 CSV 或使用 `--with-json`，省略 `--ephemeral`。进度和预计剩余时间按阶段打印到标准错误流。
- 历史默认关闭。要观测变化，首轮加 `--history-mode record`，下次在同样的扫描选项上加 `--incremental --history-mode read`，或将 `read` 换成 `record` 继续积累。本轮始终重新计量。只有本机、卷、来源、筛选和策略都一致，才跳过大小未变的非绿灯项的占用探测。网页列出最近 30 天内可比较的余量变化。

## 两分钟体验

在仓库根目录运行下面两条命令。输入是虚构的 X 盘清单，不会扫描你的硬盘，也不会连接模型。

```sh
python storage_analyzer.py analyze --scan examples/round1.json --out-dir state/demo1
python storage_analyzer.py analyze --scan examples/round2.json --previous state/demo1/report.html --registry examples/registry.json --out-dir state/demo2
```

打开 `state/demo2/report.html`，搜索 `Cache` 可看到两项。样例是没有本机来源记录的历史导出，报告展示当前占用，并解释为何不能求差或套用保留决定。[可信配对测试](tests/test_workflow.py) 在临时目录注入来源映射，验证 Code Cache 增长 712 MiB。重复运行请换用新的输出目录。

### 深度分析与本机观察

```sh
python storage_analyzer.py analyze --scan examples/deep.json --detail deep --focus-volume C --target-free-gib 40 --plan-migration --destination D
python storage_analyzer.py analyze --drives C --detail deep --target-free-gib 40 --focus-volume C --plan-migration --destination D
```

第一条命令仅分析合成样例。打开报告后可检查 22 GiB 的缺口、豆包的 8 GiB 构成与模型的 24 GiB 逻辑搬运量。第二条命令适用于有 D 盘的 Windows。目标是让 C 盘可用空间达到 40 GiB。省略 `--destination` 时会列出可比较的目标。存储池、峰值、写入权限或产品支持未知时，报告列出待核条件。规划不会移动文件，也不会改变清理账本。

- 默认 `--detail standard`。深度模式按应用、配置档和用途展示已读文件，分别说明会话、回滚备份、数据库和缓存。只有明确开启本机深度采集的 `--local-evidence` 才额外核对有限的白名单元数据。不会读取聊天、代码和备份正文。
- 历史默认 `off`。连续观察时在每轮本机新扫描上选择 `--history-mode record`，只读比较选 `read`。传入 `--previous` 或 `--registry` 默认进入只读模式。两份原始报告也要能核对本机来源映射。分享副本和摘要不能建立基线。
- `python storage_analyzer.py history` 查看观测库大小，`history --clear` 清除当前状态目录的观测及关联映射，保留报告、原档案与审计日志。详见[数据契约](references/report-data-contract.md)和[本轮验证记录](references/next-validation.md)。


### 第四版交互报告

命令行、独立生成器和本地服务默认使用第四版。点击磁盘切换范围，点击绿灯、黄灯、红灯分区筛选目录，展开明细查看判断依据和执行状态。导入 CSV 时同步汇总文件类型、大文件和应用占用。自动生成的草稿全部先列入黄灯，供人工复核。

要体验下图的双盘报告，运行 `python storage_analyzer.py report --analysis examples/reviewed.json --out-dir state/reviewed`，打开 `state/reviewed/report.html`。这份独立样例使用虚构数据，未配置清理目标。

![第四版双盘容量、增长排行和三色分区](assets/report-v4-preview.png)

- 生成命令加 `--template classic` 即可切回[原版布局](assets/report-preview.png)。两个版本共用同一份空间账本。
- 运行 `python scripts/server.py examples/reviewed.json --read-only`，根路径和 `/v4` 打开第四版。右上角的「文件操作」通往经典版 `/classic`，权限仍由本地服务控制。
- 普通 HTML 导出保留整份报告，CSV 导出保留当前筛选结果。分享时选「导出脱敏副本」生成 `storage-shared.html`。副本会隐藏名称、路径、设备、备注、历史和命令，仍保留大小、数量、分级和状态。请检查这些数字能否公开。
- 换电脑打开报告仍显示扫描时记录的设备。只有 CSV 来自当前电脑时，才给 `analyze --csv` 加 `--local-device` 读取本机设备及卷的当前信息。

| 平台 | 原生扫描 | 离线报告 |
|---|---|---|
| Windows | `analyze --drives C,D` 指定盘符，`--live` 使用默认扫描范围 | 支持 |
| macOS | `analyze --live` 查看常用位置，`analyze --roots` 逐文件统计指定目录或挂载卷 | 支持 |
| Linux | 不支持 | 支持导入已有清单 |

统一入口 `python storage_analyzer.py analyze` 还可接 `--csv 清单.csv` 或 `--scan 扫描.json`。只有 CSV 时按覆盖未知处理。草稿基于目录规则和最大的 30 个其他叶目录，全部先标黄灯，无操作授权。两个子命令均支持 `--probe`、`--previous` 和 `--registry`。

默认只生成一份可离线使用的 `report.html`，保存在 `state/reports/` 下的独立子目录。可用 `--out-dir` 指定新位置。第四版网页可以直接导入上一份第四版 HTML，`--previous` 和 `report --analysis` 也支持同一文件。需要编辑或留存来源时加 `--with-json` 另存 `analysis.json` 和 `manifest.json`。原始扫描 CSV 和审计状态仍用于复核。报告可能含个人路径，请勿直接公开。

## 目录

- [为什么做这个项目](#为什么做这个项目)
- [快速开始](#快速开始)
- [用法](#用法)
- [配置](#配置)
- [项目结构](#项目结构)
- [开发](#开发)
- [常见问题](#常见问题)
- [已知限制](#已知限制)
- [如何贡献](#如何贡献)
- [许可证](#许可证)

## 为什么做这个项目

已经有很多工具能回答「哪个目录最大」。这个 Skill 想回答的是下一个问题：**这些占地方的东西，哪些能删、怎么删、删了会怎样。**

它是给 Agent 用的，不是又一个 GUI 分析器。整个流程写在 `SKILL.md` 里，Agent 读完之后自己决定怎么扫、怎么分级、怎么处置；22 个 Python 脚本是它调用的工具，不需要你手动敲。

作者做这件事的直接动机：想要一个能被 Agent 直接调用、跨轮记住结论的清理工具。

**可选的 Windows 全盘增量审计。** 获准记录且本机来源匹配时，第 1 轮把每个 ≥20MB 目录的定性写进 `state/registry.json`，第 2 轮从 `registry.py diff` 的增量清单开始，而不是每次从零重看一遍。没有这一层，同一条路径会在每一轮被当成「新发现」重复分析。

0.4.0 起还多了一层「可信」：每个数字都带时间、来源、范围与可信度；「该不该清」和「现在能不能清」分成两个维度；复扫后分开展示路径减少量和卷可用空间变化。工具不该把一个估算值说得像实测值。

## 快速开始

前置要求：

- Python 3，仅用标准库，无需 `pip install`
- Windows 和 macOS 支持本机扫描。macOS 已做[实机验证](references/macos-review.md)，已验证 Finder 移入及恢复临时文件。首次授权弹窗仍待验证。Linux 支持离线分析
- 可选：Everything 的 `es.exe` 或 WizTree 的 `WizTree64.exe`，装了扫描会快很多

仓库不含安装脚本。把整个目录放进宿主 Agent 的 skills 路径即可，本机实测位置是 `~/.agents/skills/storage-analyzer`。

### macOS 只读分析

在仓库根目录运行。命令结束时会打印本地报告路径。

```sh
python3 storage_analyzer.py analyze --live
```

要看下载目录中的单个大文件、文件类型和两轮增减，可用以下命令。两轮之间可隔一段时间，保留同一个 `run_dir`。第二轮打开 `$run_dir/second/report.html`。

```sh
run_dir=$(mktemp -d)
python3 storage_analyzer.py analyze --roots ~/Downloads --history-mode record --inventory-out "$run_dir/files.csv" --out-dir "$run_dir/first"
python3 storage_analyzer.py analyze --roots ~/Downloads --previous "$run_dir/first/report.html" --out-dir "$run_dir/second"
```

`--roots` 可同时指定多个互不包含的目录，例如 `--roots ~/Downloads "/Volumes/备份盘/项目"`。默认每个目录显示最大的 40 个直接子项。用 `--top 80 --min-mb 10` 调整明细，文件汇总仍统计所有已读普通文件。只需报告时可省略 `--inventory-out`。CSV 含完整路径，请使用扫描范围之外的新文件名。

`--live` 摘要按分配空间筛选，`--roots` 按每个路径的逻辑字节数统计。两种口径均标记部分覆盖。只有两轮指定范围、目录身份和门槛一致且读取成功时，才对比两轮都列出的同类项目。详见 [Mac 扫描指南](references/macos.md)。

若需要保存原始分组摘要，可用下列命令完成同一轮分析。每次运行使用新目录。

```sh
run_dir=$(mktemp -d)
python3 scripts/scan.py --out "$run_dir/scan.json"
python3 storage_analyzer.py analyze --scan "$run_dir/scan.json" --out-dir "$run_dir/report"
```

Mac 扫描只覆盖指定位置，按大小和数量筛选。报告中的候选总量包含需复核的项目，实际释放量要在操作后复扫。真实报告含私人路径，分享前请检查。

### Windows 全盘分析

使用新的输出目录。以下可选流程要求允许记录状态、所有固定盘完整采集且本机来源匹配。清单须全部传入。审查和报告完成后，才用相同的 `--scan`、`--csv` 输入运行 `registry.py baseline` 和 `audit.py commit`。指定盘或部分结果跳过全盘档案。

```sh
# 0. 环境体检（只读，几十秒）：系统版本、权限、更新/待重启、磁盘压力
python scripts/environment.py --drives C,D --out "%TEMP%\storage_env.json"

# 1. 全盘扫描，产出 JSON 与每盘一份 CSV
python storage_analyzer.py analyze --live --detail deep --history-mode record --with-json --out-dir "%TEMP%\sa-round"

# 2. 决定审计强度，再跑增量审计（多盘要把 CSV 全传）
python scripts/audit.py plan --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --scan "%TEMP%\sa-round\analysis.json"
python scripts/rules.py  --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --out "%TEMP%\rules_hits.json"
python scripts/orphan.py --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --min-mb 50 --out "%TEMP%\orphans.json"
python scripts/apps.py   build --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"
python scripts/registry.py diff --scan "%TEMP%\sa-round\analysis.json" --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"

# 3. 探测候选，复核临时分析 JSON，生成独立网页
python scripts/probe.py --paths "<候选目录>" --env "%TEMP%\storage_env.json" --out "%TEMP%\probe.json"
python scripts/build_report.py "%TEMP%\sa-round\analysis.json" report.html --env "%TEMP%\storage_env.json" --probe "%TEMP%\probe.json"
```

第 3 步可以通过 `--with-json` 在临时目录准备草稿，复核后作为 `storage_analysis.json` 传入。结构见 `scripts/build_report.py` 顶部注释与 [references/report-data-contract.md](references/report-data-contract.md)。

## 用法

```mermaid
flowchart LR
    A[environment.py<br/>环境体检] --> B[scan.py<br/>全盘扫描]
    B --> C[scan_C.csv / scan_D.csv<br/>路径,大小]
    C --> D[audit.py 选档<br/>rules / orphan / apps / registry]
    D --> E[probe.py<br/>执行状态探测]
    E --> F[analysis JSON]
    F --> G[server.py<br/>本地报告服务]
    G --> H[网页内移回收站/授权删除]
    H --> I[verify.py<br/>复扫路径与卷变化]
```

**数据源自动降级**：Everything → WizTree → `os.scandir` 全盘遍历。三者导出的都是同一份「路径,大小」CSV，后续聚合完全一致。`--source` 可以强制指定其中一个。

**扫描可信度**写在输出的 `coverage` 字段里：`complete` / `partial` / `limited` / `suspect`，复用旧清单时还会标 `reused`。`suspect=true` 表示文件数为 0 但磁盘已用，这种结果不能用来做清理决策。

**三灯分级**（清理性质）：

| 灯 | 含义 | 网页上能做什么 |
|---|---|---|
| 🟢 可自动清理 | 纯缓存、临时文件、安装包残留，可再生 | 移到回收站（`--allow-rm` + 逐路径授权后可永久删除） |
| 🟡 需人工判断 | 含用户数据或有判断成本 | 移到回收站 / 打开目录 |
| 🔴 谨慎清理 | 想动但不建议手删，应走正规卸载 | 打开目录 |

**执行状态**（独立的第二个维度，由 `probe.py` 实测）：`likely_available` / `in_use` / `permission_blocked` / `pending_restart` / `user_keep` / `unknown`。一个绿灯项也可能因为文件被占用而暂时动不了，报告会把原因写在卡片上，而不是假装能删。

报告服务启动后的实际输出（数字随扫描结果变化）：

```text
$ python scripts/server.py "%TEMP%\storage_analysis.json" --scan "%TEMP%\storage_scan.json"
报告服务已启动：http://127.0.0.1:30228/
交互报告 http://127.0.0.1:30228/v4 | 经典版文件操作 http://127.0.0.1:30228/classic
权限级别：L1 移回收站（默认）。
永久删除：关闭（默认）。需要时加 --allow-rm 启动并在网页逐路径授权。
L3 永不删除：系统目录、用户文档/下载/桌面、应用数据库、登录态、凭据与源码仓库。
允许的根目录：<user profile> | C:\Program Files | C:\Program Files (x86)
用完按 Ctrl+C 停止服务（服务关掉后按钮与授权立即失效）
```

服务绑定 `127.0.0.1`，端口随机，每次启动生成随机 token。关掉服务，网页上的按钮与全部授权立即失效；`--status` 可查上一次会话是否还活着。

## 配置

环境变量：

| 名称 | 必填 | 默认值 | 说明 |
|---|---|---|---|
| `STORAGE_ANALYZER_STATE` | 否 | `<repo>/state` | 覆盖状态目录（`registry.json`、`audit.jsonl` 存放处） |
| `STORAGE_ANALYZER_WIZTREE` | 否 | 自动探测 | 指定 WizTree 可执行文件路径，便携版用 |
| `TEMP` / `TMP` | 否 | 系统临时目录 | 扫描中间 CSV 的落盘位置 |

`scan.py` 主要参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--drives` | 全部固定盘 | 逗号分隔，如 `C,D` |
| `--source` | `auto` | `auto` / `everything` / `wiztree` / `walk` |
| `--wiztree-admin` | 关 | 走提权路径导出，覆盖受保护目录 |
| `--reuse-csv` | 关 | 复用已有 CSV，跳过导出阶段（会校验身份与年龄） |
| `--max-csv-age` | `24` | 复用清单的最大年龄（小时），超时拒绝 |
| `--min-dir` | `10` | 目录聚合的最小 MB 阈值 |
| `--top` | `80` | 各组输出条目数上限 |
| `--out` | 空 | 写 JSON 到文件；不填则输出到 stdout |

`server.py` 主要参数：

| 参数 | 默认值 | 说明 |
|---|---|---|
| `--allow-rm` | **关** | 开放 L2 永久删除；仍需网页逐路径输入确认短语授权 |
| `--no-allow-rm` | — | 显式关闭永久删除（默认即关闭，保留兼容） |
| `--read-only` | 关 | L0 只读，只保留「打开目录」 |
| `--grant-ttl` | `600` | 永久删除授权有效期（秒） |
| `--allow-root PATH` | 仅 `%USERPROFILE%` 与两个 `Program Files` | 额外放行的根目录，可重复 |
| `--port` | `0` | 监听端口，0 表示随机 |
| `--no-browser` | 关 | 启动后不自动打开浏览器 |
| `--status` | — | 只打印上一次服务会话状态（pid / 端口 / 是否存活）后退出 |
| `--template` | `v4` | 选择第四版 `v4` 或经典版 `classic` 作为首页 |
| `--inspection` | 空 | 本轮 `inspector.py all` 的 JSON 输出 |
| `--scan` / `--env` / `--probe` | 空 | 本轮扫描 / 体检 / 探测 JSON，用于报告的时间基准与执行状态 |

其他脚本：

| 脚本 | 主要参数 |
|---|---|
| `environment.py` | `--drives`、`--candidates`、`--timeout`、`--out` |
| `probe.py` | `--paths`、`--env`、`--max-files`、`--max-depth`、`--no-write-probe`、`--out` |
| `inspector.py` | `types` / `big` / `apps` / `userdata` / `caches` / `tree` / `risk` / `denied` / `all`；`--csv`、`--path`、`--depth`、`--min-mb`、`--timeout`、`--out` |
| `audit.py` | `plan` / `commit`；`--mode`、`--csv`、`--scan`、`--force`、`--out` |
| `growth.py` | `--csv`、`--days`、`--min-mb`、`--registry`、`--audit-log`、`--out` |
| `verify.py` | `snapshot` / `compare`；`--paths`、`--drive`、`--before`、`--scan-id`、`--scope-key`、`--audit-log`、`--out` |
| `act.py` | `--report`、`--mode trash|open`、`--paths`、`--allow-root`、`--yes`（不提供 rm） |

`--out` 建议始终使用。PowerShell 的 `>` 会写出带 BOM 的 UTF-8，后续 `json.load` 会直接报错。

## 运行期行为

- **服务生命周期**：启动写 `state/server.json`（pid / 端口 / session / 报告 / 参数）。Ctrl+C 或关窗口后按钮与授权立即失效；异常退出留下的记录可用 `--status` 查看，重启会分配新端口与新 token。
- **授权不持久**：L2 的 grant 只存在进程内存，绑定报告指纹 + 精确路径 + TTL（默认 600 秒）+ 单次使用。换报告、重启服务、超时都要重新授权。检查与占用在同一把锁内完成（`claim()`），并发请求下同一路径只有一个能通过。
- **旧报告与新扫描不混用**：报告指纹变了，旧页面与旧授权一律 403；要用新扫描就重新生成报告并重启服务。
- **临时 CSV 保留**：`scan_<盘符>.csv` 在扫描后到报告交付前不能删（增量审计与复扫要用）。默认 24 小时内可被 `--reuse-csv` 复用；本轮彻底结束、用户确认不再复扫后再清理，只删自己命名的 `scan_*.csv` / `scan_*.csv.wiz`。
- **多个报告并存**：建议一次只让一个服务实例处理一份报告，避免「旧页面点删除、删的是新报告路径」。需要对比时先停旧服务再启新的。
- **跨终端**：Windows 用 `python` 或 `py -3`，macOS 用 `python3`；命令里的 `%TEMP%` 在 bash 下换成 `$TMPDIR` 或 `/tmp`。

## 项目结构

```text
storage-analyzer/
├── SKILL.md              # Skill 入口：流程、规则、渐进式披露索引
├── scripts/
│   ├── scan.py           # 全盘扫描，数据源降级，产出 JSON + CSV
│   ├── environment.py    # 扫描前环境体检（只读）
│   ├── probe.py          # 执行状态探测（占用/权限/待重启）
│   ├── rules.py          # 规则引擎：成组命中清理候选
│   ├── orphan.py         # 卸载残留：数据目录在、应用本体不在
│   ├── apps.py           # 应用登记表与「未审查清单」
│   ├── registry.py       # 跨轮档案：baseline / diff / mark / stats + 大小样本
│   ├── audit.py          # 自适应审计：light / standard / full
│   ├── growth.py         # 增长监测与主动建议
│   ├── inspector.py      # 深度分析：类型/大文件/应用/用户数据/缓存
│   ├── drilldown.py      # 单目录下钻（Live / Inventory 双模式）
│   ├── inventory.py      # CSV 解析、目录树、文件类型与应用画像
│   ├── contracts.py      # 数据契约与互斥空间账本
│   ├── device_info.py
│   ├── report_model.py   # 报告归一化：双维度 + 账本 + 时间基准
│   ├── build_report.py   # 把 analysis JSON 注入模板，生成静态报告
│   ├── server.py         # 本地报告服务 + 四级权限删除 API
│   ├── act.py            # 命令行执行入口（只提供 trash / open）
│   ├── safety.py         # 统一安全层：路径校验、L3 保护、快照、授权
│   ├── verify.py         # 清理前后测量与验证
│   ├── history.py        # 报告里的「新发现 / 删后复发」标注
│   ├── statefile.py      # 状态文件原子写与跨进程锁
│   └── report_util.py    # 模板注入前的转义
├── references/           # 20 篇按场景拆分的参考文档
├── assets/
│   ├── report_v4.html
│   └── report_template.html
├── tests/                # 单元测试 + 渲染冒烟 + 基准脚本
└── state/                # 运行时状态，已在 .gitignore 中忽略
```

## 开发

```sh
# 语法检查（CI 里跑的那条）
python -m py_compile scripts/*.py

# 单元测试：按平台和权限跳过部分用例（真实回收站 / 符号链接权限 / node 缺失）
python -m unittest discover -s tests -v

# 性能基准（可选，会临时生成最大 225 MB 的合成清单）
python tests/bench.py --rows 100000,1000000,3000000
```

CI 在 `.github/workflows/tests.yml`：Ubuntu + Windows + macOS 矩阵，Python 3.11，只跑上面两条命令。

真实回收站用例要设 `SA_REAL_RECYCLE=1` 才会执行，跑完会在你的回收站里留下测试项；报告模板渲染冒烟需要本机有 `node`，没有就跳过。

**性能实测**（合成清单，Windows 11 / Python 3.12，详见 [docs_bench.md](docs_bench.md)）：

| 清单行数 | 读取 | 目录树构建 | 多维聚合 | 树峰值内存 |
|---|---|---|---|---|
| 100,000 | 0.04 s | 0.26 s | 0.62 s | ~0.1 MB |
| 1,000,000 | 0.45 s | 2.68 s | 5.21 s | ~0.1 MB |
| 3,000,000 | 1.25 s | 8.22 s | 16.01 s | ~0.1 MB |

该表使用固定的 552 个树节点。清单按行读取，目录树内存随目录数量和路径结构变化。更多分布见[新版基准](docs_bench.md)。

## 常见问题

**扫出来的文件数是 0，但磁盘明明装满了？**
`scan.py` 会比对「文件数为 0」与「磁盘已用」，矛盾时标 `coverage.suspect=true`、`partial=true`。常见原因是数据源工具没启动或权限不足，按 `fallback_reasons` 排查后重扫，不要基于这种结果做清理决策。

**没装 Everything 也没装 WizTree 会怎样？**
自动回退到 `os.scandir` 全盘遍历。能用，但百万文件级别要几十分钟。装了任一索引工具，单盘通常十几秒。

**报告页上某些项没有「移到回收站」按钮？**
离线报告只读。在本地服务中先点「文件操作」。如果经典版也没有按钮，可能是该项没有 `trash_paths`，或者路径不在允许根目录内（跨盘要 `--allow-root "D:\"`）。执行状态是 `in_use` / `permission_blocked` / `pending_restart` 时按钮仍在，但卡片会显示占用进程或原因；点了失败会逐项报错，不会降级为更危险的操作。

**点了「永久删除」提示 403 授权失败？**
0.4.0 起永久删除默认关闭。要么启动时没加 `--allow-rm`，要么确认短语输错、授权过期（默认 600 秒）、报告改过（指纹变了），或者服务重启过（授权是内存态）。重新在网页上授权即可，不要绕过。

**上次的报告还能点删除吗？**
不能。服务重启或报告更新后，旧页面上的按钮和授权全部失效；重新启动服务、用新地址打开即可。用 `--status` 可以看上次服务是否还活着。

**`--reuse-csv` 报「清单过旧」？**
默认只复用 24 小时内的清单（`--max-csv-age`）。确实要复用旧清单就显式放宽，但报告会标 `reused`、`complete=false`，不能再说「完整覆盖」。

**用 PowerShell 生成 JSON 后读取报 `Unexpected UTF-8 BOM`？**
`>` 会写带 BOM 的 UTF-8。改用各脚本的 `--out` 参数，它们直接写无 BOM 的 UTF-8。

## 已知限制

- **Linux 不支持**：`scan.py` 遇到 Linux 直接返回 `unsupported_platform`。
- **macOS** 的默认摘要不能直接推算增减。对比时使用 `--roots` 和上一轮原始报告。Windows 的 Restart Manager、系统更新和待重启检测在 Mac 上不可用，缺少证据时状态为 `unknown`。详见[实机评审与改进计划](references/macos-review.md)。
- **非管理员权限有盲区**：WizTree 普通权限读不到 `WindowsApps` 等受保护目录，此时 `coverage.limited=true`；卷影副本 `System Volume Information` 始终读不到，总量会有差额。
- **L3 保护会让一部分真实垃圾也删不掉**：Downloads 里的安装包、桌面临时文件、`Documents` 下的大目录，即使报告列出来也只能人工处理。这是刻意的取舍——宁可少删，不可误删。
- **执行状态探测有采样上限**：大目录只抽样前 200 个文件、2 层深度，深处被占用的文件可能漏判；`likely_available` 只表示「现在可以试」。
- **如何读复扫结果**　`verify.py compare` 只对独立根目录累加正差。原路径逻辑大小减少、原路径磁盘占用估算减少、所测卷可用空间净变化分开显示。移入回收站后卷可用空间可能不变。缺少基线、读取失败、实测 0 B 分别显示不同状态。
- **不提供「一键全自动清盘」**：每一步清理都需要明确的路径清单与（L2 时）逐路径授权。

## 如何贡献

问题与建议提到 [Issues](https://github.com/ChenChen913/storage-analyzer/issues)，欢迎 PR。

如果是新增清理规则，请把规则加进 `scripts/rules.py` 的 `RULES`，并补一条测试——规则引擎是成套清理的兜底，手工按文件名挑文件会漏。

## 许可证

[MIT](LICENSE) © 2026 数字生命卡兹克

本仓库改造自 [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills) 的 `storage-analyzer`，仅发布并改造这一个 skill，归属与改造范围见 [NOTICE](NOTICE)。
