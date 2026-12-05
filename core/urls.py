"""接口路由。

正式接口：健康检查 / 匿名会话 / 额度快照 / 轻量注册 / 登录退出 / prompt 查看；
业务接口：真人经历 / 模型要点 / 意图诊断 / 泡泡树 / 路径；
「先试着」与经历广场接口见下方分组。

历史说明：第 3 步曾有 /api/_test/* 临时验证接口，按用户点名的防后门硬约束，
在第 4 步接入真实业务接口时已整体删除（7 项清单见 HANDOVER.md 第 10.1 节）。
"""
from django.urls import path

from . import views

urlpatterns = [
    # ---------- 基础 ----------
    path("api/status", views.status, name="api-status"),
    path("api/session", views.session, name="api-session"),
    path("api/quota", views.quota_view, name="api-quota"),
    path("api/register", views.register, name="api-register"),
    path("api/account", views.account_view, name="api-account"),
    path("api/login", views.login_view, name="api-login"),
    path("api/logout", views.logout_view, name="api-logout"),
    path("api/prompts", views.prompts_view, name="api-prompts"),

    # ---------- 业务主流程（Node Demo v3.4 的 5 个业务接口）----------
    path("api/excerpts", views.excerpts, name="api-excerpts"),
    path("api/model-excerpts", views.model_excerpts, name="api-model-excerpts"),
    path("api/analyze", views.analyze, name="api-analyze"),
    path("api/branch", views.branch, name="api-branch"),
    path("api/path", views.path_result, name="api-path"),

    # ---------- 第 5 步：「先试着」示例困惑（纯读库，人工维护） ----------
    path("api/try-this", views.try_this, name="api-try-this"),

    # ---------- 第 6 步：经历广场（未登录可读，发布/删除需会话）----------
    path("api/plaza", views.plaza_list, name="api-plaza-list"),
    path("api/plaza/mine", views.plaza_mine, name="api-plaza-mine"),
    path("api/plaza/detail", views.plaza_detail, name="api-plaza-detail"),
    path("api/plaza/publish", views.plaza_publish, name="api-plaza-publish"),
    path("api/plaza/delete", views.plaza_delete, name="api-plaza-delete"),
    path("api/plaza/report", views.plaza_report, name="api-plaza-report"),
    path("api/plaza/like", views.plaza_like, name="api-plaza-like"),
]

# 预置资料库已按用户要求整体移除：无 /api/seed、无 /data/seed.json；
# /api/excerpts 无条件真实调用知乎开放平台 zhihu_search，与 DEV_MODE 无关。
