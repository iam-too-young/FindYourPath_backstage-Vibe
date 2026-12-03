"""
业务规则层（第 4 步）：从 Node Demo v3.4 server.js 逐条翻译，行为与原型一致。

职责：把 DeepSeek 原始输出规范化成前端契约结构；实现三级资料链路、确定性直出规则、
      runId 竞态所需的快照语义、来源标注（source / notice）。
本模块不写数据库、不直接发 HTTP 请求；只做纯函数式的清洗与规则判定，便于单元测试。

v3.4 铁律（改动前务必读 HANDOVER.md 第 4.5 节）：
  · 路径阶段不展示文献（前端 setPhase 负责）；这里保证结果里不夹带终止提示；
  · truncated 恒 false、note 恒空；
  · 禁止「终止 / 中途结束 / 第几环 / q 编号」等字样；
  · 资料不足时按当前困惑现生成，绝不退回静态预置导致换困惑答案不变。
"""
import html
import re
import time
from typing import Any, Dict, List, Optional, Set

from . import prompts
from .providers.base import ProviderError

# 与 Node server.js / app.js 保持一致
VERSION = "3.4"
MAX_DEPTH = 6
MIN_AXES = 4
MAX_AXES = 6
MAX_PRESET = 2
MAX_BUBBLES = 3


