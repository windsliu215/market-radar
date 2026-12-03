# Market Radar — 每日美股盘前 / 早报（全自动、云端推理）

一条 GitHub Actions 流水线，每天两次给你发一份中文美股简报：**确定性数据层**（行情+宏观+事件日历+规则打分）+ **LLM 解读层**（可换任意 OpenAI 兼容模型，默认 DeepSeek）。

## 它每天做什么

| 时间（北京） | 时间（美东） | 内容 |
|---|---|---|
| 07:00 | 前一交易日收盘后 | **早报**：隔夜美股、未来两周事件、regime 打分与失效条件 |
| 21:30 / 22:30（夏令时/冬令时） | 08:00（开盘前 1h） | **盘前**：同上 + 当日事件与关注清单 |

推送渠道：**邮件 + 企业微信群机器人**（两个都发，任一失败不影响另一个）。

## 结构

```
radar.py        抓数（Yahoo 行情 / FRED 宏观 / TradingView 日历 / Fed FOMC）→ snapshot.json
report.py       确定性简报：6 维打分、事件表（北京时间+美东）、失效条件 → brief.md
llm.py          LLM 解读层（OpenAI 兼容；数字回验，防编造）→ 追加第 5 节
notify.py       邮件（SMTP）+ 企业微信（markdown，自动分片）
pipeline.py     守卫（时区/夏令时/休市）→ 抓数 → 简报 → 解读 → 推送 → 归档
reports/        历史台账（自动 commit，按年/月归档）
```

设计原则：**LLM 挂了也必须有一份完整日报**。所有事实来自 `report.py`，LLM 只能解释不能引入数字；`llm.verify_numbers()` 会把答案里的小数逐个回到简报文本里核对，对不上就重试一次，仍对不上就在报告里显式标注。

## 一次性配置

1. 建一个**私有**仓库（例如 `windsliu215/market-radar`），把本目录 push 上去。
2. 仓库 **Settings → Secrets and variables → Actions** 添加：

| 类型 | 名称 | 说明 |
|---|---|---|
| Secret | `DEEPSEEK_API_KEY`（或 `LLM_API_KEY`） | DeepSeek 平台 key；换 OpenAI/其他就配 `LLM_API_KEY` |
| Secret | `SMTP_HOST` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASS` | 例：`smtp.qq.com` / `465`（SSL）或 `587`（STARTTLS）；QQ/163 用**授权码**当 `SMTP_PASS` |
| Secret | `MAIL_TO` / `MAIL_FROM` | 收件人（多个用逗号）/ 发件人 |
| Secret | `WECOM_WEBHOOK` | 企业微信群 → 添加机器人 → 复制完整 Webhook URL |
| Variable | `LLM_BASE_URL` / `LLM_MODEL` | 可选，默认 `https://api.deepseek.com` / `deepseek-chat` |
| Variable | `WECOM_WEBHOOK_MENTION` | 可选，`@all` 或手机号（首条消息里 @） |

3. Actions 页面点 **Run workflow**，`mode` 选 `now` 先试跑一次（不看时间守卫），确认邮件和群消息都到。

## 常用操作

```bash
# 本地试跑（不推送、不发消息）
python pipeline.py now            # 强制跑完整流程
DRY_RUN=1 python pipeline.py now  # 渲染但不发送
python report.py                  # 只重算规则简报
```

改判断口径：编辑 `report.py` 顶部 `EVENT_MAP`（事件→类别→强于预期对股市方向）和 `score()` 里的阈值权重。
改推送内容长度：企业微信单条上限 4096 字节，`notify._chunks()` 默认按 3600 分片。

## 时区 / 休市（已自动处理）

- 早报 cron `0 23 * * 0-4`（UTC），对应北京周一至周五 07:00。
- 盘前 cron 两条：`0 12 * * 1-5`（EDT）和 `0 13 * * 1-5`（EST）。`pipeline.decide()` 检查**当前美东时间是否落在 07:40–09:20**，不落在窗口内的那条自动 `exit 3`（工作流视为成功跳过）。夏令时切换不需要改任何配置。
- 休市日由 `pipeline.nyse_holidays()` 按规则**每年自动算**（含 Good Friday、Juneteenth、周末顺延），不需要维护清单。
- GitHub Actions 的 cron 有 0–15 分钟排队延迟，窗口留了 20 分钟余量；需要秒级准时请改本地计划任务。

## 定时可靠性：GitHub cron 不触发时的兜底

本仓库的 `on.schedule` 出现过 **连续 2 天、8 条 cron 表达式、0 次触发**的情况：`workflow_dispatch` 正常、
`gh api "repos/.../actions/runs?event=schedule"` 的 `total_count` 恒为 0、GitHub Status 显示 Actions operational。
为了不再出现「早上 7 点没收到」，做了三层兜底：

