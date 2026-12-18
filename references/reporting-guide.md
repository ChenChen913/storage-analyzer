# 报告生成指南

[SKILL.md](../SKILL.md) 的 Step 3 使用第四版交互报告。正式报告仅填入本轮数据。旧报告、原始扫描与归一化后的分析分别按下面的入口处理。

## 选择入口

| 任务 | 命令 | 结果 |
|---|---|---|
| 从扫描生成只读草稿 | `python storage_analyzer.py analyze --scan scan.json` | 仅生成 `report.html`，所有候选先标黄灯 |
| 与前次报告对比 | `python storage_analyzer.py analyze --scan scan.json --previous previous.html` | 从第四版网页内嵌数据读取历史，范围可比时显示变化 |
| 额外保存编辑材料 | `python storage_analyzer.py analyze --scan scan.json --with-json` | 另存 `analysis.json` 与 `manifest.json` |
| 复核后重新生成 | `python storage_analyzer.py report --analysis analysis.json` | 写入新目录，保留原文件 |
| 独立离线交付 | `python scripts/build_report.py analysis.json report.html --scan scan.json` | 单个可交互 HTML，可加 `--no-history` 跳过本机档案 |
| 完整 Skill 服务 | `python scripts/server.py analysis.json --scan scan.json` | 只监听本机，在随机端口打开第四版 |
| 沿用经典版 | 给上述任一命令追加 `--template classic` | 仍使用 `assets/report_template.html` |

默认模板是 `assets/report_v4.html`。模板包含数据占位符，请打开生成的文件或服务网址。两个版本共用 [报告数据契约](report-data-contract.md) 和 `report_model.normalize`。

## 携带同一轮的数据

1. 保留扫描编号、起止时间、`system` 与 `coverage`。`green`、`yellow`、`red` 是顶层数组，逐项记录 `name`、`path`、`size_bytes`、时间、证据和执行状态。红灯不计入候选。复核不充分的项目保留在黄灯区。
2. 有 CSV 时，`analyze` 在读取清单的同时汇总文件类型、大文件、应用、个人资料和缓存。已有 `inspector.py all` 结果可用 `--inspection inspect.json` 传入。对照原清单核实来源，文件大小和修改时间一致也无法单独证明来源。没有该结果时省略参数。
3. 服务或独立生成器按需传 `--env env.json`、`--probe probe.json`。`--scan` 会补入源设备、盘符、耗时和覆盖信息。跨机打开时保留原报告中的设备信息，禁止用当前电脑代填历史数据。
4. Windows 运行本轮 `registry.py diff` 后，服务及独立生成器会读取本地档案，标注新发现、复发和最近活跃时间。跨机器处理时优先使用只读命令行，按需传入 `--previous` 和 `--registry`。只有两轮扫描范围和时间可比时才展示增量。
5. 没有完整清单的 macOS 报告可只用 `du` 分组。Linux 支持离线导入。仅对本机导出的 CSV 使用 `--local-device`，当前卷容量可能与清单采集时间不同。

## 使用和交付

- 服务首页 `/` 与 `/index.html` 默认展示第四版。`/v4`、`/classic` 是固定入口。单击「文件操作」进入同一份分析的经典版，浏览器返回键可回到第四版。服务页禁用导入其他报告，避免操作对象和已显示的内容不一致。
- 默认只交付一份交互 HTML。复核建议和处置结果写入同一份报告，用户明确要求后再额外提供清单或其他附件。
- 离线报告支持导入第四版 HTML 和带 `ledger` 的 `analysis.json`。导入 HTML 时仅读取内嵌 JSON。导出 HTML 保存当前整份报告，不附带服务地址和令牌。导出 CSV 仅保留筛选结果。分享前检查路径、设备型号、历史说明、命令和文件名。
- 磁盘详情中核对挂载位置、容量与文件系统。共享卷或未知容量避免合计。切换磁盘时目录、排行和分区同步筛选，只有全机统计的空间构成会注明范围。
- 绿灯表示已判定可再生。还需结合占用、权限、待重启、数据时效和用户保留决定。黄灯需逐项核对，红灯请勿手动删除。`summary.overview`、`priority` 和 `long_term` 分别提供摘要、处理顺序和长期建议。
- 「空间账本」显示互斥的执行状态统计与复扫结果。只有 `verified_by_rescan` 才能给出实际测量值。路径逻辑大小、磁盘分配估算和卷可用空间变化应分别查看。「扫描信息」可查覆盖、时间和警告，未读取区域保持未知。

## 文件操作与排障

仅经典版服务页提供文件操作。`--read-only` 允许打开目录，禁止删除。默认允许将已核实的 `trash_paths` 移入回收站或废纸篓。永久删除默认关闭，即使显式开启也需要逐路径授权。根目录、保护路径与授权条件见 [安全模型](security-model.md)。操作前按 Step 3.5 记录基线。

- 看不到文件操作时，确认正在访问本轮 `server.py` 网址。经典版还需检查 `trash_paths`、服务权限和允许根目录。禁止为显示按钮而补造路径或绕过校验。
- 用 `python scripts/server.py --status` 检查上次会话。服务打印地址后打开网页，核对扫描编号、卷数、目录和账本。用 Ctrl+C 停止对应服务。变更分析后重新启动，旧授权失效。
- 页面为空时，检查 JSON 版本、顶层分区和字段类型。使用新版浏览器启用本地 JavaScript。缺少可比历史时自动改为占用排行，没有对应数据的栏目会隐藏。
- 设备型号未记录时检查原始扫描的 `system.device`。无对应品牌图标时使用操作系统或通用设备图标，缺失的机型不猜测。
