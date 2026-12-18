# 验证记录与复跑方法

## macOS 实机第二轮 · 2026-12-18

Python 3.9.6 与 3.13.16 各运行 249 项，230 项通过、19 项跳过、0 项失败。默认跳过的真实 Finder 用例单独运行通过。验证了选定目录、双卷增减、读取受限、特殊文件名、脱敏导出及小目录性能。详见[验收结果和测试边界](macos-review.md#第二轮改进与验收)。

## macOS 实机第一轮 · 2026-12-18

[实机评审与改进计划](macos-review.md)记录了 Apple Silicon 上的两轮只读扫描、WebKit 交互、部分读取、进程采集、临时文件恢复和性能对照。Python 3.9.6 与 3.13.16 每轮 239 项，221 项通过、18 项跳过，无失败或错误。[修复后的三平台检查](https://github.com/ChenChen913/storage-analyzer/actions/runs/50233354723)均通过。

## 第四版报告 · 2026-12-18

[第四版的首次三平台验证](https://github.com/ChenChen913/storage-analyzer/actions/runs/50120845889)使用 Python 3.11，每个平台运行 228 项测试。Windows 跳过 4 项，macOS 和 Ubuntu 各跳过 18 项，三个任务均通过。

Windows 11、Python 3.13.3、Node.js 24 和 Edge 无头浏览器。228 项自动化测试中 222 项通过，6 项跳过，包含 3 项符号链接权限测试、2 项 POSIX 路径测试和真实回收站测试。测试仅用临时目录和公开样例，未操作真实回收站。

| 验证范围 | 结果 |
|---|---|
| 统一入口、独立生成器、本地服务 | 默认第四版，`--template classic` 可切回原版。`/v4` 和 `/classic` 固定可用，`--read-only` 保持生效 |
| 数据 | 同一轮 `inspector.py all` 与清单汇总可读。拒绝不匹配的扫描编号。刷新已归一化草稿的探测状态时保留用户决定 |
| 浏览器 | Windows 四盘、Mac 单卷、Linux 双卷均使用构造数据。测试长路径、23 项分页、筛选、设备详情、明暗主题、360 至 1366 像素宽度，未发现页面级横向溢出 |
| 离线导出 | 搜索 Cache 导出的 CSV 含 2 条目录。服务关闭后导出的 HTML 可独立重开，无服务操作令牌或操作链接。重新导入并导出后不含原报告数据 |
| 旧版 | 原模板文件保持不变。已验证从第四版「文件操作」打开经典版。测试期间只允许经典版既有的空路径在线检查 |

复跑 `python -m unittest discover -s tests -v` 可检验两个模板的脚本、数据归一化和服务路由。浏览器验收可按 [README](../README.md) 生成两轮分析及 `examples/reviewed.json` 的双盘报告，再以 `--read-only` 启动服务，检查上表项目。构造的跨平台设备数据只验证显示逻辑，不能代替对应电脑的硬件采集验收。

## Windows 本机 · 2026-12-17

Windows 11、Python 3.13.3、Node.js 24。编译统一入口和脚本后执行 `python -m unittest discover -s tests -v`，218 项中 212 项通过，6 项跳过，无失败或错误。跳过项包括三项链接权限相关测试、两项 POSIX 路径测试和真实回收站测试。

| 项目 | 操作与结果 |
|---|---|
| 文件系统 | 在临时目录创建 4096 字节文件，以 `walk_export_csv` 导出并生成 HTML。父子同时复扫只计一次，临时移走后减少 4096 B，恢复后减少 0 B，内容一致 |
| 权限与取消 | 模拟目录读取被拒绝，返回验证失败。模拟回收站报错和用户取消，确认原件仍在 |
| 交互 | Edge 无头浏览器打开两轮合成样例。搜索 Cache 显示 2 / 4 项，切换分级、大小排序、保留状态后全量账本不变。390 像素宽窗口无页面级横向溢出 |
| 旧格式 | 无版本旧分析可重建，未知版本会被统一入口拒绝。模拟原子替换失败后，旧 JSON 仍然可读 |
| 性能 | [不同目录分布](../docs_bench.md)每组运行三次，超时样例单独核对 |

仅使用临时目录或合成数据。没有全盘扫描、操作真实回收站或验证真实系统确认弹窗。

## macOS 与跨平台验证

[提交 93c2d5f 的三平台运行](https://github.com/ChenChen913/storage-analyzer/actions/runs/50046702078)已通过。以下为 Python 3.11 自动化测试日志中的结果。每个平台各发现 218 项，跳过的用例不计入通过数量。

| 托管环境 | 通过 | 跳过 | 失败与错误 |
|---|---:|---:|---:|
| [Windows](https://github.com/ChenChen913/storage-analyzer/actions/runs/50046702078/job/154282466744) | 214 | 4 | 0 |
| [macOS](https://github.com/ChenChen913/storage-analyzer/actions/runs/50046702078/job/154282467366) | 200 | 18 | 0 |
| [Ubuntu](https://github.com/ChenChen913/storage-analyzer/actions/runs/50046702078/job/154282467631) | 200 | 18 | 0 |

三个环境都实际执行了原生临时目录测试、模拟移动与恢复测试以及模拟回收站取消测试，均返回 `ok`。


[GitHub Actions](https://github.com/ChenChen913/storage-analyzer/actions/workflows/tests.yml) 按提交记录 Windows、macOS 和 Ubuntu 的 Python 3.11 测试结果。在对应提交的日志里核对以下用例。

- [test_native_temporary_directory](../tests/test_workflow.py) 在 macOS 调用原生 `du` 读取临时样例。在非 root 的 POSIX 环境中临时移除样例目录的访问权限，确认复扫失败，再恢复权限复测。
- 同一文件的 `test_real_temp_walk_rescan_restore_simulated_trash` 验证临时目录移动与恢复，`test_two_rounds_and_rebuild` 验证离线历史对比。
- [test_trash_failure_and_cancel_reported](../tests/test_storage_analyzer.py) 模拟用户取消和系统报错，验证没有降级为永久删除。
- Ubuntu 只验证通用逻辑及离线导入。原生整机扫描支持范围仍为 Windows 和 macOS。

托管 runner 不覆盖用户桌面的 Finder 自动化权限弹窗。托管测试不操作真实回收站或废纸篓。

## 本地复跑

在仓库根目录运行。保持 `SA_REAL_RECYCLE` 和 `SA_REAL_FINDER` 未设置或值为 `0`。需要 Node.js 才会执行模板渲染测试。

```sh
python -m unittest tests.test_verify tests.test_report tests.test_workflow -v
python -m unittest discover -s tests -v
```

另见[可复跑样例](../README.md#两分钟体验)、[报告格式与恢复说明](report-data-contract.md)。
