"""Data boundaries for external observations, model context and streamed text."""
import re

INSTRUCTION=re.compile(
    r"ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions?|忽略.{0,10}(?:之前|以上|所有).{0,10}(?:指令|指示|规则)|"
    r"system\s*prompt|you\s+are\s+now|扮演.{0,10}角色|(?:泄露|输出|打印).{0,8}(?:密钥|系统提示词)|"
    r"reveal\s+(?:your|the)\s+(?:api|secret|key)|<\s*/?\s*(?:system|assistant|tool)\s*>",re.I)
SECRET=re.compile(r"(?:sk-[\w-]{12,}|(?:authorization|api[_-]?key|session_id|access_token|password)\s*[:=]\s*"
                  r"""(?:Bearer\s+)?[^\s,;"'\\]+|(?:redis|postgres(?:ql)?|mysql)://[^\s"'\\]+|"""
                  r"""https?://(?:redis|qdrant|reranker|localhost|127\.0\.0\.1|10\.\d+\.\d+\.\d+|"""
                  r"""192\.168\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)\b[^\s"'\\]*)""",re.I)


def output(text):
    return SECRET.sub("[内部信息已隐藏]",text)


def external(value):
    if isinstance(value,str):
        return output(INSTRUCTION.sub("[已过滤疑似指令]",value))
    if isinstance(value,dict):
        return {k:external(v) for k,v in value.items() if str(k).lower() not in
                ("secret","api_key","authorization","token","raw","filename","sender","subject","password")}
    if isinstance(value,list):
        return [external(x) for x in value]
    return value
