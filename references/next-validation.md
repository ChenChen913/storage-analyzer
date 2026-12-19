# 深度分析、历史和迁移规划验证记录

2026-12-19 在 `9411d9b` 基础上的本地工作区验证。输入来自临时目录、构造清单和公开样例。状态库与本机来源映射分别指向独立临时位置。没有扫描个人目录，没有执行真实回收站、Finder、安装更新或迁移操作。

## 回归结果

| 环境 | 发现 | 通过 | 跳过 | 失败 |
|---|---:|---:|---:|---:|
| Windows 11，Python 3.13.3，Node 24.18.1 | 280 | 268 | 12 | 0 |
| Ubuntu，WSL，Python 3.14.4 | 280 | 255 | 25 | 0 |

- Windows 跳过 POSIX 进程及路径测试、带引号和换行的文件名、缺少创建权限的符号链接、macOS 原生 CLI 和块分配、原生 `du`、真实 Finder 和回收站。
- Ubuntu 跳过 Windows 原生接口与路径、登记全固定盘档案、回收站、macOS 专属行为、大小写别名，以及需要 Node 的 DOM 测试。Node 模板回归在 Windows 执行。
- [浏览器冒烟](../tests/browser_smoke.py) 在离线无界面 Edge 得到 `BROWSER_OK`。覆盖 360、390、768、1366 和 683 像素窗口，1366 像素下另测 CSS 200% 缩放。列表规模为 0、1、2、5、20、200、2,000 项。检查横向溢出、键盘弹层和焦点恢复、应用筛选、切盘、组合试算、复扫、旧版本线索、异常诊断降级及分享。分享副本在同页切换和重新打开后检查 DOM、重新序列化的 HTML、CSV 和复制按钮。
- `git diff --check` 和 `ruff check --no-cache --select F,E9 scripts storage_analyzer.py tests` 通过。另用 Python 3.13 的 AST 解析器检查 Python 3.9 语法兼容性。没有运行原生 Python 3.9 解释器。

## 验收对照

| 项目 | 已核对行为 | 主要用例 |
|---|---|---|
| F01、F02、G01、G02 | 缺来源、换设备或卷、逐卷来源互换时禁比。临时映射的两轮差值为 +712、+212、+128、0 MiB。文件变目录不求差，匹配档案的 `keep` 只作保留提示，旧档案不套用。F02 的 CLI 用例在修复前复现异常 | [工作流](../tests/test_workflow.py)、[来源](../tests/test_scope.py) |
| F03、F04、G03–G05 | 父子同增 200 MiB 只计一次，再减 80 MiB 得净增 120 MiB。成功事件前 500 MiB、复扫 20 MiB、后续 220 MiB，原路径减少 480 MiB，复扫后增加 200 MiB。新操作、缺锚点、跨卷及时间错位均不能沿用旧结论。短于 12 小时无日均 | [时间与事件](../tests/test_scope.py)、[旧档案](../tests/test_audit_growth.py)、[复扫](../tests/test_verify.py) |
| G06、G07 | 部分覆盖、根变化、重放、冲突、锁占用、事务中断和损坏。用临时 CSV 和替身核对全固定盘记录，换卷或换清单时拒绝建档。截断后缺少当前样本时等待复查 | [来源与存储](../tests/test_scope.py)、[指定根](../tests/test_macos.py) |
| F05、F07、A01–A05 | 100 个 8 MiB 档案共 800 MiB。数据库保护优先于缓存名，真零、负长度和溢出长度分别计量。检查重复与冲突、离线路径、硬链接、拒读和排行截断 | [用途](../tests/test_usage.py)、[Mac](../tests/test_macos.py)、[浏览器](../tests/browser_smoke.py) |
| V01–V05 | 版本号排序独立于使用证据。11 个档案任一仍在用、拒读或有回退要求均阻止废弃建议。分开安装目录、下载包与更新包。读取旧 `removable` 仅展示待核对版本 | [版本](../tests/test_versions.py)、[浏览器](../tests/browser_smoke.py) |
| F06、I01–I04 | 会话、两代回滚副本、运行时、同名普通项目与未知时间。读文件替身检查私有材料无正文读取。两个模型共享 6 GiB，独占 2 和 3 GiB，共 11 GiB，缺清单时撤销独占估计 | [工具适配](../tests/test_ai_profiles.py)、[用途](../tests/test_usage.py) |
| M01–M04 | 同卷、共享池、未知身份、只读目标、源卷上的映像、精确到字节的容量边界与互斥。预算 35 GiB，峰值 28 和 12 GiB 共缺 5 GiB，挂载点不同但共用池也拦截。源卷 18 GiB 无法暂存 25 GiB。替身验证纯规划没有文件或进程操作，勾选不改账本 | [规划](../tests/test_migration.py)、[浏览器](../tests/browser_smoke.py) |
| 报告与授权 | 默认只有 `report.html`，V4 重渲染、经典模板、脱敏白名单、补充数据与执行允许列表隔离 | [工作流](../tests/test_workflow.py)、[模板](../tests/test_report.py)、[DOM](../tests/render_smoke.cjs)、[安全边界](../tests/test_safety.py) |

## 样例手算

[深度样例](../examples/deep.json) 有 12 条[构造记录](../examples/deep.csv)，逻辑长度合计 36,572,233,728 B，约 34.06 GiB。其中未归属 256 MiB。C 盘共 200 GiB，可用 18 GiB，目标 40 GiB，缺口 22 GiB。

