# 环境体检与执行状态探测（0.4.0）

两个脚本解决的问题不同：`environment.py` 看**这台机器现在什么状态**，`probe.py` 看**这个候选目录现在能不能动**。都只读，都不结束进程，都不更改系统设置。

## environment.py

```bash
python scripts/environment.py --drives C,D --candidates "C:\Users\me\AppData\Local\Temp" --out "%TEMP%\storage_env.json"
```

检测项（每项独立超时，默认 15 秒，单项失败不阻断其他项）：

| 项 | 内容 | 失败时 |
|---|---|---|
| `os_info` | 平台 / 版本 / 架构 / Python 版本 | 极少失败 |
| `permission` | 是否管理员（`shell32.IsUserAnAdmin`） | `unknown` |
| `processes` | 进程名 / PID / 路径（`Get-CimInstance`） | `unknown`，并提示「无法判断候选是否被占用」 |
| `services` | `wuauserv` / `BITS` / `TrustedInstaller` 等更新相关服务状态 | `unknown` |
| `reboot` | 待重启证据 | `unknown` |
| `disk_pressure` | 每个盘的 total / used / free / free_pct / `low`（<10%） | 该盘缺失 |
| `temp_write_rate` | `%TEMP%` 顶层条目最近 10 分钟修改比例（最多 3000 条） | `unknown`，只是粗略活跃度，不是精确写入速率 |
| `candidates` | 候选目录路径前缀匹配到的进程（最多 50 条） | 空 |

关键语义：

- `update_status` 三态：
  - `working`：**确实有**更新相关进程在跑。
  - `idle`：没有更新进程，且能读到更新服务状态、服务都没在跑。
  - `unknown`：读不到服务状态。**「没看到更新进程」不等于「没在更新」**，所以这里是 `unknown`，不是 `idle`。
- `reboot_status`：只有强证据（`CBS` 的 `RebootPending`、`WindowsUpdate\Auto Update\RebootRequired`）才判 `pending`；`PendingFileRenameOperations` 单条只算弱证据，结论 `unknown`。
- `confidence`：全部检测成功 = `high`；1-2 项失败 = `medium`；更多 = `low`。低可信度会传导到 `probe.py`。
- 所有检测都有 `checked_at` 与 `timeout_sec`，报告里能看出数据是什么时候测的。

## probe.py

```bash
python scripts/probe.py --paths "<候选1>" "<候选2>" --env "%TEMP%\storage_env.json" --out "%TEMP%\probe.json"
```

判定顺序（先命中先返回）：

1. 路径不存在 → `unknown`（可能已被清理或移动）。
2. `Restart Manager` 探测失败 → `unknown`。**探测失败一律 unknown，不当作安全。**
3. 有进程持有文件 → `in_use`，附 `blocking_processes`（名字 / PID / 路径）。
4. 探测期间文件被写入 → `in_use`（`name="(正在写入)"`）。
5. 权限不足 → `permission_blocked`。
6. 待重启 / 正在更新且路径在系统区（`\Windows\`、`\Program Files`、`\WindowsApps`、`\AppData\Local\Programs`）→ `pending_restart`。
7. 其余 → `likely_available`，并附「未检测到占用不代表一定能删除；最终以实际执行结果为准」。

六个状态的含义：

| 状态 | 含义 | 报告里怎么说 |
|---|---|---|
| `likely_available` | 当前没发现阻碍，可以尝试执行 | 「现在可以试」 |
| `in_use` | 有进程占用或正在写入 | 「请先退出 XX」 |
| `permission_blocked` | 当前权限不够 | 「需要提权或人工处理」 |
| `pending_restart` | 要等更新结束 / 重启后才真正释放 | 「重启后再清」 |
| `user_keep` | 用户明确保留 | 不列为候选 |
| `unknown` | 无法确认 | 「无法确认，需人工判断」 |

约束与代价：

- `MAX_FILES=200`、`MAX_DEPTH=2`：大目录只采样前 200 个文件，可能漏掉深处的占用者，`caveats` 会写明「采样达到上限」。
- `--no-write-probe` 跳过写测试，减少对只读盘的干扰，但会降低「正在写入」的发现率。
- Windows 走 Restart Manager；非 Windows 返回 `unknown`。
- **不杀进程**。`close_suggestions()` 只输出「关闭哪个应用」的建议。
- 探测是**时间点快照**：换时间、换机器、重启后都要重测，不能拿昨天的探测结果做今天的执行判断。

## 与报告的关系

- `probe.json` 通过 `--probe` 传给 `build_report.py` / `server.py`，`report_model._match_probe()` 会把祖先目录的探测结果匹配到子项。
- 空间账本按 `exec_status` 互斥分桶：`likely_available` / `in_use` / `permission_blocked` / `pending_restart` / `user_keep` / `unknown`。
- 红档单独列 `not_recommended_total`，**不计入**「候选可释放」。
