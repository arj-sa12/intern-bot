"""LLM client for every agent: Azure OpenAI or the OpenAI API (plain HTTPS, no SDK).

LLM_PROVIDER=azure   accepts whatever URL Azure shows you: the bare resource URL, a .../openai/v1/... URL,
                     a Responses API URL (.../openai/v1/responses) or a full chat-completions URL
LLM_PROVIDER=openai  needs only OPENAI_API_KEY and OPENAI_MODEL (api.openai.com is built in)
LLM_PROVIDER=bedrock needs only BEDROCK_API_KEY and BEDROCK_MODEL, through Bedrock's OpenAI-compatible
                     endpoint (bedrock-runtime.<BEDROCK_REGION>.amazonaws.com/openai/v1). Filling in
                     BEDROCK_API_KEY is enough on its own: it wins over whatever LLM_PROVIDER says.

Speaks both the Chat Completions and the Responses API, and works with chat and reasoning models:
parameters a model rejects (temperature, JSON mode, reasoning effort, token-limit names) are detected
from the 400 error, dropped or renamed, and the request is retried.
"""

from __future__ import annotations

import json
import logging
import random
import re
import threading
import time
import urllib.parse

from .net import Http, NetworkError

log = logging.getLogger("coldmail.llm")

OPENAI_DEFAULT_BASE = "https://api.openai.com/v1"
BEDROCK_BASE_TEMPLATE = "https://bedrock-runtime.{region}.amazonaws.com/openai/v1"
BEARER_PROVIDERS = ("openai", "bedrock")  # Authorization: Bearer, model named in the body


class LLMError(Exception):
    pass


class LLMConfigError(LLMError):
    """A problem every call will hit (wrong endpoint, key, model or no quota), so the run should stop."""


_UNSUPPORTED_WORDS = ("unsupported", "not supported", "unrecognized", "unknown parameter", "does not support",
                      "is not allowed", "invalid parameter")
_USE_RESPONSES_HINTS = ("operationnotsupported", "operation is not supported", "use the responses api",
                        "only supported in the responses", "not supported by the chat completions",
                        "chat completions api is not supported", "is not supported for chat", "v1/responses")
_CHAT_STYLES = ("deployments", "v1", "openai_chat")


def detect_style(endpoint: str, configured: str) -> str:
    """Azure only: which URL shape the endpoint is."""
    if configured and configured != "auto":
        return configured
    path = urllib.parse.urlsplit(endpoint.strip()).path.rstrip("/")
    if path.endswith("/responses"):
        return "responses"
    if "/openai/v1" in path:
        return "v1"
    if "/chat/completions" in path:
        return "full_url"
    if path.endswith("/models"):
        return "inference"
    return "deployments"


def parse_json_object(text: str) -> dict | None:
    t = (text or "").strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    for candidate in (t, t[t.find("{"): t.rfind("}") + 1] if "{" in t and "}" in t else ""):
        if not candidate:
            continue
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    return None


def model_names(cfg) -> tuple[str, str]:
    """(main model, fast model) for the configured provider; fast may be empty."""
    provider = getattr(cfg, "llm_provider", "azure")
    if provider == "bedrock":
        return cfg.bedrock_model, cfg.bedrock_model_fast
    if provider == "openai":
        return cfg.openai_model, cfg.openai_model_fast
    return cfg.azure_deployment, cfg.azure_deployment_fast


def make_clients(cfg, http: Http) -> tuple["ChatClient", "ChatClient"]:
    main_name, fast_name = model_names(cfg)
    main = ChatClient(cfg, http, main_name)
    fast = ChatClient(cfg, http, fast_name) if fast_name and fast_name != main_name else main
    return main, fast


