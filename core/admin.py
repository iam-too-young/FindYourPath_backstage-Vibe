"""
Django admin：让「额度可自定义 / IP 可放行 / 注册机会可修改」在后台直接点，
不用改代码、不用重启。第 3 步起这是正式的管理入口（不是临时接口）。
"""
from django.contrib import admin, messages
from django.utils.html import format_html

from .models import (
    DailyTryThis,
    DecisionTrail,
    GlobalDailyUsage,
    IpRecord,
    ModerationLog,
    PlazaPost,
    PlazaReport,
    QuotaAttemptLog,
    QuotaConfig,
    SearchRun,
    SensitiveWord,
    SessionDailyUsage,
    Visitor,
)
from .quota import reset_all


@admin.register(QuotaConfig)
class QuotaConfigAdmin(admin.ModelAdmin):
    list_display = ("global_daily_limit", "session_daily_limit", "ip_max_identities",
                    "gate_enabled", "updated_at")
    fieldsets = (
        ("额度上限（改完即时生效，无需重启）", {
            "fields": ("global_daily_limit", "session_daily_limit", "ip_max_identities"),
        }),
        ("开关", {"fields": ("gate_enabled",)}),
    )

    def has_add_permission(self, request):
        # 单例：已有配置就不允许再新增，避免多套规则
        return not QuotaConfig.objects.exists()

    def has_delete_permission(self, request, obj=None):
        return False


@admin.action(description="放行所选 IP（不受身份数上限约束）")
def whitelist_on(modeladmin, request, queryset):
    n = queryset.update(is_whitelisted=True)
    messages.success(request, "已放行 %s 个 IP" % n)


@admin.action(description="取消放行所选 IP")
def whitelist_off(modeladmin, request, queryset):
    n = queryset.update(is_whitelisted=False)
    messages.success(request, "已取消放行 %s 个 IP" % n)


@admin.action(description="重置所选 IP 的已用身份数（重新给满注册机会）")
def reset_identity_count(modeladmin, request, queryset):
    n = queryset.update(identity_count=0)
    messages.success(request, "已重置 %s 个 IP 的已用身份数" % n)


@admin.register(IpRecord)
class IpRecordAdmin(admin.ModelAdmin):
    list_display = ("ip_masked", "identity_count", "effective_limit", "is_whitelisted",
                    "custom_max_identities", "note", "created_at")
    list_filter = ("is_whitelisted",)
    search_fields = ("ip_masked", "note", "ip_hash")
    readonly_fields = ("ip_hash", "ip_masked", "created_at", "updated_at")
    list_editable = ("custom_max_identities", "is_whitelisted", "note")
    actions = (whitelist_on, whitelist_off, reset_identity_count)
    fieldsets = (
        ("标识（只读，脱敏）", {"fields": ("ip_hash", "ip_masked")}),
        ("可控项", {"fields": ("is_whitelisted", "custom_max_identities", "identity_count", "note")}),
        ("时间", {"fields": ("created_at", "updated_at")}),
    )
    help_text = "放行=不受上限约束；单独上限留空则跟随全局配置；identity_count 可手动改小以重新给机会。"


@admin.register(Visitor)
class VisitorAdmin(admin.ModelAdmin):
    list_display = ("id", "session_key_short", "ip_record", "registered", "is_active",
                    "created_at", "last_seen_at")
    list_filter = ("is_active",)
    readonly_fields = ("session_key", "created_at", "last_seen_at")
    search_fields = ("session_key", "zhihu_user_id")

    @admin.display(description="会话标识")
    def session_key_short(self, obj):
        return obj.session_key[:12] + "…"

    @admin.display(description="已注册", boolean=True)
    def registered(self, obj):
        return bool(obj.user_id)


@admin.action(description="一键重置今日额度（清空当日计数与流水、重置所有 IP 已用身份数）")
def reset_today(modeladmin, request, queryset):
    result = reset_all()
    messages.success(request, "已重置 %s：全局 %s 行 / 个人 %s 行 / 流水 %s 条 / IP %s 条" % (
        result["date"], result["globalRows"], result["sessionRows"],
        result["logsDeleted"], result["ipRecordsReset"]))


