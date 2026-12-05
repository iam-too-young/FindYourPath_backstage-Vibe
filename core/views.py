"""
接口层（第 2～7 步）：健康检查 / 匿名会话 / 额度 / 注册 / prompt + 业务主流程 + 先试着 + 广场。

设计约定：
  · 业务接口的返回结构严格对齐 Node Demo v3.4 前端契约（app.js 的 API 对象）；
  · POST 业务接口用 csrf_exempt：本项目为同源匿名会话 Demo，无 Django 登录态，
    前端不引入 CSRF token（H5 复用只改接口地址）；register 仍保留 CSRF 校验；
  · 额度闸门只挂在 /api/excerpts（点一次「开始拆解」扣 1 次），泡泡与路径不再扣；
  · runId 竞态：前端每次开始拆解生成新 runId，后端以 SearchRun.run_key 记录并快照。
"""
import hashlib
import json
import re
from typing import Optional

from django.conf import settings
from django.contrib.auth import (
    authenticate as auth_authenticate,
    get_user_model,
    login as auth_login,
    logout as auth_logout,
)
from django.core.cache import cache
from django.db import connection, transaction
from django.http import Http404, JsonResponse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt, ensure_csrf_cookie
from django.views.decorators.http import require_GET, require_POST

from . import identity, logic, moderation, prompts, quota, services
from .models import PlazaLike, PlazaPost, SearchRun, Visitor
from .providers import provider_status, zhihu_secret_masked
from .providers.base import ProviderError

STAGE = 4
VERSION = "0.9.8"


def _json(data, status=200):
    return JsonResponse(data, status=status, json_dumps_params={"ensure_ascii": False})


def _error(code, message="", status=400, **extra):
    payload = {"ok": False, "code": code, "error": code, "message": message or code}
    payload.update(extra)
    return _json(payload, status=status)


def _body(request) -> dict:
    try:
        return json.loads(request.body.decode("utf-8") or "{}")
    except (ValueError, UnicodeDecodeError):
        return {}


def _visitor(request) -> Optional[Visitor]:
    return identity.visitor_from_request(request)


def _require_visitor(request):
    v = _visitor(request)
    return (v, None) if v is not None else (
        None, _error("NO_SESSION", "请先获取匿名会话", status=403))


def _run(request, body: dict, visitor=None) -> Optional[SearchRun]:
    """
    按服务端生成的 runKey 找本次流程，且必须属于当前匿名身份。
    绝不按前端自增的 runId 跨身份查找：多个设备/标签页的 runId 都从 1 开始，
    旧实现 .first() 会命中别人的 run，导致自己公开自己的路径却报 Forbidden。
    """
    key = str(body.get("runKey") or body.get("runId") or "").strip()
    if not key:
        return None
    qs = SearchRun.objects.filter(run_key=key)
    if visitor is not None:
        qs = qs.filter(visitor=visitor)
    return qs.order_by("-id").first()


def _require_run(request, body: dict, visitor) -> tuple:
    """
    烧钱接口的统一闸门：必须有【服务端生成的 runKey】且属于当前身份。

    runKey 只能由 /api/excerpts（已过额度闸门）发放，所以攻击者无法凭空
    调 /api/analyze|branch|path|model-excerpts 消耗 DeepSeek 余额；
    同时 run 存在意味着 model_calls 预算计数一定会执行（见 services.record_model_call）。

    返回 (run, None) 或 (None, error Response)。
    """
    run = _run(request, body, visitor=visitor)
    if run is None:
        return None, _error(
            "NO_RUN", "请先开始一次拆解获取流程标识，再调用此接口", status=403)

    # 防止“一次额度、多次换题”：runKey 与当初扣额度时检索的困惑必须绑定。
    # 前端主流程始终原样回传 state.query，因此不影响正常用户；伪造/篡改一律拒绝。
    query = str(body.get("query") or "").strip()
    if query and query != str(run.query or "").strip():
        return None, _error(
            "RUN_QUERY_MISMATCH", "本次流程与困惑不匹配，请重新开始拆解", status=403)
    return run, None


def _moderation_failure(exc: ProviderError):
    """内容安全故障必须明确停止；不能静默放行，也不能把内部错误码透给用户。"""
    return _error(
        "MODERATION_UNAVAILABLE", "内容安全检测暂时不可用，请稍后重试", status=503)


