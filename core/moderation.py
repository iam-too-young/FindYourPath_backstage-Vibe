"""
敏感词检查的唯一入口（第 7 步）：DB 词库优先，文件词库兜底。

约束（用户拍板）：
  · 覆盖搜索框、自定义泡泡、广场发布、热榜改写困惑句、轻量注册昵称；
  · 命中审计只存「类别 + 哈希」，绝不回传 / 存储命中原文；
  · dev=false 且阿里云未就绪时明确报错，不静默放行。

v0.9.8 自定义泡泡口径（用户拍板）：敏感词检测必须在「点自定义、要过下一环」
那一刻生效，命中就不让过下一环，而不是等公开时才判。做法：
  · 本模块 client_words() 把 DB(enabled) + 文件词库合并去重，随 /api/status
    一次性下发（status 本就是启动必调的只读接口，不产生费用）；
  · 前端 customGuard 用这份词库做本地即时匹配，命中即拦、保留输入与焦点，
    不卡住；少于 80 字的长度限制同时在前端与后端 CUSTOM_TEXT_MAX 收敛；
  · 公开时 plaza_publish 仍把各环 customText 并进「同一次」check_text 做权威兜底。
全程不新增任何阿里云 / 模型 / 知乎调用，额度消耗不变，也无盗刷面。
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


def client_words() -> list:
    """
    v0.9.8：供前端「自定义泡泡」提交那一刻做本地即时预检的轻量词表。

    只读 DB(enabled=True) + 文件词库，零网络、零额度、不调用任何审核 Provider。
    只下发「词本身」（小写去重），不下发类别、命中哈希或任何命中原文。
    定位是即时预检层：权威判定仍在 plaza_publish 的同一次 check_text，
    因此生产态不会因泡泡提交而新增任何阿里云调用（防额度盗刷）。
    """
    words, seen = [], set()
    for raw, _cat in (_db_words() + _file_words()):
        w = str(raw or "").strip().lower()
        if w and w not in seen:
            seen.add(w)
            words.append(w)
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
