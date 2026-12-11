"""
Modularized LLM client for CASA test data generation.
This is a dedicated copy with enhanced error handling and logging for test data workflows.
"""
import httpx
import logging
import asyncio

from app.config import Config

logger = logging.getLogger(__name__)

# Load configuration at module initialization
global_config = Config()
nexus_completions_url = global_config.APP_NEXUS_COMPLETIONS_URL
nexus_api_key = global_config.APP_STATS_API_KEY

# Log configuration status on module load
logger.info("CASA LLM Module initialized")
if nexus_completions_url:
    env_label = "UAT" if "uat" in nexus_completions_url.lower() else "DEV"
    logger.info("  ✓ Nexus URL configured (%s): %s", env_label, nexus_completions_url[:60] + "...")
    
    # Suggest UAT endpoint if using dev
    if "dev" in nexus_completions_url.lower():
        logger.info("  💡 Tip: If DEV Nexus is down, you can try UAT endpoint in config/config.properties")
else:
    logger.warning("  ⚠️  Nexus URL not configured - update config/config.properties")

DEFAULT_TIMEOUT = httpx.Timeout(connect=30.0, read=300.0, write=60.0, pool=60.0)
MAX_RETRIES = 5  # Increased from 3 to handle temporary 502s
INITIAL_BACKOFF_SECONDS = 2.0  # Increased from 1.5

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
        self.model = raw_response.get('model', 'unknown')
        self.usage = raw_response.get('usage', {})
        self.finish_reason = raw_response.get('finish_reason', 'unknown')
        self.response_id = raw_response.get('id', '')
        self.created = raw_response.get('created', '')
        
        # KP AI Gateway specific fields
        self.final_result = raw_response.get('final_result', '')
        self.status = raw_response.get('status', '')
        self.request_id = raw_response.get('request_id', '')
        
        # OpenAI-style fields if present
        if 'choices' in raw_response and raw_response['choices']:
            choice = raw_response['choices'][0]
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


async def invoke_llm(messages, 
                     model="gpt-4o-aisvc", 
                     temperature=0.3, 
                     max_tokens=16000, 
                     nuid="casa-testdata", 
                     teamName="CASA", 
                     assistantName="TestDataGen",
                     event="test_data_generation", 
                     sessionId="casa-testdata-session",
                     timeout_seconds: float | None = None,
                     max_retries: int | None = None):
    """
    Call Nexus completions endpoint for CASA test data generation.
    
    Raises ValueError if URL is not properly configured.
    """
    if not nexus_completions_url:
        raise ValueError(
            "APP_NEXUS_COMPLETIONS_URL not configured. "
            "Set it in config/config.properties and restart the application."
        )
    
    if not (nexus_completions_url.startswith("http://") or nexus_completions_url.startswith("https://")):
        raise ValueError(
            f"APP_NEXUS_COMPLETIONS_URL must start with http:// or https://. "
            f"Got: {nexus_completions_url}"
        )
    
    # Nexus endpoint commonly requires non-empty metadata fields in many flows.
    # Use safe defaults and drop truly empty optional fields.
    payload = {
        "messages": [_msg_to_dict(m) for m in messages],
        "nuid": nuid or "casa-testdata",
        "teamName": teamName or "CASA",
        "assistantName": assistantName or "TestDataGen",
        "event": event or "test_data_generation",
        "sessionId": sessionId or "casa-testdata-session",
        "model": model,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }

    payload = {k: v for k, v in payload.items() if v not in (None, "")}

    effective_timeout = DEFAULT_TIMEOUT if timeout_seconds is None else httpx.Timeout(
        connect=30.0,
        read=float(timeout_seconds),
        write=60.0,
        pool=60.0,
    )
    effective_retries = MAX_RETRIES if max_retries is None else max(1, int(max_retries))

    last_exc = None
    for attempt in range(1, effective_retries + 1):
        try:
            logger.info(
                "[CASA-LLM] Attempt %d/%d: Calling %s", 
                attempt, effective_retries, nexus_completions_url.split('/')[-1]
            )
            async with httpx.AsyncClient(timeout=effective_timeout) as client:
                resp = await client.post(
                    nexus_completions_url,
                    json=payload,
                    headers={"Content-Type": "application/json", "x-api-key": nexus_api_key}
                )
            
            # Check for 502 Bad Gateway (temporary service issue)
            if resp.status_code == 502:
                last_exc = httpx.HTTPStatusError(
                    "502 Bad Gateway - Nexus service temporarily unavailable",
                    request=resp.request,
                    response=resp
                )
                if attempt == effective_retries:
                    logger.error(
                        "[CASA-LLM] ❌ Nexus returned 502 Bad Gateway after %d attempts.\n"
                        "           The Nexus service appears to be down or misconfigured.\n"
                        "           • Check if service is operational in DEV: https://dev-aiportal-web-2.aisvc.aksnp.azure.kp.org\n"
                        "           • Try UAT endpoint: https://uat-aiportal-web-2.aisvc.aksnp.azure.kp.org/api/nexus/completions\n"
                        "           • Verify API key in config/config.properties",
                        attempt
                    )
                    raise last_exc
                backoff = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
                logger.warning(
                    "[CASA-LLM] ⚠️  502 Bad Gateway (attempt %d/%d). Service may be restarting. Retrying in %.1fs...",
                    attempt, effective_retries, backoff
                )
                await asyncio.sleep(backoff)
                continue
            
            logger.info("[CASA-LLM] ✓ Status %d (attempt %d)", resp.status_code, attempt)
            break
            
        except (httpx.ReadTimeout, httpx.ConnectTimeout, httpx.ConnectError) as exc:
            last_exc = exc
            if attempt == effective_retries:
                logger.error(
                    "[CASA-LLM] ❌ Failed after %d attempts: %s",
                    attempt,
                    repr(exc),
                )
                raise
            backoff = INITIAL_BACKOFF_SECONDS * (2 ** (attempt - 1))
            logger.warning(
                "[CASA-LLM] ⚠️  Attempt %d/%d failed: %s. Retrying in %.1fs",
                attempt,
                effective_retries,
                type(exc).__name__,
                backoff,
            )
            await asyncio.sleep(backoff)

    if last_exc is not None and "resp" not in locals():
        raise last_exc

    try:
        resp.raise_for_status()
    except httpx.HTTPStatusError as exc:
        body_preview = (exc.response.text or "")[:500]
        logger.error(
            "[CASA-LLM] HTTP %d from Nexus. Body: %s",
            exc.response.status_code,
            body_preview,
        )
        raise

    data = resp.json()
    result = _extract_llm_text(data)
    # Final safety net: always return a string
    if not isinstance(result, str):
        result = str(result)
    logger.info("[CASA-LLM] ✓ Extracted response: %d chars", len(result))
    return result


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

    # Last resort: stringify the whole response
    return str(resp_json)