# ---------------------------------------------------------------------------
# 账号登录：使用 Django 标准 sessionid，各浏览器独立登录、映射到同一 Visitor
# ---------------------------------------------------------------------------
LOGIN_MAX_ATTEMPTS = 5
LOGIN_LOCK_SECONDS = 600


def _set_visitor_cookie(resp, visitor):
    """把当前身份 Cookie 对齐到本次解析出的 Visitor；线上自动 Secure。"""
    resp.set_cookie(identity.VISITOR_COOKIE, visitor.session_key,
                    max_age=settings.VISITOR_COOKIE_MAX_AGE, httponly=True,
                    samesite="Lax", secure=not settings.DEBUG)
    return resp


def _login_throttle_keys(request, username):
    def digest(value):
        return hashlib.sha256(
            (settings.SECRET_KEY + "|" + value).encode("utf-8")).hexdigest()[:32]
    ip = identity.client_ip(request)
    return ("fyp:login:u:%s" % digest((username or "").lower()),
            "fyp:login:i:%s" % digest(ip))


def _login_locked(keys):
    return any((cache.get(k) or 0) >= LOGIN_MAX_ATTEMPTS for k in keys)


def _login_failed(keys):
    for key in keys:
        cache.add(key, 0, LOGIN_LOCK_SECONDS)
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, LOGIN_LOCK_SECONDS)


def _login_succeeded(keys):
    cache.delete_many(keys)


# ===========================================================================
# 基础接口
# ===========================================================================
@require_GET
def status(request):
    """只读健康检查：不触发模型/知乎调用，不产生费用，不回显密钥。"""
    db_ok = False
    db_name = settings.DATABASES["default"]["NAME"]
    try:
        with connection.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        db_ok = True
    except Exception:
        db_ok = False
    cfg = quota._current_config()
    return _json({
        "ok": True, "app": "知前带后", "version": VERSION, "stage": STAGE,
        "devMode": settings.DEV_MODE, "oauthReady": settings.OAUTH_READY,
        "debug": settings.DEBUG, "timeZone": settings.TIME_ZONE,
        "database": {"engine": "mysql", "name": db_name, "connected": db_ok},
        "providers": provider_status(),
        "configured": {"deepseekKey": bool(settings.DEEPSEEK_API_KEY),
                       "zhihuSecret": zhihu_secret_masked() != "(none)"},
        "limits": {
            "maxInputLength": settings.MAX_INPUT_LENGTH,
            "maxModelCallsPerRun": settings.MAX_MODEL_CALLS_PER_RUN,
            "quotaGlobalDaily": cfg.global_daily_limit,
            "quotaPerSessionDaily": cfg.session_daily_limit,
            "ipMaxIdentities": cfg.ip_max_identities,
            "quotaResetTz": settings.TIME_ZONE,
        },
        "quotaGateEnabled": bool(cfg.gate_enabled),
        "accountEnabled": True,
        "promptsApiEnabled": settings.PROMPTS_API_ENABLED,
        # v0.9.8：自定义泡泡提交那一刻的本地即时预检词表（DB + 文件词库，
        # 零网络零额度）。status 本就是启动必调接口，这里不新增任何请求；
        # 生产态真实内容安全审核仍在 plaza_publish 的「同一次」check_text。
        "customGuardWords": moderation.client_words(),
        "customTextMax": services.CUSTOM_TEXT_MAX,
        # ---- 前端 app.js 兼容字段（H5 复用只改接口地址，后端适配旧契约）----
        "cli": zhihu_secret_masked() != "(none)",  # 密钥就绪（含 zhihu-cli 凭据库），真实 API 直连
        "deepseek": bool(settings.DEEPSEEK_API_KEY),
        "deepseekMasked": _mask_key(settings.DEEPSEEK_API_KEY),
        "zhihuSecretMasked": zhihu_secret_masked(),
        "model": settings.DEEPSEEK_MODEL,
        "server": "ok",
        "categories": prompts.INTENT_CATEGORIES,
    })


def _mask_key(key: str) -> str:
    if not key:
        return "(none)"
    return key[:7] + "..." + key[-4:] + " len=" + str(len(key))


