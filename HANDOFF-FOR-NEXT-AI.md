# 知前带后 · 全量交接文档（交给下一个 AI）

> **生成时间**：2026-12-01 12:45（Asia/Shanghai）
> **最后同步**：2026-12-01 23:45（0.7.6：「先试着」改为纯读库的人工维护内容池，不再调知乎/模型）
> **数据来源**：完整对话记录（102 条用户消息，2026-11-22 21:51 ~ 2026-12-01 12:44）+ 8 份工作日志 + `MEMORY.md` + `HANDOVER.md` + 当前磁盘代码逐文件核验
> **文档定位**：自包含。下一个 AI 只拿到本文件也应能完整接手。不依赖"去看另一个文件"才能理解。
> **优先级**：本文「当前真实状态」> 实际代码 > `HANDOVER.md` 正文末节 > `HANDOVER.md` 头部 > 旧 PRD/TDD > 旧日志。`HANDOVER.md` 头部已过时，见第 12 节。
> **一句话现状**：黑客松 Demo「知前带后」已完成正式版 H5 + Django 5.2 + MySQL，版本 **0.7.6**，31/31 测试通过，功能与手机端适配已完成；后台服务**已按用户要求全部停止**；仅剩线上部署（明确推迟）与若干记住但未做的待办。

---

## 0. 先读这 12 条硬约束（违反即返工）

| # | 约束 | 说明 |
|---|---|---|
| 1 | **禁止恢复任何预置库 / Mock 资料 / 静默降级** | `seed.json`、`/api/seed`、`/data/seed.json`、`MockZhihuProvider` 全部物理删除。换困惑必换真实资料；任何一步失败直接停止报错（502），不得退回假数据 |
| 2 | **禁止重新引入 `_test` 命名接口** | 用户点名担心「模型幻觉导致忘记删后门」。7 项删除清单已完成，`/api/_test/*` 全 404，`settings.TEST_API_ENABLED` 不存在。验证一律用隔离测试库 + 单元测试 |
| 3 | **禁止把明文密钥写进任何文件 / 日志 / 回复** | 知乎 Access Secret 与 DeepSeek Key 只存在系统密钥链 / 用户级环境变量。**历史对话 jsonl 里第 002、010 条用户消息含明文密钥，不要去读取、引用或复述** |
| 4 | **额度改动必须先告知用户、由用户决定** | 尤其任何会新增消耗知乎 `question_discovery` / `zhida_openai` 的接口，不得擅自启用 |
| 5 | **前端错误码必须人话化** | 禁止把 `QUOTA_XXX` 等内部码显示给用户，`ERR_MESSAGES` 已做映射 |
| 6 | **路线与人文关怀必须同屏** | 关怀在路径下方伴生，不是并列功能页、不是独立 tab |
| 7 | **泡泡固定 4–6 环、每层固定 3 个（2 具体处境 + 1「＋自定义」）** | `MAX_DEPTH=6 / MIN_AXES=4 / MAX_PRESET=2 / MAX_BUBBLES=3`。旧「3-6 个 / 5 preset」已作废 |
| 8 | **终止零提示** | `truncated` 恒 false、`note` 恒空；全链路禁止「终止 / 中途结束 / 第几环 / q 编号」字样，包括发给模型的 prompt |
| 9 | **广场不按困惑去重** | 用户明确「找重复不是看发送者重复，先去掉防困惑重复」。同一困惑可多次公开；只保留同一条拆解 run 的幂等 |
| 10 | **日志窗口已删除，不要恢复** | 黑色命令条/终端面板全删；`status-pill` 服务状态胶囊保留；`log()/logDebug()` 保留但由 `DEBUG_TRACE=false` 默认静默 |
| 11 | **所有 Python 命令用绝对路径** | `C:\Users\MoreMods\.conda\envs\FindYourPath\python.exe`。PATH 里的 `python` 是 3.13 + Django 6.1.3，会串环境 |
| 12 | **第 9 步线上部署明确推迟** | 等用户说「可以了」再动 Ubuntu / 阿里云 / nginx / HTTPS / CORS。不擅自买资源、不擅自改部署配置 |

---

## 1. 产品定义（不可擅改）

**名称**：知前带后（黑客松参赛 Demo）
**一句话**：把说不出口的困惑，变成可走的决策路径；路径下方同屏给出人文关怀。
**核心流程**：

```
说出困惑
  → 检索同处境真人经历（知乎开放平台按当前困惑实时检索，source=zhihu，带原文链接）
  → 第一次生成：意图分类 + 澄清维度 + 是否需要泡泡
  → 泡泡澄清（树状，4–6 环，用户可自定义、可「就此结束」）
  → 第二次生成：决策路径 + 同屏人文关怀
  → 结果页可「公开到广场」
```

**关键规则**：
- 明确问题（概率 / 结果评估类，如「我得奖概率多大」）走 `applyDirectRule` **确定性直出**，不给泡泡，锁定四模块「扣分情况 → 往年得奖的大体情况 → 预测分数线 → 给出概率和原因」。规则优先于模型判断（实测 DeepSeek 会误判）。
- 意图分类是**开放体系**（`INTENT_CATEGORIES`），按类别给对应的**具体处境**泡泡，禁止「是/否」泛化选项。
- 「＋自定义」后继续走预生成子树；「就此结束」至少完成 2 层才出现。
- 真人经历卡片默认短摘要、可展开全文：纯展示层折叠，不新增 API、不消耗额度。
- 首次进入泡泡阶段缓缓飘入（`balloonRise`），第二轮起用原 `balloonIn`；肥皂泡半透明淡彩质感。
- 分岔（泡泡）阶段**整块隐藏真人经历区**；进度条固定 2–3 个节点，不选一次就撑大一次。

**资料链路（最终口径）**：`/api/excerpts` 每次真实请求官方 `GET /content/zhihu_search?Query=&Count=`，返回真人回答 + 原文链接；失败抛 `ProviderError` → 502 停止。`/api/model-excerpts` 是**独立可选**的 AI 要点接口，**不再自动兜底**。`DEV_MODE` 只管本地便利（回环 IP 放行、本地敏感词、prompts 接口），**不控制资料真伪**。

---

## 2. 完整时间线（从第一次对话到现在）

### 2.1 阶段划分

