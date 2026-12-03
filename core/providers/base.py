"""
Provider 统一接口 —— 业务代码只认这些接口，不感知数据来自 Mock 还是真实服务。

第 2 步只定义接口与骨架；具体业务接口（7 个）在第 4 步接入。
"""
from abc import ABC, abstractmethod


class ProviderError(Exception):
    """带稳定错误码的 Provider 异常，便于前端映射文案。"""

    def __init__(self, code, message=""):
        self.code = code
        self.message = message or code
        super().__init__(self.message)


class ZhihuProvider(ABC):
    name = "base"

    @abstractmethod
    def search_excerpts(self, query, limit=8):
        """返回真人经历摘录列表，每条至少含 id/title/author/summary/url/source。"""

    @abstractmethod
    def recommend_questions(self, query, limit=3):
        """问题发现，供「先试着」备用。"""

    @abstractmethod
    def question_answers(self, question_id, limit=5):
        """按问题取回答摘要。"""

    @abstractmethod
    def hot_list(self, limit=10):
        """热榜，供「先试着」每日刷新。"""

    @abstractmethod
    def quota(self):
        """额度查询（Mock 模式不消耗真实额度）。"""


class LLMProvider(ABC):
    name = "base"

    @abstractmethod
    def chat(self, system, user, *, max_tokens=1800, temperature=0.3, timeout=None):
        """返回模型输出文本；失败抛 ProviderError。"""


class ModerationProvider(ABC):
    name = "base"

    @abstractmethod
    def check(self, text):
        """返回 {'passed': bool, 'categories': [...], 'hit_hash': str|None}
        审计只存类别与哈希，绝不返回/存储命中原文。"""
