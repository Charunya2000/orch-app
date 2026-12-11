import time
import logging
import httpx
from typing import Dict, Optional, List

from app.config import Config
global_config = Config()



class KPAIClient:
    def __init__(self, environment: str = 'dev', 
                 user_id: str = "case360_api_user", agent_id: str = "agent_case360_stimator", 
                 session_id: str = "case360_session_001", event: str = "case360_estimation",
                 host_system: str = "CASE360_API", user_name: str = "Case360 User", 
                 ip_address: str = "10.0.0.1", role: str = "user"):


        self.client_id = global_config.APG_CLIENT_ID
        self.client_secret = global_config.APG_CLIENT_SECRET
        self.client_domain = global_config.APIGEE_DOMAIN
        self.token_url = global_config.APIGEE_TOKEN_URL


        self.access_token = None
        self.refresh_token = None
        self.expires_at = 0  # epoch seconds

        
        self.user_id = user_id
        self.agent_id = agent_id
        self.session_id = session_id
        self.event = event
        self.host_system = host_system
        self.user_name = user_name
        self.ip_address = ip_address
        self.role = role
        
        self.chat_url = f"{self.client_domain}/api/itops/siae/kpaigateway/v1r/chat/completions"
        self.app_id = "APP-7232"


    async def authenticate(self) -> bool:
        """Obtain or refresh OAuth2 token."""
        now = time.time()

        # Reuse valid token (refresh 60s before expiry)
        if self.access_token and now < self.expires_at - 60:
            return True

        try:
            async with httpx.AsyncClient(timeout=30) as client:
                if self.refresh_token:
                    # Try refreshing first
                    logging.info("Refreshing access token...")
                    data = {
                        "grant_type": "refresh_token",
                        "refresh_token": self.refresh_token,
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                    }
                else:
                    # Normal client credentials grant
                    logging.info("Requesting new access token...")
                    data = {
                        "grant_type": "client_credentials",
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                    }

                response = await client.post(
                    self.token_url,
                    data=data,
                    headers={
                        "Accept": "application/json",
                        "Content-Type": "application/x-www-form-urlencoded",
                    }
                )

            if response.status_code == 200:
                token_data = response.json()
                self.access_token = token_data.get("access_token")
                self.refresh_token = token_data.get("refresh_token", self.refresh_token)
                expires_in = token_data.get("expires_in", 3600)
                self.expires_at = now + expires_in
                logging.info("Authentication successful. Token valid for %s seconds.", expires_in)
                return True

            else:
                logging.error(f"Auth failed: {response.status_code} - {response.text}")
                # If refresh failed, retry with client_credentials
                if self.refresh_token and response.status_code == 400:
                    logging.info("Refresh failed. Falling back to client_credentials.")
                    self.refresh_token = None
                    return await self.authenticate()

            return False

        except Exception as e:
            logging.exception(f"Auth error: {e}")
            return False

    async def chat_with_conversation(self, conversation, model="gpt-4o-aisvc", temperature=0.34, max_tokens=1000):
        if not await self.authenticate():
            logging.error("Failed to authenticate before sending chat request.")
            return {"error": "Authentication failed", "final_result": "Authentication failed"}

        payload = {
            "role": "both",
            "prompt": conversation,
            "user_id": self.user_id,
            "app_id": self.app_id,
            "agent_id": self.agent_id,
            "session_id": self.session_id,
            "event": self.event,
            "host_system": self.host_system,
            "user_name": self.user_name,
            "ip_address": self.ip_address,
            "model": model,
            "temperature": temperature,
            "max_tokens": max_tokens
        }

        async with httpx.AsyncClient(timeout=60) as client:
            response = await client.post(
                self.chat_url,
                json=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.access_token}"
                }
            )

        if response.status_code == 200:
            return response.json()
        else:
            return {"error": f"API Error {response.status_code}", "final_result": response.text}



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

class AIResponse:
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
    

