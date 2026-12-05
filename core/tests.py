"""
自动化测试。运行方式（Django 会创建并自动销毁隔离的临时测试库，不碰开发库）：
    python manage.py test core -v 2

覆盖：额度判定顺序与文案、跨天恢复、并发不超卖、IP 注册上限/放行/单独上限/重置、
      轻量注册不重置额度、表关系紧密；第 4 步起另覆盖业务接口契约、闸门挂载、
      广场点赞 / 排序与软删、敏感词拦截、先试着按日缓存。
"""
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

from django.core.cache import cache
from django.test import Client, TestCase, TransactionTestCase, override_settings

from . import identity, quota
from .models import (
    GlobalDailyUsage, IpRecord, PlazaPost, QuotaAttemptLog, QuotaConfig,
    SearchRun, SensitiveWord, SessionDailyUsage, Visitor,
)

HOST = {"HTTP_HOST": "localhost"}   # 测试客户端默认 testserver 会被 ALLOWED_HOSTS 拦


@override_settings(MODERATION_PROVIDER="local", DEV_MODE=True, DEBUG=True)
class Base(TestCase):
    def setUp(self):
        cfg = QuotaConfig.get_solo()
        cfg.global_daily_limit = 10
        cfg.session_daily_limit = 2
        cfg.ip_max_identities = 5
        cfg.gate_enabled = True
        cfg.save()
        self.cfg = cfg
        self.visitor, denial = identity.create_visitor("203.0.113.10", bypass_loopback=False)
        assert denial is None

    def make_client(self):
        return Client(**HOST)

    def _client_with_session(self):
        c = self.make_client()
        c.get("/api/session")
        return c


class StatusTests(Base):
    def test_status_reports_stage4_and_no_test_api(self):
        r = self.make_client().get("/api/status")
        self.assertEqual(r.status_code, 200)
        b = r.json()
        self.assertEqual(b["stage"], 4)
        self.assertTrue(b["database"]["connected"])
        self.assertTrue(b["quotaGateEnabled"])
        self.assertNotIn("testApiEnabled", b)
        self.assertEqual(b["limits"]["ipMaxIdentities"], 5)

    def test_status_publishes_custom_guard_words(self):
        """v0.9.8：/api/status 下发 DB+文件词库，供自定义泡泡提交那一刻本地预检。

        只读、零费用、不调用任何审核 Provider；enabled=False 的词不下发，
        重复词去重，且不回显任何密钥 / 命中原文。
        """
        SensitiveWord.objects.create(word="内部测试违禁词", category="other", enabled=True)
        SensitiveWord.objects.create(word="已禁用词abc", category="other", enabled=False)
        r = self.make_client().get("/api/status")
        self.assertEqual(r.status_code, 200)
        b = r.json()
        self.assertEqual(b["version"], "0.9.8")
        words = b.get("customGuardWords")
        self.assertIsInstance(words, list)
        low = [str(w).lower() for w in words]
        self.assertIn("内部测试违禁词", low)                 # DB 启用词
        self.assertIn("__test_blocked_word__", low)          # 文件词库兜底
        self.assertIn("加我微信", low)                        # 文件词库广告导流词
        self.assertNotIn("已禁用词abc", low)                  # 禁用词不下发
        self.assertEqual(low.count("__test_blocked_word__"), 1)   # 合并去重
        from . import services as _services
        self.assertEqual(b["customTextMax"], _services.CUSTOM_TEXT_MAX)
        self.assertNotIn("accessKeySecret", json.dumps(b))

    def test_client_words_does_not_call_provider(self):
        """词表下发绝不能触发阿里云/模型调用（防额度盗刷）。"""
        from unittest.mock import patch
        from . import moderation
        with patch("core.moderation.get_moderation_provider") as gp:
            words = moderation.client_words()
            gp.assert_not_called()
        self.assertIsInstance(words, list)
        self.assertIn("__test_blocked_word__", words)

    def test_no_test_backdoor_routes(self):
        """防后门核心断言：任何 /api/_test/* 路由都不存在，且全局无 TEST_API 配置。"""
        from django.urls import Resolver404, resolve
        for p in ("/api/_test/state", "/api/_test/consume", "/api/_test/reset"):
            with self.assertRaises(Resolver404):
                resolve(p)
            self.assertEqual(self.make_client().get(p).status_code, 404)

    def test_no_preset_seed_routes(self):
        """预置资料库已删除：/api/seed 与 /data/seed.json 必须 404。"""
        for p in ("/api/seed", "/data/seed.json"):
            self.assertEqual(self.make_client().get(p).status_code, 404)

    def test_no_zhihu_mock_provider(self):
        """知乎只有真实 HTTP Provider，工厂与状态标识里都没有 Mock 分支。"""
        from . import providers
        from .providers import zhihu as zhihu_mod
        self.assertFalse(hasattr(zhihu_mod, "MockZhihuProvider"))
        self.assertEqual(providers.provider_status()["zhihu"], "http")
        self.assertIsInstance(providers.get_zhihu_provider(), zhihu_mod.HttpZhihuProvider)