| 阶段 | 日期 | 做了什么 | 产出 |
|---|---|---|---|
| A | 11-22 21:51 ~ 22:01 | 安装 `zhihu-cli` skill 0.7.5 / CLI 0.6.3，配置 Access Secret（系统密钥链），查询额度 | 环境就绪，`auth status --verify` valid |
| B | 11-22 22:33 ~ 22:50 | 三路检索（知乎 + 全网竞品）→ 3 个选题方向 → 用户选 A 融合 C → 选题 HTML → PRD / TDD（**未编码**） | `知前带后-黑客松选题.html`、`知前带后-PRD-产品需求文档.md`、`知前带后-TDD-技术设计文档.md` |
| C | 11-23 ~ 11-26 | Node Demo 从 v1.1 迭代到 **v3.4**，反复按用户反馈修交互/视觉/逻辑 | `知前带后/` 目录（server.js / app.js / styles.css / prompts.js / index.html / data/seed.json / README） |
| D | 11-26 ~ 11-29 | 正式前后端架构决策收敛，**明确「问题全部解决前不编码」**，多轮只读核查、用户逐条拍板 | 决策基线（见第 7 节） |
| E | 11-29 14:00 ~ 11-30 | Django 5.2 + MySQL 落地：第 1～8 步一次性完成 | 正式项目 `FindYourPath/` |
| F | 11-30 17:00 ~ 12-01 12:20 | 人工测试 → 按反馈批量修 bug → 手机适配 → 跨设备 → 移除日志窗口 | 版本 0.7.4 |
| G | 12-01 23:10 ~ 23:30 | 用户报 admin「每日缓存」字段设计缺陷 | 查 `auth_user` 账号归属；修 `usage_date` 非空默认值 + 更名；迁移 0005 | 版本 0.7.5 |
| H | 12-01 23:38 ~ 23:45 | 用户定新方案：「试试」改从数据库读、自己定期更新、不再拉知乎分析 | 去热榜/DeepSeek；`load_try_this()` 纯读库取最新一批；`usage_date` 去 unique 改批次标记；前端动态渲染 + 事件委托；迁移 0006 | 版本 0.7.6 |

### 2.2 用户逐条反馈 → 根因 → 修复（本表是接手者最该读的部分）

| # | 用户反馈 | 真实根因 | 修复 | 版本 |
|---|---|---|---|---|
| 1 | 选 A 但要融合 C，不是拼接 | — | 路线下方同屏伴生「人文关怀层」三模块（承认代价 / 松绑焦虑 / 今天的一件小事），随路径上下文生成 | 选题 HTML |
| 2 | 知乎 API 能否生成 AI 总结、多少次 | — | 只有 `answer` 是 AI 生成（`zhida_openai` 2 次/天）；`question answers` 与 `zhihu_search` 都是摘录非生成 | 设计答复 |
| 3 | 改「先取摘录 → 两次生成」链路，先别编码 | — | PRD/TDD v1.1：DeepSeek 主力，知乎 CLI 只取摘录 | 文档 |
| 4 | 树状 / 提供 DeepSeek Key / 终止语义 | — | D1 树状、D2 Key、D3 已答有效且告知未答（**后被 v3.4 推翻**） | 文档 |
| 5 | 「＋自定义」继续走预生成子树；至少两层才可结束 | — | 克隆兄弟 preset 子树给 custom；≥2 层显示终止 | v1.1 |
| 6 | 问题明确时不该给泡泡；要顶部日志框 | DeepSeek 会把概率题误判为需泡泡 | 新增 `/api/analyze` 诊断；**确定性规则优先**（`DIRECT_PATTERN` 命中强制直出并锁四模块）；顶部终端日志框 | v2.0 |
| 7 | 改问题重新点「开始拆解」，问题与结果不匹配 | `start()/finishPath()` 均 async，旧流程 await 返回后继续读写全局 `state` 覆盖新结果；`state.mode` 降级后不恢复 | 引入 `runId` 流程代数，所有 await 后 `isStale()` 校验；`finishPath` 调用瞬间快照全部输入；`baseMode` 每轮重置 | v2.0 |
| 8 | 知乎失败后直接读预置是错的，导致换困惑答案不变 | 失败时不仅换静态 seed，还把 `state.mode` 置 seed → 诊断/路径全走写死的 CMC 模板 | 三级资料链路：知乎 → DeepSeek 按当前困惑现生成（`/api/model-excerpts`，`source=model`）→ 才 seed；全链路来源标注 | v2.1（**后被完全推翻**） |
| 9 | 泡泡选项不对；prompt 在哪我要自己编辑 | 无分类、无维度 | prompt 全抽到 `prompts.js`（`GET /api/prompts` 查看）；`/api/analyze` 只做分类+维度，`/api/branch` 按维度生成具体处境泡泡 | v2.2 |
| 10 | 树 JSON 太大被截断 | `max_tokens=2200` 不够 3 层树 | 提到 6000→8000；prompt 加「压缩写法」（只给首个 preset 带 next，服务端复制给其余）；两次失败按维度本地造树（非静态） | v2.2 / v2.3 |
| 11 | 泡泡可以不只 3 个但不超过 6 个 | — | 3-5 preset + 1 custom = 4-6 个 | v2.3（**后被 v3.0 推翻**） |
| 12 | 真人经历内容太多，用摘要 | — | `briefOf()` 150 字短摘要 + 展开全文；**零新增 API、零额度** | v2.3 |
| 13 | 「试试」每天更新 | 用户明确「现在只记住，不需要操作」 | 写入 MEMORY.md 待办，代码未动 | 未实现 |
| 14 | 环节可超 3 环但 <7、选项 <4、每环可自定义 | — | `MAX_DEPTH=6 / MIN_AXES=4 / MAX_PRESET=2 / MAX_BUBBLES=3`；每环含 custom；`unansweredBrief()` 防止 prompt 撑爆 | v3.0 |
| 15 | 页面太简陋，要 App 化 | — | 全屏磨砂弹窗、经历逐一淡入、GameCenter 气球、结果页逐一淡入、扁平化设计、步骤条 | v3.0 |
| 16 | 经历呈现完立刻被清空 | `openModal('bubbles')` 直接 `hidden` + 淡入完立刻推进 | 保留经历、加「继续」按钮、回看条、缩略卡带、30s 兜底 | v3.1 / v3.2（**方向全错**） |
| 17 | 更差了！要自动下一步、不要按钮；「先显示后逐一消失」没修 | **真根因是纯 CSS**：`.excerpt.fade-item{opacity:0; animation:fadeUp ... backwards}`。`backwards` 只在 delay 期间套 `from` 帧，播完回落到 `opacity:0`；`--d` 错峰 → 观感正是逐一消失 | 删基础 `opacity:0`，`backwards` → `both`；撤掉全部按钮/回看条/停留；改「淡入完成 + AI 管线就绪」双条件自动门 `maybeAdvance()` | v3.3 |
| 18 | 路径阶段不要再展示文献；搜索范围应在「说出困惑」阶段；终止不要提示 | 三处：`setPhase` 未隐藏经历；筛选 DOM 放错位置；终止字样**端到端**贯穿（前端→prompt→模型→结果） | path 阶段 `hidden` 经历；筛选移到首页 `.scope-row`（id 不变零回归）；全链路切断 `questionId/unanswered/stoppedAt`，`sanitizeResult()` 强制 `truncated=false, note=''`，prompt 明令禁止 | v3.4 |
| 19 | 正式前后端：Django + MySQL，先别编码 | — | 决策收敛 5 轮（见第 7 节），零编码 | 文档 |
| 20 | 弃 exe、Django 直连 HTTP，先跑通 | — | `GET /api/v1/quota` 带 Bearer + `X-Request-Timestamp` 返回 `Code:0`，真实鉴权通过 | 验证 |
| 21 | 额度盗刷：每账号 2 次 + 全局 10 次 | mock 可无限注册 | 双限额闸门：全局优先、事务 + 行锁防超卖、每日 0 点（Asia/Shanghai）按日期分桶重置、上限存 DB 配置表 | 设计 |
| 22 | `.env` 从哪读；先建文件我来填 | — | 创建 `.env`（25 项）+ `.gitignore`；`load_dotenv(override=True)` | 第 2 步前 |
| 23 | 检查填写，有问题就终止 | `DB_PASSWORD` 留空 → pymysql `1045 Access denied` | **依令终止，未写第 2 步任何文件**；用户填好后才继续 | 第 6 轮 |
| 24 | 临时验证接口要标 `_test` 防后门；匿名身份要 IP 注册限制且可控；保证表关系紧密 | — | 6 张表 + 外键链 DDL 验证；`ip_policy` 命令；`_test` 三重开关 | 第 3 步 / 0.3.0 |
| 25 | 上下文被截断，重读记忆继续 | — | 重读 MEMORY + HANDOVER，一次性补全后端第 4～7 步 | 0.4.x |
| 26 | `API_BASE is not defined`，掉进预置模式 | 批量抽 `API_BASE` 时只替换了 8 处调用，**漏了顶部常量定义** | 补 `const API_BASE = '';`；静态资源加 `?v=` 破缓存；`--noreload` 改模板必须重启 | 0.4.1 |
| 27 | 参考资料不是新一轮查找；连接失败禁止继续加载；不要再使用预置库 | `dev=true` 下 `MockZhihuProvider` 无视 query 读固定 `seed.json` 8 条；前端另有 3 处降级继续传假资料 | 删除 `core/data/seed.json`、`static/seed.json`、`/api/seed`、`/data/seed.json` 路由与 `seed_view`；删前端 `state.mode/baseMode/seed` 三状态、所有 fallback 函数；改单一 `serviceReady`，失败 `abortFlow()` 停止 | 0.4.2 |
| 28 | 作者下拉漂到左上角；知乎 API 失败；去掉 mock 要真实数据 | ①原生 `select` 弹层在内嵌预览定位错乱；②`.env` Secret 空 + 端点写错 `POST /zhihu_search`；③密钥与网络本身正常（`zhihu-cli quota` Code:0） | ①隐藏 select 存值 + `enhanceSelects()` 把弹层挂 body、fixed 定位；②改官方 `GET /content/zhihu_search?Query=&Count=`，密钥运行时用 `CredReadW` 从 Windows 凭据库 `zhihu-cli:access-secret` 读取；③删 `MockZhihuProvider`，工厂恒返回 `HttpZhihuProvider` | 0.5.0 |
| 29 | 顺手发现 | `DailyTryThis` 写入用了不存在的 `fromCache` | 改 `from_cache`；迁移 0003 | 0.5.0 |
| 30 | 补「我 / 困惑广场 / 拆解困惑」三模块 | — | 三 tab + 4 视图；广场列表/详情/举报/撤回；「我」注册与额度；结果页「公开到广场」 | 0.6.0 |
| 31 | 六条 bug：额度不及时、下拉不更新、错误码人话化、广场去重复 + 点赞 + 排序、列表动效、泡泡质感 | 见第 10 节 | 见第 10 节 | 0.7.0 |
| 32 | runserver 绑 `0.0.0.0:8000` + 前端 `0.0.0.0:80` 跨设备测试 | — | 两个 runserver 同时跑（同一份 Django，同源）；`ALLOWED_HOSTS=*` | — |
| 33 | 公开自己的困惑也报 Forbidden；整页适配手机；分岔区每选一次框变小且混入真人经历 | ①**前端 `runId` 只是自增代数**，跨设备都从 1 开始，后端拿它当 `SearchRun.run_key` 且 `.first()` 命中别人的 run；②无媒体查询；③`.compact` 常驻经历区 + 进度条逐环堆叠节点 | ①`/api/excerpts` 由服务端生成 `token_urlsafe(18)` 的 `runKey` 返回，前端 `state.runKey` 全链路透传，`_run()` 按当前 visitor 过滤；②≤620/≤380 媒体查询全站收拢、`100dvh` 弹窗、输入 16px 防 iOS 缩放；③`setPhase('bubbles')` 整块隐藏经历、`renderProgress()` 固定节点 | 0.7.3 |
| 34 | 去掉前端日志窗口；问前后端如何联系 | — | 删除日志 DOM/样式/绑定；保留 `log()` 静默函数；回答架构口径（第 3 节） | 0.7.4 |
| 35 | admin 里「每日缓存」`usage_date` 非空但表单不传值 | `readonly_fields` 把唯一且非空的 `usage_date` 从新增表单剔除，模型又无 default | 加 `default=timezone.localdate`；admin 更名「每日缓存」+ 说明 + 条数列；迁移 0005；2 条回归测试 | 0.7.5 |
| 36 | 「试试」改为从数据库读、用户定期更新、不再拉知乎分析 | 旧实现按当天查缓存 + 未命中自动调热榜/DeepSeek；`usage_date` 按日唯一，不适合定期维护 | `load_try_this()` 纯读库取最新一批；`usage_date` 去 unique 改批次标记；前端动态渲染 + 事件委托；迁移 0006；4 条新回归 | 0.7.6 |
| 35 | **结束后台任务，输出本文件** | — | 停止 80/8000 两个 runserver，端口监听归零 | 本文件 |