@require_GET
@ensure_csrf_cookie
def session(request):
    """首次访问下发匿名身份（HttpOnly Cookie）+ CSRF cookie；重复访问复用。"""
    visitor, created, denial = identity.ensure_visitor(request)
    if denial:
        return _error(denial["code"], denial["message"], status=429)
    payload = {"ok": True, "created": created,
               "visitor": identity.visitor_brief(visitor),
               "quota": quota.snapshot(visitor)}
    resp = _json(payload)
    # 已登录时也把残留的匿名 fyp_sid 覆盖为账号原 Visitor，避免新旧身份混用。
    return _set_visitor_cookie(resp, visitor)


@require_GET
def quota_view(request):
    """只读今日剩余次数，不扣、不建行。"""
    v = _visitor(request)
    return _json({"ok": True, "quota": quota.snapshot(v),
                  "visitor": identity.visitor_brief(v)})


@require_POST
def register(request):
    """轻量注册：给会话补名字，不清零额度、不重复领额度。"""
    v = _visitor(request)
    if v is None:
        return _error("NO_SESSION", "请先获取匿名会话", status=403)
    if v.user_id:
        return _error("ALREADY_REGISTERED", "当前会话已注册", status=409)
    body = _body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    if not (3 <= len(username) <= 32):
        return _error("BAD_USERNAME", "用户名长度需在 3-32 之间", status=400)
    if len(password) < 8:
        return _error("BAD_PASSWORD", "密码至少 8 位", status=400)
    mod = moderation.check_text(username, "username", visitor=v)
    if not mod["passed"]:
        return _error("MODERATION_REJECTED", "用户名含敏感词", status=400)
    User = get_user_model()
    if User.objects.filter(username=username).exists():
        return _error("USERNAME_TAKEN", "用户名已被占用", status=409)
    user = User.objects.create_user(username=username, password=password)
    v.user = user
    v.save(update_fields=["user"])
    # 注册即登录：建立 sessionid，后续换浏览器可通过账号找回同一个 Visitor。
    auth_login(request, user)
    resp = _json({"ok": True, "username": user.username,
                  "visitor": identity.visitor_brief(v), "quota": quota.snapshot(v)})
    return _set_visitor_cookie(resp, v)


@require_GET
def account_view(request):
    """只读账号状态；不回显密码、密钥或任何第三方 Token。"""
    user = getattr(request, "user", None)
    authenticated = bool(user is not None and
                         getattr(user, "is_authenticated", False))
    v = _visitor(request)
    return _json({
        "ok": True,
        "authenticated": authenticated,
        "username": user.get_username() if authenticated else "",
        "visitor": identity.visitor_brief(v),
        "quota": quota.snapshot(v),
        "anonymousMerge": False,
    })


@require_POST
def login_view(request):
    """账号登录：CSRF 校验 + 简单失败限流；成功后恢复账号原 Visitor。"""
    body = _body(request)
    username = str(body.get("username") or "").strip()
    password = str(body.get("password") or "")
    keys = _login_throttle_keys(request, username)
    if not username or not password:
        return _error("LOGIN_REQUIRED_FIELDS", "请输入用户名和密码", status=400)
    if _login_locked(keys):
        return _error("LOGIN_TOO_MANY_ATTEMPTS",
                      "尝试次数过多，请稍后再试", status=429)

    user = auth_authenticate(request, username=username, password=password)
    if user is None:
        _login_failed(keys)
        return _error("LOGIN_FAILED", "用户名或密码不正确", status=401)

    auth_login(request, user)
    v, _, denial = identity.ensure_visitor(request)
    if denial:
        auth_logout(request)
        return _error(denial["code"], denial["message"], status=429)
    if v is None:
        auth_logout(request)
        return _error("ACCOUNT_NOT_BOUND", "账号数据异常，请联系管理员", status=409)

    _login_succeeded(keys)
    resp = _json({"ok": True, "username": user.get_username(),
                  "visitor": identity.visitor_brief(v), "quota": quota.snapshot(v)})
    return _set_visitor_cookie(resp, v)


