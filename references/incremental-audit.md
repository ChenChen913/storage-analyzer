# 增量审计指南（v3 + 0.4.0 自适应强度）

仅在用户允许本机历史记录、需要全盘审计且覆盖完整时使用下列步骤。第一步选择 `python storage_analyzer.py analyze --live --detail deep --history-mode record --with-json --out-dir "%TEMP%\sa-round"` 生成本轮原始分析，使用新目录，避免重复扫描。下列 `--scan` 指向该目录中的 `analysis.json`。先做 `audit plan` 与 `registry diff`，再完成复核、报告、基线和审计提交。旧档案无来源时保留原件，使用独立状态目录建立基线。

> 本文件是 SKILL.md Step 1.5 的展开说明。仅 Windows 适用：四个工具依赖全盘清单 CSV（Everything / WizTree / walk 三种数据源格式一致）与 Windows 注册表/目录布局，macOS 指定目录清单不适用此 Windows 流程，直接跳过进入 Step 2。

扫描完成后、人工分析开始前，依次跑增量工具。它们解决的是六轮实战暴露的结构性问题：跨轮失忆、成套清理失败、卸载残留无人认领、没审过的应用被 TopN 挤掉。0.4.0 起先由 `audit.py` 决定这一轮该花多少力气。

## 目录

- 自适应审计档位（0.4.0）
- 工具与命令
- 首轮与后续轮次的顺序
- 分析过程中的写回
- 多盘与常见误用

## 自适应审计档位（0.4.0）

```bash
python scripts/audit.py plan --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --scan "%TEMP%\sa-round\analysis.json" --out "%TEMP%\audit_plan.json"
```

| 档位 | 什么时候 | 查什么 | 跳过什么 |
|---|---|---|---|
| `light` | 距上次完整审计 ≤3 天、清单变化 ≤5%、48 小时内无清理、无新应用、新增大目录 ≤3、未定性 ≤20 | 异常增长、清理后复发、清单是否变化、档案完整性 | 全量重定性、逐应用复核 |
| `standard` | 日常默认（不满足 light，也没触发 full） | 新目录（≥100MB）、显著增长、删后复发、未定性项、应用/规则变化 | 全量重定性 |
| `full` | 距上次完整审计 >30 天 / 变化率 ≥40% / ≥3 个新应用 / 新增大目录 ≥50 / 大目录累计增长 ≥总量 30% / 覆盖不完整 / 档案损坏 / 用户要求 | 全部 | 无 |

- 判据是**多信号**的：清单变化率、新应用数、新增目录数、大目录增长占比、`coverage` 是否完整、`registry.json` 是否损坏、扫描记录与清单文件数是否相差 >5%。
- `--force light|standard|full` 可覆盖自动判断。
- 计划里有 `reasons`（为什么这档）、`checks`（要做什么）、`skips`（这轮不做什么）、`must_do`（三条不可跳过：本轮清单必须重新生成、每个 ≥20MB 新目录必须定性、清理后必须复扫验证）。
- 本轮结束必须 `python scripts/audit.py commit --mode <mode> --csv ... --scan ...`，否则下一轮会按「上次审计时间缺失」判 `full`。
- 轻量档不等于「可以不看新东西」：`must_do` 仍然生效，只是复用旧定性。

## 工具与命令