# ---------------------------------------------------------------------------
# 通用工具
# ---------------------------------------------------------------------------
def strip_html(value: Any) -> str:
    text = re.sub(r"<[^>]+>", "", str(value or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def extract_json(raw: Any) -> Dict[str, Any]:
    """从模型输出里稳健抽出 JSON 对象（容忍 ```json 代码块与前后解释文字）。"""
    if isinstance(raw, dict):
        return raw
    s = str(raw or "").strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"```\s*$", "", s).strip()
    first, last = s.find("{"), s.rfind("}")
    if first == -1 or last <= first:
        raise ProviderError("NO_JSON_OBJECT", "模型未返回 JSON 对象")
    try:
        import json
        return json.loads(s[first:last + 1])
    except ValueError as exc:
        raise ProviderError("BAD_JSON", "模型 JSON 解析失败") from exc


def excerpt_block(excerpts: List[dict]) -> str:
    """把资料拼成带编号的 user 消息片段；明确区分真人摘录与 AI 生成要点。"""
    lines = []
    for e in excerpts or []:
        meta = ("AI 模型生成·非真人经历" if e.get("source") == "model"
                else "%s（%s赞）" % (e.get("author", ""), e.get("voteUp", 0)))
        lines.append("[%s] %s — %s\n%s" % (
            e.get("id", "?"), e.get("title", ""), meta, strip_html(e.get("summary", ""))))
    return "\n\n".join(lines)


def source_notice(excerpts: List[dict]) -> str:
    """资料来源声明：模型要点必须显式告知模型，避免把 AI 内容当真人证据。"""
    if any(e.get("source") == "model" for e in (excerpts or [])):
        return ("\n【资料来源说明】本次参考资料由 DeepSeek 按用户当前困惑现生成，不是知乎真人回答、"
                "没有原文链接。请按\"参考要点\"使用，不得当作真人实证或编造统计数据。\n")
    return ""


def valid_evidence_ids(value: Any, valid_ids: Set[int]) -> List[int]:
    out = []
    if isinstance(value, list):
        for item in value:
            try:
                n = int(item)
            except (TypeError, ValueError):
                continue
            if n in valid_ids and n not in out:
                out.append(n)
    return out


def llm_meta(label: str, system: str, user: str, content: str,
             t0: float, usage: Optional[dict] = None) -> dict:
    """前端运行日志用的通信元信息（不回显任何密钥）。"""
    return {
        "label": label,
        "model": "deepseek-chat",
        "elapsedMs": int((time.time() - t0) * 1000),
        "systemChars": len(system or ""),
        "userChars": len(user or ""),
        "responseChars": len(content or ""),
        "usage": usage,
        "requestPreview": (user or "")[:360],
        "responsePreview": (content or "")[:460],
    }


# ---------------------------------------------------------------------------
# 解码后的规范化（与 Node 同名函数一一对应）
# ---------------------------------------------------------------------------
def sanitize_analysis(raw: Dict[str, Any]) -> Dict[str, Any]:
    obj = raw or {}
    need_bubbles = obj.get("needBubbles") if isinstance(obj.get("needBubbles"), bool) else True
    analysis = str(obj.get("analysis") or "")[:400]
    decision_reason = str(obj.get("decisionReason") or "")[:160]

    raw_cat = obj.get("intentCategory") or {}
    known = next((c for c in prompts.INTENT_CATEGORIES if c["id"] == raw_cat.get("id")), None)
    category = {
        "id": str(raw_cat.get("id") or (known["id"] if known else "feasibility"))[:40],
        "label": str(raw_cat.get("label") or (known["label"] if known else "这条路是否可行"))[:30],
        "description": str(raw_cat.get("description") or
                           (known["description"] if known else ""))[:120],
        "whyMatched": str(raw_cat.get("whyMatched") or "")[:100],
        "custom": not known,
    }

    axes = []
    for a in (obj.get("clarifyAxes") if isinstance(obj.get("clarifyAxes"), list) else []):
        if not isinstance(a, dict):
            continue
        axis = str(a.get("axis") or "")[:30]
        if not axis:
            continue
        hints = [str(h)[:40] for h in (a.get("optionHints") or []) if h][:5]
        axes.append({"axis": axis, "question": str(a.get("question") or "")[:120],
                     "optionHints": hints})
    axes = axes[:MAX_AXES]

    pool = (known or prompts.INTENT_CATEGORIES[0])["clarifyAxes"]
    for a in pool:
        if len(axes) >= MIN_AXES:
            break
        if not any(x["axis"] == a["axis"] for x in axes):
            axes.append({"axis": a["axis"], "question": a["question"],
                         "optionHints": list(a["optionHints"])})
    generic = [
        {"axis": "可投入的时间", "question": "接下来你能稳定投入多少时间？",
         "optionHints": ["时间比较完整", "只能挤零碎时间"]},
        {"axis": "失败后的退路", "question": "如果结果不理想，你有备选吗？",
         "optionHints": ["有退路，可以试错", "没有备选，只能走通"]},
    ]
    for a in generic:
        if len(axes) >= MIN_AXES:
            break
        if not any(x["axis"] == a["axis"] for x in axes):
            axes.append(dict(a))

    bubble_hint = str(obj.get("bubbleHint") or (known["bubbleHint"] if known else ""))[:240]
    focus = []
    for f in (obj.get("focusAreas") if isinstance(obj.get("focusAreas"), list) else []):
        if not isinstance(f, dict):
            continue
        title = str(f.get("title") or "")[:30]
        if title:
            focus.append({"title": title, "question": str(f.get("question") or "")[:120]})
    focus = focus[:5]
    if not need_bubbles and len(focus) < 2:
        focus = [
            {"title": "关键情况梳理", "question": "先厘清影响结论的主要因素"},
            {"title": "经验与历史参照", "question": "从摘录中找同处境者的真实经历"},
            {"title": "综合判断与原因", "question": "给出结论并说明依据与不确定性"},
        ]
    # tree 恒为 null：泡泡树由 /api/branch 依据分类与维度单独生成
    return {
        "intentCategory": category, "clarifyAxes": axes, "bubbleHint": bubble_hint,
        "needBubbles": need_bubbles, "decisionReason": decision_reason,
        "analysis": analysis, "focusAreas": focus, "tree": None,
    }


def sanitize_tree(node: Any, depth: int, valid_ids: Set[int],
                  ctx: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """递归规范化泡泡树：4-6 层、每层固定 3 个气泡（2 preset + 1 custom）。"""
    ctx = ctx or {"axes": []}
    axes = ctx.get("axes") or []
    max_d = min(MAX_DEPTH, max(MIN_AXES, len(axes)))
    if not isinstance(node, dict) or depth > max_d:
        return None
    axis = axes[depth - 1] if depth - 1 < len(axes) else None
    out = dict(node)
    out["id"] = out.get("id") or ("q" + str(depth - 1))
    out["question"] = str(out.get("question") or
                          (axis["question"] if axis else "你更接近哪一种情况？"))[:120]
    out["rationale"] = str(out.get("rationale") or
                           ("澄清「%s」这个分水岭" % axis["axis"] if axis
                            else "这是处境的关键分水岭"))[:100]

    raw_opts = out.get("options") if isinstance(out.get("options"), list) else []
    presets = [o for o in raw_opts if isinstance(o, dict) and o.get("kind") != "custom"][:MAX_PRESET]
    custom = next((o for o in raw_opts if isinstance(o, dict) and o.get("kind") == "custom"), None)

    if len(presets) < 2:
        hints = (axis["optionHints"][:MAX_PRESET]
                 if axis and len(axis.get("optionHints", [])) >= 2
                 else ["已经有一定积累，方向比较清楚", "刚起步，还在摸索"])
        presets = [{"id": "o%d" % i, "label": h, "kind": "preset",
                    "evidenceIds": [], "next": None} for i, h in enumerate(hints)]
        custom = None

    options = [dict(p) for p in presets[:MAX_BUBBLES - 1]]
    if not custom:
        custom = {"label": "＋自定义", "kind": "custom", "evidenceIds": [], "next": None}
    options.append(dict(custom))

    for i, opt in enumerate(options):
        opt["id"] = opt.get("id") or ("o%d" % i)
        opt["label"] = str(opt.get("label") or ("选项%d" % (i + 1)))[:40]
        opt["kind"] = "custom" if opt.get("kind") == "custom" else "preset"
        opt["evidenceIds"] = valid_evidence_ids(opt.get("evidenceIds"), valid_ids)
        opt["next"] = (sanitize_tree(opt["next"], depth + 1, valid_ids, ctx)
                       if depth < max_d and opt.get("next") else None)
    out["options"] = options

    if depth < max_d:
        donor = next((o for o in options if o["kind"] == "preset" and o.get("next")), None)
        if not donor:
            next_axis = axes[depth] if depth < len(axes) else None
            hints = (next_axis["optionHints"][:MAX_PRESET]
                     if next_axis and len(next_axis.get("optionHints", [])) >= 2
                     else ["已经有清晰的方向", "还在摸索，想再看一步"])
            first = next((o for o in options if o["kind"] == "preset"), options[0])
            first["next"] = sanitize_tree({
                "id": str(out["id"]) + "_x",
                "question": (next_axis["question"] if next_axis
                             else "这一步之后，你更接近哪种状态？"),
                "rationale": ("澄清「%s」" % next_axis["axis"] if next_axis
                              else "继续澄清你的处境"),
                "options": [
                    {"id": "x%d" % i, "label": h, "kind": "preset",
                     "evidenceIds": (first["evidenceIds"][:1] if i == 0 else []), "next": None}
                    for i, h in enumerate(hints)
                ],
            }, depth + 1, valid_ids, ctx)
            donor = first
        if donor and donor.get("next"):
            for opt in options:
                if not opt.get("next"):
                    import copy
                    opt["next"] = copy.deepcopy(donor["next"])
    return out


FALLBACK_AXES = [
    {"axis": "起点与前置基础", "question": "你现在的起点更接近哪种情况？",
     "optionHints": ["相关基础已学完，做过练习", "学过但不成体系", "基本零基础", "跨专业，前置课几乎没修"]},
    {"axis": "时间与资源约束", "question": "接下来你能调动多少精力？",
     "optionHints": ["时间完整，能稳定投入", "被挤占，只有零碎时间", "几乎抽不出额外时间", "平时没空，但有整块假期可冲刺"]},
    {"axis": "信息与经验来源", "question": "这条路上，你能拿到多少过来人的信息？",
     "optionHints": ["有人能带，信息比较充分", "只有零散的公开信息", "几乎没人可问"]},
    {"axis": "代价与备选路径", "question": "短期看不到结果时，你更接近哪种处境？",
     "optionHints": ["有退路，可以试错", "代价较高，需要谨慎", "没有备选，只能走通"]},
    {"axis": "阶段目标与验收", "question": "做到什么程度，你会认为这条路走通了？",
     "optionHints": ["拿到一个具体结果", "把基础补到能独立做事", "先验证自己是否适合"]},
]


def build_tree_from_axes(axes: Any, category: Optional[dict] = None) -> Dict[str, Any]:
    """模型两次失败时的本地兜底：按「本次分类的澄清维度」造树，绝不使用静态 CMC 树。"""
    ax = [a for a in (axes if isinstance(axes, list) else [])[:MAX_AXES] if isinstance(a, dict)]
    for a in FALLBACK_AXES:
        if len(ax) >= MIN_AXES:
            break
        if not any(x.get("axis") == a["axis"] for x in ax):
            ax.append(dict(a))
    depth = min(MAX_DEPTH, max(MIN_AXES, len(ax)))

    def make_node(i):
        a = ax[i] if i < len(ax) else ax[-1]
        hints = (a.get("optionHints") or [])[:MAX_PRESET]
        if len(hints) < 2:
            hints = ["已经有一定积累", "刚起步，还在摸索"]
        options = [
            {"id": "o%d" % k, "label": str(h)[:40], "kind": "preset",
             "evidenceIds": [], "next": None}
            for k, h in enumerate(hints)
        ]
        options.append({"id": "o%d" % len(options), "label": "＋自定义",
                        "kind": "custom", "evidenceIds": [], "next": None})
        node = {
            "id": "q%d" % i,
            "question": str(a.get("question") or
                            ("关于「%s」，你更接近哪种情况？" % a.get("axis", "处境")))[:120],
            "rationale": ("澄清「%s」" % a.get("axis", "关键变量"))[:100],
            "options": options,
        }
        if i + 1 < depth:
            for opt in node["options"]:
                opt["next"] = make_node(i + 1)
        return node

    return {"tree": make_node(0), "local": True,
            "category": (category or {}).get("id", "unknown")}


def sanitize_result(raw: Dict[str, Any], valid_ids: Set[int],
                    focus_titles: Optional[List[str]] = None) -> Dict[str, Any]:
    """路径结果规范化；v3.4 强制 truncated=false / note=''。"""
    obj = raw or {}

    def norm_step(s):
        s = s if isinstance(s, dict) else {}
        return {"label": str(s.get("label") or "")[:60],
                "detail": str(s.get("detail") or "")[:600],
                "evidenceIds": valid_evidence_ids(s.get("evidenceIds"), valid_ids)}

    steps = [norm_step(s) for s in (obj.get("steps") or [])
             if isinstance(s, dict) and s.get("label")]
    if not steps and focus_titles:
        steps = [{"label": t, "detail": "", "evidenceIds": []} for t in focus_titles]
    if not steps:
        raise ProviderError("EMPTY_STEPS", "模型未返回任何路径步骤")
    steps = steps[:6]

    c = obj.get("conclusion") or {}
    conclusion = None
    if c.get("label"):
        conclusion = {"label": str(c["label"])[:60], "detail": str(c.get("detail") or "")[:600],
                      "evidenceIds": valid_evidence_ids(c.get("evidenceIds"), valid_ids)}

    care_raw = obj.get("care") or {}
    defaults = {"acknowledge": "承认代价", "release": "松绑焦虑", "action": "今天的一件小事"}
    care = {}
    for key in ("acknowledge", "release", "action"):
        item = care_raw.get(key) or {}
        care[key] = {
            "title": str(item.get("title") or defaults[key])[:30],
            "text": str(item.get("text") or "（暂无内容）")[:500],
            "evidenceIds": valid_evidence_ids(item.get("evidenceIds"), valid_ids),
        }

    return {
        "title": str(obj.get("title") or "")[:40],
        "overview": str(obj.get("overview") or "")[:400],
        "steps": steps,
        "conclusion": conclusion,
        "truncated": False,       # v3.4：恒 false，禁止终止提示
        "note": "",               # v3.4：恒空
        "care": care,
    }


# ---------------------------------------------------------------------------
# 确定性产品规则：概率 / 结果评估类问题一律直出
# ---------------------------------------------------------------------------
DIRECT_PATTERN = re.compile(
    r"概率|几率|胜算|机会有多大|可能性有多大|几成把握|成功率|通过率|分数线|预测.*分|能拿.*奖|能不能拿奖")
AWARD_PATTERN = re.compile(r"得奖|获奖|拿奖|奖项|省奖|国奖|名次|获奖概率")
AWARD_FOCUS = [
    {"title": "扣分情况", "question": "哪些因素会拉低得分或结果：基础、技巧、投入、规则"},
    {"title": "往年得奖的大体情况", "question": "过来人描述的获奖者画像与竞争格局"},
    {"title": "预测分数线", "question": "基于摘录对门槛或竞争力的粗略参考区间，非官方分数线"},
    {"title": "给出概率和原因", "question": "给出参考概率区间、依据与不确定性说明"},
]
GENERIC_FOCUS = [
    {"title": "关键失利因素", "question": "哪些因素会拉低这件事的结果"},
    {"title": "往年的大体情况", "question": "过来人描述的成功者画像与竞争格局"},
    {"title": "参考区间预测", "question": "基于摘录对门槛的粗略参考区间，非官方数据"},
    {"title": "给出概率和原因", "question": "给出参考概率区间、依据与不确定性说明"},
]


def apply_direct_rule(query: str, analysis: Dict[str, Any]) -> bool:
    """命中概率/结果评估类时强制直出并锁定分类与重点模块；返回是否命中。"""
    if not DIRECT_PATTERN.search(str(query or "")):
        return False
    analysis["needBubbles"] = False
    analysis["tree"] = None
    analysis["focusAreas"] = [dict(f) for f in
                              (AWARD_FOCUS if AWARD_PATTERN.search(str(query or ""))
                               else GENERIC_FOCUS)]
    analysis["decisionReason"] = "这是一个明确的结果/概率评估问题，资料足以支撑直接分析，无需再追问处境"
    analysis["intentCategory"] = {
        "id": "outcome_evaluation", "label": "结果/概率评估",
        "description": "用户想直接知道结果、概率或门槛，已有明确可评估对象",
        "whyMatched": "命中概率/分数线/获奖评估类确定性规则", "custom": True,
    }
    analysis["clarifyAxes"] = []
    if not analysis.get("analysis"):
        analysis["analysis"] = "基于摘录对可能性做谨慎的概括分析，结论为参考性估计而非官方统计。"
    return True
