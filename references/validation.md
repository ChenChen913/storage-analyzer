# 验证记录与复跑方法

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

托管 runner 不覆盖用户桌面的 Finder 自动化权限弹窗。尚无独立 Mac 桌面手工验收记录。真实回收站及废纸篓操作不在本次验证范围内。

## 本地复跑

在仓库根目录运行。保持 `SA_REAL_RECYCLE` 未设置或值为 `0`。需要 Node.js 才会执行模板渲染测试。

```sh
python -m unittest tests.test_verify tests.test_report tests.test_workflow -v
python -m unittest discover -s tests -v
```

另见[可复跑样例](../README.md#两分钟体验)、[报告格式与恢复说明](report-data-contract.md)。
