"""
额度闸门（第 3 步）

规则（已拍板，不再变动）：
  1. 判定顺序固定：先全局、后个人。全局满了 → 所有人都返回「总额度不足」，
     哪怕这个人自己还有 2 次；全局没满、个人满了 → 返回「额度不足」。
  2. 点一次「开始拆解」扣 1 次；泡泡、生成路径都不再扣。
  3. 每天 0 点（Asia/Shanghai）自动恢复：按 usage_date 分桶，不跑定时任务、不删历史。
  4. 放行与两次 +1 全在同一个事务里，对计数行加 select_for_update 行锁，防并发超卖。
  5. 上限每次判定都从 QuotaConfig 读，后台改完立刻生效；环境变量只是首次初始值。
  6. dev=true 同样生效（本地演示也需要防刷），与 dev 三态无关。

错误码（前端据此显示文案，不弹技术报错、不偷偷降级去用预制数据）：
  QUOTA_GLOBAL_EXHAUSTED  → 「总额度不足」
  QUOTA_SESSION_EXHAUSTED → 「额度不足」
"""
from dataclasses import dataclass, field
from typing import Optional

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import (
    GlobalDailyUsage,
    QuotaAttemptLog,
    QuotaConfig,
    SessionDailyUsage,
    Visitor,
)

MSG_GLOBAL = "总额度不足"
MSG_SESSION = "额度不足"


@dataclass
class GateResult:
    allowed: bool
    code: str = "OK"
    message: str = ""
    remaining_global: int = 0
    remaining_session: int = 0
    date: str = ""
    detail: dict = field(default_factory=dict)

    def as_dict(self):
        return {
            "allowed": self.allowed,
            "code": self.code,
            "message": self.message,
            "remainingGlobal": self.remaining_global,
            "remainingSession": self.remaining_session,
            "date": self.date,
            "detail": self.detail,
        }


def today():
    """Asia/Shanghai 当天日期（TIME_ZONE 已设为 Asia/Shanghai，USE_TZ=True）。"""
    return timezone.localdate()


def _ensure_row(model, **lookup):
    """
    在事务【外】确保当日计数行存在，返回主键。
    get_or_create 自带 IntegrityError 重试，首次创建不会因并发撞唯一键而失败；
    之后事务内只对该【已提交可见】的行 select_for_update，避免 REPEATABLE READ
    快照读不到对方未提交行的问题。
    """
    row, _ = model.objects.get_or_create(**lookup, defaults={"used": 0})
    return row.pk


def _current_config():
    """只读拿配置；单例行尚未创建时用 settings 初始值构造一个未保存对象，不写库。"""
    from django.conf import settings
    cfg = QuotaConfig.objects.filter(pk=1).first()
    if cfg is not None:
        return cfg
    return QuotaConfig(
        global_daily_limit=settings.QUOTA_GLOBAL_DAILY_LIMIT,
        session_daily_limit=settings.QUOTA_PER_SESSION_DAILY_LIMIT,
        ip_max_identities=settings.IP_MAX_IDENTITIES,
        gate_enabled=True,
    )


def snapshot(visitor: Optional[Visitor] = None):
    """只读快照：给首页显示「今日剩余次数」，不扣、不建行、不产生副作用。"""
    cfg = _current_config()
    d = today()
    g = GlobalDailyUsage.objects.filter(usage_date=d).first()
    g_used = g.used if g else 0
    s_used = 0
    if visitor is not None:
        s = SessionDailyUsage.objects.filter(visitor=visitor, usage_date=d).first()
        s_used = s.used if s else 0
    return {
        "date": d.isoformat(),
        "gateEnabled": cfg.gate_enabled,
        "global": {
            "limit": cfg.global_daily_limit,
            "used": g_used,
            "remaining": max(0, cfg.global_daily_limit - g_used),
        },
        "session": {
            "limit": cfg.session_daily_limit,
            "used": s_used,
            "remaining": max(0, cfg.session_daily_limit - s_used),
            "hasVisitor": visitor is not None,
        },
        "ip": {"limit": cfg.ip_max_identities},
    }


def consume(visitor: Visitor, note: str = "") -> GateResult:
    """
    模拟一次「开始拆解」：扣 1 次全局 + 1 次个人，或返回对应的超限结果。

    第 4 步起本函数已挂在真实入口 /api/excerpts（点一次「开始拆解」扣 1 次），
    判定规则未改；泡泡与生成路径都不再扣额度。详见 HANDOVER.md。
    """
    cfg = QuotaConfig.get_solo()
    d = today()
    if not cfg.gate_enabled:
        s = snapshot(visitor)
        return GateResult(True, "OK", "", s["global"]["remaining"], s["session"]["remaining"],
                         d.isoformat(), {"bypassed": True, "note": note})

    # 事务外先确保两行存在（首次创建并发安全），事务内再逐行加锁
    g_pk = _ensure_row(GlobalDailyUsage, usage_date=d)
    s_pk = _ensure_row(SessionDailyUsage, visitor=visitor, usage_date=d)

    with transaction.atomic():
        g = GlobalDailyUsage.objects.select_for_update().get(pk=g_pk)
        if g.used >= cfg.global_daily_limit:
            QuotaAttemptLog.objects.create(
                visitor=visitor, ip_record=visitor.ip_record, usage_date=d,
                result=QuotaAttemptLog.DENIED_GLOBAL)
            return GateResult(False, "QUOTA_GLOBAL_EXHAUSTED", MSG_GLOBAL, 0,
                              max(0, cfg.session_daily_limit - _session_used(visitor, d)),
                              d.isoformat())

        s = SessionDailyUsage.objects.select_for_update().get(pk=s_pk)
        if s.used >= cfg.session_daily_limit:
            QuotaAttemptLog.objects.create(
                visitor=visitor, ip_record=visitor.ip_record, usage_date=d,
                result=QuotaAttemptLog.DENIED_SESSION)
            return GateResult(False, "QUOTA_SESSION_EXHAUSTED", MSG_SESSION,
                              max(0, cfg.global_daily_limit - g.used), 0, d.isoformat())

        GlobalDailyUsage.objects.filter(pk=g.pk).update(used=F("used") + 1)
        SessionDailyUsage.objects.filter(pk=s.pk).update(used=F("used") + 1)
        QuotaAttemptLog.objects.create(
            visitor=visitor, ip_record=visitor.ip_record, usage_date=d,
            result=QuotaAttemptLog.ALLOWED)

        return GateResult(
            True, "OK", "",
            max(0, cfg.global_daily_limit - (g.used + 1)),
            max(0, cfg.session_daily_limit - (s.used + 1)),
            d.isoformat(),
        )


def _session_used(visitor, d):
    row = SessionDailyUsage.objects.filter(visitor=visitor, usage_date=d).first()
    return row.used if row else 0


def reset_all():
    """管理员一键重置：清空当日两个计数桶 + 审计流水 + 所有 IP 的已用身份数（不动历史日期）。"""
    d = today()
    with transaction.atomic():
        a = GlobalDailyUsage.objects.filter(usage_date=d).update(used=0)
        b = SessionDailyUsage.objects.filter(usage_date=d).update(used=0)
        c = QuotaAttemptLog.objects.filter(usage_date=d).delete()[0]
        e = 0
        from .models import IpRecord
        e = IpRecord.objects.update(identity_count=0)
    return {"date": d.isoformat(), "globalRows": a, "sessionRows": b,
            "logsDeleted": c, "ipRecordsReset": e}
