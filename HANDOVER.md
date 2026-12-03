# 知前带后 · 项目交接文档（HANDOVER）

> **更新时间**：2026-11-30 23:05（Asia/Shanghai）
> **更新依据**：逐文件核查当前磁盘、数据库、测试与真实 API 调用结果，不依赖对话记忆
> **一句话现状**：Node 原型 v3.4 已完成；正式 Django + MySQL 项目完成 **第 1～8 步**（环境 / 地基 / 身份额度 / 业务接口 / 先试着 / 广场 / 敏感词 / 知乎真实联调）。`stage=4 / version=0.7.0`，**25 项测试全过**，`_test` 后门已彻底删除。**知乎 Mock 与预置库全部移除**：`/api/excerpts` 真实调用知乎开放平台 `zhihu_search`，返回真人回答 + 原文链接（source=zhihu），换困惑必换资料；前端连接失败即停止、不再降级。**前端三模块布局 + v0.7 修复**：额度即时刷新、自定义下拉选中即更新、错误码人话化；广场取消困惑去重、新增可取消点赞与时间/赞数排序、列表展开动效；泡泡改为透明淡色肥皂泡质感，首轮缓缓飘上、第二轮起恢复原动效。**仅剩第 9 步 Ubuntu/阿里云迁移（已推迟）**。
> **本文地位**：当本文与旧 PRD/TDD、旧 README、长期记忆冲突时，**以本文 + 实际代码为准**。

---

## 0. 先看这一节：9 条红线（防止理解偏差）

| # | 红线 | 后果 |
|---|---|---|
| 1 | **`_test` 后门已于第 4 步彻底删除**：无 `test_views.py`、无 `ENABLE_TEST_API`/`TEST_API_ENABLED` 配置、无 `/api/_test/*` 路由 | 用户点名担心「模型幻觉忘删」。已用测试断言任何 `_test` 路由都 404；全局业务代码 0 命中（仅本文与防后门测试字符串里保留字样） |
| 2 | **当前 `dev=true`**：知乎检索/热榜 = **官方 HTTP API 真实直连**（密钥运行时从 zhihu-cli 凭据库读取），敏感词 = 本地词库，**DeepSeek 真实调用（有费用）**，DB = 本地 MySQL | `DEV_MODE` 只管本地开发便利，不再控制资料真伪；禁止再写任何 Mock Provider |
| 3 | **额度闸门已挂真实入口 `/api/excerpts`**：点一次「开始拆解」扣 1 次，全局 10 / 单会话 2，先全局后个人，429 + `QUOTA_GLOBAL_EXHAUSTED`/`QUOTA_SESSION_EXHAUSTED` | 泡泡与路径不再扣额度；超限前端显示「总额度不足」/「额度不足」，不偷偷降级 |
| 4 | **泡泡规则 = 4–6 环 / 每层固定 3 个气泡（2 具体处境 + 1「＋自定义」）**，`MAX_DEPTH=6 / MIN_AXES=4 / MAX_PRESET=2 / MAX_BUBBLES=3` | 旧记忆里的「3-6 个 / 5 preset」是 v2.x 过时信息，以 v3.4 为准 |
| 5 | **终止不提示**：`truncated` 恒 `false`、`note` 恒空；全链路禁止「终止 / 中途结束 / 第几环 / q 编号」字样 | 由 `logic.sanitize_result()` 强制；「是否中途结束」只静默存 `SearchRun.stopped`，绝不回显前端/日志/prompt |
| 6 | **知乎摘录全文不入库、不进广场正文**：广场详情只放标题 / 作者署名 / 来源 / 原文链接，点击跳原文 | `services.build_evidence_links()` 只保留 4 字段；测试断言详情里无 `summary` |
| 7 | **密钥绝不写进任何项目文件、日志、记忆**；`.env` 已 gitignore，用户曾主动拒绝分享其敏感内容 | 不要从对话/日志/旧 Demo 翻明文；正式部署前知乎 Secret 须换新 |
| 8 | **所有 Python 命令用绝对路径** `C:\Users\MoreMods\.conda\envs\FindYourPath\python.exe` | PATH 里的 `python` 是另一个 3.13 + Django 6.1.3，直接敲会串环境 |
| 9 | **第 8 步真实联调已完成**（用户明确要求真实测试）；第 9 步 Ubuntu/阿里云/nginx 已明确推迟 | 知乎额度会真实消耗，注意与线上共用 Secret 互抢额度；不擅自买资源 |
| 10 | **预置库与知乎 Mock 已整体删除**：`/api/excerpts` 真实请求 `zhihu_search`（source=zhihu，带原文链接），无 `seed.json`、无 `/api/seed`、无 `MockZhihuProvider` | 用户点名「换困惑答案不变」是错误；前端服务失败即停止，绝不降级到预置数据 |

> 表达风格：对话里用户说过「看不懂」长文，日常回复用大白话短句；本交接文档面向专业接手者刻意写详细。

---

## 1. 产品内核（不可擅改）

