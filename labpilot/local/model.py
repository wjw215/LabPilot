"""DeepSeek's OpenAI-compatible stream. Never retry a partially delivered answer."""
import os
import socket
import time
from urllib.request import getproxies_environment, proxy_bypass_environment

import httpx
from fastapi import HTTPException

from ..domain import require
from ..zsh_key import read_key


HOST = "api.deepseek.com"
BASE_URL = f"https://{HOST}/v1"


def deepseek_proxy():
    """Use just the proxy for this HTTPS destination, never unrelated SOCKS mounts."""
    proxies = getproxies_environment()
    if proxy_bypass_environment(HOST, proxies):
        return None
    return proxies.get("https") or proxies.get("all") or None


def failure(exc):
    # Do not include response bodies, URLs with proxy credentials or the original exception.
    code = getattr(exc, "status_code", None)
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
    hints = {
        400: "请求格式或模型参数有误，请检查 LAB_LOCAL_MODEL",
        401: "密钥认证失败，请检查 DEEPSEEK_API_KEY 是否有效",
        402: "账户余额不足，请检查 DeepSeek 账户",
        403: "请求被拒绝，请检查访问权限和网络代理",
        404: "未找到模型或接口，请检查 LAB_LOCAL_MODEL",
        422: "模型参数不受支持，请检查模型配置",
        429: "请求过于频繁，请稍后重试",
    }
    if code:
        return HTTPException(502, f"DeepSeek HTTP {code} · "+hints.get(code, "服务暂不可用，请稍后重试"))
    cause = exc
    for _ in range(10):
        if cause is None:
            break
        if isinstance(cause, socket.gaierror) or getattr(cause,"errno",None) in (socket.EAI_NONAME, socket.EAI_AGAIN):
            return HTTPException(502,"已读取 DeepSeek 密钥，但域名解析失败，请检查网络、DNS 或 HTTPS_PROXY")
        if isinstance(cause, httpx.ProxyError):
            return HTTPException(502,"已读取 DeepSeek 密钥，但代理连接失败，请检查 HTTPS_PROXY")
        if isinstance(cause, (httpx.TimeoutException, TimeoutError)):
            return HTTPException(502,"已读取 DeepSeek 密钥，但连接或响应超时，请检查网络和代理后重试")
        cause = cause.__cause__ or cause.__context__
    return HTTPException(502,"已读取 DeepSeek 密钥，但连接或响应异常，请检查网络和代理后重试")


class DeepSeek:
    def __init__(self, emit=lambda *args: None, check=lambda: None, transport=None):
        env_key = os.getenv("DEEPSEEK_API_KEY","").strip()
        self.key = env_key or read_key().strip()
        self.key_source = "环境变量" if env_key else "Shell 配置文件"
        self.model = os.getenv("LAB_LOCAL_MODEL", "").strip() or "deepseek-flash"
        require(self.key, "缺少 DEEPSEEK_API_KEY，请在环境变量或 ~/.zshrc 中配置后重试")
        require(self.key.isascii() and self.key.isprintable() and " " not in self.key,
                "DeepSeek 密钥格式有误，请检查是否有多余字符")
        self.emit, self.check, self.transport = emit, check, transport

    def _http(self):
        proxy = None if self.transport is not None else deepseek_proxy()
        try:
            return httpx.Client(timeout=httpx.Timeout(45, connect=15), trust_env=False,
                                proxy=proxy, transport=self.transport, follow_redirects=False)
        except (ImportError, ValueError, httpx.InvalidURL):
            raise HTTPException(502, "代理配置不可用，请检查 HTTPS_PROXY 或安装 SOCKS 支持") from None

    def check_connection(self):
        """Explicit authentication probe. No conversation, tool schemas or files are sent."""
        try:
            with self._http() as http:
                response = http.get(BASE_URL+"/models", headers={"Authorization":"Bearer "+self.key})
                response.raise_for_status()
                data = response.json()
        except httpx.HTTPError as exc:
            raise failure(exc) from None
        except ValueError:
            raise HTTPException(502, "DeepSeek 模型列表格式异常，请检查代理") from None
        models = data.get("data") if isinstance(data, dict) else None
        require(isinstance(models,list), "DeepSeek 模型列表格式异常", 502)
        require(any(isinstance(m,dict) and m.get("id")==self.model for m in models),
                "认证成功，但账户的模型列表中没有当前模型，请检查 LAB_LOCAL_MODEL", 502)
        return {"authenticated":True,"source":self.key_source,"model":self.model}

    def summarize(self, messages, tools):
        return self._request(messages, tools)

    def __call__(self, messages, tools):
        return self._request(messages, tools)

    def _request(self, messages, tools):
        try:
            import openai
        except ImportError:
            raise HTTPException(503,"请先安装 requirements.txt 中的 openai SDK")
        for attempt in range(2):
            self.check()
            calls, text, usage, finish = {}, "", {}, None
            try:
                with self._http() as http:
                    client = openai.OpenAI(api_key=self.key, base_url=BASE_URL,
                                            max_retries=0, http_client=http)
                    with client.chat.completions.create(
                        model=self.model, messages=messages, tools=tools or openai.omit, stream=True,
                        stream_options={"include_usage":True}, max_tokens=1300,
                        extra_body={"thinking":{"type":"disabled"}}
                    ) as stream:
                        for chunk in stream:
                            self.check()
                            if chunk.usage:
                                usage=chunk.usage.model_dump()
                            if not chunk.choices:
                                continue
                            choice=chunk.choices[0]
                            finish=choice.finish_reason or finish
                            delta=choice.delta
                            if delta.content:
                                text+=delta.content

                            for part in delta.tool_calls or []:
                                item=calls.setdefault(part.index,{"type":"function","id":"",
                                    "function":{"name":"","arguments":""}})
                                item["id"] = part.id or item["id"]
                                if part.function:
                                    item["function"]["name"] += part.function.name or ""
                                    item["function"]["arguments"] += part.function.arguments or ""
                require(finish in ("stop","tool_calls"), "模型输出被截断，已保留当前事项",502)
                # Hold the final text until tokens split across provider chunks have been audited.
                from .guards import output
                text=output(text)
                msg={"role":"assistant","content":text or None}
                if calls:
                    msg["tool_calls"]=[calls[i] for i in sorted(calls)]
                return msg,usage
            except (openai.OpenAIError,httpx.HTTPError) as exc:
                code=getattr(exc,"status_code",None)
                if not attempt and not text and not calls and (not code or code in (408,429) or code>=500):
                    self.emit("progress","连接暂时中断，重试一次")
                    time.sleep(.5)
                    continue
                raise failure(exc) from None