@require_POST
def logout_view(request):
    """退出登录：清 Django 会话与账号身份 Cookie；下次访问重新分配匿名身份。"""
    auth_logout(request)
    resp = _json({"ok": True, "authenticated": False})
    resp.delete_cookie(identity.VISITOR_COOKIE, samesite="Lax")
    return resp


@require_GET
def prompts_view(request):
    if not settings.PROMPTS_API_ENABLED:
        raise Http404("prompts api disabled")
    return _json(prompts.all())


# ===========================================================================
# 业务主流程
# ===========================================================================
@csrf_exempt
@require_POST
def excerpts(request):
    """
    点一次「开始拆解」：先过额度闸门（扣 1 次），再实时检索知乎真人经历。
    检索失败返回明确 502，前端直接停止，不降级、不读预置库。
    """
    body = _body(request)
    query = str(body.get("query") or "").strip()[:settings.MAX_INPUT_LENGTH]
    if not query:
        return _error("QUERY_REQUIRED", "请先写下你的困惑", status=400)
    v, err = _require_visitor(request)
    if err:
        return err

    try:
        mod = moderation.check_text(query, "query", visitor=v)
    except ProviderError as exc:
        return _moderation_failure(exc)
    if not mod["passed"]:
        return _error("MODERATION_REJECTED", "困惑内容含敏感词，请修改后再试", status=400)

    # ⚠️ 闸门挂点：点一次开始拆解扣 1 次，判定顺序与文案由 quota.consume 保证
    gate = quota.consume(v)
    if not gate.allowed:
        return _error(gate.code, gate.message, status=429, quota=gate.as_dict())

    # runKey 必须由服务端生成且全局唯一：前端那个自增 runId 只是请求代数（竞态保护），
    # 不能拿来当流程主键，否则跨设备/跨标签页必然撞号。
    run_key = identity.secrets.token_urlsafe(18)
    run = SearchRun.objects.create(visitor=v, run_key=run_key, query=query,
                                   excerpt_source="zhihu", flow="guided")
    try:
        items, meta = services.fetch_excerpts(query, int(body.get("count") or 8), run=run)
        source = items[0].get("source", "zhihu") if items else "zhihu"
        run.excerpt_source = source
        run.save(update_fields=["excerpt_source"])
        return _json({"excerpts": items, "source": source, "debug": meta,
                      "runId": run_key, "runKey": run_key, "quota": gate.as_dict()})
    except ProviderError as exc:
        return _error(exc.code, exc.message or "资料获取失败", status=502,
                      runId=run_key, runKey=run_key, quota=gate.as_dict())


@csrf_exempt
@require_POST
def model_excerpts(request):
    """第二级：DeepSeek 按当前困惑现生成参考要点（AI 生成 · 非真人经历）。"""
    body = _body(request)
    query = str(body.get("query") or "").strip()[:settings.MAX_INPUT_LENGTH]
    if not query:
        return _error("QUERY_REQUIRED", "请先写下你的困惑", status=400)
    v, err = _require_visitor(request)
    if err:
        return err
    try:
        mod = moderation.check_text(query, "query", visitor=v)
    except ProviderError as exc:
        return _moderation_failure(exc)
    if not mod["passed"]:
        return _error("MODERATION_REJECTED", "困惑内容含敏感词", status=400)
    # 闸门：烧钱接口必须由服务端 runKey 背书（只能从已扣额度的 /api/excerpts 拿到）
    run, err = _require_run(request, body, v)
    if err:
        return err
    try:
        items, meta = services.model_excerpts(query, int(body.get("count") or 6), run=run)
        if run:
            run.excerpt_source = "model"
            run.save(update_fields=["excerpt_source"])
        return _json({"excerpts": items, "source": "model", "debug": meta,
                      "runId": str(body.get("runId") or "")})
    except ProviderError as exc:
        return _error(exc.code, exc.message, status=502)


