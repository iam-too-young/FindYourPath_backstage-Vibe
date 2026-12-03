"""
知乎开放平台 Provider —— 官方 HTTP API 直连（不再有任何 Mock）。

端点与字段严格按 Skill 的 references/http-api.md：
  GET /api/v1/content/zhihu_search   Query / Count            → Data.Items[]
  GET /api/v1/content/hot_list       Limit                    → Data.Items[]
  GET /api/v1/user/question_recommendations  Query / Count     → Data.Items[]
  GET /api/v1/content/question_answers       QuestionUrl/...   → Data.Items[]
  GET /api/v1/quota                                            → Data[]

Access Secret 的读取顺序：进程环境变量(.env/系统) → Windows 凭据库
（zhihu-cli 保存的 LegacyGeneric:target=zhihu-cli:access-secret）。
只存在于内存，绝不写入项目文件、日志只输出掩码。
"""
import sys
import time
from typing import Dict, List

import requests
from django.conf import settings

from .base import ProviderError, ZhihuProvider

_KEYCHAIN_TARGET = "LegacyGeneric:target=zhihu-cli:access-secret"


def _read_keychain_secret() -> str:
    """从 Windows 凭据库读取 zhihu-cli 已保存的 Secret；失败返回空串，绝不回显。"""
    if sys.platform != "win32":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        class _Attr(ctypes.Structure):
            _fields_ = [
                ("Keyword", wintypes.LPWSTR),
                ("Flags", wintypes.DWORD),
                ("ValueSize", wintypes.DWORD),
                ("Value", ctypes.POINTER(wintypes.BYTE)),
            ]

        class _Cred(ctypes.Structure):
            _fields_ = [
                ("Flags", wintypes.DWORD),
                ("Type", wintypes.DWORD),
                ("TargetName", wintypes.LPWSTR),
                ("Comment", wintypes.LPWSTR),
                ("LastWritten", wintypes.FILETIME),
                ("CredentialBlobSize", wintypes.DWORD),
                ("CredentialBlob", ctypes.POINTER(wintypes.BYTE)),
                ("Persist", wintypes.DWORD),
                ("AttributeCount", wintypes.DWORD),
                ("Attributes", ctypes.POINTER(_Attr)),
                ("TargetAlias", wintypes.LPWSTR),
                ("UserName", wintypes.LPWSTR),
            ]

        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.CredReadW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
            ctypes.POINTER(ctypes.POINTER(_Cred)),
        ]
        advapi32.CredReadW.restype = wintypes.BOOL
        advapi32.CredFree.argtypes = [ctypes.c_void_p]

        ptr = ctypes.POINTER(_Cred)()
        if not advapi32.CredReadW(_KEYCHAIN_TARGET, 1, 0, ctypes.byref(ptr)):
            return ""
        try:
            blob = ctypes.string_at(ptr.contents.CredentialBlob,
                                    ptr.contents.CredentialBlobSize)
        finally:
            advapi32.CredFree(ptr)
        # Windows 凭据库的 Blob 可能是 UTF-8 或 UTF-16LE；先试 UTF-8，
        # 且只接受纯 ASCII（Access Secret 形态），避免把 UTF-16 误当成 UTF-8。
        for enc in ("utf-8", "utf-16-le"):
            try:
                value = blob.decode(enc)
            except UnicodeDecodeError:
                continue
            if value and all(ord(ch) < 128 for ch in value):
                return value
        return ""
    except Exception:
        return ""


def zhihu_secret() -> str:
    """进程环境变量优先，其次 keychain；不落盘、不回显。"""
    return str(settings.ZHIHU_ACCESS_SECRET or "").strip() or _read_keychain_secret()


def zhihu_secret_masked() -> str:
    s = zhihu_secret()
    return (s[:4] + "..." + s[-4:]) if s else "(none)"


