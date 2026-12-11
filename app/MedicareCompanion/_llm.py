
import os
import re
import sys
import logging
import httpx

try:
    import tiktoken
    _ENCODING = tiktoken.get_encoding("cl100k_base")
except Exception:
    tiktoken = None
    _ENCODING = None


from app.config import Config
global_config = Config()

logger = logging.getLogger(__name__)


def _embed_dbg(message: str) -> None:
    """Emit an embeddings proof line to stderr AND to MEDICARE_DEBUG_FILE.

    router.py's `_dbg` (which `--debug-file` feeds) lives in another module and
    only logs what the router itself calls. This mirrors its file-append
    behavior so embedding-routing proof shows up in the SAME debug file when
    MEDICARE_DEBUG_FILE is set (e.g. `--serve --debug-file ...`), not just on
    stderr. Always logs via the module logger too."""
    logger.info(message)
    print(message, file=sys.stderr, flush=True)
    file_path = os.getenv("MEDICARE_DEBUG_FILE", "").strip()
    if file_path:
        try:
            with open(file_path, "a", encoding="utf-8") as fh:
                fh.write(message + "\n")
        except Exception as e:  # never let logging break the request path
            print(f"[_embed_dbg] could not write to {file_path}: {e}", file=sys.stderr, flush=True)


envlbl_ = global_config.ENVLBL
nexus_completions_url = global_config.APP_NEXUS_COMPLETIONS_URL
nexus_api_key = global_config.APP_STATS_API_KEY

# The Nexus gateway exposes embeddings as a SIBLING of the completions route:
# the same base URL with the trailing "/completions" segment swapped for
# "/embeddings". (There is no separate embeddings URL in config — it is
# derived, exactly like app/dmss/_embed.py does it.) Embeddings do NOT go
# through the chat /completions endpoint; they have their own path.
nexus_embeddings_url = (
    nexus_completions_url.replace("/completions", "/embeddings")
    if nexus_completions_url else ""
)
# Model name the gateway routes to. Must be the SAME model the Searchlight
# index was built with (process_searchlight.py → text-embedding-ada-002),
# or the query vector won't be comparable to the stored content_vector.
embedding_model_name = global_config.DEPLOYMENT_NAME_EMBED


