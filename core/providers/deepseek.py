"""
DeepSeek Provider —— 真实调用（用户拍板：dev=true 也不 Mock，要看到真实模型效果）。

只提供「一次对话」的能力，不包含任何业务 prompt；prompt 全部集中在 core/prompts.py。
第 2 步只把能力备好，不在 /api/status 里触发调用，避免无谓花费。
"""
import requests
from django.conf import settings

from .base import LLMProvider, ProviderError


class DeepSeekProvider(LLMProvider):
    name = "real"

    def __init__(self):
        self.api_key = settings.DEEPSEEK_API_KEY
        self.base = settings.DEEPSEEK_BASE_URL.rstrip("/")
        self.model = settings.DEEPSEEK_MODEL
        self.default_timeout = settings.DEEPSEEK_TIMEOUT

    def chat(self, system, user, *, max_tokens=1800, temperature=0.3, timeout=None):
        if not self.api_key:
            raise ProviderError("DEEPSEEK_KEY_MISSING", "未配置 DEEPSEEK_API_KEY")
        try:
            resp = requests.post(
                "%s/chat/completions" % self.base,
                headers={
                    "Authorization": "Bearer %s" % self.api_key,
                    "Content-Type": "application/json",
                },
                json={
                    "model": self.model,
                    "messages": [
                        {"role": "system", "content": system},
                        {"role": "user", "content": user},
                    ],
                    "temperature": temperature,
                    "max_tokens": max_tokens,
                    "stream": False,
                    "response_format": {"type": "json_object"},
                },
                timeout=timeout or self.default_timeout,
            )
        except requests.Timeout as exc:
            raise ProviderError("DEEPSEEK_TIMEOUT") from exc
        except requests.RequestException as exc:
            raise ProviderError("DEEPSEEK_NETWORK", str(exc)) from exc

        if resp.status_code == 402:
            raise ProviderError("INSUFFICIENT_BALANCE", "DeepSeek 余额不足")
        if resp.status_code == 401:
            raise ProviderError("DEEPSEEK_UNAUTHORIZED", "DeepSeek Key 无效")
        if resp.status_code == 429:
            raise ProviderError("DEEPSEEK_RATE_LIMIT", "DeepSeek 限流")
        if resp.status_code != 200:
            raise ProviderError("DEEPSEEK_HTTP_%d" % resp.status_code, resp.text[:200])

        try:
            return resp.json()["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError) as exc:
            raise ProviderError("DEEPSEEK_BAD_RESPONSE") from exc