@csrf_exempt
@require_POST
def analyze(request):
    """第一次生成：意图分类（开放体系）+ 澄清维度 + 是否需要泡泡。"""
    body = _body(request)
    query = str(body.get("query") or "").strip()[:settings.MAX_INPUT_LENGTH]
    excerpts = body.get("excerpts") or []
    if not query:
        return _error("QUERY_REQUIRED", "请先写下你的困惑", status=400)
    v, err = _require_visitor(request)
    if err:
        return err
    run, err = _require_run(request, body, v)
    if err:
        return err

    # “拆解困惑”阶段的敏感词闸门：必须在 DeepSeek 调用前执行。
    # 只检查用户困惑本身，不检查泡泡自定义内容，也不把第三方参考资料当用户输入送审。
    try:
        mod = moderation.check_text(query, "query", visitor=v)
    except ProviderError as exc:
        return _moderation_failure(exc)
    if not mod["passed"]:
        return _error("MODERATION_REJECTED", "困惑内容含敏感词，请修改后再试", status=400)

    # 幂等保护：同一次拆解重复请求/双击/重试时直接复用已生成分析，绝不重复烧模型额度。
    if run.analysis:
        return _json({"analysis": run.analysis, "debug": {"cached": True}})

    valid_ids = {int(e.get("id", 0)) for e in excerpts if isinstance(e, dict)}
    user_text = ("用户困惑：" + query + "\n\n【参考资料】\n" + logic.excerpt_block(excerpts)
                 + logic.source_notice(excerpts) + prompts.USER_TEMPLATES["analyzeTail"])
    try:
        data, meta = services.llm_call(prompts.SYS_ANALYZE_RESOLVED, user_text,
                                       max_tokens=2600, label="① 意图分类与问题诊断", run=run)
        analysis = logic.sanitize_analysis(data)
    except ProviderError as exc:
        return _error(exc.code, exc.message, status=502)
    rule_override = logic.apply_direct_rule(query, analysis)
    if rule_override:
        meta["ruleOverride"] = True
    if run:
        run.analysis = analysis
        run.flow = "direct" if not analysis["needBubbles"] else "guided"
        run.save(update_fields=["analysis", "flow"])
    return _json({"analysis": analysis, "debug": meta})


@csrf_exempt
@require_POST
def branch(request):
    """生成 4-6 环泡泡树；两次失败时按本次分类维度本地造树，绝不静态预置。"""
    body = _body(request)
    query = str(body.get("query") or "").strip()[:settings.MAX_INPUT_LENGTH]
    excerpts = body.get("excerpts") or []
    intent = body.get("intent") or {}
    cat = intent.get("intentCategory") or {}
    axes = intent.get("clarifyAxes") or []
    valid_ids = {int(e.get("id", 0)) for e in excerpts if isinstance(e, dict)}
    v, err = _require_visitor(request)
    if err:
        return err
    run, err = _require_run(request, body, v)
    if err:
        return err

    cat_block = ("\n\n【意图分类】\nid=%s｜label=%s\n说明：%s\n判定理由：%s"
                 "\n\n【澄清维度】（逐层对应，选项优先采用 optionHints）\n%s"
                 "\n\n【泡泡提示】\n%s" % (
                     cat.get("id", "feasibility"), cat.get("label", "这条路是否可行"),
                     cat.get("description", ""), cat.get("whyMatched", ""),
                     "\n".join("%d. %s｜建议问题：%s\n   具体处境候选：%s" % (
                         i + 1, a.get("axis", ""), a.get("question", ""),
                         " / ".join(a.get("optionHints", [])) or "（自行设计）")
                         for i, a in enumerate(axes)) or "（模型未给维度，请按类别自行设计分水岭维度）",
                     intent.get("bubbleHint", "选项必须是互斥的具体处境，禁止是/否式空泛标签")))
    user_text = ("用户困惑：" + query + "\n\n【参考资料】\n" + logic.excerpt_block(excerpts)
                 + logic.source_notice(excerpts) + cat_block + prompts.USER_TEMPLATES["branchTail"])

    tree, meta, local = None, None, False
    for attempt in range(2):
        try:
            data, meta = services.llm_call(prompts.SYS_BRANCH, user_text, max_tokens=8000,
                                           label="①b 分类驱动泡泡树生成", run=run)
            tree = logic.sanitize_tree(data.get("root") or data, 1, valid_ids, {"axes": axes})
            if tree:
                break
        except ProviderError:
            continue
    if tree is None:
        fb = logic.build_tree_from_axes(axes, cat)
        tree, local = fb["tree"], True
    return _json({"tree": tree, "local": local, "debug": meta,
                  "runId": str(body.get("runId") or "")})


