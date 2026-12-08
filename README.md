# 本地多账号邮件工作台（修订版）

一个纯本地、纯前端 + 标准库 Python 服务的多账号邮件工作台，用于在公用电脑上安全地在
**客服甲 / 客服乙 / 客户箱 / 密送箱**之间切换。所有地址、邮件与投递均为**虚构样本**
（`*.example.test`），不连接任何真实邮件服务。

## 1. 旧版缺陷与本次修订

| 旧发布版问题 | 修订做法 |
| --- | --- |
| 刚显示未读清单就并行下载两个邮箱的全部正文（`Promise.all(['A','B'])` + 大聚合 JSON） | 冷开只取账号信息与**当前箱摘要**；正文仅在点击某封时按 `/api/mail/<箱>/<编号>` 单独拉取 |
| 切换后前一个邮箱晚到的正文会填进当前阅读区，并成为下载/回复对象 | 每次切箱/换信推进会话号并 `AbortController` 中止在途请求；响应回来后校验会话与当前箱，失效即丢弃，不渲染、不成为操作对象 |
| 两箱邮件同名（都叫“补寄申请”）时正文/附件易串 | 缓存键、正文、附件下载全部带 `箱/编号` 归属，按各自数据文件提供 |
| 已读边界不清 | 已读拆为独立的 `POST /api/read/<箱>/<编号>`，**只有正文真正渲染（打开）后**才落账；切箱、看摘要、收发送回执都不改动任何副本 |
| 回复投递规则不明、密送可能收到回复 | 服务端统一构造信封：单回只投原发件人；回全投公开地址并排除当前发件账号；密送地址不出现在任何回复信封中 |
| 各收件箱副本混在一个数组 | 每个收件箱持有独立副本并持久化到 `records/state.json`，互不影响 |

## 2. 目录结构

```
.
├── data/
│   ├── lab.json            # 账号、原信信封、邮件归属、各接口延迟（复现竞态）
│   └── mail/               # 每封邮件独立的正文 JSON（含 proof 填充）与附件 .txt
├── server/lab.py           # 标准库 HTTP 服务：静态托管 + API + 延迟注入 + 状态持久化
├── site/
│   ├── index.html          # 工作台界面
│   └── app.js              # 懒加载、会话号竞态隔离、按箱缓存、下载与回复
├── tests/
│   ├── run-checks.mjs      # Playwright 浏览器验证（7 场景 45 断言）
│   └── run.sh              # 一键运行验证
├── records/                # 浏览器记录（HAR/trace/截图/下载/流量汇总/状态）
├── Dockerfile
└── docker-compose.yml
```

## 3. 本地启动

### 方式 A：直接用容器自带 Python（无第三方依赖）

```bash
/opt/python-3.12/bin/python3 server/lab.py --port 8000
# 打开输出的 http://127.0.0.1:8000 ；端口传 0 则随机分配
```

### 方式 B：Docker / Compose（一键启动）

```bash
docker compose up --build
# 浏览器访问 http://127.0.0.1:8000
```

> 说明：当前交付容器内没有 Docker 守护进程，因此 Dockerfile/Compose 已交付但未在本容器内
> 实际构建；已用与容器 `CMD` 等价的 `python3 server/lab.py --host 0.0.0.0 --port 8000`
> 验证可启动、页面与接口均返回 200。

### 测试账号（全部为虚构样本地址）

| 视图 | 名称 | 地址 |
| --- | --- | --- |
| 甲箱 | 客服甲 | `agent-a@example.test` |
| 乙箱 | 客服乙 | `agent-b@example.test` |
| 客户箱 | 客户箱（原发件人） | `customer@example.test` |
| 密送箱 | 审计密送 | `audit-bcc@example.test` |

样本原信：客户箱发往公开收件人客服甲、客服乙，并密送密送箱；主题“补寄申请”。
甲、乙两箱各有两封同名邮件（A1/A2、B1/B2），各自带独立附件 `*.txt`。

### 重置数据

```bash
curl -X POST http://127.0.0.1:8000/api/reset
```

## 4. 接口与投递规则