---

## 3. 当前架构：前后端怎么联系

**结论：Django 同时是「页面宿主」和「API 服务」，前端是同源的原生 JS 单页应用（CSR）。既不是纯 Django 模板渲染，也不是完全前后端分离部署。可称「同源 SPA + JSON API」。**

| 环节 | 实现 |
|---|---|
| 页面入口 | `config/urls.py`：`TemplateView.as_view(template_name="index.html")` |
| 模板内容 | `templates/index.html` 只有静态 div / 容器，**没有任何 `{{ }}` 业务数据注入** |
| 静态资源 | `static/app.js` + `static/styles.css`，DEBUG 下由 Django `static()` 同源托管 |
| 页面渲染 | 全部由 `app.js` 用 DOM API / `innerHTML` 客户端渲染，`state` 是前端状态机 |
| 数据交互 | `fetch(API_BASE + '/api/...')`，`API_BASE = ''` **同源相对路径**，JSON 收发 |
| 后端返回 | `core/views.py` 全部 `JsonResponse`（`_json()` / `_error()`），**无返回 HTML 的业务视图** |
| 身份 | `/api/session` 下发 HttpOnly Cookie `fyp_sid`，同源自动携带 → 无需 CORS / JWT |
| 数据源 | Django 后端独占：MySQL、知乎开放平台、DeepSeek、额度闸门、敏感词；前端零 Secret |
| CSRF | 同源匿名 Demo，业务 POST 用 `csrf_exempt`；**唯一例外 `/api/register` 需 CSRF**：`/api/session` 下发 csrftoken，前端读 Cookie 放 `X-CSRFToken` 头 |