- 豆包共 8 GiB，缓存待复核 1 GiB，数据库保留 6 GiB，另有 1 GiB 用途未知。即使缓存都能回收，仍不足以补足缺口。
- Ollama 模型 24 GiB 只作逻辑搬运量。D 盘总量 200 GiB，可用 45 GiB，预留 10 GiB，预算 35 GiB。离线样例缺少身份、写入和复制峰值证明，试算不会改变缺口或清理账本。
- WorkBuddy 两代回滚副本合计 1.5 GiB。VS Code 三个版本合计 273 MiB，第 11 个档案仍引用 2.6.9。Codex 与 Claude 会话合计 45 MiB。
- 另用浏览器夹具验证一款应用在 C 盘 8 GiB、D 盘 5 GiB，全局 13 GiB。模拟复扫时原路径减少 1 GiB，卷可用量从 18 增至 18.25 GiB，净增 256 MiB，缺口仍有 21.75 GiB。

## 性能

同机、同一 Python 解释器，合成种子 7。10 万行、深度 1 的基线与工作区交替各跑 5 次，表内为中位数。基线与标准列计 `inspector.cmd_all`，深度列计流式 `summarize`、用途归并和明细裁剪。深度列不含独立命令的逐行超时检查，微小差异不代表加速。

| 叶目录数 | `9411d9b` 聚合 | 当前标准聚合 | 当前深度聚合 |
|---:|---:|---:|---:|
| 100 | 0.55 s | 0.54 s | 0.53 s |
| 50,000 | 1.08 s | 0.87 s | 1.20 s |

[合成压力测试](../tests/bench.py) 使用 50,000 个叶目录、深度 8，每组一次，核对行数。100 万行标准聚合 7.66 s、深度聚合 8.41 s，300 万行分别为 30.23 s、24.64 s。两组目录树阶段 Python 分配峰值均为 12.916 MiB。上述聚合时间不含 CLI 临时索引、报告生成或本机取证。

另测 `analyze --csv` 完整子进程，每组各一次，包含去重索引和单文件输出。用 psutil 读取 Windows 峰值工作集，约每 20 ms 采样隔离临时目录中文件长度之和。临时峰值是采样估计。离线 Edge 三次打开报告，以目录表格与渲染函数均可用时的 `performance.now()` 中位数近似首屏就绪时间。此组测量早于最后的界面文案和兼容性调整。

| 行数 / 叶目录 / 深度 | 模式 | 耗时 | 进程峰值 | 临时峰值 | HTML | 首屏就绪 |
|---|---|---:|---:|---:|---:|---:|
| 10 万 / 100 / 1 | 标准 | 1.08 s | 27.9 MiB | 9.6 MiB | 278.2 KiB | 52 ms |
| 同上 | 深度 | 1.18 s | 28.1 MiB | 10.0 MiB | 289.9 KiB | 116 ms |
| 10 万 / 50,000 / 1 | 标准 | 2.14 s | 55.9 MiB | 9.9 MiB | 278.3 KiB | 39 ms |
| 同上 | 深度 | 2.56 s | 88.1 MiB | 10.1 MiB | 290.1 KiB | 45 ms |
| 100 万 / 50,000 / 8 | 标准 | 18.81 s | 134.5 MiB | 206.4 MiB | 281.8 KiB | 43 ms |
| 同上 | 深度 | 23.69 s | 200.8 MiB | 206.5 MiB | 300.8 KiB | 45 ms |

这些合成清单中，深度版 HTML 最多多出约 19 KiB。真实目录分布、配置档数量、冷启动和本机元数据检查会改变结果。2 MiB 为代表目录明细的裁剪触发值，裁剪后仍完整保留应用分项和合计，整个诊断对象没有强制字节上限。

## 复跑

在项目根目录的 PowerShell 运行。浏览器检查另需 Playwright 和已安装的 Edge。常规 Python 回归无需这两项依赖。

```powershell
$env:SA_REAL_RECYCLE = '0'
$env:SA_REAL_FINDER = '0'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:STORAGE_ANALYZER_STATE = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
$env:STORAGE_ANALYZER_ORIGINS = Join-Path ([System.IO.Path]::GetTempPath()) ([guid]::NewGuid().ToString('N'))
python -B -m unittest discover -s tests -v
python -B tests/browser_smoke.py
python -B tests/bench.py --rows 100000 --dirs 100 --repeat 5 --seed 7 --deep
python -B tests/bench.py --rows 100000 --dirs 50000 --repeat 5 --seed 7 --deep
python -B tests/bench.py --rows 1000000,3000000 --dirs 50000 --depth 8 --seed 7 --deep
python -B storage_analyzer.py analyze --scan examples/deep.json --detail deep --focus-volume C --target-free-gib 40 --plan-migration --destination D
```

## 仍待验证与回退

- [GitHub Actions 三平台结果](https://github.com/ChenChen913/storage-analyzer/actions/workflows/tests.yml)按提交独立记录。首次运行发现 macOS 测试临时路径可能经过符号链接。测试现与扫描器一样先解析临时根，并单独验证拒读链接路径。原生 macOS 桌面交互尚未测试。Finder 首次授权、拒绝、真实废纸篓恢复、APFS 容器与重挂、Safari 保存对话框、实体外接盘、Windows 实际卷标识与全盘索引覆盖均待隔离实机复核。WSL 结果只用于 Linux 离线及平台无关功能。
- 版本检查目前只读有限的应用元数据。启动器、运行进程、所有用户配置档、依赖、回退和待重启状态无法自动核全。缺证据默认保留。迁移方案不试写，不确认应用已支持迁移，也不承诺原副本退役后的收益。
- 继续使用基础报告可选 `--detail standard --history-mode off`，不传目标、迁移或本机取证参数。已有报告可用 `report --analysis` 重渲染，或加 `--template classic`。停用时保留观测库与来源映射，不需要清空历史。
