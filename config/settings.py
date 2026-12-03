"""
知前带后 · Django 配置（第 2 步：地基配置）

读取顺序（迁移 Ubuntu 时一行代码都不用改）：
  1. 项目根 .env 存在 → load_dotenv(override=True)，.env 优先
  2. 服务器上不放 .env → 直接用系统环境变量 / 阿里云 Secret 注入
  3. 业务代码只从 django.conf.settings 取值，不直接读 os.environ、不读任何密钥文件

三态：
  DEV_MODE=true    本地开发便利（回环 IP 放行、本地敏感词、prompts 接口）；
                   知乎与 DeepSeek 都是真实调用，资料无 Mock、无预置
  DEV_MODE=false   线上：关闭本地放行、敏感词接阿里云；知乎仍为 HTTP 直连；OAuth 未开放
  OAUTH_READY      预留：等知乎 OAuth 开放后启用
"""
from pathlib import Path
import os

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent

# 方案 1：有 .env 就听 .env；没有就听环境变量。override=True 让 .env 覆盖系统同名变量。
load_dotenv(BASE_DIR / ".env", override=True)


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default).strip()


def _env_bool(key: str, default: bool = False) -> bool:
    v = _env(key).lower()
    if not v:
        return default
    return v in ("1", "true", "yes", "on")


def _env_int(key: str, default: int) -> int:
    try:
        return int(_env(key, str(default)))
    except ValueError:
        return default


def _env_list(key: str, default: str = "") -> list:
    return [x.strip() for x in _env(key, default).split(",") if x.strip()]


# ---------------------------------------------------------------------------
# 运行模式（三态）
# ---------------------------------------------------------------------------
DEV_MODE = _env_bool("DEV_MODE", True)
OAUTH_READY = _env_bool("OAUTH_READY", False)   # 预留，当前恒 False
DEBUG = _env_bool("DEBUG", False)
ALLOWED_HOSTS = _env_list("ALLOWED_HOSTS", "127.0.0.1,localhost")

# 线上禁用 /api/prompts：仅本地 dev 可查看 prompt 全文
PROMPTS_API_ENABLED = DEBUG and DEV_MODE

def _load_secret_key() -> str:
    configured = _env("SECRET_KEY")
    if configured:
        return configured
    if not DEBUG:
        from django.core.exceptions import ImproperlyConfigured
        raise ImproperlyConfigured("线上运行必须在 .env / 环境变量中配置 SECRET_KEY")
    # 本地留空：生成一次并缓存，避免每次重启都换 key 导致会话失效
    path = BASE_DIR / ".django_secret_key"
    if path.exists():
        return path.read_text(encoding="utf-8").strip()
    from django.core.management.utils import get_random_secret_key
    key = get_random_secret_key()
    path.write_text(key, encoding="utf-8")
    return key


SECRET_KEY = _load_secret_key()

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "core",   # 知前带后业务 app
]
# 将来真正前后端分离时：pip install django-cors-headers，
# INSTALLED_APPS 加 "corsheaders"、MIDDLEWARE 首位加 "corsheaders.middleware.CorsMiddleware"，
# 并配置 CORS_ALLOWED_ORIGINS / CORS_ALLOW_CREDENTIALS=True。当前同源，不需要跨域。

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ],
        },
    },
]

# ---------------------------------------------------------------------------
# 数据库：本地 MySQL（PyMySQL 适配放在 config/__init__.py）
# ---------------------------------------------------------------------------
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.mysql",
        "NAME": _env("DB_NAME", "findyourpath"),
        "USER": _env("DB_USER", "root"),
        "PASSWORD": _env("DB_PASSWORD"),
        "HOST": _env("DB_HOST", "127.0.0.1"),
        "PORT": _env("DB_PORT", "3306"),
        "OPTIONS": {"charset": "utf8mb4"},
        "CONN_MAX_AGE": 60,
    }
}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

LANGUAGE_CODE = "zh-hans"
TIME_ZONE = "Asia/Shanghai"
USE_I18N = True
USE_TZ = True

STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
# 第 4 步：H5 三文件（app.js / styles.css）+ seed.json 放在项目根 static/，
# 由本目录提供；index.html 单独放 templates/（用 {% static %} 标签引用资源）。
STATICFILES_DIRS = [BASE_DIR / "static"]

DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# ---------------------------------------------------------------------------
# 会话 Cookie（第 3 步匿名会话标识的主载体）
# ---------------------------------------------------------------------------
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_SECURE = not DEBUG   # 本地 http 必须 False，否则 Cookie 根本不会发送
CSRF_COOKIE_HTTPONLY = False
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_COOKIE_SECURE = not DEBUG
CSRF_TRUSTED_ORIGINS = _env_list("CSRF_TRUSTED_ORIGINS")

# ---------------------------------------------------------------------------
# 第三方服务（这些值绝不出现在日志 / 接口响应里）
# ---------------------------------------------------------------------------
DEEPSEEK_API_KEY = _env("DEEPSEEK_API_KEY")
DEEPSEEK_BASE_URL = _env("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
DEEPSEEK_MODEL = _env("DEEPSEEK_MODEL", "deepseek-chat")
DEEPSEEK_TIMEOUT = _env_int("DEEPSEEK_TIMEOUT", 40)

ZHIHU_API_BASE = _env("ZHIHU_API_BASE", "https://developer.zhihu.com/api/v1")
ZHIHU_ACCESS_SECRET = _env("ZHIHU_ACCESS_SECRET")   # dev=true 用不到，留空
ZHIHU_OAUTH_APP_ID = _env("ZHIHU_OAUTH_APP_ID")
ZHIHU_OAUTH_APP_KEY = _env("ZHIHU_OAUTH_APP_KEY")
ZHIHU_OAUTH_REDIRECT_URI = _env("ZHIHU_OAUTH_REDIRECT_URI")

ALIYUN_ACCESS_KEY_ID = _env("ALIYUN_ACCESS_KEY_ID")
ALIYUN_ACCESS_KEY_SECRET = _env("ALIYUN_ACCESS_KEY_SECRET")
ALIYUN_MODERATION_REGION = _env("ALIYUN_MODERATION_REGION", "cn-shanghai")
# auto：配置了阿里云密钥就真实审核；仅 dev 且未配置密钥时用本地词库。
# 也可显式指定 local / aliyun，便于测试与排障。
MODERATION_PROVIDER = (_env("MODERATION_PROVIDER", "auto") or "auto").strip().lower()

# ---------------------------------------------------------------------------
# 安全 / 额度（额度闸门本体在第 3 步建表，这里只是初始值）
# ---------------------------------------------------------------------------
MAX_INPUT_LENGTH = _env_int("MAX_INPUT_LENGTH", 500)
MAX_MODEL_CALLS_PER_RUN = _env_int("MAX_MODEL_CALLS_PER_RUN", 8)
QUOTA_GLOBAL_DAILY_LIMIT = _env_int("QUOTA_GLOBAL_DAILY_LIMIT", 10)
QUOTA_PER_SESSION_DAILY_LIMIT = _env_int("QUOTA_PER_SESSION_DAILY_LIMIT", 2)
QUOTA_RESET_TZ = _env("QUOTA_RESET_TZ", "Asia/Shanghai")

# 同一 IP 最多创建多少个匿名身份（默认值；运行时以 DB 配置表 QuotaConfig 为准，后台可改）
IP_MAX_IDENTITIES = _env_int("IP_MAX_IDENTITIES", 5)
# 本地 dev 时回环地址（127.0.0.1 / ::1）自动放行，避免本机演示清几次 Cookie 就撞满 5 个。
# 线上 DEV_MODE=false 时该放行自动失效，防止反代后 REMOTE_ADDR 全为 127.0.0.1 而全体绕过限制。
IP_LOOPBACK_BYPASS = _env_bool("IP_LOOPBACK_BYPASS", True)
# 默认不信客户端伪造的 X-Forwarded-For；第 9 步上 nginx 反代后再打开，并只取最右一跳。
TRUST_X_FORWARDED_FOR = _env_bool("TRUST_X_FORWARDED_FOR", False)
# IP 加盐哈希用的独立盐；留空则复用 SECRET_KEY。线上建议显式配置，避免换 SECRET_KEY 后旧记录对不上。
IP_HASH_SALT = _env("IP_HASH_SALT") or SECRET_KEY

# 匿名会话 Cookie 有效期（秒）：1 年
VISITOR_COOKIE_MAX_AGE = _env_int("VISITOR_COOKIE_MAX_AGE", 365 * 24 * 3600)

# dev=true 使用的本地敏感词库；第 7 步改为 DB 可维护 + 阿里云内容安全
SENSITIVE_WORDS_FILE = BASE_DIR / "core" / "data" / "sensitive_words.txt"
