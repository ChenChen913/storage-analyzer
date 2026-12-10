# 增长监测与主动建议（0.4.0）

`growth.py` 回答的是「空间为什么一直涨」，不是「哪里大」。

```bash
python scripts/growth.py --csv "%TEMP%\scan_C.csv" --days 30 --min-mb 100 --out "%TEMP%\growth.json"
```

参数：`--days`（观察窗口，默认 7）、`--min-mb`（目录门槛，默认 100）、`--registry` / `--audit-log`（状态文件路径，一般不用改）。

## 数据来源

| 来源 | 内容 | 局限 |
|---|---|---|
| `state/registry.json` 的目录样本 | 每轮 `registry.py baseline` 记录 ≥20MB 目录的大小（最多保留 24 条历史，同尺寸每天最多一条） | 只有跑过 baseline 的目录才有历史 |
| `state/audit.jsonl` 的清理事件 | 只认成功的 `rm` / `trash`，跳过 `batch` 汇总行 | 手工在文件管理器删的不在里面 |
| 本轮 CSV | 只用于「下载目录大文件」这一条建议（≥500MB 且路径含 downloads） | 依赖本轮清单 |

## 输出结构

- `growing`：窗口内增长最多的目录（`delta_bytes` / `samples` / `per_day_bytes` / `app` / `category` / `last_active_days`）。
- `regrowth_after_cleanup`：清理过又长回来的目录（`cleaned_at` / `mode` / `size_at_cleanup_bytes` / `current_bytes` / `regrowth_bytes`）。
- `cache_recurrence`：其中属于缓存的复发项，说明「清完还会回来」，重点应放在限制缓存而不是反复清。
- `long_term`：30 天窗口增长 ≥5GB 的目录。
- `app_growth`：按应用聚合的增长。
- `suggestions`：五类建议，每条带 `text` / `evidence` / `confidence`：
  - `app_growth`（medium）：某应用持续变大。
  - `cache_recurrence`（high）：缓存清理后回流。
  - `log_growth`（medium）：日志类目录增长。
  - `dev_cache_growth`（medium）：npm / pip / Gradle / Docker 等开发缓存增长。
  - `downloads_big_files`（low）：下载目录堆积大文件。

## 硬性约束

- **样本不足不编速度**：`MIN_SAMPLES=2`，少于 2 个样本 `growth_of()` 返回 `None`，`growth.json` 只写 `warning`。
- **目录 mtime ≠ 文件访问时间**：`last_active_days` 只能当参考，涉及「长期没用」的结论一律 `low`，不许据此自动删除。
- **只读**：不删文件、不改 registry、不清理 audit 日志。
- **建议不是命令**：`suggestions` 只描述现象与方向，具体清理仍要回到三灯分级与 `probe.py`。

## 与其他模块的关系

```text
registry.py baseline（每轮记样本）
        │
audit.jsonl（清理事件） ──► growth.py ──► suggestions（带证据/可信度）
        ▲                                   │
        └── server.py / act.py 写入          └── Agent 决定是否写进报告或对话摘要
```

跨轮记忆的完整链路见 [incremental-audit.md](incremental-audit.md)。
