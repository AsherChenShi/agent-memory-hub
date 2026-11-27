"""Narrow bilingual topic hints for reviewing legacy memory text."""

import re
import unicodedata


def _terms(*phrases):
    patterns = []
    for phrase in phrases:
        literal = re.escape(phrase)
        patterns.append(rf"(?<![a-z0-9]){literal}(?![a-z0-9])" if phrase.isascii() else literal)
    return "(?:" + "|".join(patterns) + ")"


_CLOCK_TIME = (
    r"(?<![0-9])(?:[01]?[0-9]|2[0-3])[:：][0-5][0-9](?![0-9])"
    r"|(?<![第0-9零一二三四五六七八九十])[0-9零一二三四五六七八九十]{1,3}点(?:整|半)?"
)
_RETENTION_WINDOW = (
    r"[0-9零一二两三四五六七八九十百]{1,4}\s*(?:小时|天|日|周|月|年|批|份|轮|代)"
    r"|\b[0-9]+\s+(?:hours?|days?|weeks?|months?|years?|batches|copies|generations)\b"
)
_ACKNOWLEDGED_WRITE = _terms("已提交", "已写入", "已落盘", "已入库", "已插入", "already committed",
                            "already persisted", "already stored", "already inserted")
_SKIP_WRITE = _terms("跳过", "略过", "不再写", "无需重记", "避免二次", "skip", "skips", "ignore",
                     "omit", "ignore duplicates")

# Require independent clues in one sentence. A time, an operation, or an
# isolated word such as “history” only supplies context for the other clue.
_RULES = {
    "workflow.resume": ((
        _terms("中断", "断点", "断线", "上次进度", "已保存进度", "未完成进度", "checkpoint",
               "checkpoints", "interrupted", "interruption", "saved progress", "last offset"),
        _terms("继续", "接着", "恢复", "续跑", "续传", "续作", "resume", "resumes", "resuming",
               "continue", "continues", "pick up"),
    ),),
    "write.idempotency": (
        (
            _terms("保存", "写入", "落盘", "写盘", "持久化", "提交", "入库", "落库", "回执", "persist",
                   "persisted", "write", "writes", "commit", "committed", "store", "insert", "upsert", "receipt"),
            _terms("幂等", "重复写", "二次写", "重复提交", "重复落盘", "重复插入", "只写一次", "idempotent",
                   "idempotency", "duplicate", "replayed"),
        ),
        (_ACKNOWLEDGED_WRITE, _SKIP_WRITE),
    ),
    "schedule.start_time": ((
        _terms("开始", "启动", "触发", "开跑", "执行", "开工", "拉起", "start", "starts", "launch",
               "launches", "begins", "trigger"),
        _terms("清晨", "凌晨", "早上", "上午", "中午", "下午", "傍晚", "午夜", "夜间", "dawn",
               "morning", "afternoon", "evening", "midnight", "noon") + "|" + _CLOCK_TIME,
    ),),
    "data.retention": ((
        _terms("保留", "保存", "留存", "只留", "留档", "归档", "清退", "定期清除", "过期删除",
               "retain", "keeps", "keep", "retention", "archive", "purge", "expire", "delete"),
        _terms("近期", "最近", "永久", "长期", "过期", "到期", "滚动", "最新几批", "forever",
               "indefinitely", "latest", "newest", "expiration") + "|" + _RETENTION_WINDOW,
    ),),
}
_MATCHERS = {
    name: tuple(tuple(re.compile(group) for group in groups) for groups in alternatives)
    for name, alternatives in _RULES.items()
}
REVIEW_TOPICS = frozenset(_MATCHERS)
_SENTENCES = re.compile(r"[\n\r。；;！？!?]+|\.\s+")


def topic_hints(text):
    """Return candidate search keys from text, without adding scope or values."""
    sentences = _SENTENCES.split(unicodedata.normalize("NFKC", text).casefold())
    return {
        name for name, alternatives in _MATCHERS.items()
        if any(all(pattern.search(sentence) for pattern in patterns)
               for sentence in sentences for patterns in alternatives)
    }