| 层 | 机制 | 生效条件 |
|---|---|---|
| 1 | GitHub 自带 cron（每个时点 2–3 条） | GitHub 调度正常时 |
| 2 | **本机 Windows 任务计划**：`scripts/trigger_cloud.bat` 调 `gh workflow run`（3 秒，不含计算） | 电脑开机且在线 |
| 3 | 本机直接跑完整流水线（`trigger_cloud.bat` 在 dispatch 失败时自动 fallback，需代理在线） | GitHub 不可达 |

已注册的计划任务（周一至周五，均开启「错过就补跑」+「唤醒计算机」）：

```
MarketRadar_AM_0700   07:00   gh workflow run radar.yml -f mode=auto
MarketRadar_AM_0730   07:30   备份
MarketRadar_PRE_2050  20:50   夏令时/冬令时都落在美东 07:50-08:50 窗口内
MarketRadar_PRE_2110  21:10   备份
```

重复触发不会重复发：`pipeline.decide()` 检查 `reports/…/<日期>-<am|pre>.md` 是否已存在，存在就 `exit 3`。
早报窗口放宽到 **北京 07:00–11:00**，晚到（例如 09:30 才开机）也能补发当天那份。

检查计划任务：

```powershell
Get-ScheduledTask -TaskName MarketRadar_* | Select TaskName, State
Get-ScheduledTaskInfo -TaskName MarketRadar_AM_0700
Get-Content "$env:USERPROFILE\invest-radar\logs\trigger.log" -Tail 20
```

要让第三方 cron 服务（cron-job.org / Cloudflare Worker）兜底，只需让它 POST：

```
POST https://api.github.com/repos/windsliu215/market-radar/actions/workflows/radar.yml/dispatches
Authorization: Bearer <fine-grained PAT, Actions: write>
{"ref":"main","inputs":{"mode":"auto"}}
```


### 用第三方 cron（cron-job.org）做第三层兜底

GitHub 的 `schedule` 在这台账号上一直不投递，所以用外部调度器直接打 dispatch 接口，完全不依赖本机开机。

**第 1 步：建 fine-grained PAT（只在网页做，API 建不了）**

1. https://github.com/settings/personal-access-tokens/new
2. Token name: `market-radar-cron`；Expiration: 90 天
3. Resource owner: `windsliu215`；Repository access: **Only select repositories** → 只勾 `market-radar`
4. Permissions → Repository permissions → **Actions: Read and write**（其余留 No access）
5. Generate token，复制 `github_pat_...`（只显示一次）

**第 2 步：在 cron-job.org 建任务**

| 字段 | 值 |
|---|---|
| URL | `https://api.github.com/repos/windsliu215/market-radar/actions/workflows/radar.yml/dispatches` |
| Method | `POST` |
| Header 1 | `Authorization: Bearer github_pat_xxx` |
| Header 2 | `Accept: application/vnd.github+json` |
| Header 3 | `Content-Type: application/json` |
| Body | `{"ref":"main","inputs":{"mode":"auto"}}` |
| 成功判定 | HTTP **204** |
| 时间 | 每天 07:00、07:30、20:50、21:10（时区选 Asia/Shanghai） |

**第 3 步：本机验证一次**（PowerShell，把 TOKEN 换成你的）

```powershell
$h = @{ Authorization = "Bearer $env:GH_PAT"; Accept = "application/vnd.github+json" }
$b = '{"ref":"main","inputs":{"mode":"auto"}}'
Invoke-WebRequest -Method POST -Headers $h -Body $b -ContentType "application/json" -Uri `
  "https://api.github.com/repos/windsliu215/market-radar/actions/workflows/radar.yml/dispatches" -UseBasicParsing
```

返回 204 就通了。之后 GitHub cron / 本机任务 / 外部 cron 三路并存也没关系：守卫 + 归档去重保证一个时点只发一条。
## 故障排查
## 故障排查

| 现象 | 原因 / 处理 |
|---|---|
| 工作流成功但没收到消息 | secrets 没配齐 → 日志里 `[notify]` 会打印 `skipped` 及缺哪个变量 |
| 企业微信收不到 | Webhook 失效/机器人被移出群；或内容超 4096 字节（已自动分片） |
| `AI 解读未生成` | LLM 调用失败（key 错/额度用尽），第 1–4 节不受影响 |
| 报告里出现 `数据缺口` 警告 | 某个源抓取失败（Yahoo 偶发），相关阈值请以盘中实时值复核 |
| 明明该发却没发 | 看日志 `[guard]` 行：可能是窗口不对或当天休市 |

## 本地运行时（可选）

公司内网才能访问的内部 LLM 网关也能用同一套代码：`LLM_BASE_URL` 指向内网网关 + `LLM_API_KEY` 用内网 key，然后本地跑 `python pipeline.py now`。但**这些内网凭据绝不能出现在 GitHub 仓库或 Actions secrets 里**。

_Educational analysis only, not investment advice._