"""
敏感词检查的唯一入口（第 7 步）：DB 词库优先，文件词库兜底。

约束（用户拍板）：
  · 覆盖搜索框、自定义泡泡、广场发布、热榜改写困惑句、轻量注册昵称；
  · 命中审计只存「类别 + 哈希」，绝不回传 / 存储命中原文；
  · dev=false 且阿里云未就绪时明确报错，不静默放行。
"""
import hashlib
from typing import Optional

from django.conf import settings

from .models import ModerationLog, SensitiveWord, Visitor
from .providers.base import ProviderError
from .providers import get_moderation_provider


def _db_words():
    try:
        return list(SensitiveWord.objects.filter(enabled=True).values_list("word", "category"))
    except Exception:
        return []


def _file_words():
    words = []
    try:
        with open(settings.SENSITIVE_WORDS_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line and not line.startswith("#"):
                    words.append((line.lower(), "other"))
    except (OSError, UnicodeDecodeError):
        pass
    return words


def check_text(text: str, scene: str, visitor: Optional[Visitor] = None,
               audit: bool = True) -> dict:
    """
    返回 {'passed': bool, 'categories': [...], 'hit_hash': str|None, 'code': str|None}。
    命中时不返回任何原文；审计记录只写类别与哈希。
    """
    value = str(text or "")
    if not value:
        result = {"passed": True, "categories": [], "hit_hash": None, "code": None}
        if audit:
            ModerationLog.objects.create(visitor=visitor, scene=scene, categories=[],
                                         hit_hash="", passed=True)
        return result

    # 先走 provider（dev=false 时会明确抛错，不静默放行）
    try:
        provider_result = get_moderation_provider().check(value)
    except ProviderError:
        raise
    except Exception as exc:
        raise ProviderError("MODERATION_ERROR", str(exc)) from exc

    # dev=true 本地模式：再叠加 DB 词库（后台可维护、即时生效）
    passed = bool(provider_result.get("passed", True))
    categories = list(provider_result.get("categories") or [])
    hit_hash = provider_result.get("hit_hash")
    if settings.DEV_MODE:
        words = _db_words() or _file_words()
        lowered = value.lower()
        local_hits = [(w, cat) for w, cat in words if w and w in lowered]
        if local_hits:
            passed = False
            for _, cat in local_hits:
                if cat not in categories:
                    categories.append(cat)
            hit_hash = hashlib.sha256("|".join(sorted(w for w, _ in local_hits))
                                      .encode("utf-8")).hexdigest()[:16]

    if audit and not passed:
        ModerationLog.objects.create(visitor=visitor, scene=scene, categories=categories,
                                     hit_hash=hit_hash or "", passed=False)
    result = {
        "passed": passed,
        "categories": categories,
        "hit_hash": hit_hash,
        "code": None if passed else "MODERATION_REJECTED",
    }
    return result