把说不出口的困惑变成可走的决策路径。**路线与人文关怀同屏**（关怀在路径下方伴生）。
流程：说出困惑 → 取同处境真人经历 → 第一次生成（意图分类 + 问题串）→ 泡泡澄清（树状）→ 第二次生成（路径 + 关怀）。
明确问题（概率/结果评估）走 `applyDirectRule` 直出，不给泡泡。「＋自定义」后继续预生成子树；「就此结束」至少两层。
资料链路 = **知乎开放平台按当前困惑实时检索**（`source=zhihu`，真人回答 + 原文链接）；`/api/model-excerpts` 是独立可选的 AI 要点接口，**不再自动兜底**。`runId` 防串台，`validEvidenceIds` 防引用不存在的编号。
**任何一步失败都停止并报错**，绝不静态预置导致换困惑答案不变。

---

## 2. 两个代码库

| | Node Demo（原型 v3.4，行为基准，不再开发） | Django（正式，当前唯一继续开发） |
|---|---|---|
| 路径 | `C:\Users\MoreMods\WorkBuddy\2026-11-22-21-51-35\知前带后\` | `C:\Users\MoreMods\Documents\WorkSpace\PythonProjects\DjangoProjects\FindYourPath\` |
| 端口 | 5173 | 8000 |
| 用途 | H5 三文件 + prompt + server.js 逻辑来源 | 全部业务 |

H5 两文件已复制进 `static/`（app.js / styles.css，seed.json 已删除），`index.html` 在 `templates/`（用 `{% static %}` 标签）。
前端接口地址已抽成 `app.js` 顶部的 `API_BASE = ''`（同源相对路径）；将来前后端分离只改这一个常量 + 后端开 CORS。
作者/时间筛选不用原生 `select` 弹层（内嵌预览会漂到左上角）：隐藏 `select` 存值，弹层挂到 `body` 用 fixed 定位（`enhanceSelects()`）。

**v0.6.0 三模块布局**（顶部 `module-tabs`）：
- **拆解困惑**（`coach`）= 原主流程（home 输入 → 弹窗 → result）；结果页新增 `publishBtn`「公开到广场」→ `POST /api/plaza/publish`（带 runId + excerpts + trail，不重新检索、不扣额度）。
- **困惑广场**（`plaza`）= `GET /api/plaza` 列表卡片；点开 = `GET /api/plaza/detail?id=` 详情弹层（路径步骤 / 分岔轨迹 / 原文链接，无摘录全文）；举报 = `POST /api/plaza/report`；本人卡片可撤回 = `POST /api/plaza/delete`。
- **我**（`me`）= `GET /api/quota` 身份 + 今日额度；轻量注册 `POST /api/register`（**带 CSRF**：`/api/session` 下发 csrftoken，前端 `X-CSRFToken` 头）；「我公开过的路径」以 sessionStorage 记录的 publish 返回 id 为准。
- ⚠️ 归属提示：后端广场 list/detail 统一返回 `author:"匿名"`、**不回显 owner id**，前端无法从接口判断「我的卡片」；`isMyPost()` 只认本浏览器会话内 publish 真实返回的 id，清浏览数据即失效——与匿名身份口径一致。若将来要跨设备看「我的」，需后端加过滤接口（现未做）。
- 广场/我两个视图切换时 `switchView()` 会隐藏步骤条、高亮对应 tab；拆解中途切走先 `cancelFlow()`。

**v0.7.0 用户反馈修复**（静态资源带 `?v=0.7.0`，必须强刷）：
- 首页额度三个时机刷新：初始化、切回 coach、`/api/excerpts` 闸门快照返回时立即上屏（`applyGateQuota()`），不再只在初始化拉一次。
- 自定义下拉 `enhanceSelects()` 选中后立即 `btn.textContent = ...` + `render()`，并按需重绘经历列表，不再「再展开一次才更新」。
- `errText()` 把 `QUOTA_SESSION_EXHAUSTED` / `QUOTA_GLOBAL_EXHAUSTED` / `INSUFFICIENT_BALANCE` 等内部码全部翻译成人话；后端中文 message 原样沿用，页面与运行日志不再出现内部代码。
- 广场**取消按困惑去重**（删除 `query_hash` 字段与去重查询）：同一困惑多次公开生成多张卡片，仅保留「同一条拆解记录不能重复公开」的 run 级幂等。
- 广场新增点赞：`POST /api/plaza/like`（toggle，可取消；`PlazaLike` 唯一约束 + 行锁防重复）；列表/详情回传 `likeCount` / `liked`；排序 `GET /api/plaza?sort=new|likes`（默认时间）；前端有排序切换与逐张展开动效，连点期间禁用按钮防重复请求。
- 泡泡改成半透明淡彩肥皂泡（径向渐变 + 白边 + 高光 + 深色字）；首轮 `first-round` 类用 `balloonRise` 缓缓飘上，第二轮起恢复原 `balloonIn`，选中时破泡动效显式覆盖首轮规则。

---

## 3. 环境（3 个坑）

| 项 | 事实 |
|---|---|
| Python | `C:\Users\MoreMods\.conda\envs\FindYourPath\python.exe`（3.11.18） |
| Django | 5.2.19 LTS；依赖 PyMySQL 1.2.4 / requests 2.34.2 / python-dotenv 1.2.4 |
| MySQL | 8.0.46，`MySQL80` 服务运行，库 `findyourpath`（utf8mb4） |
| mysql 客户端 | `C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe`（不在 PATH） |
| 时区 | `Asia/Shanghai`，`USE_TZ=True` |

坑 1：直接敲 `python` 会到系统 3.13 + Django 6.1.3；用绝对路径。
坑 2：`mysql` 客户端不在 PATH；用绝对路径。
坑 3：PyMySQL 适配在 `config/__init__.py`（`pymysql.install_as_MySQLdb()`），必须在包初始化里（早于 settings 加载）。
技巧：PowerShell 用 `$code | & $py -`（stdin）给 Python 传代码；中文字面量经管道会失真，断言用 `\uXXXX`。测试客户端用 `Client(HTTP_HOST='localhost')`（默认 `testserver` 被 ALLOWED_HOSTS 拦）。

---

## 4. 已锁定设计决策（勿重议）

- **dev 二态**：`dev=true`（现在，本地便利）→ `dev=false`（线上，关闭回环放行 + 敏感词接阿里云）；`oauth_ready` 预留，知乎 OAuth 未开放，不返 state / 无 PKCE / 无 refresh / 无撤销。
- **谁真谁假**：**知乎真实 HTTP 直连** / 敏感词本地 / **DeepSeek 真实** / MySQL 本地 / 额度闸门生效；无 Mock、无预置资料。
- **额度闸门**：全局 10 + 单会话 2，每天 0 点（Asia/Shanghai）重置（按 `usage_date` 分桶，不跑 cron）；上限存 `fyp_quota_config` 单例（admin 可改即时生效）；先全局后个人；事务 + `select_for_update()` 防超卖（8 线程测试验证）；挂 `/api/excerpts`。
- **账号**：HttpOnly Cookie `fyp_sid` 匿名身份为主；可选轻量注册（用户名 3-32 / 密码 ≥8，Django auth 哈希），注册只补名字不清额度。同一 IP 最多 5 个身份，白名单/单独上限/重置都落 `fyp_ip_record`（admin 或 `ip_policy` 命令）。IP 只存 HMAC 哈希 + 脱敏，不存明文；默认只信 `REMOTE_ADDR`。
- **广场**：默认不公开 → 结果页显式公开 → 写快照（路径 + 轨迹 + 文献链接，无全文）→ 统一「匿名」→ 可删不可改（软删）→ 归一化精确去重命中提示「已有人问过」并跳已有卡片 → 未登录可看 → 先发后审 + 举报 → 敏感词后端强制。
- **数据**：终止只存不显；轨迹照存；不做泡泡质量评分；敏感词命中只存类别 + 哈希。
- **安全最小集**：输入长度上限 500、单次流程模型调用上限 8、`DEBUG=False`（线上）、`ALLOWED_HOSTS`/CSRF、`/api/prompts` 线上禁用。
- **推迟**：Ubuntu/阿里云 ECS/RDS、nginx/services、子域名、HTTPS、内容安全 RAM、OAuth 配置，全部等用户说「可以了」。

---

## 5. 当前文件结构与职责

```
FindYourPath/
├── HANDOVER.md                 ← 本文
├── manage.py / requirements.txt / .env（含密钥，已忽略）/ .env.example / .gitignore
├── config/
│   ├── __init__.py             ← PyMySQL 适配（必须在 settings 前）
│   ├── settings.py             ← 全配置走 .env，dev 三态，时区，静态目录
│   ├── urls.py                 ← admin / 首页 TemplateView / include core.urls / static
│   └── wsgi.py / asgi.py
├── templates/index.html        ← 四视图（home/result/plaza/me）+ 三模块 tab + 广场详情弹层
├── static/
│   ├── app.js                  ← H5 状态机（API_BASE；runId；连接失败即停；enhanceSelects；三模块 + plaza/register 接口）
│   └── styles.css              ← H5 样式（.fade-item 用 both；.select-popup fixed 下拉；三模块/广场/我）
└── core/
    ├── models.py               ← 13 张 fyp_ 表（第 3 步 6 张 + 第 5～7 步 7 张）
    ├── identity.py             ← IP + 匿名身份
    ├── quota.py                ← 额度闸门（consume 已挂 /api/excerpts）
    ├── logic.py                ← Node v3.4 业务规则翻译（纯函数，易测）
    ├── services.py             ← 编排层：资料链路 / 模型预算 / 先试着 / 广场
    ├── moderation.py           ← 敏感词检查唯一入口（DB 词库 + 审计）
    ├── prompts.py              ← ★ 唯一可编辑 prompt 入口（改完重启 Django）
    ├── views.py                ← 全部接口
    ├── urls.py                 ← 全部路由（无 _test）
    ├── admin.py / tests.py     ← 后台管理 / 25 项测试（provider 全打桩，零费用）
    ├── providers/              ← base / zhihu(真实 HTTP+凭据库读密钥) / deepseek(真实) / moderation / 工厂
    ├── data/                   ← sensitive_words.txt(占位)
    ├── management/commands/ip_policy.py
    └── migrations/0001 + 0002_* + 0003_alter_dailytrythis_source + 0004_remove_plazapost_query_hash_plazapost_like_count_and_more
