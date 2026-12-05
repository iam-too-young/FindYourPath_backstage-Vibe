"""
知前带后 · 第 3 步数据模型：匿名身份 + 额度闸门 + IP 注册限制

表关系（全部显式外键，任何一条业务记录都能沿外键追到「哪个 IP / 哪个身份 / 哪一天」）：

    QuotaConfig (单例 pk=1，规则唯一来源)
        |  读取规则（不建物理外键，避免把单例表绑死在业务表上）
        v
    IpRecord --1:N--> Visitor --0/1:1--> auth.User (轻量注册，可选)
       |                 |
       |                 +--1:N--> SessionDailyUsage (visitor + usage_date)
       |                 +--1:N--> QuotaAttemptLog
       +--1:N---------------------> QuotaAttemptLog

    GlobalDailyUsage (usage_date 唯一) 与 SessionDailyUsage 通过 usage_date 对齐同一天。
    QuotaAttemptLog 同时外键到 IpRecord 和 Visitor，把「谁 / 从哪个 IP / 哪天 / 判定了什么」串成一条链。

合规：审计流水只存结果码与时间，不存用户困惑原文；IP 只存加盐哈希 + 脱敏展示，不存明文。

交接约定（用户明确要求「保证数据库各个表的关系紧密」）：
  第 6 步新建「用户数据 / 经历广场 / 决策轨迹 / 合规审计」等表时，
  必须显式外键关联到 Visitor（沿用 fyp_ 前缀），保持任何一条业务记录都能沿外键
  追到「哪个 IP / 哪个身份 / 哪一天」，不要建孤立表。详见 HANDOVER.md 第 7.1 节。
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class QuotaConfig(models.Model):
    """额度规则的单一来源。环境变量只是首次初始值，后台改动即时生效。"""

    global_daily_limit = models.PositiveIntegerField("全站每日总额度", default=10)
    session_daily_limit = models.PositiveIntegerField("单身份每日额度", default=2)
    ip_max_identities = models.PositiveIntegerField("单 IP 最多身份数", default=5)
    gate_enabled = models.BooleanField("启用额度闸门", default=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "fyp_quota_config"
        verbose_name = "额度配置"
        verbose_name_plural = "额度配置（单例，改完即时生效）"

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1, defaults={
            "global_daily_limit": settings.QUOTA_GLOBAL_DAILY_LIMIT,
            "session_daily_limit": settings.QUOTA_PER_SESSION_DAILY_LIMIT,
            "ip_max_identities": settings.IP_MAX_IDENTITIES,
            "gate_enabled": True,
        })
        return obj

    def __str__(self):
        return "额度配置(全站%s/身份%s/IP%s)" % (
            self.global_daily_limit, self.session_daily_limit, self.ip_max_identities)


class IpRecord(models.Model):
    """IP 维度的注册限制记录；放行标志与单独上限都在这里，管理员可改。"""

    ip_hash = models.CharField("IP 加盐哈希", max_length=64, unique=True)
    ip_masked = models.CharField("脱敏展示", max_length=64)
    is_whitelisted = models.BooleanField("放行（不受身份数限制）", default=False)
    custom_max_identities = models.PositiveIntegerField(
        "单独上限（留空则用全局配置）", null=True, blank=True)
    identity_count = models.PositiveIntegerField("已创建身份数", default=0)
    note = models.CharField("备注", max_length=200, blank=True, default="")
    created_at = models.DateTimeField("首次出现", auto_now_add=True)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "fyp_ip_record"
        verbose_name = "IP 注册限制"
        verbose_name_plural = "IP 注册限制"
        indexes = [models.Index(fields=["is_whitelisted"])]

    @property
    def effective_limit(self):
        if self.custom_max_identities is not None:
            return self.custom_max_identities
        return QuotaConfig.get_solo().ip_max_identities

    def __str__(self):
        flag = " [放行]" if self.is_whitelisted else ""
        return "%s (%s/%s)%s" % (self.ip_masked, self.identity_count, self.effective_limit, flag)


class Visitor(models.Model):
    """匿名身份。Cookie 里的 session_key 是唯一标识；轻量注册只是给它补个名字，不影响额度。"""

    session_key = models.CharField("匿名会话标识", max_length=64, unique=True)
    ip_record = models.ForeignKey(
        IpRecord, on_delete=models.PROTECT, related_name="visitors",
        verbose_name="来源 IP 记录")
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="visitor", verbose_name="轻量注册账号")
    zhihu_user_id = models.CharField("知乎用户 ID（OAuth 预留）", max_length=64, blank=True, default="")
    is_active = models.BooleanField("有效", default=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)
    last_seen_at = models.DateTimeField("最近活跃", auto_now=True)

    class Meta:
        db_table = "fyp_visitor"
        verbose_name = "匿名身份"
        verbose_name_plural = "匿名身份"
        indexes = [models.Index(fields=["is_active"])]

    def __str__(self):
        return "Visitor#%s (%s)" % (self.pk, self.ip_record.ip_masked)


class GlobalDailyUsage(models.Model):
    """全站每日计数桶。按 usage_date 分桶实现每天 0 点自动恢复，不需要跑定时任务。"""

    usage_date = models.DateField("日期（Asia/Shanghai）", unique=True)
    used = models.PositiveIntegerField("已用次数", default=0)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "fyp_global_daily_usage"
        verbose_name = "全站每日计数"
        verbose_name_plural = "全站每日计数"

    def __str__(self):
        return "%s: %s 次" % (self.usage_date, self.used)


class SessionDailyUsage(models.Model):
    """单身份每日计数桶，外键到 Visitor。"""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="daily_usages",
        verbose_name="匿名身份")
    usage_date = models.DateField("日期（Asia/Shanghai）", db_index=True)
    used = models.PositiveIntegerField("已用次数", default=0)
    updated_at = models.DateTimeField("更新时间", auto_now=True)

    class Meta:
        db_table = "fyp_session_daily_usage"
        verbose_name = "单身份每日计数"
        verbose_name_plural = "单身份每日计数"
        constraints = [
            models.UniqueConstraint(fields=["visitor", "usage_date"], name="uniq_visitor_date")
        ]

    def __str__(self):
        return "Visitor#%s %s: %s 次" % (self.visitor_id, self.usage_date, self.used)


class QuotaAttemptLog(models.Model):
    """审计流水：把 IP、身份、日期、判定结果串成一条可追溯链。不存困惑原文。"""

    ALLOWED = "allowed"
    DENIED_GLOBAL = "denied_global"
    DENIED_SESSION = "denied_session"
    DENIED_IP = "denied_ip"
    BYPASSED = "bypassed"
    RESULT_CHOICES = [
        (ALLOWED, "放行"),
        (DENIED_GLOBAL, "拒绝：总额度不足"),
        (DENIED_SESSION, "拒绝：额度不足"),
        (DENIED_IP, "拒绝：IP 身份数达上限"),
        (BYPASSED, "闸门关闭，跳过"),
    ]

    visitor = models.ForeignKey(
        Visitor, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="attempts", verbose_name="匿名身份")
    ip_record = models.ForeignKey(
        IpRecord, on_delete=models.CASCADE, related_name="attempts",
        verbose_name="来源 IP 记录")
    usage_date = models.DateField("日期（Asia/Shanghai）", db_index=True)
    result = models.CharField("判定结果", max_length=24, choices=RESULT_CHOICES)
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_quota_attempt_log"
        verbose_name = "额度审计流水"
        verbose_name_plural = "额度审计流水"
        indexes = [models.Index(fields=["usage_date", "result"])]

    def __str__(self):
        return "%s %s %s" % (self.usage_date, self.result, self.ip_record.ip_masked)


# ===========================================================================
# 第 5～7 步新增业务表
# 约定（用户「保证数据库各表关系紧密」）：每张表都显式外键到 Visitor 或能沿 FK 追到它。
# 「是否中途结束」只在 DecisionTrail.stopped 静默存库，绝不回显到前端 / 日志 / prompt。
# ===========================================================================

class SearchRun(models.Model):
    """一次「开始拆解」的完整记录；串起困惑、资料来源、意图分类与最终结果。"""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="runs", verbose_name="匿名身份")
    run_key = models.CharField("流程标识", max_length=64, db_index=True)
    query = models.CharField("用户困惑", max_length=500)
    excerpt_source = models.CharField("资料来源", max_length=16, default="")
    flow = models.CharField("流程类型", max_length=12, default="guided")  # guided / direct
    analysis = models.JSONField("意图诊断", default=dict, blank=True)
    result = models.JSONField("路径结果", default=dict, blank=True)
    evidence_links = models.JSONField("文献链接快照（无全文）", default=list, blank=True)
    model_calls = models.PositiveIntegerField("本次模型调用次数", default=0)
    stopped = models.BooleanField("是否中途结束（只存不显）", default=False)
    created_at = models.DateTimeField("开始时间", auto_now_add=True)
    completed_at = models.DateTimeField("完成时间", null=True, blank=True)

    class Meta:
        db_table = "fyp_search_run"
        verbose_name = "拆解记录"
        verbose_name_plural = "拆解记录"
        indexes = [models.Index(fields=["visitor", "created_at"])]

    def __str__(self):
        return "Run#%s %s (%s)" % (self.pk, self.query[:20], self.excerpt_source)


class DecisionTrail(models.Model):
    """泡泡点选轨迹（广场详情页要用）；不做任何质量评分。"""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="trails", verbose_name="匿名身份")
    run = models.ForeignKey(
        SearchRun, on_delete=models.CASCADE, related_name="trails", verbose_name="拆解记录")
    depth = models.PositiveIntegerField("第几环")
    question = models.CharField("问题原文", max_length=200)
    label = models.CharField("所选选项", max_length=120)
    is_custom = models.BooleanField("是否自定义", default=False)
    # 内部决策轨迹只存哈希、不存自定义原文（隐私）；公开卡片的 trail_snapshot
    # 按产品口径另存原文供广场详情展示，见 services.publish_to_plaza。
    custom_hash = models.CharField("自定义文本哈希", max_length=32, blank=True, default="")
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_decision_trail"
        verbose_name = "决策轨迹"
        verbose_name_plural = "决策轨迹"
        indexes = [models.Index(fields=["run", "depth"])]

    def __str__(self):
        return "Run#%s 第%s环 %s" % (self.run_id, self.depth, self.label[:16])


class DailyTryThis(models.Model):
    """「先试着」示例困惑：**人工维护的内容池，只读，不再自动刷新**。

    2026-12-01 起按用户要求改为：用户在 admin/数据库里定期更新 `items`，
    前端 `/api/try-this` 只读取**日期最新的一批**，不再调用知乎热榜或 DeepSeek，
    不再按天自动生成新行、不扣任何额度。

    usage_date 的语义已从「按日缓存的当天唯一键」改为「这批内容的日期标记」：
      - 非空、由服务端 default 按 Asia/Shanghai 当天自动填（admin 中只读）；
      - **不再 unique**：同一天可以新增多个批次，方便人工反复调整；
      - 读取时按 (usage_date, id) 倒序取第一条，因此不要求「今天必须有行」，
        用户隔几天更新一次也能一直生效。
    source / from_cache 是旧自动刷新链路留下的历史字段，本版已停用。
    """

    usage_date = models.DateField("内容日期（批次标记）", db_index=True,
                                  default=timezone.localdate)
    items = models.JSONField("困惑短句（最多 6 条生效）", default=list)
    source = models.CharField("来源（历史字段，已停用）", max_length=16, default="manual")
    from_cache = models.BooleanField("是否来自昨日缓存（历史字段，已停用）", default=False)
    created_at = models.DateTimeField("生成时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_daily_try_this"
        verbose_name = "每日缓存"
        verbose_name_plural = "每日缓存"

    def __str__(self):
        return "%s (%s, %d 条)" % (self.usage_date, self.source, len(self.items or []))


class SensitiveWord(models.Model):
    """敏感词库（DB 可维护，后台增删改即时生效；命中审计只存类别与哈希）。"""

    CATEGORY_CHOICES = [
        ("politic", "政治敏感"), ("porn", "色情低俗"), ("violence", "暴力"),
        ("abuse", "辱骂攻击"), ("fraud", "诈骗广告"), ("other", "其他"),
    ]
    word = models.CharField("词", max_length=64, unique=True)
    category = models.CharField("类别", max_length=16, choices=CATEGORY_CHOICES, default="other")
    enabled = models.BooleanField("启用", default=True)
    created_at = models.DateTimeField("创建时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_sensitive_word"
        verbose_name = "敏感词"
        verbose_name_plural = "敏感词库"

    def __str__(self):
        return "%s (%s)" % (self.word, self.get_category_display())


class ModerationLog(models.Model):
    """敏感词命中审计：只存类别与哈希，不存原文。"""

    visitor = models.ForeignKey(
        Visitor, null=True, blank=True, on_delete=models.SET_NULL,
        related_name="moderation_logs", verbose_name="匿名身份")
    scene = models.CharField("场景", max_length=24)  # query/custom_bubble/plaza/try_this/username
    categories = models.JSONField("命中类别", default=list)
    hit_hash = models.CharField("命中哈希", max_length=32, blank=True, default="")
    passed = models.BooleanField("是否通过", default=False)
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_moderation_log"
        verbose_name = "敏感词审计"
        verbose_name_plural = "敏感词审计"
        indexes = [models.Index(fields=["scene", "created_at"])]

    def __str__(self):
        return "%s %s %s" % (self.scene, "通过" if self.passed else "拦截", self.created_at)


class PlazaPost(models.Model):
    """
    经历广场卡片：默认不公开，结果页用户显式勾选后才生成；可删除不能编辑（软删）。
    快照只含路径 + 泡泡轨迹 + 文献链接，绝不含摘录全文；名称统一匿名。
    """

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="plaza_posts", verbose_name="匿名身份")
    run = models.OneToOneField(
        SearchRun, on_delete=models.CASCADE, related_name="plaza_post", verbose_name="拆解记录")
    query = models.CharField("困惑原文", max_length=500)
    title = models.CharField("卡片标题", max_length=80)
    overview = models.CharField("路径总述", max_length=600, blank=True, default="")
    result_snapshot = models.JSONField("路径快照", default=dict)
    trail_snapshot = models.JSONField("泡泡轨迹快照", default=list)
    evidence_links = models.JSONField("文献链接（标题/署名/来源/原文链接）", default=list)
    is_public = models.BooleanField("已公开", default=True)
    is_deleted = models.BooleanField("已撤回（软删）", default=False)
    report_count = models.PositiveIntegerField("举报数", default=0)
    like_count = models.PositiveIntegerField("点赞数", default=0)
    created_at = models.DateTimeField("发布时间", auto_now_add=True)
    deleted_at = models.DateTimeField("撤回时间", null=True, blank=True)

    class Meta:
        db_table = "fyp_plaza_post"
        verbose_name = "经历广场卡片"
        verbose_name_plural = "经历广场"
        indexes = [models.Index(fields=["is_public", "is_deleted", "created_at"])]

    def __str__(self):
        return "Plaza#%s %s%s" % (self.pk, self.query[:20], "（已撤回）" if self.is_deleted else "")


class PlazaLike(models.Model):
    """广场点赞：一个匿名身份对一张卡片至多一条记录，再点即取消（toggle）。"""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="plaza_likes", verbose_name="匿名身份")
    post = models.ForeignKey(
        PlazaPost, on_delete=models.CASCADE, related_name="likes", verbose_name="卡片")
    created_at = models.DateTimeField("点赞时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_plaza_like"
        verbose_name = "广场点赞"
        verbose_name_plural = "广场点赞"
        constraints = [
            models.UniqueConstraint(fields=["visitor", "post"], name="uniq_visitor_post_like")
        ]

    def __str__(self):
        return "Like#%s Plaza#%s" % (self.pk, self.post_id)


class PlazaReport(models.Model):
    """举报入口（先发后审）：同一身份对同一卡片只可举报一次。"""

    visitor = models.ForeignKey(
        Visitor, on_delete=models.CASCADE, related_name="plaza_reports", verbose_name="匿名身份")
    post = models.ForeignKey(
        PlazaPost, on_delete=models.CASCADE, related_name="reports", verbose_name="卡片")
    reason = models.CharField("举报原因", max_length=120, blank=True, default="")
    status = models.CharField("处理状态", max_length=16, default="pending")
    created_at = models.DateTimeField("时间", auto_now_add=True)

    class Meta:
        db_table = "fyp_plaza_report"
        verbose_name = "广场举报"
        verbose_name_plural = "广场举报"
        constraints = [
            models.UniqueConstraint(fields=["visitor", "post"], name="uniq_visitor_post_report")
        ]

    def __str__(self):
        return "Report#%s Plaza#%s" % (self.pk, self.post_id)