class HttpZhihuProvider(ZhihuProvider):
    """dev=true/false 都走真实直连；dev 只控制本地 IP 放行等开发便利，不造假资料。"""

    name = "zhihu-http"

    def __init__(self):
        self.base = str(settings.ZHIHU_API_BASE or "https://developer.zhihu.com/api/v1").rstrip("/")
        self._secret = None

    @property
    def secret(self) -> str:
        if self._secret is None:
            self._secret = zhihu_secret()
        return self._secret

    def _headers(self) -> Dict[str, str]:
        if not self.secret:
            raise ProviderError("ZHIHU_SECRET_MISSING",
                                "未找到知乎 Access Secret（环境变量或 zhihu-cli 凭据库）")
        return {
            "Authorization": "Bearer %s" % self.secret,
            "X-Request-Timestamp": str(int(time.time())),
            "Content-Type": "application/json",
        }

    def _request(self, path: str, params: Dict[str, object]):
        url = "%s/%s" % (self.base, path.lstrip("/"))
        try:
            resp = requests.get(url, headers=self._headers(), params=params, timeout=20)
        except requests.RequestException as exc:
            # 只报异常类型，避免任何响应/请求内容里意外夹带凭证
            raise ProviderError("ZHIHU_NETWORK", "知乎接口网络异常：%s" % type(exc).__name__)
        if resp.status_code != 200:
            raise ProviderError("ZHIHU_HTTP_%d" % resp.status_code,
                                "知乎接口返回 HTTP %d" % resp.status_code)
        try:
            body = resp.json()
        except ValueError as exc:
            raise ProviderError("ZHIHU_BAD_JSON", "知乎接口返回不是 JSON") from exc
        code = body.get("Code")
        if code not in (0, "0", None):
            code = str(code)
            message = str(body.get("Message") or "")
            if code == "20001":
                message = "Access Secret 鉴权失败，请在知乎开放平台重新生成"
            elif code == "30001":
                message = "触发频率限制或当日额度已耗尽，请查看知乎开放平台用量"
            raise ProviderError("ZHIHU_API_%s" % code, message or "知乎接口业务错误")
        return body.get("Data")

    @staticmethod
    def _items(data) -> List[dict]:
        if isinstance(data, dict):
            rows = data.get("Items") or []
        elif isinstance(data, list):
            rows = data
        else:
            rows = []
        return [r for r in rows if isinstance(r, dict)]

    def search_excerpts(self, query, limit=8):
        data = self._request("content/zhihu_search", {
            "Query": str(query or ""),
            "Count": max(1, min(10, int(limit or 8))),
        })
        rows = self._items(data)
        if not rows:
            raise ProviderError("NO_EXCERPTS", "知乎没有返回与当前困惑相关的真人经历")
        out = []
        for i, row in enumerate(rows):
            out.append({
                "id": i + 1,
                "title": str(row.get("Title") or "")[:120],
                "author": str(row.get("AuthorName") or "知乎用户")[:60],
                "voteUp": int(row.get("VoteUpCount") or 0),
                "summary": str(row.get("ContentText") or "")[:1200],
                "url": str(row.get("Url") or ""),
                "editTime": int(row.get("EditTime") or 0),
                "badgeText": str(row.get("AuthorBadgeText") or "")[:40],
                "authorityLevel": str(row.get("AuthorityLevel") or ""),
                "source": "zhihu",
            })
        return out

    def hot_list(self, limit=10):
        data = self._request("content/hot_list", {"Limit": max(1, min(30, int(limit or 10)))})
        return [{
            "id": i + 1,
            "title": str(r.get("Title") or "")[:120],
            "url": str(r.get("Url") or ""),
            "summary": str(r.get("Summary") or "")[:300],
            "source": "zhihu",
        } for i, r in enumerate(self._items(data))]

    def recommend_questions(self, query, limit=3):
        params = {"Count": max(1, min(20, int(limit or 3)))}
        if str(query or "").strip():
            params["Query"] = str(query).strip()
        data = self._request("user/question_recommendations", params)
        return [{
            "id": str(r.get("Url") or i + 1),
            "title": str(r.get("Title") or "")[:120],
            "url": str(r.get("Url") or ""),
            "source": "zhihu",
        } for i, r in enumerate(self._items(data))]

    def question_answers(self, question_id, limit=5):
        qid = str(question_id or "")
        url = qid if qid.startswith("http") else "https://www.zhihu.com/question/%s" % qid
        data = self._request("content/question_answers", {
            "QuestionUrl": url, "Offset": 0, "Limit": max(1, min(50, int(limit or 5))),
        })
        return [{
            "id": i + 1,
            "summary": str(r.get("Summary") or "")[:600],
            "url": str(r.get("Url") or ""),
            "source": "zhihu",
        } for i, r in enumerate(self._items(data))]

    def quota(self):
        return self._request("quota", {})