```

---

## 6. 接口清单（全部已实现）

**基础**：`GET /api/status`（stage4/0.7.0，含 cli/deepseek/categories/zhihuSecretMasked）、`GET /api/session`（下发 Cookie + CSRF）、`GET /api/quota`（只读快照，前端「我」页读身份 id/额度）、`POST /api/register`（需 `X-CSRFToken`）、`GET /api/prompts`（线上禁用）。`/api/seed` 与 `/data/seed.json` 已删除（404）。

**三模块前端对应**：coach → 业务主流程 5 接口；plaza → `/api/plaza?sort=new|likes`、`/api/plaza/detail`、`/api/plaza/publish`、`/api/plaza/delete`、`/api/plaza/report`、`/api/plaza/like`；me → `/api/session`、`/api/quota`、`/api/register`。

**业务主流程**（POST，返回结构对齐 Node v3.4 前端契约）：
| 接口 | 作用 | 关键点 |
|---|---|---|
| `/api/excerpts` | 真人经历 | **闸门挂点**；真实请求知乎 `zhihu_search`，失败返回 502 并停止；返回 `{excerpts, source, runId, quota}` |
| `/api/model-excerpts` | AI 参考要点 | 全链路标注 `source=model` /「AI 生成·非真人经历」 |
| `/api/analyze` | 意图分类 + 问题诊断 | 开放体系；`tree` 恒 null；`applyDirectRule` 直出 |
| `/api/branch` | 泡泡树 | 4-6 环 / 每层 3 个；两次失败按维度本地造树（非静态） |
| `/api/path` | 路径 + 同屏关怀 | `truncated=false`/`note=""`；静默存轨迹与 `stopped` |

**「先试着」**：`GET /api/try-this`。**v0.7.6 起纯读库**：用户在 admin 定期维护 `fyp_daily_try_this.items`，接口取「内容日期」最新一批（最多 6 条），不再调知乎热榜 / DeepSeek、不再自动写库、不扣额度。前端 `app.js` 已接线，首页与弹窗两处 chip 动态渲染 + 事件委托。修过 `fromCache`→`from_cache` 字段 bug。详见第 16、17 节。

**经历广场**：`GET /api/plaza`（列表，未登录可读）、`GET /api/plaza/detail?id=`（详情，无全文）、`POST /api/plaza/publish`（去重/敏感词/快照，需会话）、`POST /api/plaza/delete`（软删）、`POST /api/plaza/report`（举报）。

---

## 7. 数据库表（14 张 fyp_ 表，全部外键关联 Visitor）

第 3 步 6 张：`QuotaConfig`(单例) / `IpRecord` / `Visitor` / `GlobalDailyUsage` / `SessionDailyUsage` / `QuotaAttemptLog`。
第 5～7 步新增 7 张，v0.7 再加 1 张：
- `SearchRun`（一次拆解：query / source / flow / analysis / result / evidence_links / model_calls / stopped）
- `DecisionTrail`（泡泡轨迹，跑 FK→SearchRun + Visitor；`custom_hash` 只存哈希不存原文）
- `DailyTryThis`（人工维护内容池；`usage_date` 为批次日期标记：非空、`db_index`、**不再 unique**、`default=timezone.localdate`；读取取最新一批，不要求等于今天；admin 名「每日缓存」）
- `SensitiveWord`（DB 可维护词库，admin 增删改即时生效）
- `ModerationLog`（命中只存 scene/categories/hit_hash，不存原文）
- `PlazaPost`（快照 + like_count + 软删；OneToOne→SearchRun；**query_hash 已删除，不再按困惑去重**）
- `PlazaReport`（举报，UniqueConstraint(visitor, post)）
- `PlazaLike`（v0.7 新增，点赞 toggle，UniqueConstraint(visitor, post)）

外键链：`IpRecord → Visitor → {SessionDailyUsage, QuotaAttemptLog, SearchRun}`；`SearchRun → {DecisionTrail, PlazaPost}`；`PlazaPost → {PlazaLike, PlazaReport}`。无孤立表。

---

## 8. 当前真实状态（2026-11-30 实测）

- **迁移**：`0001_initial` + `0002_*` + `0003_alter_dailytrythis_source` + `0004_remove_plazapost_query_hash_plazapost_like_count_and_more` 都已应用；开发库 14 张 fyp_ 表。
- **测试**：`manage.py test core` → **25/25 OK**（隔离临时库，provider 全打桩、零费用）；新增断言：相同困惑两次公开产生两张卡片、点赞 toggle 计数 1→0→1、按赞数排序正确。
- **HTTP 验收**：首页 `/` 200、`/static/app.js` 200、`/static/styles.css` 200、`/api/status` 200（stage4/0.7.0，zhihu=http）；JS `node --check` 通过；页面静态资源带 `?v=0.7.0`，含 `plazaSorts` + 2 个 `sort-btn`。
- **v0.7 点赞实测**：对现有广场卡片 `POST /api/plaza/like` → `{liked:true,likeCount:1}`，再点 → `{liked:false,likeCount:0}`，详情回读一致；`GET /api/plaza?sort=likes` 200。
- **三模块接口验收**（2026-11-30 23:0x）：`GET /api/quota` 返回 visitor id + ipMasked + session/global 额度；`GET /api/plaza` 当时返回空列表，v0.7 实测已有 1 张公开卡片；`GET /api/plaza/detail?id=9999` → 404；`POST /api/register`（临时会话 + X-CSRFToken）返回 registered=true。今日额度已重置（全局 0/10）。
- **真实联调**（2026-11-30 22:4x）：`zhihu-cli quota` Code:0；`POST /api/excerpts` 用「30 岁转行做程序员」返回 5 条真人回答（作者 / 赞同数 / 原文链接齐全），source=zhihu；与先前「零基础学微积分」的真实搜索结果完全不同。
- **闸门验收**（隔离库）：连点 3 次 `/api/excerpts` → 前 2 次 200（source=zhihu），第 3 次 429 `QUOTA_SESSION_EXHAUSTED`。冒烟后已重置应用今日计数（全局 0/10、单人 0/2）。
- **防后门**：`/api/_test/*` 全部 404，`settings.TEST_API_ENABLED` 不存在，覆盖测试通过。
- **密钥**：全项目文本扫描 0 命中。冒烟测试产生了 `Visitor#3`（127.0.*.*），未清理（避免误伤用户记录）。

---

## 9. 过时信息纠正（旧日志/记忆里仍留着，别被带偏）

| 来源 | 过时内容 | 正确内容 |
|---|---|---|
| `MEMORY.md` | 泡泡「每层 3-6 个 / 5 preset」 | 4-6 环 / 每层固定 3 个（2+1） |
| `MEMORY.md` | prompt 入口是 `prompts.js` + 重启 node | Django 是 `core/prompts.py` + 重启 Django |
| `MEMORY.md` | 终止时告知未答 | v3.4 全链路禁止终止字样 |
| 旧日志 | `dev=true` 零费用零网络 / 知乎 Mock | 知乎与 DeepSeek 都真实调用；dev 只管本地便利 |
| 旧日志 | 「业务表尚未建」 | 已建 13 张 fyp_ 表 |
| 旧日志 | 闸门临时接口 `/api/quota` | `/api/quota` 是只读快照；闸门挂 `/api/excerpts` |

---

## 10. 待办（剩余步骤）

### 第 8 步 · 真实联调（✅ 已完成 2026-11-30）
用户明确要求「去除 zhihu mock、真实测试」后完成：`HttpZhihuProvider` 按官方 GET 端点实现（Bearer + 秒级 timestamp），密钥运行时从 Windows 凭据库 `zhihu-cli:access-secret` 读取，不写项目文件、日志只掩码。已实测 `quota`、`zhihu_search` 与 `/api/excerpts`。注意本地与未来阿里云共用 Secret 会互抢额度（知乎搜索 10/天、热榜 2/天、问题发现 10/天）。

### 第 9 步 · Ubuntu / 阿里云迁移（已推迟）
`gunicorn + nginx + systemd`、`whitenoise`、`CRON_TZ=Asia/Shanghai`、密钥进环境变量/阿里云 Secret、HTTPS、CORS 白名单、`oauth_ready` 预留位。nginx/services 改动、ECS/RDS 版本、子域名、内容安全 RAM、Ubuntu 版本等信息等用户说「可以了」再收集。

---

## 11. 风险与长期坑

1. 全局 10 次/天很少，评委点几下就没了：用 admin 改 `fyp_quota_config` 或重置，首页显示剩余次数。
2. DeepSeek 曾 `402 Insufficient Balance`：开工前确认 `.env` 那把 Key 有余额；单次流程模型调用上限 8 兜底。
3. 热榜仅 2 次/天：刷新失败回退昨日缓存、绝不重试（已实现）。
4. 无 Mock ≠ 静默降级：知乎检索失败直接 502，前端停止；`source` 只会是 `zhihu`（独立 AI 接口才是 `model`）。
5. 换困惑答案不变：真实 `zhihu_search` 每次按 query 现取（已实测两套困惑结果不同）。
6. prompt 唯一入口：只改 `core/prompts.py`，重启 Django，用 `/api/prompts` 核对。
7. CSS 动画终态：`.fade-item` 必须 `both`，别改回 `backwards`（否则经历显示后消失）。
8. 前端 API_BASE：默认 `''` 同源；分离时只改这一个常量 + 后端 CORS。

---

## 12. 命令速查（绝对路径）

```powershell
$py = "C:\Users\MoreMods\.conda\envs\FindYourPath\python.exe"
$d  = "C:\Users\MoreMods\Documents\WorkSpace\PythonProjects\DjangoProjects\FindYourPath"
& $py "$d\manage.py" check
& $py "$d\manage.py" migrate
& $py "$d\manage.py" makemigrations core
& $py "$d\manage.py" test core -v 2
& $py "$d\manage.py" runserver          # 这个窗口别关
# 另开窗口：
curl.exe -s http://127.0.0.1:8000/api/status
curl.exe -s http://127.0.0.1:8000/api/session
curl.exe -s http://127.0.0.1:8000/api/quota
curl.exe -s http://127.0.0.1:8000/api/try-this
curl.exe -s http://127.0.0.1:8000/api/plaza
# IP 策略
& $py "$d\manage.py" ip_policy 203.0.113.7 --show
& $py "$d\manage.py" ip_policy 203.0.113.7 --whitelist on
& $py "$d\manage.py" ip_policy 203.0.113.7 --limit 10
& $py "$d\manage.py" ip_policy 203.0.113.7 --reset
```

## 13. 跨设备测试（2026-11-30）

- 需两台服务同时运行，均由同一份 Django 提供前端 + API（同源，`API_BASE=''`）：
  - `& $py "$d\manage.py" runserver 0.0.0.0:8000 --noreload`
  - `& $py "$d\manage.py" runserver 0.0.0.0:80 --noreload`
- **LAN IP 会随网络变化**：2026-11-30 为 `172.20.10.2`，2026-12-01 换网后变为
  `10.61.146.121`（WLAN，网关 `10.61.0.1`）。每次换网络用
  `Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway }` 重新取当前 IP。
  手机/另一台电脑访问（服务绑 `0.0.0.0`，所有网卡都监听）：
  - `http://<当前LAN IP>/`（端口 80）
  - `http://<当前LAN IP>:8000/`（端口 8000）
- `.env` / `.env.example` 的 `ALLOWED_HOSTS` 已改为 `*`，Host 头不再拦截任意 LAN IP。
- Windows 防火墙需放行入站 TCP 80、8000（需管理员权限）：
  `netsh advfirewall firewall add rule name="FindYourPath-Dev" dir=in action=allow protocol=TCP localport=80,8000`
- 额度按全局 10/天 + 访客 2/天，手机和电脑是不同匿名 Cookie，分开计数；同 IP 注册上限仍生效。

## 14. 手机端测试后的修复（2026-11-30，v0.7.3）

- **公开困惑误报 Forbidden 的根因**：前端 `runId` 只是自增的请求代数，跨设备/标签页都从 1 开始；
  后端旧代码把它当 `SearchRun.run_key` 存库并 `.first()` 查找，结果命中别人的 run。
  现改为 `/api/excerpts` 由服务端生成全局唯一 `runKey`（`token_urlsafe(18)`）返回，
  前端 `state.runKey` 在 analyze / branch / path / publish 全程透传；`_run()` 额外按当前访客过滤。
  测试新增「两台设备 runId 撞号时仍只能发自己的 run」用例。
- **分岔区不再混入真人经历**：`setPhase('bubbles')` 直接隐藏 `phaseExcerpts`，删除 `.compact` 常驻限高区。
  `renderProgress()` 不再逐环堆叠已选节点，改为固定 2-3 个节点，泡泡框高度稳定。
- **手机适配**：新增 ≤620px / ≤380px 媒体查询，收拢顶栏、三模块 tab、Hero、输入卡、
  结果页、弹窗与广场详情；弹窗按 `100dvh` 限高，输入框 16px 防 iOS 缩放；
  泡泡改为「问题在上、三个泡泡分两排」，`decision-banner:empty` 不再留空横条。
- 验证：`check` 0 issues、JS 语法 OK、**26/26 测试**；无头 Edge 以 500px 宽度渲染首页与
  第一/第二轮泡泡阶段，无横向溢出，真人经历区已隐藏，三个泡泡完整不重叠。

## 15. 移除前端日志窗口 + 架构口径（2026-12-01，v0.7.4）

### 15.1 日志窗口已删除
- 用户认为产品已较完整，要求去掉页面顶部的「运行日志」黑色命令条 / 终端面板。
- 删除清单：`templates/index.html` 的 `navLogBtn` 按钮与整个 `log-shell` 区块；
  `static/app.js` 的 `LOG_TAGS` / `logCount` / `toggleLog()` / 三处事件绑定；
  `static/styles.css` 的 `.nav-btn` `.nav-ico` `.log-badge` 与整个日志样式块、
  ≤620px 响应式里的日志覆盖规则。
- **保留 `status-pill`**（右上角「服务就绪」状态胶囊），它与日志是两回事。
- **保留 `log()` / `logDebug()` 函数但改为默认静默**：全流程有 63 处轨迹埋点，
  若直接删函数会全部报错。现由 `DEBUG_TRACE = false` 控制，默认不碰任何 DOM、不产生 UI；
  需要排查时改成 `true`，轨迹写到浏览器控制台。线上 HTML/CSS 中 `.log-*` 残留数为 0。

### 15.2 前后端连接方式（回答用户提问）
**结论：Django 同时承担「页面宿主」和「API 服务」，前端是同源的原生 JS 单页应用（CSR）。
既不是纯 Django 模板渲染，也不是完全前后端分离部署。** 具体：

| 环节 | 实现 |
| --- | --- |
| 页面入口 | `config/urls.py`：`path("", TemplateView.as_view(template_name="index.html"))`，Django 渲染**一个几乎空的 HTML 骨架** |
| 模板内容 | `templates/index.html` 只有静态 div / 容器，**没有任何后端数据注入**（无 `{{ }}` 循环渲染业务数据） |
| 静态资源 | `static/app.js` + `static/styles.css`，DEBUG 下由 Django `static()` 同源托管（线上交 nginx） |
| 页面渲染 | 全部由 `app.js` 用 DOM API / `innerHTML` 客户端渲染，`state` 是前端状态机 |
| 数据交互 | `fetch(API_BASE + '/api/...')`，`API_BASE = ''`（**同源相对路径**），JSON 请求/响应 |
| 后端返回 | `core/views.py` 全部 `JsonResponse`（`_json()` / `_error()`），**没有返回 HTML 的业务视图** |
| 身份 | `/api/session` 下发 HttpOnly Cookie `fyp_sid`，同源自动携带，因此无需 CORS / 无需 JWT |
| 数据源 | Django 后端独占：MySQL、知乎开放平台、DeepSeek、额度闸门、敏感词，密钥不落前端 |

所以是「**同源 SPA + JSON API**」：部署上只有一个 Django 进程（本项目为跑 80/8000 两个
实例方便跨设备测试），没有独立的前端 dev server、没有 Node 中间层、没有构建工具。

- 为什么这样选：黑客松 Demo 要快；同源省掉 CORS / CSRF 跨域配置，HttpOnly Cookie 天然可用，
  额度闸门和密钥都留在后端，前端拿不到任何 Secret。
- 若要改成**完全分离**：只需把 `API_BASE` 指向后端域名 + 后端开 CORS 与
  `CSRF_TRUSTED_ORIGINS`、Cookie 设 `SameSite=None; Secure`（需 HTTPS）、静态资源交给
  nginx/CDN 或 Vite，Django 只留 `/api/*`。业务代码几乎不用改。

## 16. 每日缓存字段修复（2026-12-01，v0.7.5）

**用户反馈**：admin 后台把「先试着每日缓存」改为「每日缓存」后，发现 `fyp_daily_try_this` 有一个非空字段 `usage_date`，
「无论如何是非空的，但前端没有传值」。

**根因（已用代码复现）**：
- 模型 `usage_date = DateField(unique=True)`：`null=False`、无 `default`、非空、每天唯一。
- `core/admin.py` 的 `DailyTryThisAdmin.readonly_fields = ("usage_date", "created_at")` 把该字段从新增表单剔除
  （实测 `get_form()` 只有 `items / source / from_cache`），但模型没有兜底默认值。
- 因此在 admin 点「增加」必然 `IntegrityError: (1048, "Column 'usage_date' cannot be null")`。
- 另有更深一层：**产品前端 `static/app.js` 从未调用 `/api/try-this`**，首页「试试：」是 `index.html` 写死的 3 个 chip，
  所以这张表至今 0 行，接口与缓存形同虚设。

**修法（0.7.5）**：
- `core/models.py`：`usage_date` 加 `default=timezone.localdate`（`USE_TZ=True` + `TIME_ZONE=Asia/Shanghai`，
  与 `refresh_try_this()` 的 `timezone.localdate()` 完全一致）；`verbose_name` 改为「每日缓存」。
  日期属系统内部字段，前端不传、admin 不填。
- `core/admin.py`：保留 `usage_date` 只读，新增 `help_text` 说明日期自动生成、列表增加「困惑条数」列。
- `core/migrations/0005_alter_dailytrythis_usage_date_default.py`：`AlterField` + `AlterModelOptions`，
  `sqlmigrate` 全为 **no-op**，不动任何数据行。已应用。
- `core/tests.py`：新增 2 条回归（字段约束 + admin 新增表单不传日期仍能保存），**28/28 通过**。
- 真实库验证：以事务回滚方式走 admin 表单保存，`usage_date=2026-12-01` 自动填充成功，回滚后仍 0 行。

**后续（v0.7.6）**：用户改为「纯读库 + 自己定期更新」，见第 17 节，未启用任何扣额度接口。

## 17. 「先试着」改为人工维护内容池（2026-12-01，v0.7.6）

**用户决策**：「前端的试试变成从数据库提取到的信息，我会定期在数据库里更新信息，
这个地方不再需要从知乎热榜拉取再分析了，注意 models 对应的 usage_date 的处理」。

**`usage_date` 的处理（本轮核心）**：
- 语义从「按日缓存的当天唯一键」改为「这批内容的日期标记」。
- **去掉 `unique=True`** → `db_index=True`：同一天可新增多个批次，人工反复调整不再撞唯一约束。
- 保留 `null=False` + `default=timezone.localdate`（服务端按 Asia/Shanghai 当天自动填，admin 只读）。
- 读取改为 `order_by("-usage_date", "-id").first()`：**取日期最新的一批，不再要求等于今天**
  （用户是「定期」更新而非每天更新，按 `usage_date == today` 会导致隔天就查不到）。
- `items` 最多 6 条生效；`source` / `from_cache` 标注为停用的历史字段，`source` 默认值改 `manual`。
- 迁移 `0006`：SQL 仅把唯一索引换成普通索引（`DROP INDEX` + `CREATE INDEX`），**不动数据行**。

**其它改动**：
- `core/services.py`：`refresh_try_this()` → `load_try_this()`，纯读库、零外部调用、零写库、零额度；
  删掉不再使用的 `timedelta` 导入。`core/views.py` / `core/urls.py` 同步。
- `core/prompts.py`：`SYS_TRY_THIS`、`USER_TEMPLATES["tryThis"]` 标注已停用（保留常量，因 `/api/prompts` 仍展示全文）。
- `core/admin.py`：列表改为「日期 / 困惑短句预览 / 条数 / 生成时间」，help_text 说明人工维护规则。
- `templates/index.html`：删除两处写死 chip，改为 `#tryExamples` / `#tryAgain` 空容器（初始 `hidden`）。
- `static/app.js`：新增 `API.tryThis()`、`renderTryChips()`、`loadTryChips()`；`init()` 末尾独立加载，
  失败只隐藏示例区、不影响主流程；chip 点击由静态绑定改为 `document` 事件委托。
- `core/urls.py` 底部过时注释顺手同步为「无条件真实调用 zhihu_search，与 DEV_MODE 无关」。
- 库中已插入 1 条初始示例（3 条困惑句，`usage_date=2026-12-01`），用户可在 admin 改 `items` 或新增一行。

**验证**：`check` 0 issues、JS 语法 OK、迁移一致性 `No changes detected`、**31/31 测试通过**
（新增 4 条：取最新一批 / 不按今天过滤、零外部调用零写库、空表、同日多批取最后）；
线上 `/api/try-this` 返回 `source=manual` 与 3 条 items；无头 Edge 长截图确认 3 个 chip 从数据库渲染、布局正常。

**文档结束。** 若本文与代码不一致，以实际代码 + 数据库为准并第一时间更新本文。


---

## 18. v0.8.0（2026-12-03）：阿里云内容安全落地 + 额度闸门补齐

**背景**：AI 分析文档 `AI分析后的问题.md` 指出两处致命项——`DEV_MODE=false` 时审核 provider 直接抛错整站 500；四个烧钱接口（analyze/branch/path/model-excerpts）不校验身份/不过闸门，且 `record_model_call(run=None)` 直接 return 可绕过预算刷爆 DeepSeek。本轮全部修复。

### 18.1 阿里云内容安全（真实接入，实测通过）
- SDK：`alibabacloud-green20220302==3.7.0`，已写入 `requirements.txt`（用清华源安装，官方源卡死）。
- `core/providers/moderation.py` 的 `AliyunModerationProvider.check()` 从空壳抛错改为真实调用：
  - endpoint `green-cip.cn-shanghai.aliyuncs.com`，serviceCode 默认 `chat_detection`（实测可用；`comment_detection`/`nickname_detection` 亦可，带 pro/llm 的均未开通返回 400）。
  - 密钥从 `settings.ALIYUN_ACCESS_KEY_ID`/`ALIYUN_ACCESS_KEY_SECRET`（`.env`/环境变量）读取，**绝不落盘到代码**；缺失/SDK 异常一律抛 ProviderError，不静默放行。
  - 响应只映射 `labels`（风险类别）到 `categories` + 16 位哈希；`reason.riskWords`（命中原文）绝不读取/回传/存储，符合审计约束。
- 实测：正常文本 `passed=True`；「博彩加微信…」→ `categories=['contraband']` + 纯哈希。
- ⚠️ 用户提供的 AccessKey 曾明文出现在对话中，**已提醒轮换**；部署用新 key 经环境变量注入。

### 18.2 额度闸门（四个烧钱接口）
- `core/views.py` 新增 `_require_run(request, body, visitor)`：强制服务端生成的 `runKey` 且属于当前身份。runKey 只由 `/api/excerpts`（已过额度闸门）发放，攻击者无法凭空调用模型接口。
- `/api/analyze`、`/api/branch`、`/api/path`、`/api/model-excerpts` 全部补 `_require_visitor` + `_require_run`；无/伪造/跨身份 runKey 一律 403 `NO_RUN`。
- `core/services.py` 的 `record_model_call()`：`if run is None: return` 改为抛 `RUN_REQUIRED`，堵死不带 runKey 绕过 8 次预算的路径（服务层防御 + 接口层闸门双保险）。
- **额度数值未改**（用户已自行调整，测试期保持）；闸门只补「谁能调」，不动「扣几次」。

### 18.3 测试与版本
- 测试 31 → **37**（新增 6 条：阿里云类别映射不泄漏原文 / 空文本 / 缺密钥报错 / 四接口无 runKey 403 / 伪造 runKey / 跨身份 runKey / record_model_call 缺 run 抛错）。
- `manage.py test core` **37/37 通过**，`check` 0 issues。
- 版本 `0.7.6 → 0.8.0`（`views.VERSION` + 模板静态资源 `?v=0.8.0`）。

---

## 19. v0.8.1（2026-12-03）：拆解敏感词补齐 + 防重复烧额度

- `/api/analyze` 在 DeepSeek 调用前独立执行敏感词检测；命中返回 `MODERATION_REJECTED`，模型调用数与 run 预算均不增加。
- 审核服务故障统一返回 503 `MODERATION_UNAVAILABLE`，明确停止、不静默放行；`/api/excerpts` 的审核异常也不再冒泡成 500。
- `_require_run()` 新增 query 绑定：有效 runKey 不能篡改成另一个困惑重复使用，返回 403 `RUN_QUERY_MISMATCH`。
- `/api/analyze` 成功保存后按 run 幂等返回，重复请求/双击不会二次调用 DeepSeek。
- 敏感词只检查拆解困惑 query；未扩展到泡泡自定义内容或路径接口。
- 审核工厂根因修复：新增 `MODERATION_PROVIDER=auto`；配置阿里云密钥时即使 `DEV_MODE=True` 也优先真实审核，只有 dev 且无密钥才用本地词库。运行态 `/api/status` 已确认 `moderation=aliyun`。
- 测试 37 → **43**，43/43 通过；版本 `0.8.1`，静态资源 `?v=0.8.1`。

---

## 20. v0.8.2（2026-12-03）：广场详情关闭跳错修复

- 根因：通用 `.modal-close` 绑定把广场详情关闭按钮也绑成了 `cancelFlow()`，导致关闭详情跳回首页。
- 修复：拆解流程关闭按钮改为只绑定 `#overlay .modal-close`；广场详情继续使用独立 `closePlazaDetail()`。
- 版本 `0.8.2`，静态资源 `?v=0.8.2`；JS 语法检查通过，后端 43/43 测试通过。
