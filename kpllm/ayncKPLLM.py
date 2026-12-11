# Simple ROM Search Test
import sys
import os
import requests
import json
from typing import Dict, Any, Optional, List

import httpx
import asyncio
from typing import Dict, Any, Optional, List

import logging

# Add parent directories to path
#sys.path.append(os.path.dirname(os.path.dirname(os.path.dirname(__file__))))


def load_config():
    """Load config from properties file"""
    config = {}
    config_path = "_config/config.properties"
    
    try:
        with open(config_path, 'r') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#'):
                    key, value = line.split('=', 1)
                    config[key.strip()] = value.strip()
        return config
    except Exception as e:
        # print(f"Config error: {e}")
        return {}





class KPAIClient:
    def __init__(self, config: Dict[str, str], environment: str = "dev", 
                 user_id: str = "rom_api_user", agent_id: str = "agent_rom_estimator", 
                 session_id: str = "rom_session_001", event: str = "rom_estimation",
                 host_system: str = "ROM_API", user_name: str = "ROM User", 
                 ip_address: str = "10.0.0.1", role: str = "user"):
        
        self.client_id = config['APG_CLIENT_ID']
        self.client_secret = config['APG_CLIENT_SECRET']
        self.token_url = "https://fam-uat.kp.org/as/token.oauth2"
        self.access_token = None
        
        self.user_id = user_id
        self.agent_id = agent_id
        self.session_id = session_id
        self.event = event
        self.host_system = host_system
        self.user_name = user_name
        self.ip_address = ip_address
        self.role = role
        
        if environment == "qa":
            self.chat_url = "https://api-gtwy-dev.kp.org/api/itops/siae/kpaigateway/v1r/chat/completions"
            self.app_id = "APP-7232"
        else:
            self.chat_url = "https://api-gtwy-qa.kp.org/api/itops/siae/kpaigateway/v1r/chat/completions"
            self.app_id = "APP-7232"

    async def authenticate(self) -> bool:
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    self.token_url,
                    data={'grant_type': 'client_credentials'},
                    headers={
                        'Accept': 'application/json',
                        'Content-Type': 'application/x-www-form-urlencoded'
                    },
                    auth=(self.client_id, self.client_secret)
                )
            
            if response.status_code == 200:
                self.access_token = response.json().get('access_token')
                return bool(self.access_token)
            else:
                pass
                # print(f"Auth failed: {response.status_code} - {response.text}")
            return False
        except Exception as e:
            # print(f"Auth error: {e}")
            return False

    async def chat_with_conversation(
        self,
        conversation: List[Dict],
        model: str = "gpt-4o",
        temperature: float = 0.34,
        max_tokens: int = 1000
    ) -> dict:
        # if not self.access_token:
        #     await self.authenticate()  # make authenticate async

        if not self.access_token and not self.authenticate():
            logging.info("Failed to authenticate LLM")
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
                    'Content-Type': 'application/json',
                    'Authorization': f'Bearer {self.access_token}'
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
    def __init__(self, config: Dict[str, str], environment: str = "dev", 
                 max_tokens: int = 1000, temperature: float = 0.34, model: str = "gpt-4o",
                 user_id: str = "rom_api_user", agent_id: str = "agent_rom_estimator", 
                 session_id: str = "rom_session_001", event: str = "rom_estimation",
                 host_system: str = "ROM_API", user_name: str = "ROM User", 
                 ip_address: str = "10.0.0.1", role: str = "user"):
        
        self.client = KPAIClient(
            config, environment, user_id, agent_id, session_id, 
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
    
    # def _convert_messages_to_conversation(self, messages: List) -> List[Dict]:
    #     """Convert LangChain messages to KP AI Gateway conversation format"""
    #     conversation = []
        
    #     for msg in messages:
    #         if isinstance(msg, SystemMessage):
    #             conversation.append({
    #                 "role": "system",
    #                 "content": msg.content
    #             })
    #         elif isinstance(msg, HumanMessage):
    #             if isinstance(msg.content, list):
    #                 # Handle complex content (like image + text)
    #                 conversation.append({
    #                     "role": "user", 
    #                     "content": msg.content  # Pass the full complex content as-is
    #                 })
    #             else:
    #                 # Simple text content
    #                 conversation.append({
    #                     "role": "user",
    #                     "content": msg.content
    #                 })
        
    #     return conversation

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
async def create_llm(max_tokens: int = 16000, temperature: float = 0.34, model: str = "gpt-4o",
                     environment: str = "dev", user_id: str = "rom_api_user", 
                     agent_id: str = "agent_rom_estimator", session_id: str = "rom_session_001", 
                     event: str = "rom_estimation", host_system: str = "ROM_API", 
                     user_name: str = "ROM User", ip_address: str = "10.0.0.1", 
                     role: str = "user") -> Optional[KPLLMWrapper]:
    """Async factory for KP LLM"""
    try:
        config = load_config()
        if not config or 'APG_CLIENT_ID' not in config:
            # print("Missing APG config")
            return None
        logging.info("Initializing NexusOS Azure OpenAI")
        
        llm = KPLLMWrapper(
            config=config,
            environment=environment,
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
        return llm
    except Exception as e:
        # print(f"Failed to initialize KP LLM: {e}")
        return None




def test_kp_ai():
    """Test KP AI Gateway"""
    config = load_config()
    if not config:
        # print("Failed to load config")
        return
    
    # Create client (uses dev by default)
    client = KPAIClient(config, environment="dev")
    
    # Test queries
    queries = [
        "What is ROM estimation?",
        "How do you calculate project costs?"
    ]
    
    for query in queries:
        # print(f"\n--- Testing AI: {query} ---")
        response = client.chat(query, model="gpt-4o", temperature=0.3)
        # print(f"Response: {response[:200]}...")
        # print("-" * 40)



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