**为什么这样选**：黑客松 Demo 求快；同源省掉跨域配置，HttpOnly Cookie 天然可用，额度闸门和密钥锁在后端。

**若要改成完全分离**：`API_BASE` 指向后端域名 + 后端开 CORS / `CSRF_TRUSTED_ORIGINS` + Cookie `SameSite=None; Secure`（需 HTTPS）+ 静态资源交 nginx/Vite，Django 只留 `/api/*`。业务代码几乎不用动。

**部署形态**：只有 Django 进程，没有独立前端 dev server、没有 Node 中间层、没有构建工具。跨设备测试时跑 80 / 8000 两个实例，都是同一份代码。

---

## 4. 代码结构与文件职责

**两个代码库**：

| | Node Demo（原型 v3.4，行为基准，**不再开发**） | Django（正式，唯一继续开发） |
|---|---|---|
| 路径 | `C:\Users\MoreMods\WorkBuddy\2026-11-22-21-51-35\知前带后\` | `C:\Users\MoreMods\Documents\WorkSpace\PythonProjects\DjangoProjects\FindYourPath\` |
| 端口 | 5173 | 8000（+ 80 跨设备） |
| 用途 | H5 三文件 + prompt + server.js 逻辑来源 | 全部业务 |

**Django 项目结构**：

```
FindYourPath/
├── HANDOVER.md                 ← 项目快速交接（15 节，头部过时，见第 12 节）
├── HANDOFF-FOR-NEXT-AI.md      ← 本文件
├── manage.py / requirements.txt / .env（含密钥，已 gitignore）/ .env.example / .gitignore
├── config/
│   ├── __init__.py             ← PyMySQL install_as_MySQLdb()（必须早于 settings 加载）
│   ├── settings.py             ← 全配置走 .env；DEV_MODE/OAUTH_READY；时区 Asia/Shanghai；静态目录
│   ├── urls.py                 ← admin / 首页 TemplateView / include core.urls / DEBUG static
│   └── wsgi.py / asgi.py
├── templates/index.html        ← 四视图（home/result/plaza/me）+ 三模块 tab + 广场详情弹层
├── static/
│   ├── app.js                  ← H5 状态机：API_BASE / runKey / DEBUG_TRACE / enhanceSelects / 三模块 / 全部接口
│   └── styles.css              ← H5 样式：肥皂泡、气球动效、select-popup fixed、≤620/≤380 响应式
└── core/
    ├── models.py               ← 14 张 fyp_ 表
    ├── identity.py             ← IP + 匿名身份（HMAC 脱敏、事务行锁、回环放行）
    ├── quota.py                ← 额度闸门（consume 挂 /api/excerpts）
    ├── logic.py                ← Node v3.4 业务规则翻译（纯函数，易测）
    ├── services.py             ← 编排层：资料链路 / 模型预算 / 先试着 / 广场
    ├── moderation.py           ← 敏感词唯一入口（DB 词库 + 文件兜底 + 审计）
    ├── prompts.py              ← ★ 唯一可编辑 prompt 入口（改完重启 Django，/api/prompts 核对）
    ├── views.py                ← 全部接口（VERSION = "0.7.6"）
    ├── urls.py                 ← 17 条路由（无 _test）
    ├── admin.py / tests.py     ← 后台管理 / 26 项测试（provider 全打桩，零费用）
    ├── providers/              ← base / zhihu(真实 HTTP + 凭据库读密钥) / deepseek / moderation / 工厂
    ├── data/sensitive_words.txt
    ├── management/commands/ip_policy.py
    └── migrations/0001_initial + 0002_* + 0003_alter_dailytrythis_source + 0004_remove_plazapost_query_hash_plazapost_like_count_and_more
```

**前端三模块**（顶部 `module-tabs`）：
- **拆解困惑**（coach）= 主流程（输入 → 弹窗经历 → 泡泡 → 结果）；结果页 `publishBtn`「公开到广场」。
- **困惑广场**（plaza）= 列表卡片 → 详情弹层（路径 / 分岔轨迹 / 原文链接，**无摘录全文**）→ 举报 / 撤回 / 点赞 / 排序。
- **我**（me）= 身份 + 今日额度 + 轻量注册 + 我公开过的路径。

**归属口径**：后端广场 list/detail 统一返回 `author:"匿名"`、**不回显 owner id**，前端用 sessionStorage `fyp_my_plaza_posts` 记录本会话 publish 返回的 `post.id`，`isMyPost()` 只认本会话；清浏览数据即失效。跨设备看「我的」需后端加过滤接口（**未做**）。

---

## 5. 接口清单（17 条，全部已实现）

**基础**：`GET /api/status`、`GET /api/session`、`GET /api/quota`（只读快照）、`POST /api/register`（需 `X-CSRFToken`）、`GET /api/prompts`（线上禁用）。

**业务主流程**（POST，返回结构对齐 Node v3.4 前端契约）：

| 接口 | 作用 | 关键点 |
|---|---|---|
| `/api/excerpts` | 真人经历 | **额度闸门挂点**（扣 1 次）；真实知乎 `zhihu_search`；失败 502 停止；返回 `{excerpts, source, debug, runId, runKey, quota}`，`runId` 与 `runKey` 同为服务端 `token_urlsafe(18)` |
| `/api/model-excerpts` | AI 参考要点 | 独立可选接口，全链路 `source=model` /「AI 生成·非真人经历」，**不自动兜底** |
| `/api/analyze` | 意图分类 + 问题诊断 | 开放体系；`tree` 恒 null；`applyDirectRule` 直出 |
| `/api/branch` | 泡泡树 | 4-6 环 / 每层 3 个；两次失败按维度本地造树（非静态） |
| `/api/path` | 路径 + 同屏关怀 | `truncated=false` / `note=""`；静默存轨迹与 `stopped` |

**「先试着」**：`GET /api/try-this`。**v0.7.6 起改为纯读库**（用户 2026-12-01 明确要求）：用户定期在 admin / 数据库里维护 `fyp_daily_try_this.items`，接口用 `order_by("-usage_date", "-id").first()` 取**日期最新的一批**（最多 6 条），**不再调用知乎热榜、不再调用 DeepSeek、不再自动写库、不消耗任何额度**。表为空时返回 `items: []` + `empty: true`，前端隐藏示例区，不影响主流程。

> **前端已接线（v0.7.6）**：`static/app.js` 新增 `API.tryThis()` / `renderTryChips()` / `loadTryChips()`；
> 首页 `#tryExamples` 与弹窗内 `#tryAgain` 两处写死 chip 已删除，改由接口动态渲染，
> 点击改用 `document` 事件委托（动态节点同样可点）。库中已放 1 条初始示例（3 条困惑句），
> 用户在 admin 改 `items` 或新增一行即生效。`prompts.SYS_TRY_THIS` / `USER_TEMPLATES["tryThis"]` 保留但标注停用。