class QuotaGateTests(Base):
    def test_session_order_per_session_then_global_priority(self):
        self.cfg.global_daily_limit = 3
        self.cfg.session_daily_limit = 2
        self.cfg.save()
        b, _ = identity.create_visitor("203.0.113.11", bypass_loopback=False)

        self.assertTrue(quota.consume(self.visitor).allowed)
        self.assertTrue(quota.consume(self.visitor).allowed)
        third = quota.consume(self.visitor)
        self.assertFalse(third.allowed)
        self.assertEqual(third.code, "QUOTA_SESSION_EXHAUSTED")
        self.assertEqual(third.message, "额度不足")

        self.assertTrue(quota.consume(b).allowed)          # global used -> 3
        fourth = quota.consume(b)                          # b 自己还剩 1 次
        self.assertFalse(fourth.allowed)
        self.assertEqual(fourth.code, "QUOTA_GLOBAL_EXHAUSTED")
        self.assertEqual(fourth.message, "总额度不足")

        g = GlobalDailyUsage.objects.get(usage_date=quota.today())
        self.assertEqual(g.used, 3)

    def test_cross_day_recovery_without_cron(self):
        quota.consume(self.visitor)
        yesterday = quota.today() - timedelta(days=1)
        GlobalDailyUsage.objects.all().update(usage_date=yesterday)
        SessionDailyUsage.objects.all().update(usage_date=yesterday)
        s = quota.snapshot(self.visitor)
        self.assertEqual(s["global"]["remaining"], self.cfg.global_daily_limit)
        self.assertEqual(s["session"]["remaining"], self.cfg.session_daily_limit)

    def test_config_change_takes_effect_immediately(self):
        self.cfg.global_daily_limit = 1
        self.cfg.save()
        self.assertTrue(quota.consume(self.visitor).allowed)
        self.assertEqual(quota.consume(self.visitor).code, "QUOTA_GLOBAL_EXHAUSTED")

    def test_reset_clears_today(self):
        quota.consume(self.visitor)
        result = quota.reset_all()
        self.assertEqual(result["globalRows"], 1)
        self.assertEqual(quota.snapshot(self.visitor)["global"]["remaining"],
                         self.cfg.global_daily_limit)


class IpLimitTests(Base):
    IP = "198.51.100.23"

    def _record(self):
        return IpRecord.objects.get(ip_hash=identity.ip_hash(self.IP))

    def test_sixth_identity_denied(self):
        seq = [identity.create_visitor(self.IP, bypass_loopback=False)[0] is not None
               for _ in range(6)]
        self.assertEqual(seq, [True] * 5 + [False])
        self.assertEqual(self._record().identity_count, 5)
        self.assertEqual(self._record().visitors.count(), 5)

    def test_whitelist_allows_more(self):
        for _ in range(5):
            identity.create_visitor(self.IP, bypass_loopback=False)
        rec = self._record()
        rec.is_whitelisted = True
        rec.save()
        v, denial = identity.create_visitor(self.IP, bypass_loopback=False)
        self.assertIsNone(denial)
        self.assertIsNotNone(v)

    def test_custom_limit_and_reset(self):
        for _ in range(5):
            identity.create_visitor(self.IP, bypass_loopback=False)
        rec = self._record()
        rec.custom_max_identities = 2
        rec.save()
        self.assertIsNotNone(identity.create_visitor(self.IP, bypass_loopback=False)[1])
        rec.identity_count = 0
        rec.save()
        self.assertIsNone(identity.create_visitor(self.IP, bypass_loopback=False)[1])

    def test_ip_hash_is_masked_not_plaintext(self):
        identity.create_visitor(self.IP, bypass_loopback=False)
        rec = self._record()
        self.assertNotEqual(rec.ip_hash, self.IP)
        self.assertNotIn(self.IP, rec.ip_masked)
        self.assertEqual(len(rec.ip_hash), 64)