def _estimate_text_tokens(text: str) -> int:
    """Best-effort token count for a single string (debug/logging only)."""
    if not text:
        return 0
    if _ENCODING is not None:
        try:
            return len(_ENCODING.encode(text))
        except Exception:
            pass
    # Fallback: ~4 chars per token is a reasonable rough estimate for English text.
    return max(1, len(text) // 4)


def estimate_prompt_tokens(messages) -> int:
    """
    Best-effort estimate of the prompt token count for a list of chat
    messages (debug/logging only — NOT used for request sizing/limits).
    Uses the cl100k_base tokenizer (tiktoken) when available, plus a small
    per-message overhead allowance; falls back to a rough chars/4 estimate
    if tiktoken is unavailable.
    """
    total = 0
    for m in messages:
        content = getattr(m, "content", "") or ""
        total += _estimate_text_tokens(content) + 4  # per-message role/formatting overhead
    return total


class LLMInvocationError(Exception):
    """
    Raised when the completions endpoint responds successfully (HTTP 200) but
    the payload itself reports a failure — e.g. `{"completion": {"error": ...,
    "final_result": None, "prompt": [...]}}` when the request exceeded the
    model's token limit. Without this, `_extract_llm_text` had no matching
    branch for that shape and fell through to `str(resp_json)`, which dumped
    the ENTIRE raw payload — including the full system prompt, member data,
    and every retrieved document — back to the caller as if it were the
    model's answer. Callers must catch this and show a short, generic message
    instead of the raw error/payload.
    """
    def __init__(self, message: str, raw_response: dict = None):
        super().__init__(message)
        self.message = message
        self.raw_response = raw_response or {}
        self.is_token_limit = bool(re.search(r'token limit exceeded', message, re.IGNORECASE))
        # When the gateway reports a token-limit failure it embeds the actual
        # request token count and the model's limit in the message text, e.g.
        # "128000 Token limit exceeded (your token count: 134214)" — parse both
        # out so callers can log the REAL token count that caused the failure,
        # not just an estimate.
        self.token_limit = None
        self.actual_tokens = None
        limit_match = re.search(r'([\d,]+)\s+Token limit exceeded', message, re.IGNORECASE)
        if limit_match:
            self.token_limit = int(limit_match.group(1).replace(',', ''))
        actual_match = re.search(r'token count:\s*([\d,]+)', message, re.IGNORECASE)
        if actual_match:
            self.actual_tokens = int(actual_match.group(1).replace(',', ''))

# Simple wrapper classes for LangChain compatibility
class SystemMessage:
    def __init__(self, content: str):
        self.content = content
        self.type = "system"

class HumanMessage:
    def __init__(self, content: str):
        self.content = content
        self.type = "human"

class MockResponse:
    def __init__(self, content: str):
        self.content = content

class AIMessage:
    def __init__(self, content: str, raw_response: dict = None):
        self.content = content
        self.raw_response = raw_response or {}
        
        # Extract common metadata if available
        self.model = self.raw_response.get('model', 'unknown')
        self.usage = self.raw_response.get('usage', {})
        self.finish_reason = self.raw_response.get('finish_reason', 'unknown')
        self.response_id = self.raw_response.get('id', '')
        self.created = self.raw_response.get('created', '')
        
        # KP AI Gateway specific fields
        self.final_result = self.raw_response.get('final_result', '')
        self.status = self.raw_response.get('status', '')
        self.request_id = self.raw_response.get('request_id', '')
        
        # OpenAI-style fields if present
        if 'choices' in self.raw_response and self.raw_response['choices']:
            choice = self.raw_response['choices'][0]
            self.finish_reason = choice.get('finish_reason', 'unknown')
            if 'message' in choice:
                self.role = choice['message'].get('role', 'assistant')
    
    def __str__(self):
        return self.content
    
    def get_metadata(self):
        """Get all metadata as dictionary"""
        return {
            'model': self.model,
            'usage': self.usage,
            'finish_reason': self.finish_reason,
            'response_id': self.response_id,
            'created': self.created,
            'status': self.status,
            'request_id': self.request_id,
            'raw_response_keys': list(self.raw_response.keys())
        }

def _msg_to_dict(msg):
    # Support LangChain + custom messages
    if hasattr(msg, "type") and hasattr(msg, "content"):
        role = msg.type
        if role == "human":
            role = "user"
        elif role == "ai":
            role = "assistant"
        return {"role": role, "content": msg.content}
    if hasattr(msg, "role") and hasattr(msg, "content"):
        return {"role": msg.role, "content": msg.content}
    
    role = "user"
    if isinstance(msg, SystemMessage):
        role = "system"
    elif isinstance(msg, AIMessage):
        role = "assistant"
    return {"role": role, "content": msg.content}


def _extract_llm_content(resp_json):
    if isinstance(resp_json, dict):
        if "choices" in resp_json and resp_json["choices"]:
            choice = resp_json["choices"][0]
            return choice.get("message", {}).get("content") or choice.get("text", "")
        if "content" in resp_json:
            return resp_json["content"]
        if "response" in resp_json:
            return resp_json["response"]
    return str(resp_json)

async def invoke_llm(messages, 
                     model="gpt-4o-aisvc", 
                     temperature=0.3, 
                     max_tokens=16000, 
                     nuid="", 
                     teamName="", 
                     assistantName="Insight360",
                     event="", 
                     sessionId="",
                     usage_sink: dict = None):
    """
    `usage_sink`, when passed a dict, is populated with token-count info for
    this single call (debug/logging only, never used for request sizing):
    `model`, `status` ("ok"|"error"), `prompt_tokens`, `completion_tokens`,
    `total_tokens`, `prompt_tokens_estimated` / `completion_tokens_estimated`
    (True when the gateway didn't return real usage and these are tiktoken/
    char-based estimates instead), and — on a token-limit failure —
    `token_limit` and `error`. Real usage from the gateway (when present) is
    always preferred over the estimate.
    """
    payload = {
        "messages": [_msg_to_dict(m) for m in messages],
        "nuid": nuid,
        "teamName": teamName,
        "assistantName": assistantName,
        "event": event,
        "sessionId": sessionId,
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    if usage_sink is not None:
        usage_sink["model"] = model
        usage_sink["estimated_prompt_tokens"] = estimate_prompt_tokens(messages)

    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(
            nexus_completions_url,
            json=payload,
            headers={"Content-Type": "application/json", "x-api-key": nexus_api_key}
        )
    resp.raise_for_status()
    data = resp.json()

    # Detect an explicit error in the payload BEFORE attempting text
    # extraction, so a failure (e.g. token-limit-exceeded) never falls
    # through to the "stringify the whole response" last resort below —
    # that would leak the full prompt/context back as the "answer".
    error_message = None
    if isinstance(data, dict):
        completion = data.get("completion")
        if isinstance(completion, dict) and completion.get("error"):
            error_message = str(completion["error"])
        elif data.get("error"):
            error_message = str(data["error"])
    if error_message:
        exc = LLMInvocationError(error_message, raw_response=data)
        if usage_sink is not None:
            usage_sink["status"] = "error"
            usage_sink["error"] = error_message
            if exc.actual_tokens is not None:
                usage_sink["prompt_tokens"] = exc.actual_tokens
                usage_sink["prompt_tokens_estimated"] = False
            else:
                usage_sink["prompt_tokens"] = usage_sink.get("estimated_prompt_tokens")
                usage_sink["prompt_tokens_estimated"] = True
            if exc.token_limit is not None:
                usage_sink["token_limit"] = exc.token_limit
        raise exc

    result = _extract_llm_text(data)
    # Final safety net: always return a string
    if not isinstance(result, str):
        result = str(result)

    if usage_sink is not None:
        usage_sink["status"] = "ok"
        usage = None
        if isinstance(data, dict):
            usage = data.get("usage")
            if not usage and isinstance(data.get("completion"), dict):
                usage = data["completion"].get("usage")
        if isinstance(usage, dict):
            usage_sink["prompt_tokens"] = usage.get("prompt_tokens", usage.get("input_tokens"))
            usage_sink["completion_tokens"] = usage.get("completion_tokens", usage.get("output_tokens"))
            usage_sink["total_tokens"] = usage.get("total_tokens")
        if usage_sink.get("prompt_tokens") is None:
            usage_sink["prompt_tokens"] = usage_sink.get("estimated_prompt_tokens")
            usage_sink["prompt_tokens_estimated"] = True
        else:
            usage_sink["prompt_tokens_estimated"] = False
        if usage_sink.get("completion_tokens") is None:
            usage_sink["completion_tokens"] = _estimate_text_tokens(result)
            usage_sink["completion_tokens_estimated"] = True
        else:
            usage_sink["completion_tokens_estimated"] = False

    return result
    # return _extract_llm_content(resp.json())


def _extract_llm_text(resp_json) -> str:
    """Safely extract the LLM text from the completions endpoint response."""
    if isinstance(resp_json, str):
        return resp_json

    if not isinstance(resp_json, dict):
        return str(resp_json)

    completion = resp_json.get("completion")
    if isinstance(completion, str):
        return completion

    if isinstance(completion, dict):
        # Try final_result first
        final_result = completion.get("final_result")
        if final_result and isinstance(final_result, str):
            return final_result

        # Try choices
        choices = completion.get("choices") or []
        if choices and isinstance(choices, list):
            msg = choices[0].get("message", {})
            if isinstance(msg, dict) and msg.get("content"):
                return str(msg["content"])

    # Fallback: top-level choices
    choices = resp_json.get("choices") or []
    if choices and isinstance(choices, list):
        msg = choices[0].get("message", {})
        if isinstance(msg, dict) and msg.get("content"):
            return str(msg["content"])

    # Last resort: the response didn't match any known success shape and had
    # no explicit "error" key either (that case is already raised above as
    # LLMInvocationError). Rather than stringifying the whole payload — which
    # would include the prompt/messages we sent — fail loudly and let the
    # caller show a generic error instead of leaking context.
    raise LLMInvocationError(
        "The completions endpoint returned an unrecognized response shape.",
        raw_response=resp_json,
    )


def embed(text: str, model: str = None) -> list:
    """Generate an embedding vector for `text` via the Nexus OS gateway.

    Uses the SAME gateway (base URL + x-api-key) as invoke_llm, but hits the
    sibling "/embeddings" route instead of "/completions". Returns the raw
    float vector (list[float]).

    This is synchronous on purpose: the Searchlight retrieval path in
    medicare_search.py is sync, and embeddings are a single fast call. It
    mirrors the proven request/response handling in app/dmss/_embed.py so the
    various gateway response shapes are all handled.
    """
    if not nexus_embeddings_url:
        raise ValueError("Missing required config: APP_NEXUS_COMPLETIONS_URL (needed to derive the embeddings URL)")
    if not nexus_api_key:
        raise ValueError("Missing required config: APP_STATS_API_KEY")

    used_model = model or embedding_model_name
    payload = {
        "nuid": "medicare-companion-system",
        "teamName": "medicare-companion",
        "assistantName": "MedicareCompanion",
        "content": text,
        "event": "medicare_companion_embedding",
        "sessionId": "medicare-companion-session",
        "model": used_model,
    }

    # Proof-of-routing log: shows the ACTUAL endpoint this call hits so you can
    # confirm it's the Nexus OS /embeddings route (NOT the Azure OpenAI
    # endpoint). Logs the URL and model only — never the api key or full text.
    _embed_dbg(
        f"Nexus embeddings call — endpoint={nexus_embeddings_url} "
        f"model={used_model} content_chars={len(text or '')}"
    )

    with httpx.Client(timeout=60) as client:
        resp = client.post(
            nexus_embeddings_url,
            json=payload,
            headers={"Content-Type": "application/json", "x-api-key": nexus_api_key},
        )
    resp.raise_for_status()
    data = resp.json()

    vector = _extract_embedding(data)
    # Confirms a real vector came back FROM the Nexus endpoint (dimension +
    # first few values), so a 200 that returned the wrong shape can't masquerade
    # as success. 1536 dims = text-embedding-ada-002, which must match the index.
    _embed_dbg(
        f"Nexus embeddings OK — endpoint={nexus_embeddings_url} "
        f"model={used_model} dim={len(vector)} "
        f"sample={[round(float(v), 5) for v in vector[:3]]}"
    )
    return vector


def _extract_embedding(data) -> list:
    """Pull the float vector out of whatever shape the gateway returns.

    Handles OpenAI-style {"data": [{"embedding": [...]}]}, a flat
    {"embedding": [...]}, and the nested {"completion": {...}} wrappers the
    Nexus gateway sometimes uses.
    """
    if not isinstance(data, dict):
        raise ValueError("Unexpected Nexus embeddings response: top-level JSON is not an object")

    # OpenAI-style: {"data": [{"embedding": [...]}]}
    items = data.get("data")
    if isinstance(items, list) and items and isinstance(items[0], dict):
        embedding = items[0].get("embedding")
        if isinstance(embedding, list):
            return embedding

    # Flat: {"embedding": [...]}
    embedding = data.get("embedding")
    if isinstance(embedding, list):
        return embedding

    # Nested completion wrapper: {"completion": {...}}
    completion = data.get("completion")
    if isinstance(completion, dict):
        embedding = completion.get("embedding")
        if isinstance(embedding, list):
            return embedding
        completion_data = completion.get("data")
        if isinstance(completion_data, list) and completion_data and isinstance(completion_data[0], dict):
            embedding = completion_data[0].get("embedding")
            if isinstance(embedding, list):
                return embedding

    raise ValueError(f"Unexpected Nexus embeddings response format. Keys: {list(data.keys())}")