@csrf_exempt
@require_POST
def path_result(request):
    """第二次生成：结论式路径（直出）或基于泡泡点选的路径 + 同屏人文关怀。"""
    body = _body(request)
    query = str(body.get("query") or "").strip()[:settings.MAX_INPUT_LENGTH]
    excerpts = body.get("excerpts") or []
    answers = body.get("answers") or {"answered": [], "unanswered": [], "stoppedAt": None}
    intent = body.get("intent") or {}
    direct = intent.get("needBubbles") is False
    valid_ids = {int(e.get("id", 0)) for e in excerpts if isinstance(e, dict)}
    v, err = _require_visitor(request)
    if err:
        return err
    run, err = _require_run(request, body, v)
    if err:
        return err

    focus_titles = [f.get("title", "") for f in (intent.get("focusAreas") or [])
                    if isinstance(f, dict)]
    if direct:
        user_text = ("用户困惑：" + query + "\n\n【参考资料】\n" + logic.excerpt_block(excerpts)
                     + logic.source_notice(excerpts) + "\n\n【初步分析】\n"
                     + str(intent.get("analysis") or "（无）") + "\n\n【重点模块】\n"
                     + "\n".join("%d. %s：%s" % (i + 1, f.get("title", ""), f.get("question", ""))
                                 for i, f in enumerate(intent.get("focusAreas") or []))
                     + prompts.USER_TEMPLATES["pathDirectTail"])
        system = prompts.SYS_PATH_DIRECT
        label = "② 结论式路径生成（无需泡泡）"
    else:
        answered_lines = []
        for a in (answers.get("answered") or []):
            custom = ("（用户自定义：%s）" % a.get("customText")) if (a.get("isCustom")
                                                                 and a.get("customText")) else ""
            answered_lines.append("- 问题[%s] 选择「%s」%s" % (
                a.get("questionId", "?"), a.get("label", "?"), custom))
        cat = intent.get("intentCategory") or {}
        user_text = ("用户困惑：" + query + "\n\n【意图分类】\n%s：%s\n\n【参考资料】\n%s%s"
                     "\n\n【用户回答】\n已回答：\n%s\n生成依据：请仅基于上面「已回答」的分岔生成路径；"
                     "不要询问、不要提及未回答的分岔，也不要在标题、总述、步骤、结论或 note 中出现"
                     "「终止 / 中途结束 / 第几环 / 问题编号」等字样。%s" % (
                         cat.get("label", "未分类"), cat.get("description", ""),
                         logic.excerpt_block(excerpts), logic.source_notice(excerpts),
                         "\n".join(answered_lines) or "- （未作答）",
                         prompts.USER_TEMPLATES["pathGuidedTail"]))
        system = prompts.SYS_PATH_GUIDED
        label = "② 路径与关怀生成（基于泡泡选择）"

    result, meta = None, None
    for attempt in range(2):
        try:
            data, meta = services.llm_call(system, user_text, max_tokens=2600,
                                           label=label, run=run)
            result = logic.sanitize_result(data, valid_ids, focus_titles)
            if direct:
                result["truncated"], result["note"] = False, ""
                if not result.get("conclusion") and len(result["steps"]) > 1:
                    last = result["steps"].pop()
                    result["conclusion"] = {"label": last["label"], "detail": last["detail"],
                                            "evidenceIds": last["evidenceIds"]}
                if focus_titles:
                    last_focus = focus_titles[-1]
                    last_is_conclusion = bool(re.search(r"概率|判断|结论", last_focus))
                    if result.get("conclusion") and last_is_conclusion:
                        result["conclusion"]["label"] = last_focus
                    titles = focus_titles[:-1] if last_is_conclusion else focus_titles
                    for i, title in enumerate(titles):
                        if i < len(result["steps"]):
                            result["steps"][i]["label"] = title
                        else:
                            result["steps"].append({"label": title, "detail": "",
                                                    "evidenceIds": []})
            break
        except ProviderError:
            continue
    if result is None:
        return _error("PATH_GENERATION_FAILED", "路径生成失败", status=502)

    # 静默留存：路径结果、轨迹、是否中途结束（只存 DB，绝不回显）
    if run:
        run.result = result
        run.completed_at = timezone.now()
        if answers.get("stoppedAt"):
            run.stopped = True
        run.evidence_links = services.build_evidence_links(excerpts)
        run.save(update_fields=["result", "completed_at", "stopped", "evidence_links"])
        if v and not direct:
            for i, a in enumerate(answers.get("answered") or []):
                from .models import DecisionTrail
                DecisionTrail.objects.create(
                    visitor=v, run=run, depth=int(a.get("depth") or i + 1),
                    question=str(a.get("questionId") or "")[:200],
                    label=str(a.get("label") or "")[:120],
                    is_custom=bool(a.get("isCustom")),
                    custom_hash=hashlib.md5(str(a.get("customText") or "")
                                            .encode("utf-8")).hexdigest()
                    if a.get("customText") else "",
                )
    return _json({"result": result, "debug": meta, "runId": str(body.get("runId") or "")})


