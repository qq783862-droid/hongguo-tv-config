# 红果 TV · Apple TV 客户端 —— 配置真源仓库

这是定案里「**唯一真源**」那个仓库的骨架。它**不是 App 代码**，只负责一件事：
把红果协议的易变参数做成一份可远程更新、可回滚、改动先过探针的纯数据配置。

配套定案：`../红果TV-AppleTV实现方案-20261204.md`

## 一句话架构

```
GitHub 仓库（本仓库，唯一真源）
   ├─ probe.py / diff.py   定时探针 + 上游参数 diff（观察面，不参与播放）
   ├─ gate.py              候选闸门：验证通过才合并
   └─ publish.sh           scp 原子替换 → https://guotv.uuyun.cn/config.json
                                  ↑
tvOS App 启动时异步 GET（3–5s 超时，失败静默沿用旧版）
   └─ 内置 bundled_config.json 最后兜底 → 断网照样开播
```

**没有常驻服务**：发布端点是复用已有境外服务器上的一个静态 JSON，
Actions 是离线定时任务。客户端内置兜底，所以这不是 C/S 配合。

## 目录

| 路径 | 用途 |
|---|---|
| `config/config.json` | **主配置**，发布到端点的就是这个 |
| `config/config.candidate.json` | 候选配置，改这里（闸门验证通过才合并到主配置） |
| `config/bundled_config.json` | App 内置兜底副本，随客户端打包，与主配置初始一致 |
| `scripts/common.py` | 共享工具：配置读写、字段严重度分组、拍平、轻量 HTTP |
| `scripts/probe.py` | L0 / L0P / L1~L3 探针（L0P 专查自有发布端点），失败三分类，连续复现才告警，写 `status.json` |
| `scripts/diff.py` | 4 个上游情报源的字段级参数 diff，出 `reports/YYYY-MM-DD.md` |
| `scripts/gate.py` | 候选闸门：协议类改动要求签名器可用且 L2/L3 跑通才放行 |
| `scripts/publish.sh` | scp 到服务器，`.tmp` → `mv` 原子替换 |
| `.github/workflows/config-sync.yml` | 一个 job 跑完探针 / diff / 闸门 / 发布 / 快照回写 |
| `deploy/nginx.conf` | 端点静态托管片段（独立子域名，只暴露 `/config.json`） |
| `NOTICE.md` | 上游 pin、取回日期、本地修改记录（可回滚） |
| `status.json` / `reports/` / `history/` | 探针状态、diff 报告、每版配置快照 |

## 本地验证（不需要 Xcode / Go / 联网）

```bash
python3 -m py_compile scripts/*.py
python3 scripts/probe.py --self-test      # 括号配平 / 失败分类 / 严重度分组
python3 scripts/diff.py --self-test       # 参数抽取 / 字段级 diff / 报告渲染
python3 scripts/gate.py --self-test       # 改动检测 / 协议类判定 / 签名闸门
python3 scripts/diff.py --offline         # 只用已存快照出报告
```

## 本地定时探针（launchd，备用方案 / 当前已停用）

> **当前主方案是 GitHub Actions。** 两边定时同为每小时 :17 / :47，同时跑会双写
> `status.json`、发双份告警，所以本地任务已停用：
> `~/Library/LaunchAgents/cn.uuyun.guotv.configprobe.plist` 已改名为 `.plist.disabled`，
> 双击安装入口已删除。若以后要恢复，把后缀改回 `.plist`，再执行
> `bash scripts/install_launchd.sh`；卸载内存中的任务用 `--uninstall`。

不依赖 GitHub / Actions / token，直接在 Mac 上每半小时跑一次探针（备用）。

- `scripts/probe_daemon.sh`：无人值守入口。只跑 `probe.py` 并把结果写回**同一个** `status.json`
  （必须写同一个文件，否则「连续 2 次才告警」的去抖会失效）；**不跑** diff / gate / publish，
  也不自动 commit —— 无人值守绝不碰发布链路。
- `~/Library/LaunchAgents/cn.uuyun.guotv.configprobe.plist`：`StartCalendarInterval` 每小时
  第 17、47 分各一次，`RunAtLoad` 立即跑一次，低优先级后台运行。
- `scripts/install_launchd.sh`：安装 / 查看 / 卸载。

```bash
bash scripts/install_launchd.sh             # 在本机「终端 App」里执行，注册并立即验证
bash scripts/install_launchd.sh --status    # 看任务状态、最近日志、告警标记
bash scripts/install_launchd.sh --uninstall # 停用
```

plist 已放在 `~/Library/LaunchAgents/`，**注销重新登录 macOS 也会自动加载**，无需敲命令。

产物（均已 gitignore）：

- `reports/launchd-probe.log`：每次一行 `[时间] rc=... {verdict...}`，超 512 KB 自动轮转
- `reports/ALERT.txt`：故障连续 2 次升级为 `alert` 时生成，恢复后自动删除；同时尽力发一条
  macOS 通知（设 `HG_PROBE_NO_NOTIFY=1` 可只落盘、不弹通知）