```bash
# 1) 规则引擎：成组命中清理候选（plugins zip 组 / 多版本 bin / 崩溃转储 / 巨型日志）
python scripts/rules.py --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --out "%TEMP%\rules_hits.json"
# 输出的 green_candidates / multi_version_groups 直接进分析流程，agent 只复核不定性枚举

# 2) 卸载残留检测：数据目录存在但应用本体已不在（Programs/Program Files/WindowsApps/开始菜单/卸载注册表五重比对）
python scripts/orphan.py --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --min-mb 50 --out "%TEMP%\orphans.json"
# 多盘必须全传；只传 C 盘会让 D 盘目录按 0 字节处理，导致漏报
# 输出自动附最后活动时间与置信度（high/medium/low），days_idle 大的是高置信度弃用候选

# 3) 应用登记表：枚举安装侧应用（Programs / Program Files / 注册表 InstallLocation）+ 用户侧数据目录，
#    维护「未审查应用清单」。只扫系统盘会漏掉装在其他盘的应用，注册表是跨盘安装的兜底来源
python scripts/apps.py build --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"
python scripts/apps.py list --unreviewed --min-mb 20
# 看完一个应用后：python scripts/apps.py mark <key> --note "结论"

# 4) 档案 diff（第二轮起）：与历史基线对比，只看增量和未定性项
python scripts/registry.py diff --scan "%TEMP%\sa-round\analysis.json" --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"
# 输出：新目录 / 增大≥50MB / 删后复活(活水缓存) / 未定性 / 超30天无活动的未定性目录
# 同时写 state/last_diff.json，仅用于本机审查，不自动补入报告

# 5) 深度分析（0.4.0，可选但推荐）：单次遍历出类型画像 / 大文件 / 应用画像 / 用户数据 / 缓存
python scripts/inspector.py all --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --out "%TEMP%\inspect.json"
# 百万行约 6 秒；只读清单，不递归磁盘。tree / risk 子命令做单目录下钻与子目录风险分级
```

## 首轮与后续轮次的顺序

- **首轮** 标明缺少基线，先复核 rules、orphan 和 apps build 的结果。
- **后续轮次**：直接跑 `registry.py diff`，从增量清单开始。
- **分析顺序**：未审查应用清单 > diff 增量清单 > orphans（弃用嫌疑最大）> rules 命中组 > 全量 TopN 兜底。优先看“谁没被审过”，而不是“谁大看谁”。

## 分析过程中的写回

- 每个定性的目录立刻 `python scripts/registry.py mark <路径> <green|yellow|red|keep> "<一句话理由>"` 写回档案。
- 每个看完的应用立刻 `python scripts/apps.py mark <key> --note "<一句话结论>"`。
- **分析结束后**：运行 `registry.py baseline` 固化本轮状态（含复活检测）。

## 多盘与常见误用

- `--csv` 支持传多个文件，缺省会自动发现 `%TEMP%\scan_*.csv`。**不要只传 C 盘 CSV 就跑 baseline**，D 盘在本轮属于未观测。`rules.py` 与 `orphan.py` 的 `--csv` 都接受多个值，多盘必须全传。
- PowerShell 的 `>` 写出的 JSON 带 UTF-8 BOM，`json.load` 会直接报错。用 `--out` 让脚本自己写无 BOM 文件。
- 没有跑 `diff` 就开始分析，视为流程违规。
- 手工按文件名模式挑清理项属于流程违规——必须先用 `rules.py` 拿成组结果，agent 只做复核定性。实战教训：手工按文件名模式挑了少数压缩包，同目录同类文件整批漏网，下一轮成了“新发现”。
- 脚本完整用法与设计说明见 `scripts/registry.py` / `rules.py` / `orphan.py` / `apps.py` / `inspector.py` / `audit.py` 文件头注释。规则表可持续追加到 `scripts/rules.py` 的 RULES。

## 跨轮之后：增长与复发

`registry.py baseline` 现在会顺手写大小样本（每个目录保留最近 24 条，同尺寸每天最多一条）。用户问「为什么空间一直涨」时跑：

```bash
python scripts/growth.py --csv "%TEMP%\scan_C.csv" --days 30 --min-mb 100 --out "%TEMP%\growth.json"
```

它能区分「一直在长」和「清完又长回来」，后者多半是缓存回流，重点应放在限制缓存而不是反复清。样本不足时只写 `warning`，不编速度。详见 [growth-monitoring.md](growth-monitoring.md)。