# ===========================================================================
# 第 5 步：「先试着」示例困惑
#   v0.7.6 起纯读库（人工在 admin 维护），不调用知乎热榜 / DeepSeek、不扣额度。
# ===========================================================================
@require_GET
def try_this(request):
    payload = services.load_try_this()
    return _json({"ok": True, **payload})


# ===========================================================================
# 第 6 步：经历广场
# ===========================================================================
@require_GET
def plaza_list(request):
    """未登录也可只读查看广场；sort=likes 按点赞数，其余按发布时间。"""
    sort = str(request.GET.get("sort") or "new").lower()
    if sort in ("likes", "hot", "like"):
        order, sort = ("-like_count", "-created_at"), "likes"
    else:
        order, sort = ("-created_at",), "new"
    posts = list(PlazaPost.objects.filter(
        is_public=True, is_deleted=False).order_by(*order)[:50])
    v = _visitor(request)
    liked_ids = set()
    if v is not None and posts:
        liked_ids = set(PlazaLike.objects.filter(
            visitor=v, post__in=posts).values_list("post_id", flat=True))
    return _json({"ok": True, "sort": sort,
                  "posts": [services.plaza_list_dict(p, p.pk in liked_ids) for p in posts]})


@require_GET
def plaza_mine(request):
    """
    当前账号/匿名身份公开过的卡片。已登录时按账号原 Visitor 查询，
    因此换浏览器登录后也能恢复「我公开过的路径」和撤回权限。
    """
    v = _visitor(request)
    if v is None:
        return _json({"ok": True, "posts": []})
    posts = list(PlazaPost.objects.filter(
        visitor=v, is_public=True, is_deleted=False
    ).order_by("-created_at")[:50])
    liked_ids = set(PlazaLike.objects.filter(
        visitor=v, post__in=posts).values_list("post_id", flat=True))
    return _json({"ok": True,
                  "posts": [services.plaza_list_dict(p, p.pk in liked_ids) for p in posts]})


@require_GET
def plaza_detail(request):
    pid = request.GET.get("id", "")
    try:
        post = PlazaPost.objects.get(pk=int(pid), is_public=True, is_deleted=False)
    except (ValueError, TypeError, PlazaPost.DoesNotExist):
        return _error("POST_NOT_FOUND", "卡片不存在或已撤回", status=404)
    v = _visitor(request)
    liked = bool(v is not None and PlazaLike.objects.filter(visitor=v, post=post).exists())
    return _json({"ok": True, "post": services.plaza_detail_dict(post, liked)})


@csrf_exempt
@require_POST
def plaza_like(request):
    """点赞 / 取消点赞：同一身份对同一卡片最多一条记录，重复点击即取消。"""
    v, err = _require_visitor(request)
    if err:
        return err
    try:
        pid = int((_body(request).get("id") or 0))
    except (ValueError, TypeError):
        return _error("POST_NOT_FOUND", "卡片不存在", status=404)
    with transaction.atomic():
        post = PlazaPost.objects.select_for_update().filter(
            pk=pid, is_public=True, is_deleted=False).first()
        if post is None:
            return _error("POST_NOT_FOUND", "卡片不存在或已撤回", status=404)
        like = PlazaLike.objects.filter(visitor=v, post=post).first()
        if like is not None:
            like.delete()
            PlazaPost.objects.filter(pk=post.pk).update(like_count=max(0, post.like_count - 1))
            liked = False
        else:
            PlazaLike.objects.create(visitor=v, post=post)
            PlazaPost.objects.filter(pk=post.pk).update(like_count=post.like_count + 1)
            liked = True
    post.refresh_from_db(fields=["like_count"])
    return _json({"ok": True, "liked": liked, "likeCount": post.like_count})