class KPLLMWrapper:
    def __init__(self, environment: str = 'dev', 
                 max_tokens: int = 1000, temperature: float = 0.3, model: str = "gpt-4o-aisvc",
                 user_id: str = "case360_api_user", agent_id: str = "agent_case360_estimator", 
                 session_id: str = "case360_session_001", event: str = "case360_estimation",
                 host_system: str = "case360_API", user_name: str = "case360 User", 
                 ip_address: str = "10.0.0.1", role: str = "user"):
        
        self.client = KPAIClient(
            environment, user_id, agent_id, session_id, 
            event, host_system, user_name, ip_address, role
        )
        self.temperature = temperature
        self.model = model
        self.max_tokens = max_tokens

    async def ainvoke(self, messages: List) -> AIResponse:
        """Asynchronous version of invoke() using httpx.AsyncClient"""

        conversation = self._convert_messages_to_conversation(messages)
        
        if not self.client.access_token:
            await self.client.authenticate()  # Run sync auth in thread pool
        # Run chat in threadpool since client.chat_with_conversation uses requests (sync)
        full_response = await self.client.chat_with_conversation(
            conversation,
            self.model,
            self.temperature,
            self.max_tokens
        )

        
        content_text = self._extract_content(full_response)
        return AIResponse(content_text, raw_response=full_response)
    
    async def invoke(self, messages: List) -> AIResponse:
        conversation = self._convert_messages_to_conversation(messages)
        full_response = await self.client.chat_with_conversation(
            conversation=conversation,
            model=self.model, 
            temperature=self.temperature,
            max_tokens=self.max_tokens
        )
        content_text = self._extract_content(full_response)
        return AIResponse(content_text, raw_response=full_response)
    

    def _convert_messages_to_conversation(self, messages: List) -> List[Dict]:
        """Convert LangChain or custom messages to KP AI Gateway conversation format"""
        conversation = []
        # print(f"[CONVERT] Processing {len(messages)} messages")
        
        for i, msg in enumerate(messages):
            # Handle LangChain message objects or dicts
            role = None
            content = None

            # print(f"[CONVERT] Message {i}: type={type(msg)}, hasattr type={hasattr(msg, 'type')}, hasattr content={hasattr(msg, 'content')}")
            
            if hasattr(msg, "type"):  # LangChain 0.2+
                role = msg.type
                # Convert LangChain "human" to KP AI Gateway "user"
                if role == "human":
                    role = "user"
                content = msg.content
                # print(f"[CONVERT] Message {i}: Found type={role}, content='{content}'")
            elif hasattr(msg, "role") and hasattr(msg, "content"):
                role = msg.role
                content = msg.content
                # print(f"[CONVERT] Message {i}: Found role={role}, content='{content}'")
            elif isinstance(msg, dict) and "role" in msg:
                role = msg["role"]
                content = msg.get("content", "")
                # print(f"[CONVERT] Message {i}: Dict role={role}, content='{content}'")
            elif isinstance(msg, str):
                role = "user"
                content = msg
                # print(f"[CONVERT] Message {i}: String content='{content}'")
            else:
                pass
                # print(f"[CONVERT] Message {i}: UNRECOGNIZED FORMAT - {msg}")

            if role and content:
                conv_item = {"role": role, "content": content}
                conversation.append(conv_item)
                # print(f"[CONVERT] Message {i}: Added to conversation: {conv_item}")
            else:
                pass
                # print(f"[CONVERT] Message {i}: SKIPPED - role='{role}', content='{content}'")

        # print(f"[CONVERT] Final conversation: {conversation}")
        return conversation

    
    def _extract_content(self, full_response):
        """Extract content text from response"""
        content_text = ""
        if isinstance(full_response, dict):
            if 'final_result' in full_response:
                content_text = full_response['final_result']
            elif 'choices' in full_response and full_response['choices']:
                content_text = full_response['choices'][0].get('message', {}).get('content', '')
            elif 'response' in full_response:
                content_text = full_response['response']
            elif 'error' in full_response:
                content_text = full_response['final_result']
            else:
                content_text = str(full_response)
        else:
            content_text = str(full_response)
        
        return content_text


# Updated create_llm function with all configurable parameters
async def create_llm(max_tokens: int = 16000, temperature: float = 0.34, model: str = "gpt-4o-aisvc",
                     user_id: str = "case360_api_user", 
                     agent_id: str = "agent_case360_estimator", session_id: str = "case360_session_001", 
                     event: str = "case360_estimation", host_system: str = "case360_API", 
                     user_name: str = "case360 User", ip_address: str = "10.0.0.1", 
                     role: str = "user") -> Optional[KPLLMWrapper]:
    """Async factory for KP LLM"""
    try:
        logging.info("Initializing NexusOS Azure OpenAI")
        
        llm = KPLLMWrapper(
            # config=config,
            max_tokens=max_tokens,
            temperature=temperature,
            model=model,
            user_id=user_id,
            agent_id=agent_id,
            session_id=session_id,
            event=event,
            host_system=host_system,
            user_name=user_name,
            ip_address=ip_address,
            role=role
        )
        # print(f"Async KP LLM initialized: {model}, temp={temperature}, tokens={max_tokens}")
        logging.info(f"KP LLM initialized successfully. LLM URL: {llm.client.chat_url}")
        return llm
    except Exception as e:
        # print(f"Failed to initialize KP LLM: {e}")
        return None



async def main():
    llm = await create_llm()
    if not llm:
        # print("Failed to create LLM")
        return
    
    messages = [
        SystemMessage(content="You are a helpful AI assistant."),
        HumanMessage(content="What is LLM?")
    ]
    
    response = await llm.ainvoke(messages)
    # print(response.content.strip())


if __name__ == "__main__":
    import anyio
    anyio.run(main)