**广场**：`GET /api/plaza?sort=new|likes`、`GET /api/plaza/detail?id=`、`POST /api/plaza/publish`、`POST /api/plaza/delete`（软删）、`POST /api/plaza/report`、`POST /api/plaza/like`（toggle，行锁 + 唯一约束，可取消不重复）。

**已删除**：`/api/seed`、`/data/seed.json`、`/api/_test/*`（全部 404）。

---

## 6. 数据库（14 张 `fyp_` 表，MySQL 8.0.46 / `findyourpath` / utf8mb4）

**第 3 步 6 张**：`QuotaConfig`（单例，规则唯一来源）/ `IpRecord` / `Visitor` / `GlobalDailyUsage` / `SessionDailyUsage` / `QuotaAttemptLog`

**第 5～7 步 + v0.7 共 8 张**：
- `SearchRun`：一次拆解（query / source / flow / analysis / result / evidence_links / model_calls / stopped / `run_key`）
- `DecisionTrail`：泡泡轨迹（`custom_hash` 只存哈希不存原文）
- `DailyTryThis`：**人工维护的示例困惑内容池**（`usage_date` = 内容日期/批次标记，非空、`db_index=True`、**不再 unique**、`default=timezone.localdate` 服务端按 Asia/Shanghai 当天生成、admin 中只读；读取取 `(usage_date, id)` 倒序第一条，**不要求等于今天**；`items` 最多 6 条生效；`source` / `from_cache` 是停用的历史字段；admin 名「每日缓存」）
- `SensitiveWord`（admin 可维护）/ `ModerationLog`（只存 scene/categories/hit_hash）
- `PlazaPost`：快照 + `like_count` + 软删，OneToOne→SearchRun；**`query_hash` 已删除，不再按困惑去重**
- `PlazaReport`：UniqueConstraint(visitor, post)
- `PlazaLike`（v0.7 新增）：UniqueConstraint(visitor, post)，toggle

**外键链**：`IpRecord → Visitor → {SessionDailyUsage, QuotaAttemptLog, SearchRun}`；`SearchRun → {DecisionTrail, PlazaPost}`；`PlazaPost → {PlazaLike, PlazaReport}`。无孤立表，已用 MySQL DDL 验证。

**SQL 事实**：`evidence_links` 只含 4 字段（title/author/source/url），**绝不存摘录全文**；测试断言详情里无 `summary`。

---

## 7. 已锁定设计决策及理由

| 决策 | 内容 | 理由 |
|---|---|---|
| 三态 | `dev=true`（本地便利）/ `dev=false`（线上：关本地放行、敏感词接阿里云）/ `oauth_ready`（预留，知乎 OAuth 未开放，无 PKCE/refresh/撤销） | 用户要求留迁移余地 |
| 真 / 假 | 知乎真实 HTTP 直连、DeepSeek 真实、敏感词本地、MySQL 本地、额度闸门生效；**无 Mock、无预置资料** | 用户明确「我要看到模拟的实际情况」「需要真实测试」 |
| 额度闸门 | 全局 10/天 + 单会话 2/天，每日 0 点（Asia/Shanghai）按 `usage_date` 分桶重置（不跑 cron）；上限存 `fyp_quota_config` 单例（admin 可改即时生效）；**先全局后个人**；事务 + `select_for_update()` 防超卖；只挂 `/api/excerpts`（点一次「开始拆解」扣 1 次） | 用户：mock 可无限注册 → 双限额防盗刷 |
| 账号 | HttpOnly Cookie `fyp_sid` 匿名身份为主 + 可选轻量注册（用户名 3-32 / 密码 ≥8，Django auth 哈希）；注册只补名字**不清零额度**；同一 IP 最多 5 个身份，白名单/单独上限/重置落 `fyp_ip_record`；IP 只存 HMAC 哈希 + 脱敏，默认只信 `REMOTE_ADDR` | 用户第 9 轮 3 条补充 |
| 广场 | 默认不公开 → 结果页显式公开 → 写快照（无全文）→ 统一「匿名」→ 软删不可改 → 未登录可看 → 先发后审 + 举报 → 敏感词后端强制；**取消按困惑去重**；点赞 toggle；时间/赞数排序 | 用户 v0.7 明确「找重复不是看发送者重复」 |
| 数据 | 终止只存不显；轨迹照存；不做泡泡质量评分；敏感词命中只存类别 + 哈希 | 用户拍板 |
| 安全最小集 | 输入长度上限 500、单次流程模型调用上限 8、`DEBUG=False`（线上）、`ALLOWED_HOSTS`/CSRF、`/api/prompts` 线上禁用 | 用户「我已回答」视为接受 |
| **推迟** | Ubuntu / 阿里云 ECS/RDS、nginx/services、子域名、HTTPS、内容安全 RAM、OAuth 配置 | 等用户说「可以了」 |

---

## 8. 环境、命令与 3 个必踩的坑

| 项 | 事实 |
|---|---|
| Python | `C:\Users\MoreMods\.conda\envs\FindYourPath\python.exe`（3.11.18） |
| Django | 5.2.19 LTS；PyMySQL 1.2.4 / requests 2.34.2 / python-dotenv 1.2.4 |
| MySQL | 8.0.46，`MySQL80` 服务，库 `findyourpath`；客户端 `C:\Program Files\MySQL\MySQL Server 8.0\bin\mysql.exe`（不在 PATH） |
| 时区 | `Asia/Shanghai`，`USE_TZ=True` |
| 知乎端点 | `https://developer.zhihu.com/api/v1` + `GET /content/zhihu_search?Query=&Count=`，`Authorization: Bearer` + `X-Request-Timestamp`（秒级） |

**3 个坑**：
1. 直接敲 `python` 会串到系统 3.13 + Django 6.1.3 → **一律用绝对路径**。
2. `mysql` 客户端不在 PATH → 用绝对路径。
3. PyMySQL 适配写在 `config/__init__.py`（`pymysql.install_as_MySQLdb()`），必须早于 settings 加载。

**另外 3 个操作习惯**：
- Django 测试客户端默认 Host=`testserver` 会被 `ALLOWED_HOSTS` 拦 → 用 `Client(HTTP_HOST='localhost')`。
- PowerShell 用 `$code | & $py -`（stdin 喂代码）；中文字面量经管道会失真，断言用 `\uXXXX` 转义。
- `runserver --noreload` 会缓存旧模板 → **改 `index.html` / `app.js` / `styles.css` / `views.py` 后必须重启服务**；静态资源改版本号 `?v=0.7.6` 破浏览器缓存。

**命令速查**：

```powershell
$py = "C:\Users\MoreMods\.conda\envs\FindYourPath\python.exe"
$d  = "C:\Users\MoreMods\Documents\WorkSpace\PythonProjects\DjangoProjects\FindYourPath"
& $py "$d\manage.py" check
& $py "$d\manage.py" migrate
& $py "$d\manage.py" test core -v 1
& $py "$d\manage.py" runserver 0.0.0.0:8000 --noreload   # 恢复服务（当前已停止）
& $py "$d\manage.py" runserver 0.0.0.0:80   --noreload   # 跨设备时再起
& $py "$d\manage.py" ip_policy 203.0.113.7 --show
node --check "$d\static\app.js"
```

