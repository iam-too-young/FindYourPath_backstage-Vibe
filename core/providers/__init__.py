"""
Provider 工厂 —— 全项目唯一决定「用哪个 Provider」的地方。

v0.5.0 起知乎不再有 Mock：dev=true/false 都直连官方 HTTP API。
DEV_MODE 只控制本地开发便利（回环 IP 放行、本地敏感词、prompts 接口），
不控制资料真伪；DeepSeek 与知乎在 dev 模式下都是真实调用。
"""
from django.conf import settings

from .base import ProviderError
from .deepseek import DeepSeekProvider
from .moderation import AliyunModerationProvider, LocalModerationProvider
from .zhihu import HttpZhihuProvider, zhihu_secret_masked


def get_zhihu_provider():
    return HttpZhihuProvider()


def get_llm_provider():
    return DeepSeekProvider()


def _moderation_backend() -> str:
    """决定审核后端：显式配置优先；auto 下已配阿里云密钥就必须真实审核。"""
    configured = (settings.MODERATION_PROVIDER or "auto").strip().lower()
    if configured in {"local", "aliyun"}:
        return configured
    has_aliyun = bool((settings.ALIYUN_ACCESS_KEY_ID or "").strip()
                      and (settings.ALIYUN_ACCESS_KEY_SECRET or "").strip())
    if has_aliyun:
        return "aliyun"
    return "local" if settings.DEV_MODE else "aliyun"


def get_moderation_provider():
    return (LocalModerationProvider() if _moderation_backend() == "local"
            else AliyunModerationProvider())


def provider_status():
    """给 /api/status 用的来源标识（不含任何密钥、不触发任何网络调用）。"""
    return {
        "zhihu": "http",
        "llm": "real:deepseek",
        "moderation": _moderation_backend(),
    }


__all__ = [
    "ProviderError",
    "get_zhihu_provider",
    "get_llm_provider",
    "get_moderation_provider",
    "provider_status",
    "zhihu_secret_masked",
]