限制：LaunchAgent 只在**用户登录后**运行；Mac 关机 / 睡眠期间错过的不补跑，唤醒后跑一次。
将来若改用 GitHub Actions，先 `--uninstall` 停掉本地任务，避免两边同时写 `status.json`。

## 改配置的标准流程

1. 看 `reports/` 里最新的上游 diff 报告（**只出报告，不自动同步上游**）
2. 改 `config/config.candidate.json`（不要直接改 `config.json`）
3. 本地 `python3 scripts/gate.py --dry-run` 看决策
4. push → Actions 用候选跑一遍探针 → **通过才自动合并 + 发布到端点**
5. 客户端下次启动异步拉到 → 生效，**零发版**
6. 在 `NOTICE.md` 追加一条：pin / 日期 / 改了什么 / 为什么

回滚：`history/<sha>.json` 留了每版快照，`git revert` 或直接改回候选再走闸门。

## 三层自动化边界

| 层 | 内容 |
|---|---|
| **全自动** | 探针、diff、快照回仓库、候选验证、合并发布、客户端拉取、兜底回退 |
| **半自动** | 改配置（人写候选 + 闸门自动验证），人只在探针没过时介入 |
| **人工 + 发版** | 改 Go 核心 / 签名算法 / TestFlight —— 纯数据配置改不了逻辑，苹果也禁热更代码 |

## 签名器边界（必须知道）

`probe.py` 的 **L2/L3 需要 medusa 动态签名**（SM3 + 变体 protobuf + F13 分支 + 设备指纹），
这是客户端 Go 核心的职责，探针**不重复实现算法**。

探针通过 `HG_SIGNER_URL` 指向一个**探针专用**签名 sidecar：
`POST {"path","params","identity","sign"} → {"headers": {...}}`。
未配置时 L2/L3 明确标记 `skipped`（**不伪装成功**），且闸门会**拒绝**协议类改动发布。
这个 sidecar 只服务探针，**绝不放上 `guotv.uuyun.cn`**——那会把请求聚到自己 IP，变成风控单点。

## 首次上云（一键，推荐）

不需要在 GitHub 网页上填建仓表单。在本机「终端 App」里两步：

1. 打开 token 生成页（已预填权限，滚到最底点 **Generate token**，复制 `ghp_` 开头那串）：
   `https://github.com/settings/tokens/new?scopes=repo,workflow&description=hongguo-tv-config`
2. 执行 `bash scripts/setup_github.sh`，按提示粘贴 token。

目标仓库已预填为 `https://github.com/qq783862-droid/hongguo-tv-config`（已核实：Public、
空仓、默认分支 `main`）。脚本会校验 token → 取真实用户名 → **直接使用这个已建好的仓库，
绝不另建同名仓** → 设 remote → push → 手动触发一次 workflow → 打印 Actions 链接。
需要换目标时用 `HG_REPO_URL=https://github.com/<user>/<repo>.git bash scripts/setup_github.sh`。
token 只在进程内使用，不写进 `.git/config`、不入库，用完可在 GitHub 设置里撤销。
**不要把 token 发给任何人或提交到仓库。**

前提：`main` 分支的本地改动已 commit（脚本只 push 已提交内容）；仓库必须是 Public，
否则 schedule 不会按时执行。

## GitHub Secrets 清单

| Secret | 用途 | 必需 |
|---|---|---|
| `DEPLOY_SSH_KEY` | 发布用 SSH 私钥（**绝不进客户端包 / 不进仓库**） | 发布时必需 |
| `DEPLOY_USER` / `DEPLOY_DIR` | 服务器用户与静态目录 | 发布时必需 |
| `HG_SIGNER_URL` | 探针签名 sidecar 地址 | 协议类改动发布必需 |
| `NOTIFY_WEBHOOK` | 告警 webhook（企业微信 / Telegram） | 可选 |
| `GITHUB_TOKEN` | Actions 内置，用于拉上游源、回写快照 | 自动提供 |

config 仓库必须**公开**——私有仓会让客户端读配置也得带 token，等于把凭据塞进 App。

## 端点约束（guotv.uuyun.cn）

- 马来西亚境外地域，免 ICP 备案；域名与 HTTPS 证书已就绪
- **独立子域名 + 独立站点**，目录里只放 `config.json`，不与同机其他业务混
- 只做静态 GET，**绝不顺手放签名 sidecar / 取流代理**
- `Content-Type: application/json`、`Cache-Control: no-cache`
- certbot 自动续期 + 端点探活纳入 P1 验收（证书到期会让所有客户端同时拉不到配置）
- 探针 **L0P** 会 GET 本端点的 `config.json`，校验 200 / 合法 JSON / `schema` 与必需字段齐全；
  证书过期、Nginx 挂了、文件被删或写坏，连续 2 次即升级告警（客户端此时只会静默沿用兜底配置）
- **P1 实测**：真实客厅宽带分时段（含 20:00–23:00）打端点 20–50 次；
  成功率 >95% 则单端点 + 内置兜底即可，明显不稳再加国内 COS 镜像，不提前加组件

## 合规

基于非官方授权接口，仅个人学习研究；不得绕过付费或权限保护措施；
探针低频单线程、独立身份、不带账号；GPL-3.0 衍生需开源。详见 `NOTICE.md`。