**跨设备访问**：`ALLOWED_HOSTS=*`（已在 `.env` / `.env.example`）。LAN IP **会随网络变化**（11-30 是 `172.20.10.2`，12-01 变 `10.61.146.121`），每次用 `Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway }` 重取。Windows 防火墙需管理员放行：

```powershell
netsh advfirewall firewall add rule name="FindYourPath-Dev" dir=in action=allow protocol=TCP localport=80,8000
```

**沙箱代理坑**：本机 `HTTP_PROXY` 的 `NO_PROXY` 只含 `127.0.0.1`，用 `curl` 测 LAN IP 会收到代理返回的 **502（不是服务故障）** → 必须 `curl --noproxy '*' http://<LAN IP>/api/status`。

---

## 9. 密钥、额度、安全

**密钥存放（绝不写进项目文件）**：
| 密钥 | 位置 | 脱敏值 | 读取方式 |
|---|---|---|---|
| 知乎 Access Secret | Windows 凭据库 `LegacyGeneric:target=zhihu-cli:access-secret` | `f8ec...8f1e` | `core/providers/zhihu.py` 运行时用 ctypes `CredReadW` 读（UTF-8 优先），环境变量优先 |
| DeepSeek API Key | 用户级环境变量 `DEEPSEEK_API_KEY`（HKCU\Environment，持久） | `sk-c533...0fb6` | 后端 `os.environ`；已运行 shell 可能读不到，必要时从注册表读或重启终端 |

**⚠️ 给下一个 AI 的警告**：完整对话记录 jsonl 中**第 002 条与第 010 条用户消息含明文密钥**。不要读取、引用、复述、写入任何文件。日志与回复只出现脱敏值。用户曾主动拒绝分享 `.env` 敏感内容（工具返回 `REJECTED_SENSITIVE_SHARING`），不要尝试读取或复述 `.env`。

**知乎额度事实（自然日重置，同账号所有 Secret 共享，查询额度本身不消耗）**：
| 额度项 | 上限 | 对应能力 |
|---|---|---|
| `zhihu_search` | 10/天 | 站内真人回答检索（`/api/excerpts` 用） |
| `hot_list` | **2/天** | 【v0.7.6 已停用】原「先试着」热榜，现改纯读库，不再调用 |
| `question_discovery` | 10/天 | `question recommend` 与 `question answers` **共用** |
| `zhida_openai` | **2/天** | `answer` 直答，不能作常规调用 |
| `global_search` | 10/天 | 全网搜索 |

**注意**：本地与未来线上共用同一 Secret 会互抢额度。DeepSeek 有费用，曾出现 `402 Insufficient Balance`（已映射为 `INSUFFICIENT_BALANCE` 并人话化提示）。

**额度闸门与应用额度是两回事**：闸门是应用自己的全局 10 / 单会话 2；知乎额度是上游 API 的。手机与电脑是不同匿名 Cookie，个人额度分开计，全局额度共享。

---

## 10. 全部踩坑记录（根因 / 修法 / 防复发）

| # | 现象 | 根因 | 修法 | 防复发 |
|---|---|---|---|---|
| 1 | `mysqlclient` Windows 编译失败，带崩整条 pip | 需本地编译 | 改 PyMySQL + `config/__init__.py` 适配 | 锁死 requirements |
| 2 | `python` 串到 3.13 / Django 6.1.3 | PATH 里有独立 Python313 | 全命令绝对路径 | 写进红线 |
| 3 | `.env` `DB_PASSWORD` 空 → 1045 | MySQL root 需密码 | 用户补齐；检查通过才进下一步 | 依令终止，不硬闯 |
| 4 | 测试客户端 `DisallowedHost` | 默认 Host=`testserver` | `Client(HTTP_HOST='localhost')` | 测试基类统一 |
| 5 | PowerShell 中文断言误报 | here-string 经 stdin 失真 | 断言用 `\uXXXX` | 固定写法 |
| 6 | `API_BASE is not defined` | 批量替换漏了常量定义 | 补 `const API_BASE = ''` | 改前端常量后 curl 实际响应核对 |
| 7 | 改模板不生效 | `--noreload` 缓存旧模板 | 重启 + `?v=` 破缓存 | 写进操作习惯 |
| 8 | 换困惑答案不变 | `MockZhihuProvider` 读固定 `seed.json`；前端 3 处降级 | 物理删 seed/路由/兜底，改单一 `serviceReady`，失败 `abortFlow()` | 红线 1 |
| 9 | 知乎 API 失败 | `.env` Secret 空 + 端点写成 `POST /zhihu_search` | 改官方 `GET /content/zhihu_search?Query=&Count=` + 凭据库读密钥 | 端点以官方文档为准 |
| 10 | 作者下拉漂到左上角 | 原生 `select` 弹层在内嵌预览定位错乱 | 隐藏 select 存值 + `enhanceSelects()` 挂 body、fixed 定位 | 不用原生 select 弹层 |
| 11 | 「先试着」一直静默回退 | `DailyTryThis` 写入用不存在的 `fromCache` | 改 `from_cache` + 迁移 0003 | 写库字段名对照 model |
| 12 | 页面出现 `QUOTA_XXX` 内部码 | 错误码直出 | `ERR_MESSAGES` 人话映射，`errText()` 统一 | 红线 5 |
| 13 | 广场按困惑去重不合需求 | 早期设计有 `query_hash` | 删字段 + 去重查询 + 迁移 0004；保留 run 级 OneToOne 幂等 | 红线 9 |
| 14 | 点赞可重复 / 不能取消 | 无唯一约束、无 toggle | `PlazaLike` UniqueConstraint + 行锁 toggle；前端连点禁用 | 已测 1→0→1 |
| 15 | 经历「先显示后逐一消失」，连续 3 轮改错方向 | **纯 CSS**：`opacity:0` 基础值 + `backwards` 不保留终态 + `animation-delay` 错峰 | `backwards`→`both`，删基础 `opacity:0`；撤掉全部按钮/回看条/停留，改双条件自动门 | 「元素闪一下就没」先查 `opacity` 基础值与 `animation-fill-mode`，别改业务流程 |
| 16 | 终止提示「你在 q1 后终止」 | 端到端贯穿：前端 → prompt → 模型复述 → 结果 | 全链路切断，`sanitizeResult()` 强制置空，prompt 明令禁止 | 「不要提示 X」要查全链路含 prompt |
| 17 | 公开自己的困惑报 Forbidden | 前端自增 `runId` 被当 `run_key`，`.first()` 命中别人同号 run | 服务端生成 `token_urlsafe(18)` 的 `runKey`，全链路透传 + `_run()` 按 visitor 过滤 | 主键必须服务端生成 |
| 18 | 分岔区每选一次框变小 | `renderProgress()` 逐环堆叠节点 + `.compact` 常驻经历区 | 固定 2-3 节点；`setPhase('bubbles')` 整块隐藏经历 | 已用无头 Edge 双轮截图核对 |
| 19 | `_test` 后门风险 | 临时验证接口 | 7 项清单全删 + 防后门测试 | 红线 2 |
| 20 | 删日志函数会全崩 | 全流程 63 处 `log()` 埋点 | 保留同名函数 + `DEBUG_TRACE=false` 默认静默 | 红线 10 |
| 21 | `curl` LAN IP 返回 502 | 沙箱 `HTTP_PROXY` 代理了局域网地址 | `--noproxy '*'` 直连 | 别误判为服务故障 |
| 22 | 跨设备地址失效 | 换网络后 LAN IP 变了 | 每次重取 `Get-NetIPConfiguration` | 服务绑 `0.0.0.0` 本身不受影响 |

