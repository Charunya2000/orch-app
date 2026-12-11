"""
LangChain-compatible wrapper for KP AI Gateway LLM
This module provides a LangChain BaseLLM implementation for NexusOS AI Gateway
"""
import time
import logging
import asyncio
import httpx
from typing import Dict, Optional, List, Any

from app.config import Config

# LangChain imports
from langchain_core.language_models.llms import BaseLLM
from langchain_core.callbacks.manager import CallbackManagerForLLMRun, AsyncCallbackManagerForLLMRun
from langchain_core.outputs import Generation, LLMResult

global_config = Config()


class KPAIClient:
    """Client for KP AI Gateway OAuth2 authentication and chat API"""
    
    def __init__(self, environment: str = 'dev', 
                 user_id: str = "testdata_api_user", agent_id: str = "agent_testdata_estimator", 
                 session_id: str = "testdata_session_001", event: str = "testdata_estimation",
                 host_system: str = "TESTDATA_API", user_name: str = "TestData User", 
                 ip_address: str = "10.0.0.1", role: str = "user"):

        self.client_id = global_config.APG_CLIENT_ID
        self.client_secret = global_config.APG_CLIENT_SECRET
        self.client_domain = global_config.APIGEE_DOMAIN
        self.token_url = global_config.APIGEE_TOKEN_URL

        self.access_token = None
        self.refresh_token = None
        self.expires_at = 0
        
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

        if self.access_token and now < self.expires_at - 60:
            return True

        try:
            # Log credential status (masked)
            logging.info(f"Attempting authentication to: {self.token_url}")
            logging.info(f"Client ID: {self.client_id[:10]}..." if self.client_id else "Client ID: MISSING")
            logging.info(f"Client Secret: {'SET' if self.client_secret else 'MISSING'}")
            
            async with httpx.AsyncClient(timeout=30) as client:
                if self.refresh_token:
                    logging.info("Refreshing access token...")
                    data = {
                        "grant_type": "refresh_token",
                        "refresh_token": self.refresh_token,
                        "client_id": self.client_id,
                        "client_secret": self.client_secret,
                    }
                else:
                    logging.info("Requesting new access token with client_credentials grant...")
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
                logging.info("✓ Authentication successful. Token valid for %s seconds.", expires_in)
                return True
            else:
                error_detail = response.text
                logging.error(f"✗ Auth failed: {response.status_code} - {error_detail}")
                logging.error(f"  Token URL: {self.token_url}")
                logging.error(f"  Please check APG_CLIENT_ID and APG_CLIENT_SECRET in your configuration")
                
                if self.refresh_token and response.status_code == 400:
                    logging.info("Refresh failed. Falling back to client_credentials.")
                    self.refresh_token = None
                    return await self.authenticate()

            return False

        except Exception as e:
            logging.exception(f"✗ Auth error: {e}")
            logging.error(f"  Ensure config values are set: APG_CLIENT_ID, APG_CLIENT_SECRET, APIGEE_TOKEN_URL, APIGEE_DOMAIN")
            return False

    async def chat_with_conversation(self, conversation, model="gpt-4o-aisvc", 
                                     temperature=0.34, max_tokens=1000):
        """Send chat request to KP AI Gateway"""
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
            "max_completion_tokens": max_tokens  # GPT-5 uses max_completion_tokens instead of max_tokens
        }

        try:
            async with httpx.AsyncClient(timeout=120) as client:  # Increased timeout for GPT-5
                response = await client.post(
                    self.chat_url,
                    json=payload,
                    headers={
                        "Content-Type": "application/json",
                        "Authorization": f"Bearer {self.access_token}"
                    }
                )

            if response.status_code == 200:
                try:
                    response_json = response.json()
                    logging.debug(f"API Response structure: {list(response_json.keys()) if isinstance(response_json, dict) else type(response_json)}")
                    return response_json
                except Exception as parse_error:
                    logging.error(f"Failed to parse JSON response: {parse_error}")
                    logging.error(f"Raw response text: {response.text[:500]}")
                    return {"error": "JSON parse error", "final_result": response.text}
            elif response.status_code == 503:
                logging.error(f"503 Service Unavailable - Backend may have changed (GPT-5). Response: {response.text[:500]}")
                return {"error": f"API Error {response.status_code} - Service Unavailable", "final_result": response.text}
            else:
                logging.error(f"API Error {response.status_code}: {response.text[:500]}")
                return {"error": f"API Error {response.status_code}", "final_result": response.text}
        except httpx.TimeoutException as timeout_error:
            logging.error(f"Request timeout: {timeout_error}")
            return {"error": "Request timeout", "final_result": "Request timed out waiting for response"}
        except Exception as request_error:
            logging.error(f"Request failed: {request_error}")
            return {"error": f"Request error: {str(request_error)}", "final_result": str(request_error)}


