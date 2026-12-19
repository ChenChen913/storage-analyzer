<h1 align="center">storage-analyzer</h1>

<p align="center">
  <a href="./README.md">简体中文</a> | <b>English</b>
  <br><br>
  <a href="https://github.com/ChenChen913/storage-analyzer/actions/workflows/tests.yml"><img src="https://github.com/ChenChen913/storage-analyzer/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"></a>
</p>

A storage analyzer and AI agent Skill for Windows and macOS. Scans are read-only. The default CLI builds an offline report. Cleanup requires a separate local service with permanent deletion disabled by default.

[Benchmarks](docs_bench.md) · [Validation](references/validation.md) · Python standard library

## Windows drive review

```powershell
python storage_analyzer.py analyze --live --detail deep --local-evidence --check-status --reconcile --progress --ephemeral
```

The offline report separates volume usage, indexed logical size and a second directory walk. Registry paths help identify custom installations. The review lists disjoint directories and grants no deletion rights. The optional walk skips reparse points and may take several minutes. Progress estimates apply to the current phase.

Use `--start-everything` to allow launching the adjacent Everything app when IPC is unavailable. Use `--scratch-dir D:\Temp` to place the inventory under an existing directory. Omit `--ephemeral` to keep CSVs for reuse or request `--with-json`.

History is off by default. To compare runs use `--history-mode record` first, then `--incremental --history-mode read` with the same scope and source. Incremental review always measures fresh sizes, skips unchanged non-green status checks and never reuses an earlier lock state. Compatible observations include free space changes within the last 30 days.

## Try two sample scans

Run these commands in the repository root. They use a fictional drive and require neither a live scan nor an AI model.

```sh
python storage_analyzer.py analyze --scan examples/round1.json --out-dir state/demo1
python storage_analyzer.py analyze --scan examples/round2.json --previous state/demo1/report.html --registry examples/registry.json --out-dir state/demo2
```

Open `state/demo2/report.html` and search for `Cache`. These historical exports have no local origin records. The report shows current usage and explains why changes and previous decisions are unavailable. [The pairing test](tests/test_workflow.py) checks the 712 MiB increase using a temporary identity store. Use new output directories for subsequent runs.

### Deep analysis and local history

```sh
python storage_analyzer.py analyze --scan examples/deep.json --detail deep --focus-volume C --target-free-gib 40 --plan-migration --destination D
python storage_analyzer.py analyze --drives C --detail deep --target-free-gib 40 --focus-volume C --plan-migration --destination D
```

The first command uses synthetic data only. It shows a 22 GiB gap, an 8 GiB application breakdown and a 24 GiB model store. The second command is for Windows with an enumerated D volume. Omit `--destination` to inspect available volumes. Unknown storage pools, peak costs, write access or product support require review. Planning never moves files or changes the cleanup ledger.

- `--detail standard` is the default. Deep mode groups the file stream by application, profile and purpose. It separates sessions, rollback copies and persistent databases from cache findings. `--local-evidence` is opt-in for fresh local deep scans only. It checks selected metadata within a budget. No chat, code or backup contents are read.
- History defaults to `off`. Choose `--history-mode record` on each fresh local scan to keep observations. Use `read` for a comparison without saving. Explicit `--previous` or `--registry` implies read mode. Original reports need matching local mappings. Shared copies and summary scans cannot serve as baselines.
- `python storage_analyzer.py history` shows database size. `history --clear` clears observations and their mappings for the active state directory. Existing reports, registry decisions and audit logs remain. See [the data contract](references/report-data-contract.md) and [validation notes](references/next-validation.md).


### Interactive report V4

The CLI, standalone builder and local server now default to V4. Select a volume, use the green, yellow and red sections to filter directories, and open a row to review evidence and execution status. An imported CSV also supplies file types, large files and application summaries. A draft starts with all items in yellow.

To try the two-volume example below, run `python storage_analyzer.py report --analysis examples/reviewed.json --out-dir state/reviewed`. Open `state/reviewed/report.html`. The example uses fictional data with no cleanup targets.

