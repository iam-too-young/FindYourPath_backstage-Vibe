# 知前带后 · FindYourPath · Django后端

知前带后是一个把「困惑 → 真人经历 → 决策路径」连成一条线的 H5 应用：从知乎实时检索真人回答作为参考，用逐层追问帮用户把模糊的处境问清楚，行动路径并给与安慰。
体验链接在此（域名有些丑，但是确实便宜嘿嘿）：https://www.ocrolrclrkcekxjwxkexwmwxexfe.asia/

## 技术栈

| 项目       | 版本 / 选型                          |
| -------- | -------------------------------- |
| 语言       | Python 3.10+                     |
| Web 框架   | **Django 5.2.19**                |
| 数据库      | MySQL（utf8mb4）                   |
| MySQL 驱动 | PyMySQL 1.2.4（纯 Python，免编译）      |
| 前端       | 原生 HTML / CSS / JavaScript，无构建步骤 |
| 外部服务     | 知乎开放平台、DeepSeek、阿里云内容安全          |

完整依赖见 [`requirements.txt`](requirements.txt)：

```
Django==5.2.19
PyMySQL==1.2.4
requests==2.34.2
python-dotenv==1.2.4
alibabacloud-green20220302==3.7.0
```

## 架构

Django 同源托管单页应用，不拆前后端部署：

- `templates/index.html` 是页面空壳，`static/app.js` / `static/styles.css` 是前端全部逻辑与样式；
- 前端通过同源 `/api/*` JSON 接口取数（`API_BASE = ''`），不带跨域、不做 token 透传；
- 知乎 Access Secret、DeepSeek Key 等密钥只留在后端，前端拿不到；
- 业务集中在 `core` app：身份与额度闸门、审核、模型调用、决策逻辑与广场；
- 配置从 `.env` 读取（有 `.env` 优先，无则读系统环境变量），业务代码只依赖 `django.conf.settings`。

## 本地运行

### 1. 前置要求

- Python 3.10+
- MySQL，并已建好数据库（默认名 `findyourpath`）：

```sql
CREATE DATABASE findyourpath DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
```

### 2. 安装依赖

```bash
python -m venv .venv
source .venv/bin/activate          # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. 配置环境变量

复制配置模板并填写：

```bash
cp .env.example .env
```

至少填写以下项目：

| 变量                    | 说明                               |
| --------------------- | -------------------------------- |
| `DB_PASSWORD`         | 本地 MySQL 密码                      |
| `DEEPSEEK_API_KEY`    | DeepSeek 密钥（本地开发也会真实调用）          |
| `ZHIHU_ACCESS_SECRET` | 知乎开放平台密钥；留空则运行时从 zhihu-cli 凭据库读取 |
| `SECRET_KEY`          | 本地可留空自动生成；**线上必须配置**             |

本地开发保持 `DEV_MODE=true`、`DEBUG=true`：`DEBUG=true` 时由 Django 托管静态文件，`DEV_MODE=true` 时启用本地敏感词与回环 IP 放行。两者为 `false` 即为线上模式。

> 阿里云内容安全密钥（`ALIYUN_ACCESS_KEY_ID` / `ALIYUN_ACCESS_KEY_SECRET`）仅线上模式需要；本地模式用内置词库审核。

### 4. 初始化数据库并启动

```bash
python manage.py migrate
python manage.py runserver
```

打开 <http://127.0.0.1:8000/>。健康检查：`/api/status`（返回版本号与服务配置状态）。

### 5. 运行测试

```bash
python manage.py test core
```

## 目录结构

```
.
├── config/               Django 工程配置（settings / urls / wsgi / asgi）
│   └── __init__.py       PyMySQL → MySQLdb 适配层
├── core/                 业务 app
│   ├── models.py         数据模型
│   ├── views.py          API 视图
│   ├── urls.py           接口路由
│   ├── logic.py          决策流程逻辑
│   ├── prompts.py        所有模型 prompt（统一维护）
│   ├── providers/        知乎 / DeepSeek / 内容安全 provider
│   ├── data/             本地敏感词库
│   ├── migrations/       数据库迁移
│   └── tests.py          自动化测试
├── templates/            页面空壳
├── static/               前端 JS / CSS / 背景图
├── requirements.txt      Python 依赖
├── .env.example          配置模板（无真实密钥）
└── manage.py
```

## 安全与部署提示

- **不要把任何密钥写进仓库**：`.env`、`.django_secret_key`、`*.sql` 等已在 `.gitignore` 中排除。
- **线上请显式配置** `SECRET_KEY`、`ALLOWED_HOSTS`、`CSRF_TRUSTED_ORIGINS`，并使用环境变量注入密钥，不在服务器放 `.env`。
- **生产部署**需 Gunicorn + Nginx，静态文件先 `python manage.py collectstatic --noinput`；修改了 `templates/` 或 Python 代码后必须重启 Gunicorn（进程会缓存模板），只跑 `collectstatic` 不够。
- 知乎与 DeepSeek 为真实调用，会产生费用；配额上限与 ip 注册限制在数据库中可配，环境变量只是首次初始值。
