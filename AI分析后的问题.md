I'll start by exploring the project structure to understand what we're working with.

两份交接文档已读完。现在开始核查实际代码。

注意到 `static/index.html` 这个可疑残留。继续读核心配置与代码。

关键发现：`AliyunModerationProvider` 在 `DEV_MODE=false` 时直接抛错。继续核实影响面与其他细节。

快速核对两处细节：静态目录里的残留页面，以及 LLM 接口的鉴权与预算。

核对最后两处：调试元信息是否外泄 prompt，以及 `try-this` 的重试行为。

已读完两份交接文档，并逐文件核对了 `config/`、`core/`（views / services / quota / identity / moderation / providers / models / logic）、`templates/`、`static/` 与测试。本地实测：`manage.py test core` **26/26 通过**，`check --deploy` 报 5 条警告（因当前 `.env` 还是 `DEBUG=true`）。下面是结论。

* * *

# 一、黑客松是否合格

**结论：作为「功能 Demo」合格，而且完成度明显高于平均水平；但作为「能交付评审的参赛作品」还差三块，其中一块是致命的。**

## 做得好的地方（这些是加分项）

-   产品闭环完整：说出困惑 → 真人经历检索 → 意图分类 → 泡泡澄清 → 路径 + 同屏关怀 → 公开到广场，没有半截功能。
    
-   真数据、不造假：知乎 `zhihu_search` 真实 HTTP 直连，失败直接 502 停止，全项目无 Mock、无 seed、无静默降级。这点很多参赛项目做不到。
    
-   工程纪律好：14 张表外键链完整、额度闸门用事务 + 行锁防超卖、IP 只存 HMAC 哈希、敏感词审计只存类别和哈希、密钥不落盘、`_test` 后门已彻底删干净（有专门的防后门断言）。
    
-   26 条测试全部 provider 打桩、零费用，`logic.py` 抽成纯函数便于测试。
    
-   手机端适配、错误码人话化都做了。
    

## 欠缺一：评委根本跑不动（最致命）

全局额度写死 **10 次/天**，单人 **2 次/天**。评委团几个人点几下就全站 `总额度不足`，后面所有人看到的都是报错页。 同时上游额度更紧：知乎搜索 10/天、热榜 **2 次/天**、DeepSeek 按量计费且历史上出现过 `402 余额不足`。

这不是代码 bug，是**演示策略缺失**。必须准备：提高上限、准备好兜底演示录屏、或给评委单独的白名单身份。

## 欠缺二：没有版本库，也没有面向评委的材料

-   项目目录 **不是 git 仓库**（`git rev-parse` 报 fatal）。没有提交历史、没法提交代码链接、没法证明开发过程。黑客松基本都要求交仓库。
    
-   只有两份写给 AI 的内部交接文档，**没有 README**：没有项目简介、没有架构图、没有一键启动说明、没有演示入口、没有团队分工。评委打开仓库第一眼是 400 行的「给下一个 AI 的交接」，观感很差。
    
-   没有演示视频 / 截图 / PPT 这类兜底物料。
    

## 欠缺三：后端有几处「只在本地成立」的设计

这些本地跑没事，一上公网就暴露（详见第二部分，这里只点合格性相关的）：

-   **四个烧钱接口完全不设防**：`/api/analyze`、`/api/branch`、`/api/path`、`/api/model-excerpts` 都是 `csrf_exempt`，既不校验身份（没有 `_require_visitor`），也不过额度闸门。闸门只挂在 `/api/excerpts` 一个点上。
    
-   更糟的是，单次流程 8 次模型调用的预算 `record_model_call()` 开头就是 `if run is None: return` —— 请求体里不带 `runKey` 就直接绕过预算。也就是说，任何人写个循环 POST `/api/analyze`，就能无限消耗你的 DeepSeek 余额。这是真正的资金风险，不是理论风险。
    
-   「自定义泡泡」的 `customText` 和 analyze/branch/path 里的 `query` **都没过敏感词**。敏感词只在 `/api/excerpts` 入口拦了一次，绕过入口即失效，而广场是公开内容，这有合规风险。
    

## 其他小瑕疵

-   `static/index.html` 是一个 **241 行的过期副本**（还带着已删除的日志窗口 `log-shell`、没有三模块 tab）。`STATICFILES_DIRS` 包含 `static/`，上线 `collectstatic` 后它会被公开在 `/static/index.html`，等于对外挂了一个旧版页面。建议删掉。
    
