
import httpx


from app.config import Config
global_config = Config()

envlbl_ = global_config.ENVLBL
nexus_completions_url = global_config.APP_NEXUS_COMPLETIONS_URL
nexus_api_key = global_config.APP_STATS_API_KEY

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
                     sessionId=""):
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
    async with httpx.AsyncClient(timeout=180) as client:
        resp = await client.post(
            nexus_completions_url,
            json=payload,
            headers={"Content-Type": "application/json", "x-api-key": nexus_api_key}
        )
    resp.raise_for_status()
    data = resp.json()
    result = _extract_llm_text(data)
    # Final safety net: always return a string
    if not isinstance(result, str):
        result = str(result)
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

    # Last resort: stringify the whole response
    return str(resp_json)