![V4 with two volumes, growth ranking and risk tiers](assets/report-v4-preview.png)

- Add `--template classic` to any report command for the [original layout](assets/report-preview.png). Both templates share the same ledger.
- `python scripts/server.py examples/reviewed.json --read-only` serves V4 at `/` and `/v4`. **文件操作** opens the classic controls at `/classic`. The server still enforces all permissions.
- Normal HTML exports include the full report. CSV exports follow filters. Choose **导出脱敏副本** to create `storage-shared.html` with anonymous labels and no paths, device details, history, commands or notes. Check whether the remaining sizes, counts, tiers and statuses are suitable for sharing.
- Reports retain the source computer’s identity. Add `--local-device` to `analyze --csv` only for an inventory from the current computer. This reads current device and volume metadata.

| Platform | Native scan | Offline report |
|---|---|---|
| Windows | `analyze --drives C,D` or `analyze --live` | Yes |
| macOS | `analyze --live` for common locations or `analyze --roots` for selected folders or volumes | Yes |
| Linux | Unsupported | Yes |

Use `python storage_analyzer.py analyze --scan scan.json` or `--csv inventory.csv` to import existing data. A standalone CSV has unknown coverage. Directory rules and up to 30 other large leaf directories produce manual-review items without cleanup permissions. Both commands accept `--probe`, `--previous` and `--registry`.

Each run saves a single offline `report.html` under a fresh `state/reports/` subdirectory or the chosen `--out-dir`. The V4 viewer, `--previous` and `report --analysis` accept an existing V4 HTML report. Add `--with-json` for an editable `analysis.json` and a `manifest.json` with source details. CSV inventories and internal audit state remain available for verification. Keep personal paths out of public repositories.

## Table of contents