class ChatClient:
    def __init__(self, cfg, http: Http, model: str | None = None):
        self.provider = getattr(cfg, "llm_provider", "azure")
        if self.provider == "bedrock":
            region = (getattr(cfg, "bedrock_region", "") or "ap-south-1").strip()
            base = getattr(cfg, "bedrock_base_url", "") or BEDROCK_BASE_TEMPLATE.format(region=region)
            self.endpoint = base.strip().rstrip("/")
            self.api_key = cfg.bedrock_api_key.strip()
            self.deployment = (model or cfg.bedrock_model).strip()
            self.api_version = ""
            self.style = "openai_chat"  # Bedrock speaks Chat Completions only, there is no /responses
            self._auth = {"Authorization": f"Bearer {self.api_key}"}
        elif self.provider == "openai":
            self.endpoint = (getattr(cfg, "openai_base_url", "") or OPENAI_DEFAULT_BASE).strip().rstrip("/")
            self.api_key = cfg.openai_api_key.strip()
            self.deployment = (model or cfg.openai_model).strip()
            self.api_version = ""
            self.style = "openai_chat" if getattr(cfg, "openai_api_style", "responses") == "chat" else "responses"
            self._auth = {"Authorization": f"Bearer {self.api_key}"}
        else:
            self.endpoint = cfg.azure_endpoint.strip().rstrip("/")
            self.api_key = cfg.azure_api_key.strip()
            self.deployment = (model or cfg.azure_deployment).strip()
            self.api_version = cfg.azure_api_version.strip()
            self.style = detect_style(self.endpoint, cfg.azure_api_style)
            self._auth = {"api-key": self.api_key}
        parts = urllib.parse.urlsplit(self.endpoint)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.path = parts.path.rstrip("/")
        self.temperature = cfg.llm_temperature
        self.reasoning_effort = cfg.llm_reasoning_effort
        self.max_tokens = cfg.llm_max_output_tokens
        self.timeout = cfg.llm_timeout
        self.http = http
        self._dropped: set[str] = set()
        self._token_key = "max_completion_tokens"
        self._lock = threading.Lock()
        self.usage = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0}

    @property
    def label(self) -> str:
        if self.provider == "bedrock":
            return f"Bedrock model '{self.deployment}'"
        if self.provider == "openai":
            return f"OpenAI model '{self.deployment}'"
        return f"Azure deployment '{self.deployment}'"

    # ---- URL and request shape -------------------------------------------------------------------
    @property
    def url(self) -> str:
        style = self.style
        if self.provider in BEARER_PROVIDERS:
            if self.path.endswith(("/chat/completions", "/responses")):
                return self.endpoint  # already a full URL
            return self.endpoint + ("/responses" if style == "responses" else "/chat/completions")
        if style == "responses":
            if "/openai/v1" in self.path or not self.path.endswith("/responses"):
                return self.origin + "/openai/v1/responses"
            url = self.origin + self.path  # older preview Responses API needs an api-version
            return url + ("?api-version=" + self.api_version if self.api_version else "")
        if style == "v1":
            return self.origin + "/openai/v1/chat/completions"
        if style == "full_url":
            url = self.endpoint
            if "api-version=" not in url and "/openai/v1/" not in url and self.api_version:
                url += ("&" if "?" in url else "?") + "api-version=" + self.api_version
            return url
        if style == "inference":
            return f"{self.origin}{self.path}/chat/completions?api-version={self.api_version or '2024-05-01-preview'}"
        deployment = urllib.parse.quote(self.deployment, safe="")
        return f"{self.origin}/openai/deployments/{deployment}/chat/completions?api-version={self.api_version}"

    def _needs_model_field(self) -> bool:
        return self.provider in BEARER_PROVIDERS or self.style in ("v1", "responses", "inference") or (
            self.style == "full_url" and "/deployments/" not in self.endpoint)

    def _body(self, messages: list[dict], json_mode: bool, tokens: int, dropped: set[str], token_key: str) -> dict:
        if self.style == "responses":
            system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
            items = [{"role": m["role"], "content": m["content"]} for m in messages if m["role"] != "system"]
            body: dict = {"model": self.deployment, "input": items, "max_output_tokens": tokens}
            if system:
                body["instructions"] = system
            if "store" not in dropped:
                body["store"] = False
            if json_mode and "text" not in dropped:
                body["text"] = {"format": {"type": "json_object"}}
            if self.temperature is not None and "temperature" not in dropped:
                body["temperature"] = self.temperature
            if self.reasoning_effort and "reasoning" not in dropped:
                body["reasoning"] = {"effort": self.reasoning_effort}
            return body
        body = {"messages": messages, token_key: tokens}
        if self._needs_model_field():
            body["model"] = self.deployment
        if self.temperature is not None and "temperature" not in dropped:
            body["temperature"] = self.temperature
        if self.reasoning_effort and "reasoning_effort" not in dropped:
            body["reasoning_effort"] = self.reasoning_effort
        if json_mode and "response_format" not in dropped:
            body["response_format"] = {"type": "json_object"}
        return body

    def _parse(self, data: dict) -> tuple[str, str, int, int]:
        """(text, finish reason, input tokens, output tokens) for either API."""
        usage = data.get("usage") or {}
        if self.style == "responses":
            texts = []
            for item in data.get("output") or []:
                if item.get("type") != "message":
                    continue
                for part in item.get("content") or []:
                    if part.get("type") in ("output_text", "text") and part.get("text"):
                        texts.append(part["text"])
            text = "".join(texts) or str(data.get("output_text") or "")
            reason = ((data.get("incomplete_details") or {}).get("reason") or "")
            finish = {"max_output_tokens": "length", "content_filter": "content_filter"}.get(reason, "stop")
            return text, finish, int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content") or ""
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        return (content, choice.get("finish_reason") or "stop",
                int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))

    def _adapt(self, low: str, body: dict) -> bool:
        """Learn from a 400 which parameter this model rejects. True if a retry makes sense."""
        changed = False
        unsupported = any(w in low for w in _UNSUPPORTED_WORDS)
        with self._lock:
            if self.style != "responses":
                if unsupported and "max_completion_tokens" in low and self._token_key == "max_completion_tokens":
                    self._token_key, changed = "max_tokens", True
                elif unsupported and "'max_tokens'" in low and self._token_key == "max_tokens":
                    self._token_key, changed = "max_completion_tokens", True
                params = ("temperature", "reasoning_effort", "response_format")
            else:
                params = ("temperature", "reasoning", "store")
            for param in params:
                if param in low and param in body and param not in self._dropped:
                    self._dropped.add(param)
                    changed = True
            if self.style == "responses" and "text" in body and "text" not in self._dropped and (
                    "text.format" in low or "json_object" in low):
                self._dropped.add("text")
                changed = True
            if self.provider != "bedrock" and self.style in _CHAT_STYLES and any(h in low for h in _USE_RESPONSES_HINTS):
                self.style = "responses"  # this model only speaks the Responses API
                changed = True
        return changed

    def _key_name(self) -> str:
        return {"openai": "OPENAI_API_KEY", "bedrock": "BEDROCK_API_KEY"}.get(self.provider, "AZURE_OPENAI_API_KEY")

    # ---- calls -------------------------------------------------------------------------------------
    def chat(self, messages: list[dict], *, json_mode: bool = False, max_tokens: int | None = None) -> str:
        tokens = max_tokens or self.max_tokens
        who = {"openai": "OpenAI", "bedrock": "Bedrock"}.get(self.provider, "Azure")
        for attempt in range(8):
            with self._lock:
                dropped = set(self._dropped)
                token_key = self._token_key
            body = self._body(messages, json_mode, tokens, dropped, token_key)
            url = self.url
            try:
                # retries=0: this loop handles 429/5xx itself, so quota errors are seen immediately
                resp = self.http.request("POST", url, headers=dict(self._auth), json_body=body,
                                         timeout=self.timeout, retries=0, allow_status=range(400, 600))
            except NetworkError as err:
                if attempt < 3:
                    time.sleep(3 + 2 * attempt)
                    continue
                raise LLMError(f"cannot reach {who}: {err}") from err

            status = resp.status
            if status == 200:
                text, finish, tin, tout = self._parse(resp.json())
                with self._lock:
                    self.usage["calls"] += 1
                    self.usage["prompt_tokens"] += tin
                    self.usage["completion_tokens"] += tout
                if finish == "content_filter":
                    raise LLMError(f"blocked by the {who} content filter")
                if text.strip():
                    return text
                if finish == "length" and tokens < 32000:
                    tokens *= 2  # reasoning models can spend the whole budget thinking
                    continue
                raise LLMError("the model returned an empty answer")

            message = _error_message(resp)
            low = message.lower()
            where = url.split("?")[0]
            if status in (400, 404) and self._adapt(low, body):
                continue
            if status == 400:
                limit = re.search(r"at most (\d+) (?:completion|output) tokens|maximum of (\d+)", low)
                if limit and "token" in low:
                    cap = int(limit.group(1) or limit.group(2))
                    if 256 <= cap < tokens:
                        tokens = cap
                        continue
                if "content_filter" in low or "responsibleaipolicyviolation" in low:
                    raise LLMError(f"blocked by the {who} content filter")
                raise LLMConfigError(f"{who} rejected the request (400) at {where}: {message[:300]}")
            if status in (401, 403):
                extra = ""
                if self.provider == "azure":
                    extra = " and that the key belongs to this endpoint's resource"
                elif self.provider == "bedrock":
                    extra = f" and that it is a Bedrock API key for {self.origin.split('//')[-1]}"
                raise LLMConfigError(f"{who} refused the key (HTTP {status}) at {where}: check {self._key_name()}{extra}")
            if status == 404:
                if self.provider == "bedrock":
                    raise LLMConfigError(
                        f"Bedrock returned 404 for model '{self.deployment}' at {where}: check that BEDROCK_MODEL is a "
                        "model id your account can invoke in this region (cross-region inference profiles look like "
                        f"'in.moonshotai.kimi-k3.1') and that BEDROCK_REGION is right. Bedrock said: {message[:200]}")
                if self.provider == "openai":
                    raise LLMConfigError(f"OpenAI returned 404 for model '{self.deployment}': check OPENAI_MODEL is a model "
                                         f"your account can use (platform.openai.com > Models). OpenAI said: {message[:200]}")
                raise LLMConfigError(
                    f"Azure returned 404 for {where} with deployment '{self.deployment}'. Check that "
                    "AZURE_OPENAI_DEPLOYMENT is the deployment name shown in Azure AI Foundry > Deployments "
                    f"and that AZURE_OPENAI_ENDPOINT is your resource URL. Azure said: {message[:200]}")
            if status == 429 and ("insufficient_quota" in low or "exceeded your current quota" in low):
                raise LLMConfigError(f"{who} says the account has no quota left (add credit or check billing): {message[:200]}")
            if status in (408, 409, 429, 500, 502, 503, 504):
                retry_after = resp.headers.get("retry-after")
                try:
                    delay = float(retry_after) if retry_after else 0.0
                except ValueError:
                    delay = 0.0
                delay = min(60.0, max(delay, 2 ** min(attempt, 5) + random.random()))
                log.debug("%s %s, waiting %.0fs", who, status, delay)
                time.sleep(delay)
                continue
            raise LLMError(f"{who} error {status} at {where}: {message[:300]}")
        raise LLMError(f"{who} kept failing after several retries")

    def chat_json(self, system: str, user: str, *, max_tokens: int | None = None) -> dict:
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        text = self.chat(messages, json_mode=True, max_tokens=max_tokens)
        result = parse_json_object(text)
        if result is None:
            messages += [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "That was not a valid JSON object. Reply again with only the JSON object."},
            ]
            result = parse_json_object(self.chat(messages, json_mode=True, max_tokens=max_tokens))
        if result is None:
            raise LLMError("the model did not return valid JSON")
        return result

    def preflight(self) -> None:
        """One tiny call so a wrong endpoint, key or model stops the run before any real work."""
        try:
            out = self.chat_json("You reply with JSON only.", 'Return exactly this JSON object: {"ok": true}',
                                 max_tokens=1000)
        except LLMConfigError:
            raise
        except LLMError as err:
            raise LLMConfigError(f"test call to the LLM failed: {err}") from err
        if out.get("ok") is not True:
            raise LLMConfigError(f"test call to the LLM gave an unexpected answer: {str(out)[:200]}")


AzureChat = ChatClient  # older name, kept so existing imports keep working


def _error_message(resp) -> str:
    try:
        data = resp.json()
    except (ValueError, UnicodeDecodeError):
        return resp.text()[:500]
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return " ".join(str(err.get(k, "")) for k in ("code", "param", "message") if err.get(k)).strip()
    return json.dumps(data)[:500]