---

## 11. 当前真实状态（截至 2026-12-01 23:45）

| 项 | 状态 |
|---|---|
| 版本 | `core/views.py` `VERSION = "0.7.6"`；`templates/index.html` 静态资源 `?v=0.7.6` |
| 测试 | `manage.py test core` → **31/31 OK**（隔离临时库，provider 全打桩、零费用） |
| Django 检查 | `manage.py check` → 0 issues |
| JS | `node --check static/app.js` 通过 |
| 迁移 | 0001 ~ **0006**（0005 `usage_date` 默认值；0006 去 unique 改批次标记）全部已应用；开发库 14 张 `fyp_` 表 |
| 后门 | `/api/_test/*` 全 404；`settings.TEST_API_ENABLED` 不存在；业务代码 0 命中（仅 `core/urls.py` 历史注释与 `core/tests.py` 防后门断言里保留字样） |
| 密钥 | 全项目文本扫描 0 明文命中 |
| 日志窗口 | 线上 HTML / CSS / JS 中日志相关残留数均为 0；`DEBUG_TRACE=false`；`status-pill` 保留 |
| **后台服务** | **已按用户要求停止**：原 `0.0.0.0:80`（PID 55952）与 `0.0.0.0:8000`（PID 42788）两个 `runserver` 进程已终止，端口监听数 **0**，无残留 headless Edge |
| 恢复命令 | 见第 8 节；改代码后必须重启（`--noreload`） |
| 今日额度 | 11-30 冒烟后曾重置应用计数；12-01 未再重置（用户可能已用 2 次）。不要擅自重置 |
| 遗留数据 | 冒烟测试产生的 `Visitor#3`（127.0.*.*）未清理，避免误伤用户记录 |
| 临时产物 | WorkBuddy 会话目录 `.tmp/` 下有无头浏览器历史调试截图/目录，与项目代码无关，可安全删除 |

**验证方法（恢复服务后）**：
```bash
curl --noproxy '*' -s http://127.0.0.1:8000/api/status      # version = 0.7.6
curl --noproxy '*' -s http://127.0.0.1:8000/api/prompts     # 9 个 prompt 键
curl --noproxy '*' -s http://127.0.0.1:8000/api/plaza?sort=likes
```

---

## 12. 已知「代码注释 / 文档」与实现不一致（★ 别被带偏）

这几处是历史迭代留下的过时描述，**以实际代码为准**：

| 位置 | 过时描述 | 真实情况 |
|---|---|---|
| `core/urls.py` 底部注释 | 「dev=true 走 DeepSeek，dev=false 走真实知乎」 | **v0.7.6 已同步**：现写「/api/excerpts 无条件真实调用知乎开放平台 zhihu_search，与 DEV_MODE 无关」 |
| `core/views.py` 头部注释第 9 行 | 「前端每次开始拆解生成新 runId，后端以 `SearchRun.run_key` 记录」 | `runKey` 由**服务端** `token_urlsafe(18)` 生成；前端 `runId` 只做竞态保护 |
| `HANDOVER.md` 头部（第 0 节） | 更新时间 2026-11-30 23:05 / `version=0.7.0` / 25 项测试 / 「仅剩第 9 步」 | 实际 **0.7.6 / 31 测试**；且已新增第 13/14/15/16 节（跨设备、手机适配、日志移除与架构口径、每日缓存修复） |
| `HANDOVER.md` 第 4 节「广场」 | 「归一化精确去重命中提示『已有人问过』并跳已有卡片」 | **已删除困惑去重**（v0.7），只保留 run 级幂等 |
| `HANDOVER.md` 第 6 节 `/api/excerpts` | 返回 `{excerpts, source, runId, quota}` | 实际还含 `debug` 与 **`runKey`** |
| `MEMORY.md` 旧条目 | 「终止时告知未答」/「泡泡 3-6 个 / 5 preset」/「prompt 入口 prompts.js」 | 分别是 v3.4 终止零提示 / v3.0 固定 3 气泡 / Django `core/prompts.py` |

**建议下一个 AI 第一件事**：把上表**剩余 5 处**注释/文档同步为真实实现（`core/urls.py` 已于 0.7.6 同步），避免再次产生理解偏差。

---

## 13. 未完成 / 待办 / 明确推迟

**A. 用户明确要求「现在只记住，不要操作」**
1. ~~「试试」板块每日更新为真实问题发现~~ → **已被用户 2026-12-01 23:38 的新决策取代并作废**：
   用户明确「前端的试试变成从数据库提取到的信息，我会定期在数据库里更新信息，不再需要从知乎热榜拉取再分析了」。
   现已实现 `load_try_this()` 纯读库 + 前端动态渲染（见第 5 节），**零额度消耗**。
   **不要再启用 `question recommend` / 热榜 / DeepSeek 改写**；若将来要恢复任何会扣额度的自动刷新，仍必须先告知用户评估额度。
2. 若将来把真人经历摘要改成调用官方「回答摘要 / 直答」生成，同样需先告知用户评估额度（`question_discovery` 与 `zhida_openai` 共用/独立池）。

**B. 明确推迟（等用户说「可以了」）**
3. **第 9 步线上部署**：Ubuntu / 阿里云 ECS + RDS、`gunicorn + nginx + systemd`、`whitenoise`、`CRON_TZ=Asia/Shanghai`、密钥进环境变量或阿里云 Secret、HTTPS、CORS 白名单、内容安全 RAM、`oauth_ready` 预留位、子域名。nginx/services 改动、ECS/RDS 版本、Ubuntu 版本等信息等用户给。
4. 正式上线前更换知乎 Secret（当前与本地共用同一账号额度）。
5. Windows 防火墙入站放行 TCP 80/8000（需管理员权限，当前会话不是管理员）。

**C. 已知功能缺口（未做，非阻塞）**
6. 广场「我的卡片」跨设备归属：需后端加按 visitor 过滤的接口，目前只认本浏览器会话 sessionStorage。
7. 同 IP 匿名注册上限 5 个（已实现），但前端无对应提示界面。
8. `HANDOVER.md` 头部与第 12 节列出的 6 处过时描述待同步。