- [Why this project](#why-this-project)
- [Quick start](#quick-start)
- [Usage](#usage)
- [Runtime behavior](#runtime-behavior)
- [Configuration](#configuration)
- [Project structure](#project-structure)
- [Development](#development)
- [FAQ](#faq)
- [Known limitations](#known-limitations)
- [Contributing](#contributing)
- [License](#license)

## Why this project

Plenty of tools answer "which directory is the largest". This Skill answers the next question: **of the things taking up space, which can be deleted, how, and what happens if you do.**

It is built for agents, not as another GUI analyzer. The whole workflow lives in `SKILL.md`; an agent reads it and decides how to scan, how to grade, and how to act. The 22 Python scripts are the tools it calls — you do not type them by hand.

The author's direct motivation: a cleanup tool that an agent can drive directly and that remembers its conclusions across rounds.

**Optional full Windows audit.** Once local recording is enabled and the source is verified, round 1 writes every directory of 20 MB or more into `state/registry.json`; round 2 starts from the incremental list produced by `registry.py diff` instead of re-reading everything. Without that layer, the same path shows up as a "new finding" every round and gets analyzed again.

0.4.0 adds a second layer: trust. Every number carries its own time, source, scope and confidence; "should this be cleaned" and "can it be cleaned right now" are two separate dimensions; and a verified re-scan separates path reductions from changes in volume free space.

## Quick start

Requirements:

- Python 3, standard library only, no `pip install`
- Windows and macOS support native scans. See the [Mac validation notes](references/macos-review.md). Finder moved and restored a disposable file on an authorized Mac. The first-use prompt remains untested. Linux supports offline analysis.
- Optional: Everything's `es.exe` or WizTree's `WizTree64.exe` — scans are much faster with either

The repository ships no installer. Put the whole directory into your agent's skills path; on the machine this was developed on it lives at `~/.agents/skills/storage-analyzer`.

### Read-only macOS analysis

Run this from the repository root. The command prints the path to the local report.

```sh
python3 storage_analyzer.py analyze --live
```

For a file inventory and growth comparison, keep the first report and repeat the scan later in the same shell.

```sh
run_dir=$(mktemp -d)
python3 storage_analyzer.py analyze --roots ~/Downloads --history-mode record --inventory-out "$run_dir/files.csv" --out-dir "$run_dir/first"
python3 storage_analyzer.py analyze --roots ~/Downloads --previous "$run_dir/first/report.html" --out-dir "$run_dir/second"
```

Select one or more non-overlapping paths, for example `--roots ~/Downloads "/Volumes/My Disk/Projects"`. The default list shows the 40 largest direct children per root. Use `--top 80 --min-mb 10` to change the list. File statistics still cover all regular files read. The optional `--inventory-out` CSV contains full paths and requires a new file outside the scan roots.

The default summary uses allocated space. Selected scans use logical bytes per path and skip symlinks and nested mounts. Both have partial coverage. Comparisons require successful scans, matching root identities and thresholds, and a later measurement. Only matching paths of the same type receive deltas.

To keep the original directory summary, use these commands for a single scan in a fresh directory.

```sh
run_dir=$(mktemp -d)
python3 scripts/scan.py --out "$run_dir/scan.json"
python3 storage_analyzer.py analyze --scan "$run_dir/scan.json" --out-dir "$run_dir/report"
```

The Mac scanner selects locations and applies size and count thresholds. Candidate totals include items awaiting review. Measure space changes separately after cleanup. Check reports for private paths before sharing.

### Windows full-drive analysis

Use a new output directory. This optional Windows workflow assumes permission to record state, all fixed drives scanned successfully and matching local origin records. Pass all original CSVs. Run `registry.py baseline` and `audit.py commit` with the same `--scan` and `--csv` inputs only after review. For a single drive or partial results, skip the full-drive archive.

```sh
# 0. Environment check (read-only, tens of seconds)
python scripts/environment.py --drives C,D --out "%TEMP%\storage_env.json"

# 1. Scan all fixed drives; writes one JSON plus one CSV per drive
python storage_analyzer.py analyze --live --detail deep --history-mode record --with-json --out-dir "%TEMP%\sa-round"

# 2. Pick the audit depth, then run the incremental audit (pass every CSV)
python scripts/audit.py plan --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --scan "%TEMP%\sa-round\analysis.json"
python scripts/rules.py  --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --out "%TEMP%\rules_hits.json"
python scripts/orphan.py --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv" --min-mb 50 --out "%TEMP%\orphans.json"
python scripts/apps.py   build --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"
python scripts/registry.py diff --scan "%TEMP%\sa-round\analysis.json" --csv "%TEMP%\scan_C.csv" "%TEMP%\scan_D.csv"

# 3. Probe candidates, review the temporary analysis JSON and build one offline report
python scripts/probe.py --paths "<candidate>" --env "%TEMP%\storage_env.json" --out "%TEMP%\probe.json"
python scripts/build_report.py "%TEMP%\sa-round\analysis.json" report.html --env "%TEMP%\storage_env.json" --probe "%TEMP%\probe.json"
```

Use `--with-json` in a temporary directory to draft the analysis, then review the proposed classifications and pass the reviewed file as `storage_analysis.json`. The schema is in the header comment of `scripts/build_report.py` and in [references/report-data-contract.md](references/report-data-contract.md).

## Usage

```mermaid
flowchart LR
    A[environment.py<br/>env check] --> B[scan.py<br/>full scan]
    B --> C[scan_C.csv / scan_D.csv<br/>path,size]
    C --> D[audit.py depth<br/>rules / orphan / apps / registry]
    D --> E[probe.py<br/>execution state]
    E --> F[analysis JSON]
    F --> G[server.py<br/>local report server]
    G --> H[browser<br/>trash / authorized delete]
    H --> I[verify.py<br/>re-scan and verify]
```

**Automatic data-source fallback**: Everything → WizTree → a full `os.scandir` walk. All three export the same `path,size` CSV, so downstream aggregation is identical. `--source` forces one of them.

**Scan confidence** lives in the `coverage` field: `complete` / `partial` / `limited` / `suspect`, plus `reused` when an existing CSV was reused. `suspect=true` means the file count is 0 while the disk is in use — never base a cleanup decision on that result.

**Three tiers** (cleanup nature):

| Tier | Meaning | Available in the browser |
|---|---|---|
| 🟢 Auto-cleanable | Pure cache, temp files, leftover installers, regenerable | Move to Recycle Bin (permanent delete only with `--allow-rm` + per-path grant) |
| 🟡 Needs judgment | Contains user data or costs something to decide | Move to Recycle Bin / open folder |
| 🔴 Handle with care | You may want it, but do not delete by hand — uninstall properly | Open folder |

**Execution state** (a second, independent dimension measured by `probe.py`): `likely_available` / `in_use` / `permission_blocked` / `pending_restart` / `user_keep` / `unknown`. A green item can still be temporarily unavailable because a process holds it; the report says why instead of pretending otherwise.

Actual output from the report server (counts vary with the scan):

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

The server binds `127.0.0.1` on a random port with a fresh token per session. Stop the server and the browser buttons plus every grant stop working immediately; `--status` reports whether the last session is still alive.

## Runtime behavior

- **Service lifecycle**: startup writes `state/server.json` (pid / port / session / report / flags). Ctrl+C or closing the window invalidates buttons and grants. If the process died, `--status` still shows the last session; a restart gets a new port and token.
- **Grants are not persisted**: L2 grants live in process memory and are bound to the report fingerprint + exact path + TTL (default 600 s) + single use. A new report, a restart, or a timeout all require granting again. Check-and-consume is one atomic `claim()` under a lock, so concurrent requests for the same path admit only one.
- **Old reports never apply to a new scan**: once the report fingerprint changes, old pages and old grants get 403.
- **Intermediate CSVs**: `scan_<drive>.csv` must stay until the report is delivered (incremental audit and re-scan need it). They stay reusable for `--reuse-csv` for 24 hours by default; delete them only after the user confirms no re-scan, and only the `scan_*.csv` / `scan_*.csv.wiz` files this tool created.
- **Multiple reports**: run one server instance per report. Otherwise an old page can act on paths from a new report.
- **Cross-shell**: `python` or `py -3` on Windows, `python3` on macOS; replace `%TEMP%` with `$TMPDIR` or `/tmp` in bash.

## Configuration

Environment variables:

| Name | Required | Default | Description |
|---|---|---|---|
| `STORAGE_ANALYZER_STATE` | No | `<repo>/state` | Overrides the state directory (`registry.json`, `audit.jsonl`, `server.json`) |
| `STORAGE_ANALYZER_WIZTREE` | No | auto-detected | Path to the WizTree executable, for the portable build |
| `TEMP` / `TMP` | No | system temp | Where the intermediate scan CSVs are written |

Main `scan.py` flags:

| Flag | Default | Description |
|---|---|---|
| `--drives` | all fixed drives | Comma separated, e.g. `C,D` |
| `--source` | `auto` | `auto` / `everything` / `wiztree` / `walk` |
| `--wiztree-admin` | off | Export through an elevated path, covers protected directories |
| `--reuse-csv` | off | Reuse existing CSVs, skip the export phase (identity and age are validated) |
| `--max-csv-age` | `24` | Maximum age in hours for reused CSVs; older ones are rejected |
| `--min-dir` | `10` | Minimum MB threshold for directory aggregation |
| `--top` | `80` | Cap on items per output group |
| `--out` | empty | Write JSON to a file; stdout when empty |

Main `server.py` flags:

| Flag | Default | Description |
|---|---|---|
| `--allow-rm` | **off** | Open L2 permanent deletion; still requires a per-path grant in the browser |
| `--no-allow-rm` | — | Explicitly disable permanent deletion (already the default) |
| `--read-only` | off | L0: open-folder only, no deletion |
| `--grant-ttl` | `600` | Grant lifetime in seconds |
| `--allow-root PATH` | `%USERPROFILE%` and the two `Program Files` roots | Extra allowed root, repeatable |
| `--port` | `0` | Listen port, 0 means random |
| `--no-browser` | off | Do not open a browser on start |
| `--status` | — | Print the previous session state (pid / port / alive) and exit |
| `--template` | `v4` | Choose `v4` or `classic` for the landing page |
| `--inspection` | empty | Output of `inspector.py all` from this scan |
| `--scan` / `--env` / `--probe` | empty | This round's scan / env / probe JSON for time basis and execution state |

Other scripts:

| Script | Main flags |
|---|---|
| `environment.py` | `--drives`, `--candidates`, `--timeout`, `--out` |
| `probe.py` | `--paths`, `--env`, `--max-files`, `--max-depth`, `--no-write-probe`, `--out` |
| `inspector.py` | `types` / `big` / `apps` / `userdata` / `caches` / `tree` / `risk` / `denied` / `all`; `--csv`, `--path`, `--depth`, `--min-mb`, `--timeout`, `--out` |
| `audit.py` | `plan` / `commit`; `--mode`, `--csv`, `--scan`, `--force`, `--out` |
| `growth.py` | `--csv`, `--days`, `--min-mb`, `--registry`, `--audit-log`, `--out` |
| `verify.py` | `snapshot` / `compare`; `--paths`, `--drive`, `--before`, `--out` |
| `act.py` | `--report`, `--mode trash|open`, `--paths`, `--allow-root`, `--yes` (no rm) |

Always prefer `--out`. PowerShell's `>` writes UTF-8 with a BOM, and `json.load` then fails outright.

## Project structure

```text
storage-analyzer/
├── SKILL.md              # Skill entry: workflow, rules, progressive-disclosure index
├── scripts/
│   ├── scan.py           # Full scan, data-source fallback, JSON + CSV output
│   ├── environment.py    # Pre-scan environment check (read-only)
│   ├── probe.py          # Execution-state probing (locks / permissions / reboot)
│   ├── rules.py          # Rule engine: grouped cleanup candidates
│   ├── orphan.py         # Uninstall residue: data directory present, app gone
│   ├── apps.py           # App registry and the "unreviewed" list
│   ├── registry.py       # Cross-round archive: baseline / diff / mark / stats + size samples
│   ├── audit.py          # Adaptive audit: light / standard / full
│   ├── growth.py         # Growth monitoring and proactive suggestions
│   ├── inspector.py      # Deep analysis: types / big files / apps / user data / caches
│   ├── drilldown.py      # Single-directory drill-down (live / inventory modes)
│   ├── inventory.py      # CSV parsing, directory tree, file-type and app profiles
│   ├── contracts.py      # Data contracts and the mutually exclusive space ledger
│   ├── device_info.py
│   ├── report_model.py   # Report normalization: two dimensions + ledger + time basis
│   ├── build_report.py   # Inject analysis JSON into the template, emit static report
│   ├── server.py         # Local report server + four-level permission API
│   ├── act.py            # CLI execution entry (trash / open only)
│   ├── safety.py         # Single safety layer: path checks, L3 protection, snapshots, grants
│   ├── verify.py         # Before/after measurement and verification
│   ├── history.py        # "New finding / resurrected" badges in the report
│   ├── statefile.py      # Atomic state writes and cross-process locks
│   └── report_util.py    # Escaping before template injection
├── references/           # 20 reference documents, split by scenario
├── assets/
│   ├── report_v4.html
│   └── report_template.html
├── tests/                # unit tests + render smoke + benchmark script
└── state/                # Runtime state, ignored by .gitignore
```

## Development

```sh
# Syntax check (the one CI runs)
python -m py_compile scripts/*.py

# Unit tests: environment-dependent skips (real Recycle Bin / symlink privileges / missing node)
python -m unittest discover -s tests -v

# Benchmarks (optional; creates a synthetic inventory of up to 225 MB)
python tests/bench.py --rows 100000,1000000,3000000
```

CI lives in `.github/workflows/tests.yml`: Ubuntu + Windows + macOS matrix, Python 3.11, running exactly those two commands.

Real Recycle Bin cases run only with `SA_REAL_RECYCLE=1`, and they leave test entries in your Recycle Bin. The template render smoke test needs `node` and is skipped when it is missing.

**Measured performance** (synthetic inventory, Windows 11 / Python 3.12, see [docs_bench.md](docs_bench.md)):

| Rows | Read | Tree build | Multi-dim aggregation | Peak tree memory |
|---|---|---|---|---|
| 100,000 | 0.04 s | 0.26 s | 0.62 s | ~0.1 MB |
| 1,000,000 | 0.45 s | 2.68 s | 5.21 s | ~0.1 MB |
| 3,000,000 | 1.25 s | 8.22 s | 16.01 s | ~0.1 MB |

The table holds the directory tree fixed at 552 nodes. Memory depends on the number and depth of directories. See the [distribution benchmarks](docs_bench.md).

## FAQ

**The scan reports 0 files but the disk is clearly full?**
`scan.py` compares "0 files" with "disk in use" and sets `coverage.suspect=true` and `partial=true` when they contradict. Usual causes are the index tool not running or insufficient permissions. Check `fallback_reasons`, re-scan, and do not act on that result.

**What if neither Everything nor WizTree is installed?**
It falls back to a full `os.scandir` walk. It works, but a million files takes tens of minutes. With either index tool, a single drive usually takes a dozen seconds.

**Some items have no "Move to Recycle Bin" button?**
Open **文件操作** on the local server. Offline reports are read-only. In the classic view, the item may lack `trash_paths`, or its path is outside the allowed roots. When the execution state is `in_use` / `permission_blocked` / `pending_restart` the button is still there, but the card shows the blocking process or reason; a failed click reports per-item errors and never degrades to a more dangerous operation.

**Clicking "delete permanently" returns 403?**
Permanent deletion is off by default in 0.4.0. Either the server was started without `--allow-rm`, the confirmation phrase was wrong, the grant expired (600 s default), the report changed (fingerprint), or the server restarted (grants are in-memory). Grant again in the browser; do not work around it.

**Can I still click delete on the previous report?**
No. After a restart or a report change, old buttons and grants are invalid. Start the server again and open the new URL; `--status` shows whether the last session is alive.

**`--reuse-csv` says the inventory is too old?**
Only inventories younger than 24 hours are reused by default (`--max-csv-age`). You can widen it explicitly, but the result is marked `reused` and `complete=false` — it is not full coverage.

**Reading the JSON in PowerShell fails with `Unexpected UTF-8 BOM`?**
`>` writes UTF-8 with a BOM. Use each script's `--out` flag instead; they write UTF-8 without a BOM.

## Known limitations

- **Linux is unsupported**: `scan.py` returns `unsupported_platform` there.
- **macOS** default summaries cannot establish growth. Use `--roots` and the original previous report for comparisons. Windows Restart Manager and Windows update or reboot checks are unavailable on Mac. Missing evidence yields `unknown`.
- **Blind spots without admin rights**: a normal-privilege WizTree export cannot read `WindowsApps` and similar protected directories, and then `coverage.limited=true`. Volume Shadow Copy storage (`System Volume Information`) is never readable, so totals show a gap.
- **L3 protection also blocks some real junk**: installers in Downloads, temp files on the Desktop, large folders under `Documents` can only be handled by hand. This is a deliberate trade-off — fewer deletions, fewer mistakes.
- **Probing has sampling limits**: large directories are sampled (200 files, depth 2), so a lock deep inside may be missed. `likely_available` only means "you can try now".
- **Rescan results** show logical path reduction, estimated allocation reduction and the signed change in free space on the measured volume separately. Moving files to the Recycle Bin can leave free space unchanged. Missing baselines and failed measurements are distinct from a measured zero.
- **No "one-click wipe everything"**: every cleanup needs an explicit path list and, for L2, a per-path grant.

## Contributing

File issues and suggestions at [Issues](https://github.com/ChenChen913/storage-analyzer/issues); pull requests are welcome.

For a new cleanup rule, add it to `RULES` in `scripts/rules.py` and add a test. The rule engine is the backstop for grouped cleanup — picking files by filename pattern by hand misses siblings.

## License

[MIT](LICENSE) © 2026 数字生命卡兹克 (Digital Life Kazike)

This repository is adapted from `storage-analyzer` in [KKKKhazix/khazix-skills](https://github.com/KKKKhazix/khazix-skills). Only that single skill is modified and published here; see [NOTICE](NOTICE) for attribution and the exact scope of changes.