class KPLangChainLLM(BaseLLM):
    """LangChain-compatible LLM wrapper for KP AI Gateway"""
    
    # Pydantic v2 config to allow extra fields
    model_config = {"arbitrary_types_allowed": True, "extra": "allow"}
    
    temperature: float = 0.0
    model: str = "gpt-4o-aisvc"
    max_tokens: int = 4000
    
    def __init__(self, environment: str = 'dev', 
                 max_tokens: int = 4000, temperature: float = 0.0, model: str = "gpt-4o-aisvc",
                 user_id: str = "testdata_api_user", agent_id: str = "agent_testdata_estimator", 
                 session_id: str = "testdata_session_001", event: str = "testdata_estimation",
                 host_system: str = "TESTDATA_API", user_name: str = "TestData User", 
                 ip_address: str = "10.0.0.1", role: str = "user", **kwargs):
        # Initialize parent with model parameters
        super().__init__(
            temperature=temperature,
            model=model,
            max_tokens=max_tokens,
            **kwargs
        )
        
        # Set client as instance attribute
        self.client = KPAIClient(
            environment, user_id, agent_id, session_id, 
            event, host_system, user_name, ip_address, role
        )
    
    @property
    def _llm_type(self) -> str:
        """Return type of LLM."""
        return "kp_nexus_llm"
    
    def _generate(
        self,
        prompts: List[str],
        stop: Optional[List[str]] = None,
        run_manager: Optional[CallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> LLMResult:
        """Synchronous generate method - runs async in event loop"""
        try:
            loop = asyncio.get_event_loop()
            if loop.is_running():
                # If called from async context, use nest_asyncio or raise error
                raise RuntimeError(
                    "Cannot call synchronous _generate from async context. "
                    "Use _agenerate instead."
                )
            return loop.run_until_complete(
                self._agenerate(prompts, stop, run_manager, **kwargs)
            )
        except RuntimeError:
            # Fallback: create new event loop
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            try:
                return loop.run_until_complete(
                    self._agenerate(prompts, stop, run_manager, **kwargs)
                )
            finally:
                loop.close()
    
    async def _agenerate(
        self,
        prompts: List[str],
        stop: Optional[List[str]] = None,
        run_manager: Optional[AsyncCallbackManagerForLLMRun] = None,
        **kwargs: Any,
    ) -> LLMResult:
        """Async generate method for LangChain compatibility"""
        generations = []
        
        for prompt in prompts:
            conversation = [{"role": "user", "content": prompt}]
            response = await self.client.chat_with_conversation(
                conversation, self.model, self.temperature, self.max_tokens
            )
            content = self._extract_content(response)
            generations.append([Generation(text=content)])
        
        return LLMResult(generations=generations)
    
    def _extract_content(self, full_response: Dict) -> str:
        """Extract content text from API response - supports GPT-4 and GPT-5 formats"""
        if isinstance(full_response, dict):
            # Log response structure for debugging
            logging.debug(f"Extracting content from response with keys: {list(full_response.keys())}")
            
            # Priority 1: Check for error
            if 'error' in full_response:
                error_msg = full_response.get('final_result', str(full_response))
                logging.error(f"API returned error: {error_msg}")
                raise ValueError(f"API Error: {error_msg}")
            
            # Priority 2: 'final_result' field (common format)
            if 'final_result' in full_response:
                return full_response['final_result']
            
            # Priority 3: OpenAI-style 'choices' array (used by GPT-4/5)
            if 'choices' in full_response and full_response['choices']:
                choice = full_response['choices'][0]
                if isinstance(choice, dict):
                    # Check for message.content (chat format)
                    if 'message' in choice:
                        content = choice['message'].get('content', '')
                        if content:
                            return content
                    # Check for text field (completion format)
                    if 'text' in choice:
                        return choice['text']
            
            # Priority 4: Direct 'content' field (GPT-5 may use this)
            if 'content' in full_response:
                return full_response['content']
            
            # Priority 5: 'response' field
            if 'response' in full_response:
                return full_response['response']
            
            # Priority 6: 'result' field (alternative format)
            if 'result' in full_response:
                return full_response['result']
            
            # Priority 7: 'output' field
            if 'output' in full_response:
                return full_response['output']
            
            # If no known field found, log and return string representation
            logging.warning(f"Unknown response format. Available keys: {list(full_response.keys())}")
            logging.warning(f"Response sample: {str(full_response)[:200]}")
            return str(full_response)
        
        return str(full_response)


async def create_kp_langchain_llm(
    max_tokens: int = 16000, 
    temperature: float = 0.0, 
    model: str = "gpt-4o-aisvc",
    user_id: str = "testdata_api_user", 
    agent_id: str = "agent_testdata_estimator", 
    session_id: str = "testdata_session_001", 
    event: str = "testdata_estimation", 
    host_system: str = "TESTDATA_API", 
    user_name: str = "TestData User", 
    ip_address: str = "10.0.0.1", 
    role: str = "user"
) -> Optional[KPLangChainLLM]:
    """
    Async factory function to create KP LangChain LLM
    
    Usage:
        llm = await create_kp_langchain_llm(max_tokens=8000, temperature=0.5)
        
        # Use with LangChain LLMChain
        from langchain.chains import LLMChain
        from langchain.prompts import PromptTemplate
        
        prompt = PromptTemplate(template="...", input_variables=["..."])
        chain = LLMChain(llm=llm, prompt=prompt)
        result = await chain.arun(...)
    """
    try:
        logging.info(f"Initializing KP LangChain LLM: {model}")
        
        llm = KPLangChainLLM(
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
        
        # Test authentication
        if not await llm.client.authenticate():
            logging.error("Failed to authenticate during LLM initialization")
            return None
        
        logging.info(f"KP LangChain LLM initialized successfully. URL: {llm.client.chat_url}")
        return llm
        
    except Exception as e:
        logging.exception(f"Failed to initialize KP LangChain LLM: {e}")
        return None


# Example usage
async def main():
    """Example usage of KP LangChain LLM"""
    llm = await create_kp_langchain_llm(
        max_tokens=1000,
        temperature=0.5,
        model="gpt-4o-aisvc"
    )
    
    if not llm:
        print("Failed to create LLM")
        return
    
    # Direct generation
    result = await llm._agenerate(["What is machine learning?"])
    print("Direct generation:", result.generations[0][0].text)
    
    # Use with LangChain (if you have langchain installed)
    try:
        from langchain.chains import LLMChain
        from langchain.prompts import PromptTemplate
        
        prompt = PromptTemplate(
            template="Explain {topic} in simple terms.",
            input_variables=["topic"]
        )
        chain = LLMChain(llm=llm, prompt=prompt)
        response = await chain.arun(topic="artificial intelligence")
        print("LangChain response:", response)
        
    except ImportError:
        print("LangChain not installed, skipping chain example")


if __name__ == "__main__":
    import anyio
    anyio.run(main)
