# 安全模型（0.4.0）

删除只有一条路：`scripts/safety.py`。网页（`server.py`）与命令行（`act.py`）都走同一套校验；Agent 不允许自己拼 `del` / `rd` / `rm` / `Remove-Item` / `shutil.rmtree`。

## 四级权限

| 级别 | 能做什么 | 怎么进入 |
|---|---|---|
| **L0 只读** | 只能打开目录 | `server.py --read-only` |
| **L1 移回收站**（默认） | 报告 `trash_paths` 里的路径移入回收站 / 废纸篓；打开目录 | 默认启动 |
| **L2 永久删除** | 逐路径、逐次授权后真删 | `--allow-rm` + 网页输入确认短语「永久删除」 |
| **L3 永不自动删除** | 只给人工操作建议 | 路径命中高危保护，自动生效 |

`--allow-rm` 只表示「允许发起授权」，不等于允许删除。`--no-allow-rm` 保留为兼容参数（默认就是关闭）。

## L2 授权流程

1. 网页点「永久删除」→ 弹确认框要求输入确认短语。
2. `POST /grant`，`{confirm: "永久删除", paths: [...]}` → 返回 `grant` 与 `ttl`。
3. `POST /action`，`{mode: "rm", paths: [...], grant: "..."}`。

授权对象的四个绑定：

- **绑定报告指纹**（`report_fingerprint(analysis JSON)`）：报告内容变了，旧授权立即失效。
- **绑定精确路径**：授权覆盖的是清单里的原始路径，不做前缀扩展（授权父目录 ≠ 授权子文件）。
- **绑定有效期**：`--grant-ttl`，默认 600 秒。
- **单次有效**：用过即消费，重放返回 403。检查与占用由 `GrantStore.claim()` 在同一把锁内完成，两个并发请求同时拿同一路径，只有一个能通过；先 `check` 再 `consume` 的写法会留下重放窗口，已废弃。

授权只存在于进程内存（`GrantStore`），**服务重启即全部作废**；不写盘、不可跨进程复用。

## L3 高危路径（trash 与 rm 都拒绝）

- 盘符根、用户目录根、临时目录根。
- 系统目录整棵子树：`Windows`、`System32`、`SysWOW64`、`WinSxS`、`$Recycle.Bin`、`System Volume Information`、`Recovery`、`Boot`、`EFI`、`PerfLogs`。
- `Program Files` / `Program Files (x86)` 根、`WindowsApps`、`Common Files`、`ModifiableWindowsApps`。
- `ProgramData` 根与 `ProgramData\Microsoft`。
- 用户个人数据目录整棵子树：桌面、文档、下载、图片、视频、音乐、收藏夹、联系人、存档、链接、搜索、OneDrive。
- `AppData`、`AppData\Local`、`AppData\Roaming`、`AppData\LocalLow` 根，以及 `AppData\Local\Microsoft\Windows*` 系统配置目录。
- 任意层级出现即拒绝的目录段：`.git` / `.svn` / `.hg`（源码仓库）、`.ssh` / `.gnupg` / `.aws` / `.azure` / `.kube` / `.gcloud` / `.docker`（凭据）、`XPlugin` / `Applet` / `Micromsg`（微信核心数据）。
- 登录态与凭据文件（精确文件名）：`Cookies`、`Login Data`、`Web Data`、`Bookmarks`、`History`、`Preferences`、`Local State`、`.npmrc`、`.netrc`、`.git-credentials`、`credentials`、`id_rsa`、`id_ed25519`、`.env`。
- 应用数据根本身：`Tencent\WeChat` / `WeChat Files` / `QQ` / `QQLive`、`Microsoft\Edge`、`Google\Chrome`（只拒根本身，其下具体缓存子目录仍可按白名单处理）。
- 路径形态：相对路径、UNC / 网络路径、`\\?\` / `\\.\` 前缀、网络盘 / 光驱 / 内存盘。

**已知代价**：Downloads 里的安装包、桌面上的临时文件、`Documents` 里的大目录，即使报告列出来也只能给「请人工在文件管理器处理」。这是刻意收窄，不是遗漏。

## 执行期复核

删除前对每个对象做 `snapshot()`：`dev` / `ino` / 类型 / 大小 / `mtime`。执行前再 `verify_snapshot()`：

- 被替换、类型变化（文件↔目录）、大小或时间变化 → 直接拒绝。
- 目录的 `mtime` 会因为子项增删而变，所以「刚被写入过的目录」在批量删除时可能被拒一次；重新探测后重试即可，不会自动降级。
- junction / 符号链接只删链接本身，**绝不递归**进入目标。
- 批量操作逐项返回，单项失败不影响其他项；回收站失败**不降级**为永久删除。

## 白名单

- 来源是报告 JSON 的 `trash_paths` / `app_paths`；不是 Agent 现场编的路径。
- 匹配按报告里的原始字符串（`raw_norm` 词法规范化 + 8.3 短名展开），不做 `realpath`。
- 路径还必须落在允许根内：默认 `%USERPROFILE%` 与两个 `Program Files`，其他盘用 `--allow-root` 显式放行。

## 审计日志

- 位置：`state/audit.jsonl`（`STORAGE_ANALYZER_STATE` 可改目录）。
- 每行一条 JSON：时间、session、`report_fp`、`grant`、mode、路径、结果、拒绝原因、风险级别。
- 批量结束追加一条 `action=batch` 汇总（`count` / `ok_count` / `failed`）。
- 追加写持跨进程锁，多标签页并发不会写坏；日志只追加，不提供删除接口。

## 服务生命周期

- 启动写 `state/server.json`：pid、端口、session、报告路径、启动参数、`grant_ttl`。
- `python scripts/server.py --status` 打印上次会话状态（含进程是否还活着）。
- 服务退出（Ctrl+C / 关窗口 / 崩溃）后：网页按钮失效、全部 grant 失效、`server.json` 保留为「上次会话记录」。
- 旧报告不会自动对新扫描生效：报告指纹变了，旧授权与旧页面操作一律 403。
- 异常退出后重启：重新生成 `session` 与 token，旧页面刷新即失效，重新打开启动横幅里的地址即可。

## 排障

| 现象 | 原因 |
|---|---|
| 403 `token` | 页面来自旧服务，刷新或重开启动横幅里的 URL |
| 403 `Host` | 用 `127.0.0.1` / `localhost` 访问，别用局域网 IP |
| 403 `不在允许根` | 跨盘路径，启动时加 `--allow-root "D:\"` |
| 403 `高危路径` | 命中 L3，只能人工处理 |
| 403 `授权不存在 / 过期 / 已用 / 不匹配` | 重新在网页授权；报告改过就要重新生成 |
| 400 `mode` | 只接受 `trash` / `open`（`rm` 需 L2 且带 grant） |
| 200 `ok=false` | 回收站失败，文件保持原样，按 `error` 逐项处理 |