**D. 不要再做的事**
9. 不要恢复预置库 / Mock / 静默降级 / `_test` 接口 / 日志窗口 / 按困惑去重 / 终止提示。
10. 不要擅自启用任何会新扣知乎额度的接口。

---

## 14. 用户偏好与沟通禁忌

| 项 | 事实 |
|---|---|
| 反馈风格 | **直接、重逻辑正确性**。会明确指出「降级到静态预置」「换问题答案不变」「泡泡选项不对」这类**根因问题**，要求先修根因再做表面效果 |
| 表达 | 曾两次表示「看不懂」长文/术语 → 日常回复用**大白话、短句、少表格**；但交接文档面向专业接手者刻意写详细 |
| 流程偏好 | 早期严格要求「一步一步来、问题全部解决前不编码、先给方案等确认」；11-30 明确改为「不再需要一步一步来，先把后端补好，我统一测试再提修改」 |
| 安全敏感 | 主动担心「模型幻觉导致忘记删后门」；主动拒绝分享 `.env` 敏感内容；密钥保密要求极高 |
| 额度敏感 | 涉及额度超支的改动必须先告知、由用户决定 |
| 取消指令 | 曾明确「用户取消了后台重启命令，不要重试/重启它」→ 遇到 `[SYSTEM NOTIFICATION - NOT USER INPUT]` 类通知，不要当成用户确认或批准 |
| 后台任务通知 | 停止服务导致的 `failed` 通知是预期事件，不是新故障，简短说明即可 |

---

## 15. 版本演进速查

| 版本 | 日期 | 主要变化 | 测试数 |
|---|---|---|---|
| Node v1.1 | 11-23 | 首次编码：DeepSeek 主力 + 知乎 CLI 摘录，两次生成 | — |
| v2.0 | 11-23 | `/api/analyze` 诊断、确定性直出规则、顶部日志终端、决策横幅 | — |
| v2.1 | 11-23 | 三级资料链路、`/api/model-excerpts`、全链路来源标注 | — |
| v2.2 | 11-23 | 意图分类驱动泡泡、`prompts.js` 唯一入口 | — |
| v2.3 | 11-24 | 泡泡 3-6 个、经历短摘要、试试待办 | — |
| v3.0 | 11-24 | 参数收紧 4-6 环 / 3 气泡、App 化重构 | 26 项脚本断言 |
| v3.1 / v3.2 | 11-24 ~ 11-25 | 经历保留尝试（**方向错误，已回退**） | — |
| v3.3 | 11-25 | 真根因 CSS `backwards`→`both`，双条件自动门 | 26 项脚本断言 |
| **v3.4** | **11-26** | **Node 原型定稿**：路径不显文献、搜索范围前置、终止零提示 | 26 项脚本断言 |
| Django 0.2.0 | 11-29 | 第 2 步地基配置（settings / .env / provider 骨架 / status） | — |
| 0.3.0 | 11-29 | 第 3 步：匿名身份 + 额度闸门 + IP 注册限制 | 16 |
| 0.4.1 | 11-30 | 修 `API_BASE is not defined` | 22 |
| 0.4.2 | 11-30 | **移除预置库与全部降级** | 23 |
| 0.5.0 | 11-30 | **知乎真实 HTTP 直连**、凭据库读密钥、下拉漂移修复 | 24 |
| 0.6.0 | 11-30 | 三模块布局（我 / 困惑广场 / 拆解困惑） | 24 |
| 0.7.0 | 11-30 | 六项用户反馈修复（额度 / 下拉 / 错误码 / 广场 / 动效 / 泡泡质感） | 25 |
| 0.7.1 / 0.7.2 | 11-30 ~ 12-01 | 手机适配中间版 | 26 |
| 0.7.3 | 11-30 | `runKey` 修复 Forbidden、分岔区收缩、完整手机适配 | 26 |
| 0.7.4 | 12-01 | 移除前端日志窗口 + 明确前后端架构口径 | 26 |
| 0.7.5 | 12-01 | 修复每日缓存 `usage_date` 非空默认值 + admin 更名「每日缓存」 | 28 |
| 0.7.6 | 12-01 | 「先试着」改纯读库人工维护，零额度消耗 | 31 |
| 0.8.0 | 12-03 | 阿里云内容安全真实接入 + 四接口额度闸门补齐 | 37 |
| 0.8.1 | 12-03 | 拆解敏感词补齐 + 审核工厂 auto 修复 + runKey 绑定困惑 + analyze 幂等防重复烧额度 | 43 |
| **0.8.2** | **12-03** | **广场详情关闭不再误跳首页**（当前版本） | **43** |

---

## 16. 文档与记忆索引（去哪找什么）

| 路径 | 内容 |
|---|---|
| `C:\Users\MoreMods\Documents\WorkSpace\PythonProjects\DjangoProjects\FindYourPath\HANDOVER.md` | 项目快速交接 15 节（红线 / 接口 / 表 / 命令 / 跨设备 / 手机适配 / 架构口径）。**头部过时，见本文第 12 节** |
| `...\FindYourPath\HANDOFF-FOR-NEXT-AI.md` | 本文件（全量交接） |
| `C:\Users\MoreMods\WorkBuddy\2026-11-22-21-51-35\.workbuddy\memory\MEMORY.md` | 项目长期约定、红线、待办、用户偏好 |
| `...\memory\2026-11-22.md` ~ `2026-12-01.md` | 8 份每日工作日志（按日期覆盖全部迭代细节） |
| `C:\Users\MoreMods\WorkBuddy\2026-11-22-21-51-35\知前带后\` | Node Demo v3.4 原型（`server.js` / `prompts.js` / H5 三文件 / README），**行为基准，不再开发** |
| `C:\Users\MoreMods\WorkBuddy\2026-11-22-21-51-35\知前带后-*.md` / `.html` | 选题 HTML、PRD、TDD（历史文档，部分设计已被后续决策推翻） |
| `C:\Users\MoreMods\.workbuddy\projects\...\f6343412-....jsonl` | 完整对话记录（5740 行 / 28 MB）。**含明文密钥，见第 9 节警告** |

---

**文档结束。** 与代码不一致时，以实际代码 + 数据库为准，并第一时间同步 `HANDOVER.md` 与本文件。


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

- `/api/analyze` 在 DeepSeek 前独立检测用户困惑；命中不调用模型、不增加 `model_calls`。
- 审核故障统一 503 `MODERATION_UNAVAILABLE`，不静默放行；excerpts 审核异常也不再 500。
- `_require_run()` 绑定原始 query，runKey 不能换题盗刷；analyze 成功后幂等返回，重复请求不二次调用模型。
- 按用户要求，敏感词只用于拆解困惑，不扩展至泡泡自定义内容/路径接口。
- 审核工厂根因修复：`MODERATION_PROVIDER=auto` 下，有阿里云密钥时 dev 模式也真实审核；无密钥的 dev 才用本地词库。运行态已确认 `moderation=aliyun`。
- 测试 **43/43 通过**，版本与静态资源 `0.8.1`。
