"""
匿名身份 + IP 注册限制（第 3 步）

安全口径：
  - IP 只存「加盐哈希 + 脱敏展示」，不存明文。
  - 默认只信 REMOTE_ADDR，不信客户端自带的 X-Forwarded-For（防止伪造请求头绕过限制）。
    线上经 nginx 反代时再打开 TRUST_X_FORWARDED_FOR，并只取最右一跳（第 9 步配置）。
  - 本地开发（DEV_MODE=true）回环地址默认自动放行，否则本机演示时清几次 Cookie 就会撞满 5 个；
    线上 DEV_MODE=false 时该放行自动失效，不会让反代后的 127.0.0.1 全部绕过限制。
  - 验证限制逻辑请用自动化测试（core/tests.py 直接调 create_visitor 传模拟 IP），不依赖临时接口。

可控性：放行、单独上限、重置已用次数，全部落在 fyp_ip_record 表里，
        Django admin 后台可改，也可用 `python manage.py ip_policy <ip> ...` 按明文 IP 操作。
"""
import hashlib
import hmac
import ipaddress
import secrets

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F

from .models import IpRecord, QuotaConfig, Visitor

VISITOR_COOKIE = "fyp_sid"


def client_ip(request):
    raw = (request.META.get("REMOTE_ADDR") or "0.0.0.0").strip()
    if getattr(settings, "TRUST_X_FORWARDED_FOR", False):
        xff = (request.META.get("HTTP_X_FORWARDED_FOR") or "").strip()
        if xff:
            raw = xff.split(",")[0].strip() or raw
    return raw


def normalize_ip(raw):
    try:
        return str(ipaddress.ip_address(raw))
    except (ValueError, TypeError):
        return (raw or "unknown").strip()[:64]


def mask_ip(ip):
    """脱敏展示：IPv4 保留前两段，IPv6 保留前两组，其余只留前缀。"""
    try:
        addr = ipaddress.ip_address(ip)
        if isinstance(addr, ipaddress.IPv4Address):
            parts = ip.split(".")
            return "%s.%s.*.*" % (parts[0], parts[1])
        groups = ip.split(":")
        return ":".join(groups[:2]) + ":*"
    except (ValueError, TypeError):
        return (ip[:3] or "?") + "***"


def ip_hash(ip):
    salt = (getattr(settings, "IP_HASH_SALT", "") or settings.SECRET_KEY).encode("utf-8")
    return hmac.new(salt, ip.encode("utf-8"), hashlib.sha256).hexdigest()


def is_loopback(ip):
    try:
        return ipaddress.ip_address(ip).is_loopback
    except (ValueError, TypeError):
        return ip in ("localhost", "unknown")


def _get_or_create_ip_record(ip):
    """事务内取（或建）IpRecord 并加行锁，防止同一 IP 并发创建时超卖名额。"""
    h = ip_hash(ip)
    rec = IpRecord.objects.filter(ip_hash=h).first()
    if rec is None:
        try:
            with transaction.atomic():  # savepoint：IntegrityError 不破坏外层事务
                rec = IpRecord.objects.create(ip_hash=h, ip_masked=mask_ip(ip))
        except IntegrityError:
            rec = IpRecord.objects.get(ip_hash=h)
    return IpRecord.objects.select_for_update().get(pk=rec.pk)


def create_visitor(ip, session_key=None, bypass_loopback=True):
    """
    在事务内检查 IP 注册限制并创建一个匿名身份。
    返回 (visitor, denial)；denial 为 None 表示成功，否则是 {"code","message"}。
    """
    ip = normalize_ip(ip)
    cfg = QuotaConfig.get_solo()
    bypass = (
        bypass_loopback
        and settings.DEV_MODE
        and getattr(settings, "IP_LOOPBACK_BYPASS", True)
        and is_loopback(ip)
    )
    with transaction.atomic():
        rec = _get_or_create_ip_record(ip)
        limit = rec.custom_max_identities if rec.custom_max_identities is not None else cfg.ip_max_identities
        if not bypass and not rec.is_whitelisted and rec.identity_count >= limit:
            return None, {
                "code": "IP_IDENTITY_LIMIT",
                "message": "当前网络创建的身份数已达上限",
                "limit": limit,
                "used": rec.identity_count,
            }
        visitor = Visitor.objects.create(
            session_key=session_key or secrets.token_urlsafe(32),
            ip_record=rec,
        )
        IpRecord.objects.filter(pk=rec.pk).update(identity_count=F("identity_count") + 1)
        return visitor, None


def account_visitor(request, create=False):
    """
    已登录账号对应的 Visitor。User 与 Visitor 是一对一：同一账号在多个浏览器
    都映射回同一个 Visitor，因此历史、广场归属、点赞和额度可以跨浏览器恢复。

    create=False 是只读，不新建、不消耗 IP 名额；create=True 仅用于极少数
    由 createsuperuser 创建的账号首次访问 API 时补齐绑定。
    """
    user = getattr(request, "user", None)
    if user is None or not getattr(user, "is_authenticated", False):
        return None, False, None

    visitor = Visitor.objects.select_related("ip_record").filter(user=user).first()
    if visitor is not None:
        if not visitor.is_active:
            visitor.is_active = True
            visitor.save(update_fields=["is_active"])
        return visitor, False, None
    if not create:
        return None, False, None

    ip = client_ip(request)
    visitor, denial = create_visitor(ip)
    if denial:
        return None, False, denial
    visitor.user = user
    visitor.save(update_fields=["user"])
    return visitor, True, None


def visitor_from_request(request):
    """
    只读身份解析：
      - 已登录：优先返回账号原 Visitor，忽略浏览器里可能残留的匿名 Cookie；
      - 未登录：按 fyp_sid Cookie 找匿名身份。
    绝不新建、不消耗 IP 名额、不把登录前的匿名数据自动并入账号。
    """
    visitor, _, _ = account_visitor(request, create=False)
    if visitor is not None:
        return visitor
    key = (request.COOKIES.get(VISITOR_COOKIE) or "").strip()
    if not key:
        return None
    return Visitor.objects.select_related("ip_record").filter(
        session_key=key, is_active=True).first()


def ensure_visitor(request):
    """
    确保本次请求有可用身份。返回 (visitor, created, denial)。

    已登录时返回账号的同一个 Visitor；未登录时按匿名 Cookie 复用或新建。
    created=True 时由视图负责写 Cookie。登录前的匿名记录不合并。
    """
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False):
        return account_visitor(request, create=True)

    visitor = visitor_from_request(request)
    if visitor is not None:
        return visitor, False, None
    ip = client_ip(request)
    visitor, denial = create_visitor(ip)
    return visitor, visitor is not None, denial


def visitor_brief(visitor):
    if visitor is None:
        return None
    return {
        "id": visitor.pk,
        "registered": bool(visitor.user_id),
        "ipMasked": visitor.ip_record.ip_masked,
        "createdAt": visitor.created_at.isoformat(),
    }
