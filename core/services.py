"""
服务编排层（第 4～7 步）：资料链路、模型调用预算、示例困惑、广场快照与点赞。

所有对 provider / DB 的写操作集中在此，views.py 只负责请求解析与响应封装。
"""
import copy
import json
import time
from typing import Any, Dict, List, Optional, Tuple

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from . import identity, logic, models, prompts
from .providers import get_llm_provider, get_zhihu_provider
from .providers.base import ProviderError

# 自定义填写文本的展示上限：用户口径「小于 80 字」→ 最多 79 字。
# 前端 maxlength=79 + 提交时校验；这里是存储层硬兜底，防伪造请求塞超长文本。
CUSTOM_TEXT_MAX = 79


# ---------------------------------------------------------------------------
# 模型调用预算：单次流程上限（防一次拆解烧穿 token）
# ---------------------------------------------------------------------------
def record_model_call(run: Optional[models.SearchRun]) -> None:
    """
    每次模型调用前必过此关；run 缺失或超限都明确拒绝，绝不静默放行。

    旧实现 `if run is None: return` 是资金风险：请求体不带 runKey 就能
    绕过 8 次预算无限刷 DeepSeek。现在接口层强制服务端 runKey（见
    views._require_run），这里再做一道服务层防御，双保险。
    """
    if run is None:
        raise ProviderError(
            "RUN_REQUIRED", "模型调用必须绑定一次有效的拆解流程")
    with transaction.atomic():
        run = models.SearchRun.objects.select_for_update().get(pk=run.pk)
        if run.model_calls >= settings.MAX_MODEL_CALLS_PER_RUN:
            raise ProviderError("MODEL_CALL_LIMIT", "本次流程的模型调用次数已达上限")
        models.SearchRun.objects.filter(pk=run.pk).update(model_calls=run.model_calls + 1)


def llm_call(system: str, user: str, *, max_tokens: int, label: str,
             run: Optional[models.SearchRun] = None) -> Tuple[dict, dict]:
    """调用 DeepSeek 并返回 (解析后的 JSON, 日志元信息)；失败抛 ProviderError。"""
    record_model_call(run)
    t0 = time.time()
    provider = get_llm_provider()
    raw = provider.chat(system, user, max_tokens=max_tokens, temperature=0.7)
    data = logic.extract_json(raw)
    meta = logic.llm_meta(label, system, user, str(raw), t0)
    return data, meta


# ---------------------------------------------------------------------------
# 资料链路：真实知乎站内搜索（无 Mock / 无预置 / 无静默降级）
# ---------------------------------------------------------------------------
def fetch_excerpts(query: str, count: int = 8,
                   run: Optional[models.SearchRun] = None) -> Tuple[List[dict], dict]:
    """
    第一级资料：每次按当前困惑实时请求知乎开放平台 zhihu_search，返回真人摘录。

    失败一律抛 ProviderError，由接口层返回明确错误；绝不读预置库，
    也绝不静默改用 DeepSeek 要点（那是另一条独立接口，不再自动兜底）。
    返回 (items, debug_meta)。
    """
    provider = get_zhihu_provider()
    items = provider.search_excerpts(query, limit=max(1, min(10, count or 8)))
    out = []
    for i, row in enumerate(items or []):
        d = dict(row)
        d["id"] = d.get("id", i + 1)
        d["source"] = "zhihu"
        d["summary"] = logic.strip_html(d.get("summary", ""))[:600]
        out.append(d)
    if not out:
        raise ProviderError("NO_EXCERPTS", "未取到任何真人经历资料")
    return out, {"source": "zhihu", "count": len(out)}


def model_excerpts(query: str, count: int = 6,
                   run: Optional[models.SearchRun] = None) -> Tuple[List[dict], dict]:
    """第二级：DeepSeek 按当前困惑现生成参考要点，全链路标注「AI 生成 · 非真人经历」。"""
    count = max(3, min(8, count or 6))
    user_text = prompts.USER_TEMPLATES["infer"].replace("__QUERY__", query) \
        .replace("__COUNT__", str(count))
    data, meta = llm_call(prompts.SYS_INFER, user_text, max_tokens=2000,
                          label="⓪ 模型参考要点生成", run=run)
    points = [p for p in (data.get("points") or [])
              if isinstance(p, dict) and p.get("title") and p.get("summary")][:count]
    if not points:
        raise ProviderError("EMPTY_POINTS", "模型未生成任何参考要点")
    out = [{
        "id": i + 1,
        "title": str(p.get("title"))[:60],
        "author": "DeepSeek 模型生成",
        "voteUp": 0,
        "summary": str(p.get("summary"))[:600],
        "url": "",
        "editTime": 0,
        "badgeText": str(p.get("tag") or "模型生成")[:20],
        "authorityLevel": "",
        "source": "model",
    } for i, p in enumerate(points)]
    return out, meta