- `GET /api/accounts`：账号与原信公开信封（不含密送地址以外的多余信息）。
- `GET /api/inbox/<A|B>`：**仅摘要**（编号、id、主题、未读/已读、有无附件）+ 本箱回复副本，无正文。
- `GET /api/mail/<箱>/<编号>`：单封正文（含 proof 完整性填充），纯读取、**不记已读**。
- `POST /api/read/<箱>/<编号>`：正文打开后单独记本人副本已读。
- `GET /api/attachment/<箱>/<编号>`：下载该箱该封归属的附件。
- `POST /api/send`：受理回复，body `{box,n,id,mode:"single"|"all",text}`。
  - 单回：收件仅 `customer@example.test`，无抄送。
  - 回全：收件 `customer@example.test`，抄送另一公开客服，**排除当前发件账号**。
  - 两种回复都**不会**出现在密送箱；密送箱只持有原信密送副本。
- `GET /api/copies/from`、`/api/copies/bcc`：客户箱 / 密送箱视角副本。

延迟在 `data/lab.json` 的 `delay_ms` 中配置（如甲箱首封正文 420ms），用于稳定复现
“旧正文未返回即切箱”的竞态。

## 5. 浏览器验证（验证方式与实测结论）

### 运行

```bash
bash tests/run.sh
```

脚本会自动启动服务、为每个场景创建**全新（空缓存）浏览器上下文**，用预装 Chromium
（Playwright 1.65.1）执行，并把记录写入 `records/`。最近一次实测结果：

```
=== 45 passed, 0 failed, 45 total ===
```

### 七个验证场景

1. `s1-cold-open`：导航到未读清单可操作且稳定；不预取正文、不预取乙箱。
2. `s2a-only-first`：空缓存只读第一封，仅首封记已读、第二封仍未读。
3. `s2b-open-second`：再开第二封，两封正文都能实际打开、请求各自独立。
4. `s3-race-switch`：甲箱首封正文未返回即切乙箱；晚到的甲箱正文不覆盖乙箱，乙箱可继续
   阅读、下载附件、回全，操作对象始终是乙箱 B1。
5. `s4-same-name-ownership`：两箱同名邮件的正文与附件各自归属正确。
6. `s5-reply-routing`：单回/回全信封、客户箱与另一客服箱副本、密送箱边界。
7. `s6-read-boundary` / `s7-same-box-race`：反复切箱不改变已读；同箱快速换信时旧请求被中止、
   阅读区与下载/回复对象锁定在新选中的邮件。

### 关键实测数据（Playwright 实测响应体，单位字节）

| 口径 | 实测 | 说明 |
| --- | --- | --- |
| 冷开邮件资料响应体 | **845 B**（上限 24 KiB = 24576 B） | `/api/accounts` 552 + `/api/inbox/A` 293，未取任何正文 |
| 冷开 HTML | 3326 B | 另记，不计入 24 KiB |
| 冷开程序脚本 | 12084 B | 另记，不计入 24 KiB |
| 只读首封的增量传输 | 15190 B | 正文 A1 14856 + 记已读 40 + 摘要刷新 294 |
| 再开第二封的请求 | `/api/mail/A/2` 29256、`/api/read/A/2` 46 | 第二封独立请求，等待约 225–235ms |
| 竞态被中止请求 | `/api/mail/A/1` 状态 `-1`（`net::ERR_ABORTED`） | 见 s3/s7 的 HAR |

### 浏览器记录位置

- HAR（响应体内联，可直接导入 DevTools）：`records/har/s1…s7.har`
- Trace（含快照/截图）：`records/traces/*.zip`，用预装 Playwright 打开：
  `NODE_PATH=/opt/node-22/lib/node_modules /opt/node-22/bin/npx playwright show-trace records/traces/s3-race-switch.zip`
- 截图：`records/screenshots/*.png`
- 实测下载附件：`records/downloads/B1.txt`（内容 `B1 original`）
- 逐请求流量与汇总：`records/traffic.json`、`records/traffic-summary.json`
- 完整断言日志：`records/check-run.log`

### 人工核对要点

- 甲箱打开 A1 → 切到乙箱：乙箱仍全部未读；乙箱打开 B1 后只有 B1 已读，甲箱 A1 不被记已读。
- 乙箱回全 B1：回执收件为客户箱、抄送客服甲，无客服乙、无密送箱；客户箱与甲箱出现副本，密送箱仍只有原信。
- 甲箱单回 A1：回执仅客户箱，乙箱与密送箱都收不到。

## 6. 备注

- 已读与副本状态持久化在 `records/state.json`，删除该文件或调用 `/api/reset` 即恢复初始未读。
- 全程仅使用 Python 标准库与预装的 Node/Playwright，无需联网安装运行时依赖。
