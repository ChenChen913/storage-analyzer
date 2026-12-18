# macOS 数据布局与分级参考

原生扫描覆盖指定位置，自动草稿统一进入黄灯。下面的建议用于复核，不能单凭路径授予操作权限。先确认数据用途、是否可再生成和用户的保留决定。详见[实机验证及改进计划](macos-review.md)。

## 关键目录

| 目录 | 复核重点 | 建议 |
|---|---|---|
| `~/Library/Caches/*` | 确认所属应用、离线内容和可再生成性 | 🟡 有证据表明是纯缓存后才考虑绿灯 |
| `~/.cache`、`~/.npm`、`~/.cargo`、`~/.gradle`、`~/.m2` | 开发工具目录可能混有配置和本地安装内容 | 🟡 按具体子目录核对，保留根目录 |
| `~/Library/Developer/Xcode/DerivedData` | 核对项目和构建状态 | 🟡 仅考虑可重建的产物 |
| `~/Library/Developer/CoreSimulator` | 核对模拟器设备和测试数据 | 🟡 通过开发工具管理设备，保留根目录 |
| `~/Library/Containers/*`、`~/Library/Group Containers/*` | 应用数据、聊天记录、离线文件、设置 | 🟡 先确认内容及备份 |
| `~/Library/Application Support/*` | 应用配置和本地数据 | 🟡 优先用应用内的存储管理 |
| `~/Downloads` 中的安装包 | 下载目录受个人数据规则保护 | 🟡 仅提示用户人工处理 |
| `/Applications/*.app` | 应用本体和版本 | 🔴 走应用卸载流程 |
| 系统文件、APFS 本地快照 | 与应用目录分开说明 | 不计入可清理目录 |

## 辨认"神秘 UUID 容器"

`~/Library/Containers/` 下 UUID 命名的大目录，要查清属于哪个 App：
- `ls` 进 `Data/Documents/`、`Data/Library/`，找带 bundle id 的子目录（如 `com.example.video` → 对应视频应用）
- 大头常藏在隐藏目录（如 `.Downloads/` 里的 `.bilitask` 离线视频）
- 仍只读，别动文件

## 间接释放（写进 long_term，不上红灯）

- 系统"可清除空间"磁盘紧张时自动回收
- 重启释放部分 swap / 临时快照
- 通过工具自带的管理功能检查 Homebrew 缓存和 Xcode 构建产物
- 调整 Time Machine 本地快照保留策略

## 删除机制

`server.py` 借助 `osascript` 请求访达移入废纸篓。首次请求可能需要用户决定是否允许自动化。拒绝或取消后应报告失败并保留原文件。真实交互仍待验证。