# ---------------------------------------------------------------------------
# 「先试着」示例困惑（v0.7.6 起）
#   用户要求：改为从数据库读取人工维护的内容，不再拉取知乎热榜、不再交给模型分析。
#   因此本函数零外部调用、零写库、零额度消耗，只读「日期最新的一批」。
# ---------------------------------------------------------------------------
MAX_TRY_ITEMS = 6


def load_try_this() -> Dict[str, Any]:
    """读取人工维护的示例困惑，取 usage_date 最新的一批。

    - 不按「今天」过滤：用户是**定期**更新，不是每天更新；
    - 同日多行时取 id 最大的一条（最后新增的批次）；
    - 表为空时返回空 items，前端会隐藏示例区，不影响主流程。
    """
    row = (models.DailyTryThis.objects
           .order_by("-usage_date", "-id")
           .only("items", "usage_date")
           .first())
    if row is None:
        return {"items": [], "source": "manual", "date": None,
                "fromCache": False, "empty": True}

    raw = row.items if isinstance(row.items, list) else []
    items = []
    for x in raw:
        if x is None:
            continue
        s = str(x).strip()[:60]
        if s:
            items.append(s)
        if len(items) >= MAX_TRY_ITEMS:
            break
    return {
        "items": items,
        "source": "manual",
        "date": row.usage_date.isoformat() if row.usage_date else None,
        "fromCache": False,
        "empty": False,
    }


# ---------------------------------------------------------------------------
# 广场：快照、去重、软删
# ---------------------------------------------------------------------------
def build_evidence_links(excerpts: List[dict]) -> List[dict]:
    """只保留标题 / 作者署名 / 来源 / 原文链接，绝不复制摘录正文。"""
    return [{
        "title": str(e.get("title") or "")[:120],
        "author": str(e.get("author") or "")[:60],
        "source": str(e.get("source") or ""),
        "url": str(e.get("url") or ""),
    } for e in (excerpts or []) if e.get("title") or e.get("url")]


def publish_to_plaza(visitor, run: models.SearchRun, excerpts: List[dict],
                     trail: List[dict]) -> Dict[str, Any]:
    """
    用户要求：取消「相同困惑只留一张」的去重。每次显式公开都生成独立卡片，
    不再按困惑哈希（也不按发布者）拦截。快照只用本次流程已有的 run / excerpts /
    trail，不重新检索知乎、不扣额度。
    """
    result = run.result or {}
    with transaction.atomic():
        post = models.PlazaPost.objects.create(
            visitor=visitor, run=run, query=run.query,
            title=str(result.get("title") or run.query[:40])[:80],
            overview=str(result.get("overview") or "")[:600],
            result_snapshot=result,
            trail_snapshot=[{
                "depth": t.get("depth", i + 1),
                "question": str(t.get("question", ""))[:200],
                "label": str(t.get("label", ""))[:120],
                "isCustom": bool(t.get("isCustom", False)),
                # v0.9.6：自定义填写的原文随公开卡片一起存，广场详情会展示它。
                # v0.9.7：长度收敛到 CUSTOM_TEXT_MAX（小于 80 字），与前端
                # maxlength=79、提交校验、公开时送审文本三处口径一致；
                # 非自定义项强制为空，防止伪造 isCustom=False 却塞入任意文本。
                "customText": (str(t.get("customText") or "")[:CUSTOM_TEXT_MAX]
                               if t.get("isCustom") else ""),
            } for i, t in enumerate(trail or [])],
            evidence_links=build_evidence_links(excerpts),
            is_public=True, is_deleted=False,
        )
    return {"created": True, "post": plaza_detail_dict(post)}


def plaza_list_dict(post: models.PlazaPost, liked: bool = False) -> dict:
    return {
        "id": post.pk,
        "query": post.query,
        "title": post.title,
        "overview": post.overview[:140],
        "author": "匿名",
        "steps": len((post.result_snapshot or {}).get("steps") or []),
        "reports": post.report_count,
        "likeCount": post.like_count,
        "liked": bool(liked),
        "createdAt": post.created_at.isoformat(),
    }


def plaza_detail_dict(post: models.PlazaPost, liked: bool = False) -> dict:
    """详情：路径 + 泡泡轨迹 + 文献链接（无全文），名称统一匿名。"""
    return {
        "id": post.pk,
        "query": post.query,
        "title": post.title,
        "overview": post.overview,
        "author": "匿名",
        "result": post.result_snapshot,
        "trail": post.trail_snapshot,
        "evidenceLinks": post.evidence_links,
        "likeCount": post.like_count,
        "liked": bool(liked),
        "createdAt": post.created_at.isoformat(),
    }