@admin.register(GlobalDailyUsage)
class GlobalDailyUsageAdmin(admin.ModelAdmin):
    list_display = ("usage_date", "used", "updated_at")
    readonly_fields = ("usage_date", "updated_at")
    actions = (reset_today,)


@admin.register(SessionDailyUsage)
class SessionDailyUsageAdmin(admin.ModelAdmin):
    list_display = ("visitor", "usage_date", "used", "updated_at")
    list_filter = ("usage_date",)


@admin.register(QuotaAttemptLog)
class QuotaAttemptLogAdmin(admin.ModelAdmin):
    list_display = ("created_at", "usage_date", "result", "visitor", "ip_record")
    list_filter = ("result", "usage_date")
    readonly_fields = ("visitor", "ip_record", "usage_date", "result", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# ---------------------------------------------------------------------------
# 第 5～7 步新表
# ---------------------------------------------------------------------------
@admin.register(SearchRun)
class SearchRunAdmin(admin.ModelAdmin):
    list_display = ("id", "query_short", "excerpt_source", "flow", "model_calls",
                    "stopped", "visitor", "created_at")
    list_filter = ("flow", "excerpt_source", "stopped")
    search_fields = ("query", "run_key")
    readonly_fields = ("run_key", "created_at", "completed_at")

    @admin.display(description="困惑")
    def query_short(self, obj):
        return obj.query[:30]


@admin.register(DecisionTrail)
class DecisionTrailAdmin(admin.ModelAdmin):
    list_display = ("id", "run", "depth", "question", "label", "is_custom", "created_at")
    list_filter = ("is_custom",)


@admin.register(DailyTryThis)
class DailyTryThisAdmin(admin.ModelAdmin):
    list_display = ("usage_date", "items_preview", "item_count", "created_at")
    readonly_fields = ("usage_date", "created_at")
    help_text = ("【人工维护】前台「先试着」示例困惑直接读本表：取「内容日期」最新的一批，"
                 "最多取前 6 条。改已有行的「困惑短句」即可生效；新增一行时日期自动填今天，"
                 "会覆盖旧批次。系统不再自动刷新、不调用知乎/模型、不扣额度。"
                 "「来源」「是否来自昨日缓存」是停用的历史字段，无需填写。")

    @admin.display(description="困惑短句")
    def items_preview(self, obj):
        return " / ".join(str(x)[:20] for x in (obj.items or [])[:3])

    @admin.display(description="条数")
    def item_count(self, obj):
        return len(obj.items or [])


@admin.register(SensitiveWord)
class SensitiveWordAdmin(admin.ModelAdmin):
    list_display = ("word", "category", "enabled", "created_at")
    list_editable = ("category", "enabled")
    list_filter = ("category", "enabled")
    search_fields = ("word",)


@admin.register(ModerationLog)
class ModerationLogAdmin(admin.ModelAdmin):
    list_display = ("id", "scene", "passed", "categories", "created_at")
    list_filter = ("scene", "passed")
    readonly_fields = ("visitor", "scene", "categories", "hit_hash", "passed", "created_at")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(PlazaPost)
class PlazaPostAdmin(admin.ModelAdmin):
    list_display = ("id", "query_short", "author_static", "is_public", "is_deleted",
                    "like_count", "report_count", "created_at")
    list_filter = ("is_public", "is_deleted")
    search_fields = ("query", "title")
    readonly_fields = ("like_count", "created_at", "deleted_at", "result_snapshot",
                       "trail_snapshot", "evidence_links")

    @admin.display(description="困惑")
    def query_short(self, obj):
        return obj.query[:30]

    @admin.display(description="发布者")
    def author_static(self, obj):
        return "匿名"


@admin.register(PlazaReport)
class PlazaReportAdmin(admin.ModelAdmin):
    list_display = ("id", "post", "visitor", "status", "created_at")
    list_editable = ("status",)
    list_filter = ("status",)