@csrf_exempt
@require_POST
def plaza_publish(request):
    """结果页显式公开：写快照 + 敏感词检查；不按困惑去重、不重新检索知乎。"""
    v, err = _require_visitor(request)
    if err:
        return err
    body = _body(request)
    run = _run(request, body, visitor=v)
    if run is None:
        return _error("NO_RUN", "未找到对应的拆解记录", status=404)
    if run.visitor_id != v.pk:
        return _error("FORBIDDEN", "只能公开自己的路径", status=403)
    if PlazaPost.objects.filter(run=run, is_deleted=False).exists():
        return _error("ALREADY_PUBLISHED", "这条路径已经公开过了", status=409)

    excerpts = body.get("excerpts") or []
    trail = body.get("trail") or []
    # v0.9.7：自定义文本会随卡片公开展示，必须一并过审（防广告 / 导流）。
    # 与 run.query 合并进「同一次」check_text —— 不新增审核调用、不增加额度。
    # 只取 isCustom=True 的项并截断到展示上限，防伪造请求塞超长 / 任意文本；
    # 前端已在「写下这一环」和「点公开」两处做本地预检，这里是权威兜底。
    custom_parts = []
    for t in trail:
        if not isinstance(t, dict) or not t.get("isCustom"):
            continue
        piece = str(t.get("customText") or "").strip()[:services.CUSTOM_TEXT_MAX]
        if piece:
            custom_parts.append(piece)
    audit_text = "\n".join([str(run.query or "")] + custom_parts)
    try:
        mod = moderation.check_text(audit_text, "plaza", visitor=v)
    except ProviderError as exc:
        # 审核服务故障必须明确停止，绝不静默放行后把内容公开出去。
        return _moderation_failure(exc)
    if not mod["passed"]:
        return _error("MODERATION_REJECTED", "内容含敏感词，无法公开", status=400)
    result = services.publish_to_plaza(v, run, excerpts, trail)
    return _json({"ok": True, **result})


@csrf_exempt
@require_POST
def plaza_delete(request):
    """软删除 / 撤回（留审计痕迹，非物理删）。"""
    v, err = _require_visitor(request)
    if err:
        return err
    body = _body(request)
    try:
        post = PlazaPost.objects.get(pk=int(body.get("id") or 0))
    except (ValueError, TypeError, PlazaPost.DoesNotExist):
        return _error("POST_NOT_FOUND", "卡片不存在", status=404)
    if post.visitor_id != v.pk:
        return _error("FORBIDDEN", "只能撤回自己的卡片", status=403)
    if post.is_deleted:
        return _error("ALREADY_DELETED", "卡片已撤回", status=409)
    post.is_deleted = True
    post.deleted_at = timezone.now()
    post.save(update_fields=["is_deleted", "deleted_at"])
    return _json({"ok": True, "deleted": True})


@csrf_exempt
@require_POST
def plaza_report(request):
    """先发后审的举报入口；同一身份对同一卡片只可举报一次。"""
    v, err = _require_visitor(request)
    if err:
        return err
    body = _body(request)
    try:
        post = PlazaPost.objects.get(pk=int(body.get("id") or 0), is_deleted=False)
    except (ValueError, TypeError, PlazaPost.DoesNotExist):
        return _error("POST_NOT_FOUND", "卡片不存在", status=404)
    reason = str(body.get("reason") or "")[:120]
    mod = moderation.check_text(reason, "plaza", visitor=v)
    if not mod["passed"]:
        return _error("MODERATION_REJECTED", "举报理由含敏感词", status=400)
    from .models import PlazaReport
    report, created = PlazaReport.objects.get_or_create(
        visitor=v, post=post, defaults={"reason": reason})
    if created:
        PlazaPost.objects.filter(pk=post.pk).update(report_count=post.report_count + 1)
    return _json({"ok": True, "created": created})