class RegistrationTests(Base):
    def test_register_binds_user_without_resetting_quota(self):
        quota.consume(self.visitor)   # 已用 1 次
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        r = c.post("/api/register",
                   data=json.dumps({"username": "demo_user", "password": "abcd12345"}),
                   content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.visitor.refresh_from_db()
        self.assertIsNotNone(self.visitor.user_id)
        row = SessionDailyUsage.objects.get(visitor=self.visitor, usage_date=quota.today())
        self.assertEqual(row.used, 1)                 # 没清零
        self.assertTrue(quota.consume(self.visitor).allowed)   # 还剩 1 次
        self.assertEqual(quota.consume(self.visitor).code,
                         "QUOTA_SESSION_EXHAUSTED")  # 没重复领 2 次

    def test_session_cookie_reused_not_recreated(self):
        c = self.make_client()
        before = Visitor.objects.count()   # setUp 已建 1 个，这里只关心增量
        r1 = c.get("/api/session")
        self.assertTrue(r1.json()["created"])
        key1 = r1.json()["visitor"]["id"]
        r2 = c.get("/api/session")
        self.assertFalse(r2.json()["created"])
        self.assertEqual(r2.json()["visitor"]["id"], key1)
        self.assertEqual(Visitor.objects.count(), before + 1)   # 只多了这 1 个


class AccountLoginTests(Base):
    """跨浏览器登录：多个 sessionid 映射回同一个账号 Visitor，匿名数据不合并。"""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)

    def _register(self, c, username="account_user", password="abcd12345"):
        r = c.post("/api/register",
                   data=json.dumps({"username": username, "password": password}),
                   content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def _visitor_of(self, c):
        return Visitor.objects.get(session_key=c.cookies[identity.VISITOR_COOKIE].value)

    def _make_post(self, visitor, key, title):
        run = SearchRun.objects.create(visitor=visitor, run_key=key,
                                       query=title, excerpt_source="zhihu")
        return PlazaPost.objects.create(visitor=visitor, run=run, query=title,
                                        title=title, overview="路径", result_snapshot={"steps": []})

    def test_register_establishes_django_login_session(self):
        c = self._client_with_session()
        original = self._visitor_of(c)
        d = self._register(c)
        self.assertIn("sessionid", c.cookies)
        a = c.get("/api/account").json()
        self.assertTrue(a["authenticated"])
        self.assertEqual(a["username"], d["username"])
        self.assertEqual(a["visitor"]["id"], original.pk)

    def test_other_browser_login_restores_visitor_posts_and_quota(self):
        c1 = self._client_with_session()
        original = self._visitor_of(c1)
        self._register(c1, "cross_browser", "abcd12345")
        old_post = self._make_post(original, "account-old-run", "旧浏览器发布")
        quota.consume(original)

        # 浏览器 2：先以匿名身份产生一张卡片（登录后不应合并进账号）
        c2 = self._client_with_session()
        anonymous = self._visitor_of(c2)
        anonymous_post = self._make_post(anonymous, "account-anon-run", "登录前匿名发布")

        r = c2.post("/api/login",
                    data=json.dumps({"username": "cross_browser", "password": "abcd12345"}),
                    content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["visitor"]["id"], original.pk)

        a = c2.get("/api/account").json()
        self.assertTrue(a["authenticated"])
        self.assertEqual(a["visitor"]["id"], original.pk)
        self.assertEqual(a["quota"]["session"]["used"], 1)  # 额度也按同一身份共享

        mine = c2.get("/api/plaza/mine").json()
        ids = [p["id"] for p in mine["posts"]]
        self.assertIn(old_post.pk, ids)
        self.assertNotIn(anonymous_post.pk, ids)

        # 账号身份可撤回旧发布；登录前的匿名发布不属于账号
        ok = c2.post("/api/plaza/delete", data=json.dumps({"id": old_post.pk}),
                     content_type="application/json")
        self.assertEqual(ok.status_code, 200, ok.content)
        forbidden = c2.post("/api/plaza/delete",
                            data=json.dumps({"id": anonymous_post.pk}),
                            content_type="application/json")
        self.assertEqual(forbidden.status_code, 403)

        # 即使浏览器里残留了匿名 fyp_sid，已登录账号仍优先
        c2.cookies[identity.VISITOR_COOKIE] = anonymous.session_key
        q = c2.get("/api/quota").json()
        self.assertEqual(q["visitor"]["id"], original.pk)

    def test_logout_switches_back_to_a_new_anonymous_identity(self):
        c = self._client_with_session()
        original = self._visitor_of(c)
        self._register(c, "logout_user", "abcd12345")
        r = c.post("/api/logout")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertFalse(c.get("/api/account").json()["authenticated"])
        s = c.get("/api/session").json()
        self.assertTrue(s["created"])
        self.assertNotEqual(s["visitor"]["id"], original.pk)

    def test_login_failure_is_throttled_and_does_not_create_session(self):
        c = self._client_with_session()
        for _ in range(5):
            r = c.post("/api/login",
                       data=json.dumps({"username": "nobody", "password": "wrongpass"}),
                       content_type="application/json")
            self.assertEqual(r.status_code, 401)
        r = c.post("/api/login",
                   data=json.dumps({"username": "nobody", "password": "wrongpass"}),
                   content_type="application/json")
        self.assertEqual(r.status_code, 429)
        self.assertEqual(r.json()["code"], "LOGIN_TOO_MANY_ATTEMPTS")
        self.assertFalse(c.get("/api/account").json()["authenticated"])


class RelationTests(Base):
    def test_every_row_chains_back_to_ip_record(self):
        quota.consume(self.visitor)
        self.assertEqual(Visitor.objects.filter(ip_record__isnull=True).count(), 0)
        self.assertEqual(SessionDailyUsage.objects.filter(visitor__isnull=True).count(), 0)
        self.assertEqual(QuotaAttemptLog.objects.filter(ip_record__isnull=True).count(), 0)
        log = QuotaAttemptLog.objects.first()
        self.assertEqual(log.visitor.ip_record_id, log.ip_record_id)
        self.assertEqual(log.visitor.ip_record.visitors.count(), 1)



class ConcurrentTests(TransactionTestCase):
    """MySQL 行锁防超卖：N 个线程同时扣，放行次数必须恰好等于全局上限。"""

    def test_no_oversell_under_concurrency(self):
        cfg = QuotaConfig.get_solo()
        cfg.global_daily_limit = 2
        cfg.session_daily_limit = 100   # 让全局成为唯一瓶颈
        cfg.gate_enabled = True
        cfg.save()
        visitor, _ = identity.create_visitor("203.0.113.99", bypass_loopback=False)

        def one(_):
            from django.db import connection
            try:
                return quota.consume(visitor).allowed
            finally:
                connection.close()

        with ThreadPoolExecutor(max_workers=8) as pool:
            results = list(pool.map(one, range(8)))
        self.assertEqual(sum(results), 2)
        self.assertEqual(
            GlobalDailyUsage.objects.get(usage_date=quota.today()).used, 2)


# ===========================================================================
# 第 4～7 步：业务接口契约 / 闸门挂载 / 广场 / 敏感词（provider 全部打桩，不花钱、不扣真实额度）
# ===========================================================================
from unittest.mock import patch

from . import logic as _logic


class BusinessContractTests(Base):
    """业务接口的行为契约；DeepSeek 调用被替换为本地假返回，零费用。"""

    def test_excerpts_fresh_per_query_and_quota_gate(self):
        """真实知乎检索按当前 query 现取（source=zhihu），换困惑换资料；闸门仍挂此处。"""
        c = self._client_with_session()

        class FakeZhihu:
            def search_excerpts(self, query, limit=8):
                tag = "微积分" if "微积分" in query else "转行"
                return [{
                    "id": 1, "title": tag + "真人回答", "author": "知乎答主",
                    "voteUp": 5, "summary": tag + "真人摘要",
                    "url": "https://www.zhihu.com/answer/1",
                    "editTime": 0, "badgeText": "", "authorityLevel": "2",
                    "source": "zhihu",
                }]

        with patch("core.services.get_zhihu_provider", return_value=FakeZhihu()):
            titles = []
            for i, q in enumerate(["零基础学微积分还来得及吗？", "该不该转行？"]):
                r = c.post("/api/excerpts", data=json.dumps(
                    {"query": q, "count": 8, "runId": "q%d" % i}),
                    content_type="application/json")
                self.assertEqual(r.status_code, 200, r.content)
                b = r.json()
                self.assertEqual(b["source"], "zhihu")
                self.assertGreaterEqual(len(b["excerpts"]), 1)
                self.assertEqual(b["excerpts"][0]["source"], "zhihu")
                self.assertTrue(b["excerpts"][0]["url"].startswith("https://"))
                self.assertTrue(b["quota"]["allowed"])
                # runKey 由服务端生成，绝不能复用前端自增 runId（跨设备会撞号）
                self.assertNotEqual(b["runKey"], "q%d" % i)
                self.assertTrue(SearchRun.objects.filter(
                    run_key=b["runKey"], visitor__session_key=c.cookies[identity.VISITOR_COOKIE].value
                ).exists())
                titles.append(b["excerpts"][0]["title"])
            self.assertNotEqual(titles[0], titles[1])  # 换困惑答案必须变
        third = c.post("/api/excerpts", data=json.dumps(
            {"query": "再来一次", "runId": "q3"}), content_type="application/json")
        self.assertEqual(third.status_code, 429)
        self.assertEqual(third.json()["code"], "QUOTA_SESSION_EXHAUSTED")

    def test_sanitize_tree_is_4_to_6_depth_and_3_bubbles(self):
        axes = [
            {"axis": "起点", "question": "起点？", "optionHints": ["A", "B", "C", "D"]},
            {"axis": "时间", "question": "时间？", "optionHints": ["E", "F", "G", "H"]},
            {"axis": "信息", "question": "信息？", "optionHints": ["I", "J", "K", "L"]},
            {"axis": "代价", "question": "代价？", "optionHints": ["M", "N", "O", "P"]},
        ]
        tree = _logic.build_tree_from_axes(axes, {"id": "feasibility"})
        depth, node = 0, tree["tree"]
        while node:
            depth += 1
            self.assertEqual(len(node["options"]), 3)
            kinds = [o["kind"] for o in node["options"]]
            self.assertEqual(kinds.count("custom"), 1)
            node = node["options"][0]["next"]
        self.assertGreaterEqual(depth, 4)
        self.assertLessEqual(depth, 6)

    def test_sanitize_result_forces_v34_rules(self):
        out = _logic.sanitize_result({
            "title": "测试", "overview": "总述",
            "steps": [{"label": "一步", "detail": "细节", "evidenceIds": [1, 999]}],
            "conclusion": {"label": "结论", "detail": "判断", "evidenceIds": [2]},
            "truncated": True, "note": "你在 q1 后终止",
            "care": {"acknowledge": {"title": "承认", "text": "代价", "evidenceIds": [1]},
                     "release": {"title": "松绑", "text": "焦虑", "evidenceIds": []},
                     "action": {"title": "小事", "text": "行动", "evidenceIds": []}},
        }, valid_ids={1, 2})
        self.assertFalse(out["truncated"])
        self.assertEqual(out["note"], "")
        self.assertEqual(out["steps"][0]["evidenceIds"], [1])

    def test_direct_rule_for_probability_query(self):
        analysis = {"needBubbles": True, "focusAreas": [], "analysis": ""}
        hit = _logic.apply_direct_rule("我有多大概率获奖？", analysis)
        self.assertTrue(hit)
        self.assertFalse(analysis["needBubbles"])
        self.assertEqual(analysis["intentCategory"]["id"], "outcome_evaluation")
        self.assertEqual(len(analysis["focusAreas"]), 4)

    def test_analyze_branch_path_with_mocked_llm(self):
        c = self._client_with_session()
        excerpts = [{"id": 1, "title": "摘录", "author": "甲", "voteUp": 3,
                     "summary": "内容", "url": "", "source": "zhihu"}]
        analyze_out = {
            "intentCategory": {"id": "feasibility", "label": "可行", "description": "d"},
            "clarifyAxes": [
                {"axis": "起点", "question": "起点？", "optionHints": ["A", "B", "C"]},
                {"axis": "时间", "question": "时间？", "optionHints": ["D", "E", "F"]},
                {"axis": "信息", "question": "信息？", "optionHints": ["G", "H", "I"]},
                {"axis": "代价", "question": "代价？", "optionHints": ["J", "K", "L"]},
            ],
            "needBubbles": True, "bubbleHint": "具体处境", "analysis": "分析",
        }
        branch_out = {"root": {
            "id": "q0", "question": "起点？", "rationale": "分水岭",
            "options": [
                {"id": "o0", "label": "A", "kind": "preset", "evidenceIds": [1], "next": None},
                {"id": "o1", "label": "B", "kind": "preset", "evidenceIds": [1], "next": None},
                {"id": "o2", "label": "＋自定义", "kind": "custom", "evidenceIds": [], "next": None},
            ],
        }}
        path_out = {
            "title": "路径", "overview": "总述",
            "steps": [{"label": "一步", "detail": "细节", "evidenceIds": [1]}],
            "conclusion": {"label": "结论", "detail": "判断", "evidenceIds": [1]},
            "care": {"acknowledge": {"title": "承认", "text": "代价", "evidenceIds": [1]},
                     "release": {"title": "松绑", "text": "焦虑", "evidenceIds": []},
                     "action": {"title": "小事", "text": "行动", "evidenceIds": []}},
        }
        # 烧钱接口现在强制服务端 runKey（只能由已扣额度的 /api/excerpts 发放）
        key = c.cookies[identity.VISITOR_COOKIE].value
        v = Visitor.objects.get(session_key=key)
        run = SearchRun.objects.create(
            visitor=v, run_key="gate-run-key", query="零基础起步", excerpt_source="zhihu")
        run_key = run.run_key

        outputs = iter([analyze_out, branch_out, path_out])
        def fake_llm(system, user, *, max_tokens, label, run=None):
            return next(outputs), {"label": label, "model": "fake", "elapsedMs": 1,
                                   "systemChars": 0, "userChars": 0, "responseChars": 0,
                                   "usage": None, "requestPreview": "", "responsePreview": ""}
        with patch("core.services.llm_call", side_effect=fake_llm):
            r1 = c.post("/api/analyze", data=json.dumps(
                {"query": "零基础起步", "excerpts": excerpts,
                 "runId": "biz1", "runKey": run_key}),
                content_type="application/json")
            self.assertEqual(r1.status_code, 200, r1.content)
            analysis = r1.json()["analysis"]
            self.assertIsNone(analysis["tree"])
            r2 = c.post("/api/branch", data=json.dumps(
                {"query": "零基础起步", "excerpts": excerpts,
                 "intent": analysis, "runId": "biz1", "runKey": run_key}),
                content_type="application/json")
            self.assertEqual(r2.status_code, 200, r2.content)
            tree = r2.json()["tree"]
            self.assertEqual(len(tree["options"]), 3)
            r3 = c.post("/api/path", data=json.dumps({
                "query": "零基础起步", "excerpts": excerpts, "intent": analysis,
                "answers": {"answered": [
                    {"questionId": "起点？", "label": "A", "isCustom": False,
                     "customText": "", "depth": 1}], "unanswered": [], "stoppedAt": None},
                "runId": "biz1", "runKey": run_key}), content_type="application/json")
            self.assertEqual(r3.status_code, 200, r3.content)
            result = r3.json()["result"]
            self.assertFalse(result["truncated"])
            self.assertEqual(result["note"], "")
            self.assertEqual(len(result["care"]), 3)

    def test_model_endpoints_require_server_run_key(self):
        """资金安全核心回归：四个烧钱接口无 runKey / 伪造 runKey 一律 403，零模型调用。"""
        c = self._client_with_session()
        endpoints = [
            ("/api/analyze", {"query": "x", "excerpts": []}),
            ("/api/branch", {"query": "x", "excerpts": [], "intent": {}}),
            ("/api/path", {"query": "x", "excerpts": [], "intent": {}}),
            ("/api/model-excerpts", {"query": "x", "count": 3}),
        ]
        call_counter = {"n": 0}
        def fake_llm(system, user, *, max_tokens, label, run=None):
            call_counter["n"] += 1
            raise AssertionError("不该到达模型调用")

        with patch("core.services.llm_call", side_effect=fake_llm):
            for url, payload in endpoints:
                # 1) 完全不带 runKey
                r = c.post(url, data=json.dumps(payload), content_type="application/json")
                self.assertEqual(r.status_code, 403, (url, r.content))
                self.assertEqual(r.json()["code"], "NO_RUN")
                # 2) 伪造一个不存在的 runKey
                r = c.post(url, data=json.dumps(
                    {**payload, "runKey": "forged-key"}), content_type="application/json")
                self.assertEqual(r.status_code, 403, (url, r.content))
        self.assertEqual(call_counter["n"], 0)  # 一次模型都没调

    def test_run_key_from_other_visitor_is_rejected(self):
        """跨身份 runKey 不可借用：别人的流程不能拿来刷自己的模型调用。"""
        c = self._client_with_session()
        other, _ = identity.create_visitor("203.0.113.99", bypass_loopback=False)
        SearchRun.objects.create(visitor=other, run_key="other-run", query="x")
        r = c.post("/api/analyze", data=json.dumps(
            {"query": "x", "excerpts": [], "runKey": "other-run"}),
            content_type="application/json")
        self.assertEqual(r.status_code, 403)
        self.assertEqual(r.json()["code"], "NO_RUN")

    def test_record_model_call_rejects_missing_run(self):
        """服务层防御：run 缺失必须抛错，绝不能像旧实现那样静默 return 绕过预算。"""
        from .providers.base import ProviderError
        from .services import record_model_call
        with self.assertRaises(ProviderError) as ctx:
            record_model_call(None)
        self.assertEqual(ctx.exception.code, "RUN_REQUIRED")


class PlazaTests(Base):
    def _publish(self, c, key, query):
        SearchRun.objects.create(visitor=self.visitor, run_key=key, query=query,
                                 excerpt_source="zhihu", flow="guided",
                                 result={"title": query, "steps": []})
        payload = {"runId": key, "excerpts": [
            {"id": 1, "title": "T", "author": "A", "source": "zhihu", "url": "https://x"}],
            "trail": [{"depth": 1, "question": "起点？", "label": "A", "isCustom": False}]}
        r = c.post("/api/plaza/publish", data=json.dumps(payload), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return r.json()

    def test_custom_text_kept_in_plaza_trail(self):
        """回归：泡泡「＋自定义」填写的原文要随卡片公开，详情不能只显示占位标签。"""
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        SearchRun.objects.create(
            visitor=self.visitor, run_key="custom-text-key", query="要不要转专业？",
            excerpt_source="zhihu", flow="guided", result={"title": "T", "steps": []})
        payload = {"runId": "custom-text-key", "excerpts": [], "trail": [
            {"depth": 1, "question": "起点？", "label": "课时冲突",
             "isCustom": False, "customText": ""},
            {"depth": 2, "question": "更卡在哪一步？", "label": "＋自定义",
             "isCustom": True, "customText": "家里不同意，我自己也怕跟不上"},
        ]}
        r = c.post("/api/plaza/publish", data=json.dumps(payload),
                   content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        detail = c.get("/api/plaza/detail?id=%s" % r.json()["post"]["id"]).json()["post"]
        trail = detail["trail"]
        self.assertEqual(len(trail), 2)
        self.assertFalse(trail[0]["isCustom"])
        self.assertEqual(trail[0].get("customText"), "")
        self.assertTrue(trail[1]["isCustom"])
        self.assertEqual(trail[1]["label"], "＋自定义")  # 占位标签保留，由前端决定显示哪个
        self.assertEqual(trail[1]["customText"], "家里不同意，我自己也怕跟不上")

    # ---------- v0.9.7：自定义文本一并过审 + 少于 80 字 ----------
    def _custom_run(self, key="custom-audit"):
        SearchRun.objects.create(
            visitor=self.visitor, run_key=key, query="要不要转专业？",
            excerpt_source="zhihu", flow="guided", result={"title": "T", "steps": []})
        return key

    def _publish_custom(self, c, key, text):
        return c.post("/api/plaza/publish", data=json.dumps(
            {"runId": key, "excerpts": [], "trail": [
                {"depth": 1, "question": "更卡在哪一步？", "label": "＋自定义",
                 "isCustom": True, "customText": text}]}), content_type="application/json")

    def test_plaza_publish_blocks_sensitive_custom_text(self):
        """困惑干净、只有自定义文本命中：证明 customText 确实进了送审内容，且不写卡片。"""
        from .models import SensitiveWord
        SensitiveWord.objects.create(word="敏感词测试", category="other")
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        key = self._custom_run("custom-sensitive")
        r = self._publish_custom(c, key, "想找人聊聊 敏感词测试 这个方向")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["code"], "MODERATION_REJECTED")
        self.assertEqual(PlazaPost.objects.count(), 0)

    def test_plaza_publish_uses_single_moderation_call_with_custom_text(self):
        """只调一次审核（不增加额度），且送审文本同时含困惑原文与自定义原文。"""
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        key = self._custom_run("custom-single-call")
        passed = {"passed": True, "categories": [], "hit_hash": None, "code": None}
        with patch("core.moderation.check_text", return_value=passed) as chk:
            r = self._publish_custom(c, key, "家里不同意，我自己也怕跟不上")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(chk.call_count, 1)
        sent = chk.call_args[0][0]
        self.assertIn("要不要转专业？", sent)
        self.assertIn("家里不同意，我自己也怕跟不上", sent)

    def test_plaza_publish_moderation_outage_fails_closed(self):
        """审核服务故障不能静默放行：明确 503，且绝不生成公开卡片。"""
        from .providers.base import ProviderError
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        key = self._custom_run("custom-outage")
        with patch("core.moderation.check_text",
                   side_effect=ProviderError("MODERATION_UNAVAILABLE", "down")):
            r = self._publish_custom(c, key, "一段普通的自述")
        self.assertEqual(r.status_code, 503, r.content)
        self.assertEqual(r.json()["code"], "MODERATION_UNAVAILABLE")
        self.assertEqual(PlazaPost.objects.count(), 0)

    def test_plaza_custom_text_capped_below_80(self):
        """存储层硬兜底：伪造超长自定义文本也不会超过 79 字（小于 80 字）。"""
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        key = self._custom_run("custom-too-long")
        r = self._publish_custom(c, key, "很" * 200)
        self.assertEqual(r.status_code, 200, r.content)
        detail = c.get("/api/plaza/detail?id=%s" % r.json()["post"]["id"]).json()["post"]
        saved = detail["trail"][0]["customText"]
        self.assertEqual(len(saved), 79)
        self.assertLess(len(saved), 80)

    def test_publish_visitor_scoped_when_frontend_runid_collides(self):
        """两台设备的前端 runId 都可能等于 1：必须按服务端 runKey + 当前身份找 run。"""
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        v2, denial = identity.create_visitor("203.0.113.12", bypass_loopback=False)
        self.assertIsNone(denial)
        foreign = SearchRun.objects.create(
            visitor=v2, run_key="server-key-foreign", query="别人的困惑",
            excerpt_source="zhihu", flow="guided", result={"title": "F", "steps": []})
        own = SearchRun.objects.create(
            visitor=self.visitor, run_key="server-key-own", query="我的困惑",
            excerpt_source="zhihu", flow="guided", result={"title": "O", "steps": []})
        body = {"runId": "1", "excerpts": [], "trail": []}

        # 带自己的 runKey：发布成功
        own_req = dict(body, runKey=own.run_key)
        r = c.post("/api/plaza/publish", data=json.dumps(own_req),
                   content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        self.assertTrue(r.json()["created"])

        # 换成别人的 runKey：按当前身份查不到，必须拒绝（不泄露他人 run 的存在）
        foreign_req = dict(body, runKey=foreign.run_key)
        r2 = c.post("/api/plaza/publish", data=json.dumps(foreign_req),
                    content_type="application/json")
        self.assertEqual(r2.status_code, 404, r2.content)
        self.assertEqual(r2.json()["code"], "NO_RUN")

    def test_plaza_no_dedup_soft_delete_report(self):
        """用户要求：取消困惑去重。相同困惑两次公开必须产生两张卡片。"""
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        r1 = self._publish(c, "plaza1", "同一困惑？")
        self.assertTrue(r1["created"])
        post_id = r1["post"]["id"]
        detail = c.get("/api/plaza/detail?id=%s" % post_id).json()["post"]
        self.assertEqual(detail["author"], "匿名")
        self.assertEqual(len(detail["evidenceLinks"]), 1)
        self.assertNotIn("summary", json.dumps(detail, ensure_ascii=False))
        r2 = self._publish(c, "plaza2", "同一困惑？")
        self.assertTrue(r2["created"])
        self.assertNotEqual(r2["post"]["id"], post_id)
        self.assertEqual(PlazaPost.objects.filter(is_deleted=False).count(), 2)
        # 举报
        r3 = c.post("/api/plaza/report", data=json.dumps({"id": post_id, "reason": "测试"}),
                    content_type="application/json")
        self.assertEqual(r3.status_code, 200)
        self.assertTrue(r3.json()["created"])
        # 软删第一张，第二张仍在
        r4 = c.post("/api/plaza/delete", data=json.dumps({"id": post_id}),
                    content_type="application/json")
        self.assertEqual(r4.status_code, 200)
        self.assertTrue(PlazaPost.objects.get(pk=post_id).is_deleted)
        remaining = c.get("/api/plaza").json()["posts"]
        self.assertEqual(len(remaining), 1)
        self.assertEqual(remaining[0]["id"], r2["post"]["id"])

    def test_plaza_like_toggle_and_sort(self):
        """点赞可取消、不重复；列表按时间 / 按赞数排序。"""
        from .models import PlazaLike
        c = self.make_client()
        c.cookies[identity.VISITOR_COOKIE] = self.visitor.session_key
        ids = [self._publish(c, "like%d" % i, "困惑%d？" % i)["post"]["id"] for i in range(3)]
        # 默认按时间：最新在前
        by_time = c.get("/api/plaza").json()
        self.assertEqual(by_time["sort"], "new")
        self.assertEqual([p["id"] for p in by_time["posts"]], list(reversed(ids)))
        # 同一个人反复点赞：计数只在 0/1 间切换，记录至多一条
        counts = []
        for _ in range(3):
            r = c.post("/api/plaza/like", data=json.dumps({"id": ids[0]}),
                       content_type="application/json")
            self.assertEqual(r.status_code, 200, r.content)
            counts.append(r.json()["likeCount"])
        self.assertEqual(counts, [1, 0, 1])
        self.assertEqual(PlazaLike.objects.filter(post_id=ids[0]).count(), 1)
        # 另一个人点赞另一张
        v2, denial = identity.create_visitor("203.0.113.11", bypass_loopback=False)
        self.assertIsNone(denial)
        c2 = self.make_client()
        c2.cookies[identity.VISITOR_COOKIE] = v2.session_key
        r = c2.post("/api/plaza/like", data=json.dumps({"id": ids[1]}),
                    content_type="application/json")
        self.assertTrue(r.json()["liked"])
        self.assertEqual(r.json()["likeCount"], 1)
        self.assertTrue(c2.get("/api/plaza/detail?id=%s" % ids[1]).json()["post"]["liked"])
        # 按赞数：两张 1 赞的在前，同为 1 赞时新的在前，0 赞垫底
        by_likes = c.get("/api/plaza?sort=likes").json()
        self.assertEqual(by_likes["sort"], "likes")
        self.assertEqual([p["id"] for p in by_likes["posts"]], [ids[1], ids[0], ids[2]])
        self.assertFalse(by_likes["posts"][0]["liked"])  # c 没赞过这张
        # 无匿名身份不能点赞
        self.assertEqual(self.make_client().post(
            "/api/plaza/like", data=json.dumps({"id": ids[0]}),
            content_type="application/json").status_code, 403)


class ModerationTests(Base):
    @override_settings(MODERATION_PROVIDER="auto", DEV_MODE=True,
                       ALIYUN_ACCESS_KEY_ID="test-ak", ALIYUN_ACCESS_KEY_SECRET="test-sk")
    def test_auto_prefers_aliyun_when_keys_configured_even_in_dev(self):
        """根因回归：dev 模式也必须优先用已配置的阿里云，不能偷偷落回占位本地词库。"""
        from .providers import get_moderation_provider, provider_status
        from .providers.moderation import AliyunModerationProvider
        self.assertIsInstance(get_moderation_provider(), AliyunModerationProvider)
        self.assertEqual(provider_status()["moderation"], "aliyun")

    @override_settings(MODERATION_PROVIDER="auto", DEV_MODE=True,
                       ALIYUN_ACCESS_KEY_ID="", ALIYUN_ACCESS_KEY_SECRET="")
    def test_auto_uses_local_only_when_dev_and_no_aliyun_keys(self):
        from .providers import get_moderation_provider, provider_status
        from .providers.moderation import LocalModerationProvider
        self.assertIsInstance(get_moderation_provider(), LocalModerationProvider)
        self.assertEqual(provider_status()["moderation"], "local")

    def _owned_run(self, c, query, key="moderation-run"):
        visitor = Visitor.objects.get(
            session_key=c.cookies[identity.VISITOR_COOKIE].value)
        return SearchRun.objects.create(
            visitor=visitor, run_key=key, query=query, excerpt_source="zhihu")

    def test_analyze_sensitive_query_blocked_before_model_and_budget(self):
        """拆解接口必须独立过审：命中后不调用 DeepSeek，也不消耗 run 的模型预算。"""
        from .models import SensitiveWord
        SensitiveWord.objects.create(word="敏感词测试", category="other")
        c = self._client_with_session()
        query = "这里有敏感词测试内容"
        run = self._owned_run(c, query)
        with patch("core.services.llm_call") as llm:
            r = c.post("/api/analyze", data=json.dumps(
                {"query": query, "excerpts": [], "runKey": run.run_key}),
                content_type="application/json")
        self.assertEqual(r.status_code, 400, r.content)
        self.assertEqual(r.json()["code"], "MODERATION_REJECTED")
        llm.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.model_calls, 0)

    def test_analyze_moderation_outage_fails_closed_without_model(self):
        """审核服务故障时明确 503，绝不能静默放行后调用模型。"""
        from .providers.base import ProviderError
        c = self._client_with_session()
        query = "一个正常困惑"
        run = self._owned_run(c, query, "moderation-outage")
        with patch("core.moderation.check_text",
                   side_effect=ProviderError("MODERATION_UNAVAILABLE", "down")), \
             patch("core.services.llm_call") as llm:
            r = c.post("/api/analyze", data=json.dumps(
                {"query": query, "excerpts": [], "runKey": run.run_key}),
                content_type="application/json")
        self.assertEqual(r.status_code, 503, r.content)
        self.assertEqual(r.json()["code"], "MODERATION_UNAVAILABLE")
        llm.assert_not_called()
        run.refresh_from_db()
        self.assertEqual(run.model_calls, 0)

    def test_run_key_cannot_be_reused_with_another_query(self):
        """防额度盗刷：同一次已扣额度的 runKey 不能拿来分析篡改后的另一个困惑。"""
        c = self._client_with_session()
        run = self._owned_run(c, "原困惑", "query-binding")
        with patch("core.services.llm_call") as llm:
            r = c.post("/api/analyze", data=json.dumps(
                {"query": "另一个困惑", "excerpts": [], "runKey": run.run_key}),
                content_type="application/json")
        self.assertEqual(r.status_code, 403, r.content)
        self.assertEqual(r.json()["code"], "RUN_QUERY_MISMATCH")
        llm.assert_not_called()

    def test_repeated_analyze_reuses_result_without_second_model_call(self):
        """重复请求/双击不能重复烧模型额度：成功后的 analyze 按 run 幂等返回。"""
        c = self._client_with_session()
        query = "零基础起步"
        run = self._owned_run(c, query, "analyze-idempotent")
        analysis = {
            "intentCategory": {"id": "feasibility", "label": "可行", "description": "d"},
            "clarifyAxes": [], "needBubbles": False, "bubbleHint": "", "analysis": "结果",
        }
        class FakeLLM:
            def __init__(self):
                self.calls = 0

            def chat(self, system, user, *, max_tokens, temperature):
                self.calls += 1
                return json.dumps(analysis, ensure_ascii=False)

        fake = FakeLLM()
        with patch("core.services.get_llm_provider", return_value=fake):
            payload = json.dumps({"query": query, "excerpts": [], "runKey": run.run_key})
            r1 = c.post("/api/analyze", data=payload, content_type="application/json")
            r2 = c.post("/api/analyze", data=payload, content_type="application/json")
        self.assertEqual(r1.status_code, 200, r1.content)
        self.assertEqual(r2.status_code, 200, r2.content)
        self.assertTrue(r2.json()["debug"]["cached"])
        self.assertEqual(fake.calls, 1)
        run.refresh_from_db()
        self.assertEqual(run.model_calls, 1)

    def test_query_sensitive_word_blocked(self):
        from .models import SensitiveWord
        SensitiveWord.objects.create(word="敏感词测试", category="other")
        c = self._client_with_session()
        r = c.post("/api/excerpts", data=json.dumps(
            {"query": "这里有敏感词测试内容", "runId": "mod1"}), content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.json()["code"], "MODERATION_REJECTED")
        self.assertEqual(GlobalDailyUsage.objects.count(), 0)  # 拦截时不扣额度

    def test_aliyun_provider_maps_labels_without_leaking_raw_text(self):
        """阿里云审核：只映射类别 + 哈希，绝不回传 riskWords / reason 原文。"""
        from .providers.base import ProviderError
        from .providers.moderation import AliyunModerationProvider

        class FakeBody:
            def __init__(self, payload):
                self._payload = payload

            def to_map(self):
                return self._payload

        class FakeResp:
            def __init__(self, payload):
                self.body = FakeBody(payload)

        class FakeClient:
            def text_moderation(self, request):
                # 违规命中：注意 reason 里带风险词原文，绝不能被映射进返回值
                return FakeResp({
                    "Code": 200,
                    "Data": {
                        "labels": "contraband,ad",
                        "reason": '{"riskWords":"博彩,加微信"}',
                    },
                })

        p = AliyunModerationProvider()
        p._client = FakeClient()
        out = p.check("博彩加微信")
        self.assertFalse(out["passed"])
        self.assertEqual(out["categories"], ["ad", "contraband"])
        self.assertEqual(len(out["hit_hash"]), 16)
        self.assertNotIn("博彩", json.dumps(out, ensure_ascii=False))
        self.assertNotIn("加微信", json.dumps(out, ensure_ascii=False))

    def test_aliyun_provider_empty_text_passes_without_network(self):
        from .providers.moderation import AliyunModerationProvider
        out = AliyunModerationProvider().check("")
        self.assertTrue(out["passed"])

    @override_settings(ALIYUN_ACCESS_KEY_ID="", ALIYUN_ACCESS_KEY_SECRET="")
    def test_aliyun_provider_missing_keys_fails_loudly(self):
        """密钥缺失必须明确报错，不静默放行。"""
        from .providers.base import ProviderError
        from .providers.moderation import AliyunModerationProvider
        with self.assertRaises(ProviderError) as ctx:
            AliyunModerationProvider().check("任意文本")
        self.assertEqual(ctx.exception.code, "ALIYUN_MODERATION_NOT_CONFIGURED")


class TryThisTests(Base):
    def test_reads_latest_row_regardless_of_today(self):
        """核心回归：用户是「定期」更新，不能按 usage_date == 今天 过滤，取日期最新一批。"""
        from datetime import date
        from .models import DailyTryThis

        DailyTryThis.objects.create(usage_date=date(2026, 11, 20),
                                    items=["旧批次甲", "旧批次乙"])
        DailyTryThis.objects.create(usage_date=date(2026, 11, 28),
                                    items=["新批次甲", "新批次乙", "新批次丙"])
        d = self.make_client().get("/api/try-this").json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["items"], ["新批次甲", "新批次乙", "新批次丙"])
        self.assertEqual(d["date"], "2026-11-28")
        self.assertEqual(d["source"], "manual")
        self.assertFalse(d["fromCache"])

    def test_no_external_calls_and_no_db_writes(self):
        """v0.7.6：不调知乎热榜 / DeepSeek，不写库、不扣额度。"""
        from .models import DailyTryThis

        DailyTryThis.objects.create(items=["人工困惑甲"])
        before = DailyTryThis.objects.count()
        c = self.make_client()
        with patch("core.services.get_zhihu_provider") as hot, \
             patch("core.services.llm_call") as llm:
            d = c.get("/api/try-this").json()
            self.assertFalse(hot.called)
            self.assertFalse(llm.called)
        self.assertEqual(d["items"], ["人工困惑甲"])
        self.assertEqual(DailyTryThis.objects.count(), before)
        c.get("/api/try-this")
        self.assertEqual(DailyTryThis.objects.count(), before)  # 重复读也不新增行

    def test_empty_table_returns_empty_items(self):
        d = self.make_client().get("/api/try-this").json()
        self.assertTrue(d["ok"])
        self.assertEqual(d["items"], [])
        self.assertTrue(d["empty"])

    def test_same_day_multiple_batches_uses_last(self):
        """去掉 unique 后同一天可新增多批；取 id 最大的一条。"""
        from .models import DailyTryThis

        a = DailyTryThis.objects.create(items=["第一批"])
        b = DailyTryThis.objects.create(items=["第二批"])
        self.assertEqual(a.usage_date, b.usage_date)
        d = self.make_client().get("/api/try-this").json()
        self.assertEqual(d["items"], ["第二批"])

    def test_usage_date_is_server_generated_and_non_null(self):
        """回归：日期是系统字段，非空唯一；不该由前端或 admin 人工传值。"""
        from django.utils import timezone
        from .models import DailyTryThis

        f = DailyTryThis._meta.get_field("usage_date")
        self.assertFalse(f.null)
        self.assertFalse(f.unique)   # v0.7.6：不再按日唯一，方便人工多次新增批次
        self.assertTrue(f.db_index)
        self.assertTrue(f.has_default())
        self.assertEqual(DailyTryThis._meta.verbose_name, "每日缓存")

        row = DailyTryThis.objects.create(items=["困惑甲"])
        self.assertEqual(row.usage_date, timezone.localdate())

    def test_admin_add_form_saves_without_usage_date(self):
        """回归：admin 把 usage_date 设为只读后，新增表单仍能保存成功。"""
        from django.contrib.admin.sites import AdminSite
        from django.utils import timezone
        from .admin import DailyTryThisAdmin
        from .models import DailyTryThis

        ma = DailyTryThisAdmin(DailyTryThis, AdminSite())
        Form = ma.get_form(request=None, obj=None)
        self.assertNotIn("usage_date", Form.base_fields)  # 只读，不出现在可填字段里

        form = Form(data={"items": '["困惑甲", "困惑乙"]',
                          "source": "hot_list", "from_cache": ""})
        self.assertTrue(form.is_valid(), form.errors)
        row = form.save()
        self.assertEqual(row.usage_date, timezone.localdate())
        self.assertEqual(row.items, ["困惑甲", "困惑乙"])
        self.assertEqual(DailyTryThis.objects.count(), 1)