-   接口返回的 `debug` 字段里有 `requestPreview`（360 字）和 `responsePreview`（460 字），**会把你的 prompt 原文片段吐给任何调用者**。prompt 是这个项目的核心资产，线上应该关掉。
    
-   `/api/try-this` 失败时不写当日缓存行，导致**每次刷新页面都会重试一次热榜**（热榜只有 2 次/天）。代码注释写的是「绝不重试」，实现和注释不符。
    
-   `core/urls.py` 底部注释、`views.py` 第 9 行注释仍是过时描述（交接文档第 12 节也点了这事，一直没改）。
    

**一句话判定**：技术内核够硬，但「评委体验」和「公网安全」两条腿没补齐。补上额度策略 + git 仓库 + README + 给四个烧钱接口加闸门，就是一个很完整的参赛作品。

* * *

# 二、上线阿里云要注意什么

按「会不会直接挂掉」排序。前四条是**不改就一定出事**的。

## 🔴 1. `DEV_MODE=false` 会让整站 500

`get_moderation_provider()` 在非 dev 时返回 `AliyunModerationProvider`，而它的 `check()` 是直接 `raise ProviderError("ALIYUN_MODERATION_NOT_READY")` —— 骨架没实现。 `views.py` 里调用 `moderation.check_text()` **没有任何 try/except**，所以 `/api/excerpts`、`/api/register`、`/api/plaza/publish` 会全部抛未捕获异常 → 500。

你只有两条路：要么真正接入阿里云内容安全（需要 RAM 子账号 + SDK，`requirements.txt` 里现在没有），要么上线仍保持 `DEV_MODE=true` 走本地词库。 注意：现在的本地词库 `sensitive_words.txt` **只有一个占位词** `__test_blocked_word__`，等于没有过滤能力。公开广场 + 零敏感词过滤，这是合规隐患，务必先把词库填上。

## 🔴 2. 上 nginx 反代后，IP 限制会把用户全部锁死

`client_ip()` 默认只信 `REMOTE_ADDR`。走 nginx 之后所有请求的 `REMOTE_ADDR` 都是 `127.0.0.1`，于是：

-   全站所有访客共用**同一条** `IpRecord`；
    
-   `DEV_MODE=false` 时回环放行自动失效（`IP_LOOPBACK_BYPASS` 要求 `DEV_MODE` 为真）；
    
-   第 6 个访客开始，`/api/session` 直接返回 429 `IP_IDENTITY_LIMIT`，**网站对所有新用户不可用**。
    

解决：nginx 配 `proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`，Django 侧 `TRUST_X_FORWARDED_FOR=true`。

⚠️ 但这里还有个安全坑：`client_ip()` 取的是 `xff.split(",")[0]`，也就是**最左一跳 = 客户端可随意伪造的值**。代码注释自己写的是「只取最右一跳」，实现和注释相反。打开这个开关后，攻击者改个请求头就能无限刷新身份、绕过 IP 限制。上线前建议改成取最右一跳，或在 nginx 用 `proxy_set_header X-Forwarded-For $remote_addr;` 强制覆盖。

## 🔴 3. 知乎密钥在 Linux 上读不到

`zhihu.py` 的 `_read_keychain_secret()` 第一行就是 `if sys.platform != "win32": return ""`。Ubuntu 上凭据库这条路直接废掉，只剩环境变量。 而你现在 `.env` 里 `ZHIHU_ACCESS_SECRET` 是**空值**（本地靠 Windows 凭据库兜着）。直接把项目传上去，所有检索会报 `ZHIHU_SECRET_MISSING`。

服务器上必须显式注入 `ZHIHU_ACCESS_SECRET`。另外交接文档里也提过：**上线前换一把新 Secret**，别和本地共用，否则两边互抢每天 10 次的搜索额度。

## 🔴 4. 四个接口会被人刷爆你的 DeepSeek 账单

就是上面第一部分说的那条。公网环境下这是最现实的损失来源。上线前至少要做一样：给 analyze/branch/path 也挂额度闸门、强制要求有效 `runKey` + visitor、或在 nginx 层对 `/api/` 加 `limit_req`。 另外建议在 DeepSeek 控制台设一个消费上限兜底。

## 🟠 5. 必须改的配置项

当前 `.env` 的状态是本地开发态，上服务器要逐项改：

