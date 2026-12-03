"""
敏感词 Provider。

dev=true  → LocalModerationProvider：本地小词库，零网络；再叠加 DB 词库（core/moderation.py）。
dev=false → AliyunModerationProvider：阿里云内容安全「文本审核 2.0」真实调用。

阿里云侧（2026-12-03 实测）：
  · SDK: alibabacloud-green20220302==3.7.0
  · endpoint: green-cip.<region>.aliyuncs.com（默认 cn-shanghai）
  · serviceCode: chat_detection（实测可用；comment_detection / nickname_detection 亦可）
  · keys: settings.ALIYUN_ACCESS_KEY_ID / ALIYUN_ACCESS_KEY_SECRET（.env / 环境变量，不落盘）

合规硬约束：
  · 只映射 labels（风险类别）为 categories + 哈希，绝不回传/存储命中原文；
  · 密钥缺失、SDK 异常一律抛 ProviderError，明确失败、不静默放行。
"""
import hashlib
import json
from pathlib import Path

from django.conf import settings

from .base import ModerationProvider, ProviderError

# 已实测可用的 serviceCode；可通过 ALIYUN_MODERATION_SERVICE 在 .env 覆盖
DEFAULT_SERVICE = "chat_detection"
# 单条文本长度上限（防止超长输入把审核请求打爆；用户困惑本来也限制 500 字）
MAX_TEXT_LENGTH = 2000


class LocalModerationProvider(ModerationProvider):
    name = "local"

    def __init__(self):
        self.words = []
        path = Path(settings.SENSITIVE_WORDS_FILE)
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line and not line.startswith("#"):
                    self.words.append(line.lower())

    def check(self, text):
        value = (text or "").lower()
        hits = sorted({w for w in self.words if w and w in value})
        if not hits:
            return {"passed": True, "categories": [], "hit_hash": None}
        digest = hashlib.sha256("|".join(hits).encode("utf-8")).hexdigest()[:16]
        return {
            "passed": False,
            "categories": ["local_word"],
            "hit_hash": digest,   # 只留哈希，绝不回传命中词
        }


class AliyunModerationProvider(ModerationProvider):
    """阿里云内容安全 · 文本审核 2.0（真实调用，无 Mock、无静默放行）。"""

    name = "aliyun"

    def __init__(self):
        self._client = None

    def _get_client(self):
        """惰性创建并复用 client（官方建议复用，避免每次请求重建连接）。"""
        if self._client is not None:
            return self._client

        ak = (settings.ALIYUN_ACCESS_KEY_ID or "").strip()
        sk = (settings.ALIYUN_ACCESS_KEY_SECRET or "").strip()
        if not ak or not sk:
            raise ProviderError(
                "ALIYUN_MODERATION_NOT_CONFIGURED",
                "内容安全密钥未配置，请检查 ALIYUN_ACCESS_KEY_ID / ALIYUN_ACCESS_KEY_SECRET")

        try:
            from alibabacloud_green20220302.client import Client
            from alibabacloud_tea_openapi.models import Config
        except ImportError as exc:
            raise ProviderError(
                "ALIYUN_MODERATION_SDK_MISSING",
                "内容安全 SDK 未安装，请 pip install alibabacloud-green20220302") from exc

        region = (settings.ALIYUN_MODERATION_REGION or "cn-shanghai").strip()
        config = Config(
            access_key_id=ak,
            access_key_secret=sk,
            endpoint="green-cip.%s.aliyuncs.com" % region,
            region_id=region,
            connect_timeout=3000,
            read_timeout=6000,
        )
        self._client = Client(config)
        return self._client

    def check(self, text):
        value = str(text or "").strip()
        if not value:
            return {"passed": True, "categories": [], "hit_hash": None}

        service = (getattr(settings, "ALIYUN_MODERATION_SERVICE", "") or DEFAULT_SERVICE).strip()
        params = json.dumps(
            {"content": value[:MAX_TEXT_LENGTH]}, ensure_ascii=False)

        try:
            from alibabacloud_green20220302.models import TextModerationRequest
            request = TextModerationRequest(
                service=service,
                service_parameters=params,
            )
            response = self._get_client().text_moderation(request)
        except ProviderError:
            raise
        except ImportError as exc:
            raise ProviderError(
                "ALIYUN_MODERATION_SDK_MISSING",
                "内容安全 SDK 未安装，请 pip install alibabacloud-green20220302") from exc
        except Exception as exc:
            # 不把 SDK 原始异常文本回显给用户（可能含请求细节）；错误码人话化由前端处理
            raise ProviderError("MODERATION_UNAVAILABLE", "内容安全服务暂时不可用") from exc

        body = response.body
        raw = body.to_map() if hasattr(body, "to_map") else (
            body if isinstance(body, dict) else {})

        # SDK 用 Code=200 表示业务成功；HTTP 层非 200 会由 SDK 抛异常
        if raw.get("Code") != 200:
            raise ProviderError(
                "MODERATION_UNAVAILABLE",
                "内容安全服务返回异常（%s）" % raw.get("Code"))

        data = raw.get("Data") or {}
        labels = str(data.get("labels") or "").strip()
        if not labels:
            return {"passed": True, "categories": [], "hit_hash": None}

        # 只保留风险类别标签；reason 里的 riskWords 是命中原文，绝不读取、绝不回传。
        categories = sorted({x.strip() for x in labels.split(",") if x.strip()})
        digest = hashlib.sha256("|".join(categories).encode("utf-8")).hexdigest()[:16]
        return {
            "passed": False,
            "categories": categories,
            "hit_hash": digest,
        }