| 项 | 现在 | 线上应为 |
| --- | --- | --- |
| DEBUG | true | false |
| SECRET_KEY | 空 | 必须显式配置（空值 + DEBUG=false 会直接 ImproperlyConfigured 启动失败，这是好事，但别踩） |
| ALLOWED_HOSTS | * | 你的域名 |
| CSRF_TRUSTED_ORIGINS | 空 | https://你的域名（否则注册接口的 CSRF 校验会失败） |
| IP_HASH_SALT | 空（复用 SECRET_KEY） | 显式配一个独立盐，否则以后换 SECRET_KEY 全部 IP 记录对不上 |
| TRUST_X_FORWARDED_FOR | false | true（配合第 2 条） |

另外 `.django_secret_key` 这个本地缓存文件**不要上传服务器**。

## 🟠 6. SSL 相关

你有域名和证书，SSL 在 nginx 终止，所以 Django 侧 `request.is_secure()` 默认是 `False`。需要配 `SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")`，并在 nginx 加 `proxy_set_header X-Forwarded-Proto $scheme;`。

不配的后果：Cookie 的 `secure=not DEBUG` 虽然会是 True（这个没问题），但如果你顺手打开 `SECURE_SSL_REDIRECT=True`，Django 会认为连接不安全而无限重定向。HSTS 建议等稳定后再开，开早了不好回滚。

## 🟠 7. 静态文件没人托管

`config/urls.py` 里的 `static()` 只在 `DEBUG=True` 时注册。`DEBUG=false` 之后 **CSS/JS 全部 404，页面会变成裸 HTML**。 `requirements.txt` 里目前**没有 gunicorn、没有 whitenoise**（注释说"第 9 步再加"）。所以要么装 whitenoise 加中间件，要么 `collectstatic` 到 `staticfiles/` 后用 nginx `alias` 托管。

顺带：`collectstatic` 之前记得删掉 `static/index.html` 那个过期副本。

## 🟠 8. 数据库与进程

-   MySQL 用的是 PyMySQL（纯 Python，Ubuntu 免编译，这点没问题）。
    
-   用 RDS 的话注意白名单、`utf8mb4` 字符集、以及 `CONN_MAX_AGE=60` 要和 RDS 的 `wait_timeout` 对得上。
    
-   时区：Django 已是 `Asia/Shanghai`，但**服务器系统时区和 MySQL 时区也要对齐**，否则额度「每天 0 点重置」会错位（额度是按 `usage_date` 分桶的，不跑 cron，完全依赖本地日期）。
    
-   gunicorn 超时要调大：DeepSeek 单次调用超时设的是 40 秒，一次路径生成可能叠加多次调用。gunicorn 默认 30 秒会直接杀 worker。建议 `--timeout 120`，nginx 对应 `proxy_read_timeout 120s`。因为是同步阻塞调用，worker 数量也要给够。
    

## 🟡 9. 其他

-   `/admin/` 会随域名公开暴露。建议改路径、加 IP 白名单或 basic auth，管理员密码要强（额度配置、敏感词库都在后台，被进去就全完了）。
    
-   `settings.py` 里**没有任何 LOGGING 配置**。`DEBUG=false` 之后出错只有一个 500 白页，排查全靠 gunicorn 的 stdout。上线前建议加文件日志。
    
-   `/api/prompts` 在线上会自动 404（`PROMPTS_API_ENABLED = DEBUG and DEV_MODE`），这点没问题。但前面说的 `debug.requestPreview` 泄露 prompt 片段的问题依然存在，建议线上关掉。
    
-   广场「我的卡片」只认浏览器 sessionStorage，换设备就看不到自己发的内容。不影响上线，但评委如果换设备演示会觉得是 bug，提前知道一下。
    

* * *

## 建议的上线顺序

1.  先决定敏感词走哪条路（接阿里云 or 保持 dev + 填词库）—— 这个不定，站起不来
    
2.  改 `.env` 六项 + 注入知乎新 Secret
    
3.  nginx 两个 header（XFF、X-Forwarded-Proto）+ Django 对应配置
    
4.  给四个烧钱接口加闸门 + DeepSeek 设消费上限
    
5.  装 gunicorn/whitenoise，`collectstatic`，删 `static/index.html`
    
6.  补 git 仓库 + README，调高额度上限，录一份演示视频兜底
    

前五步是「能不能活」，第六步是「能不能拿分」。