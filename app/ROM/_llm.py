"""
ROM LLM Wrapper — Enhanced with Reasoning Support
==================================================
Provides intelligent LLM calls with automatic complexity detection
and reasoning_effort optimization for GPT-5.1/O3 models.

Features:
-False Automatic complexity detection for reasoning effort selection
- Direct Azure OpenAI SDK for GPT-5.1 reasoning models
- Fallback to plain SDK call (no reasoning_effort) if primary fails
- Structured JSON response handling
- Token usage tracking
"""

import json
import logging
import os
import time
from typing import Dict, Any, Optional, List
from openai import AzureOpenAI
from app.config import Config

logger = logging.getLogger(__name__)
global_config = Config()

# ---------------------------------------------------------------------------
# Backend selection — set ROM_LLM_BACKEND=nexus to route through KP Gateway.
# Default is "azure" (direct Azure OpenAI SDK).
# ---------------------------------------------------------------------------
_ROM_LLM_BACKEND = os.getenv("ROM_LLM_BACKEND", "azure").lower()
_nexus_available = False
try:
    from app._KPLangChainLLMNexus import KPAIClient as _KPAIClient
    _nexus_available = True
except ImportError:
    pass  # Nexus package not present; Azure backend will be used

# ---------------------------------------------------------------------------
# Complexity Detection
# ---------------------------------------------------------------------------

def estimate_task_complexity(
    task_type: str,
    input_text: str,
    context_size: int = 0,
    has_similar_roms: bool = False,
    num_regions: int = 1,
) -> str:
    """
    Estimate task complexity to determine appropriate reasoning_effort.
    
    Returns: "low", "medium", or "high"
    
    NOTE: We bias toward "low" and "medium" for performance.
    "high" is reserved for actual ROM generation with complex requirements.
    """
    score = 0
    
    # Task type scoring - most tasks don't need heavy reasoning
    task_scores = {
        "clean_text": 0,           # Simple restructuring - no reasoning needed
        "optimize_query": 0,       # Query optimization - simple
        "extract_details": 1,      # Extraction is straightforward
        "generate_summary": 1,     # Summarization is moderate
        "incorporate_feedback": 1, # Feedback incorporation
        "generate_rom": 3,         # Only ROM generation truly needs reasoning
    }
    score += task_scores.get(task_type, 1)
    
    # Input length - only add for very long inputs
    input_len = len(input_text)
    if input_len > 15000:
        score += 1
    
    # Context complexity - only for massive context
    if context_size > 20000:
        score += 1
    
    # Multi-region - modest impact
    if num_regions > 4:
        score += 1
    
    # Historical data available (helps reduce complexity)
    if has_similar_roms:
        score -= 1
    
    # Map score to reasoning effort - conservative thresholds
    if score <= 1:
        return "low"
    elif score <= 3:
        return "medium"
    else:
        return "high"


def detect_regions_from_text(text: str) -> List[str]:
    """Extract region/market mentions from text."""
    if not text:
        return []
    
    text_lower = text.lower()
    regions = []
    
    region_patterns = {
        "NCAL": ["ncal", "northern california", "north cal"],
        "SCAL": ["scal", "southern california", "south cal"],
        "CO": ["colorado", " co ", "kpco"],
        "GA": ["georgia", " ga ", "kpga"],
        "HI": ["hawaii", " hi ", "kphi"],
        "NW": ["northwest", " nw ", "kpnw", "oregon", "washington"],
        "WA": ["kpwa", "washington state"],
        "MAS": ["mid-atlantic", "mas ", "kpmas"],
        "NAT": ["national", "enterprise", "all regions"],
    }
    
    for region, patterns in region_patterns.items():
        for pattern in patterns:
            if pattern in text_lower:
                regions.append(region)
                break
    
    return list(set(regions))


# ---------------------------------------------------------------------------
# LLM Client Wrapper
# ---------------------------------------------------------------------------

class ROMIntelligentLLM:
    """
    Intelligent LLM wrapper for ROM estimation.
    
    Features:
    - Automatic complexity-based reasoning effort selection
    - Direct Azure OpenAI SDK for GPT-5.1 reasoning models
    - Fallback to plain SDK call (no reasoning_effort) if reasoning call fails
    - Structured JSON response handling
    """
    
    def __init__(
        self,
        use_reasoning_model: bool = True,
        default_reasoning_effort: str = "medium",
        deployment_name: str = None,
    ):
        """
        Initialize the ROM LLM wrapper.
        
        Args:
            use_reasoning_model: Use GPT-5.1 reasoning_effort param
            default_reasoning_effort: Default reasoning effort ("low", "medium", "high")
            deployment_name: Override deployment name (default from config)
        """
        self.use_reasoning_model = use_reasoning_model
        self.default_reasoning_effort = default_reasoning_effort
        timeout_raw = os.getenv("ROM_LLM_TIMEOUT_S", "600").strip()
        self.api_timeout = None if timeout_raw in ("0", "-1", "none", "None", "") else float(timeout_raw)
        self.max_retries = int(os.getenv("ROM_LLM_RETRIES", "2"))
        
        # Deployment config
        self.deployment = deployment_name or getattr(
            global_config, 'DEPLOYMENT_NAME_GEN', 'gpt-4o-aisvc'
        )
        
        # Single Azure OpenAI client — used for both reasoning and fallback calls
        self._init_azure_client()

        # Backend routing: "azure" (default) or "nexus" (KP Gateway)
        self._backend = _ROM_LLM_BACKEND
        self._nexus_client = None
        if self._backend == "nexus" and _nexus_available:
            try:
                self._nexus_client = _KPAIClient(
                    user_id="rom_api_user",
                    agent_id="agent_rom_estimator",
                    session_id="rom_session",
                    event="rom_estimation",
                    host_system="ROM_API",
                    user_name="ROM API",
                )
                logger.info("ROM LLM: Nexus (KP Gateway) backend initialised")
            except Exception as _nx_err:
                logger.warning(f"ROM LLM: Failed to init Nexus client ({_nx_err}); will use Azure")
                self._nexus_client = None

        # Stats tracking
        self.stats = {
            "total_calls": 0,
            "reasoning_calls": 0,
            "fallback_calls": 0,
            "errors": 0,
            "total_tokens": 0,
            "total_latency_s": 0,
        }
    
    def _init_azure_client(self):
        """Initialize direct Azure OpenAI client."""
        try:
            client_kwargs = {
                "azure_endpoint": global_config.AZURE_OPENAI_ENDPOINT,
                "api_key": global_config.AZURE_OPENAI_API_KEY,
                "api_version": getattr(global_config, 'AZURE_OPENAI_API_VERSION', '2024-08-01-preview'),
                "max_retries": 1,
            }
            if self.api_timeout is not None:
                client_kwargs["timeout"] = self.api_timeout

            self.azure_client = AzureOpenAI(**client_kwargs)
            logger.info(f"ROM LLM: Azure OpenAI client initialized (deployment={self.deployment})")
        except Exception as e:
            logger.error(f"ROM LLM: Failed to initialize Azure client: {e}")
            self.azure_client = None

    def _is_retryable_error(self, error: Exception) -> bool:
        error_text = str(error).lower()
        retry_signals = [
            "timeout", "timed out", "temporarily unavailable", "service unavailable",
            "rate limit", "429", "503", "502", "connection reset", "network", "try again"
        ]
        return any(signal in error_text for signal in retry_signals)

    def _run_with_retries(self, action_name: str, action_fn):
        max_attempts = max(1, self.max_retries)
        last_error = None
        for attempt in range(1, max_attempts + 1):
            try:
                return action_fn()
            except Exception as e:
                last_error = e
                if attempt >= max_attempts or not self._is_retryable_error(e):
                    raise
                backoff = min(4.0, float(2 ** (attempt - 1)))
                logger.warning(
                    f"ROM LLM: {action_name} failed attempt {attempt}/{max_attempts} ({e}); "
                    f"retrying in {backoff:.1f}s"
                )
                time.sleep(backoff)
        raise last_error
    
    
    def _invoke_nexus(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int,
        expect_json: bool,
    ) -> Dict[str, Any]:
        """Call KP Gateway (Nexus) backend — sync wrapper around async KPAIClient."""
        conversation = [
            {"role": m["role"], "content": m["content"]}
            if isinstance(m, dict) else {"role": "user", "content": str(m)}
            for m in messages
        ]
        # asyncio.to_thread (used by workflow) runs us in a plain thread with no
        # running event loop, so asyncio.run() is safe here.
        import asyncio
        try:
            response = asyncio.run(
                self._nexus_client.chat_with_conversation(
                    conversation,
                    temperature=0,
                    max_tokens=max_tokens,
                )
            )
        except RuntimeError:
            # Rare: called from a context that already has a running loop
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                future = pool.submit(
                    asyncio.run,
                    self._nexus_client.chat_with_conversation(
                        conversation, temperature=0, max_tokens=max_tokens
                    )
                )
                if self.api_timeout is None:
                    response = future.result()
                else:
                    response = future.result(timeout=self.api_timeout + 30)

        if isinstance(response, dict) and "error" in response:
            raise Exception(f"Nexus API error: {response.get('final_result', response['error'])}")

        # Extract content (mirrors KPLangChainLLM._extract_content priority order)
        content = None
        if isinstance(response, dict):
            content = (
                response.get("final_result")
                or (response.get("choices", [{}])[0].get("message", {}).get("content")
                    if response.get("choices") else None)
                or response.get("content")
                or response.get("response")
                or response.get("result")
            )
        if not content:
            raise Exception("Nexus backend returned empty content")

        result: Dict[str, Any] = {
            "content": str(content),
            "success": True,
            "model": "nexus-gateway",
            "finish_reason": "stop",
            "reasoning_effort": None,
            "tokens": {"prompt": None, "completion": None, "total": None},
        }
        if expect_json:
            result["json"] = self._parse_json_response(str(content))
        return result

    def invoke(
        self,
        messages: List[Dict[str, str]],
        task_type: str = "general",
        input_text: str = "",
        context_size: int = 0,
        has_similar_roms: bool = False,
        num_regions: int = 1,
        reasoning_effort: str = None,
        max_tokens: int = 16000,
        temperature: float = None,
        expect_json: bool = False,
    ) -> Dict[str, Any]:
        """
        Invoke LLM with intelligent reasoning effort selection.
        
        Args:
            messages: List of message dicts [{"role": "system|user", "content": "..."}]
            task_type: Type of task for complexity estimation
            input_text: Main input text for complexity analysis
            context_size: Size of additional context (bytes)
            has_similar_roms: Whether similar ROMs are available
            num_regions: Number of regions involved
            reasoning_effort: Override reasoning effort (None = auto-detect)
            max_tokens: Maximum completion tokens
            temperature: Temperature (ignored when using reasoning)
            expect_json: Whether to parse response as JSON
            
        Returns:
            Dict with keys: content, reasoning_effort, elapsed_s, tokens, model, success
        """
        t0 = time.perf_counter()
        self.stats["total_calls"] += 1

        # ── Nexus backend (KP Gateway) ────────────────────────────────────────
        if self._backend == "nexus" and self._nexus_client:
            try:
                print(f"[ROM_LLM] Using Nexus (KP Gateway) backend for task_type={task_type}")
                result = self._run_with_retries(
                    "nexus_call",
                    lambda: self._invoke_nexus(messages, max_tokens, expect_json),
                )
                result["elapsed_s"] = round(time.perf_counter() - t0, 2)
                result["auto_reasoning"] = False
                self.stats["reasoning_calls"] += 1
                self.stats["total_latency_s"] += result["elapsed_s"]
                if result.get("content") and result["content"].strip():
                    return result
                print("[ROM_LLM] Nexus returned empty content — falling back to Azure")
            except Exception as _nx_e:
                logger.warning(f"ROM LLM: Nexus call failed ({_nx_e}), falling back to Azure")
                print(f"[ROM_LLM] Nexus failed: {_nx_e}, trying Azure...")

        # Auto-detect reasoning effort if not specified
        if reasoning_effort is None and self.use_reasoning_model:
            reasoning_effort = estimate_task_complexity(
                task_type=task_type,
                input_text=input_text,
                context_size=context_size,
                has_similar_roms=has_similar_roms,
                num_regions=num_regions,
            )
            logger.debug(f"ROM LLM: Auto-detected reasoning_effort={reasoning_effort} for task={task_type}")
        
        # Try with reasoning_effort param
        if self.azure_client and self.use_reasoning_model and reasoning_effort:
            try:
                result = self._run_with_retries(
                    "azure_reasoning_call",
                    lambda: self._invoke_with_reasoning(
                        messages, reasoning_effort, max_tokens, expect_json
                    ),
                )
                result["elapsed_s"] = round(time.perf_counter() - t0, 2)
                result["auto_reasoning"] = True
                self.stats["reasoning_calls"] += 1
                self.stats["total_latency_s"] += result["elapsed_s"]
                if result.get("tokens"):
                    self.stats["total_tokens"] += result["tokens"].get("total", 0)
                # Only return if we got usable content; otherwise fall through to plain fallback
                if result.get("content") and result["content"].strip():
                    return result
                else:
                    print(f"[ROM_LLM] Reasoning returned empty content (finish_reason={result.get('finish_reason')}), falling back to plain call")
            except Exception as e:
                logger.warning(f"ROM LLM: Reasoning call failed ({e}), falling back to plain call")
                print(f"[ROM_LLM] Reasoning call failed: {e}, trying plain SDK fallback...")
        
        # Fallback: plain SDK call without reasoning_effort
        if self.azure_client:
            try:
                print(f"[ROM_LLM] Using plain SDK fallback (no reasoning_effort) for task_type={task_type}")
                result = self._run_with_retries(
                    "azure_plain_call",
                    lambda: self._invoke_plain(messages, max_tokens, temperature, expect_json),
                )
                result["elapsed_s"] = round(time.perf_counter() - t0, 2)
                result["auto_reasoning"] = False
                result["reasoning_effort"] = None
                self.stats["fallback_calls"] += 1
                self.stats["total_latency_s"] += result["elapsed_s"]
                print(f"[ROM_LLM] Plain fallback succeeded, content_len={len(result.get('content', '') or '')}")
                return result
            except Exception as e:
                logger.error(f"ROM LLM: Plain SDK fallback also failed: {e}")
                print(f"[ROM_LLM] Plain fallback FAILED: {e}")
                import traceback
                traceback.print_exc()
        
        # Complete failure
        self.stats["errors"] += 1
        print(f"[ROM_LLM] ALL BACKENDS FAILED - returning error")
        return {
            "content": None,
            "success": False,
            "error": "LLM unavailable",
            "elapsed_s": round(time.perf_counter() - t0, 2),
        }
    
    def _invoke_with_reasoning(
        self,
        messages: List[Dict[str, str]],
        reasoning_effort: str,
        max_tokens: int,
        expect_json: bool,
    ) -> Dict[str, Any]:
        """Invoke using direct Azure OpenAI with reasoning support."""
        
        # Convert to API format (messages should already be dicts from invoke_rom_llm)
        api_messages = []
        for msg in messages:
            if isinstance(msg, dict):
                api_messages.append(msg)
            elif hasattr(msg, 'content'):
                # Handle any message object with role/type attribute
                role = getattr(msg, 'role', None) or getattr(msg, 'type', 'user')
                role = 'system' if role in ('system', 'system') else 'user'
                api_messages.append({"role": role, "content": msg.content})
        
        print(f"[ROM_LLM] _invoke_with_reasoning: deployment={self.deployment}, reasoning_effort={reasoning_effort}")
        print(f"[ROM_LLM] API messages count: {len(api_messages)}")
        # Estimate prompt size (rough: ~4 chars per token)
        total_prompt_chars = sum(len(m.get("content", "")) for m in api_messages)
        estimated_tokens = total_prompt_chars // 4
        print(f"[ROM_LLM] Estimated prompt: ~{total_prompt_chars} chars, ~{estimated_tokens} tokens, max_completion_tokens={max_tokens}")
        
        try:
            # Call API with reasoning_effort
            response = self.azure_client.chat.completions.create(
                model=self.deployment,
                messages=api_messages,
                max_completion_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
        except Exception as api_err:
            print(f"[ROM_LLM] Azure API error: {type(api_err).__name__}: {api_err}")
            # Check if it's an unsupported parameter error - try without reasoning_effort
            error_str = str(api_err).lower()
            if "reasoning" in error_str or "parameter" in error_str or "unsupported" in error_str:
                print(f"[ROM_LLM] Retrying without reasoning_effort parameter...")
                try:
                    response = self.azure_client.chat.completions.create(
                        model=self.deployment,
                        messages=api_messages,
                        max_completion_tokens=max_tokens,
                    )
                except Exception as retry_err:
                    print(f"[ROM_LLM] Retry without reasoning also failed: {retry_err}")
                    raise retry_err
            else:
                raise api_err
        
        content = response.choices[0].message.content
        usage = response.usage
        
        print(f"[ROM_LLM] Got response: content_len={len(content) if content else 0}, finish_reason={response.choices[0].finish_reason}")
        
        # Check for truncation - if finish_reason is 'length', the output was cut short.
        # For JSON outputs this almost always means broken/unparseable JSON.
        if response.choices[0].finish_reason == 'length':
            content_len = len(content) if content else 0
            print(f"[ROM_LLM] WARNING: Response truncated (finish_reason=length), content_len={content_len}")
            if expect_json or content_len < 200:
                # For JSON tasks, truncated output is useless — fall through to plain fallback
                raise Exception(f"Response truncated at {content_len} chars - max_completion_tokens exhausted by reasoning")
        
        # Check for empty content even when API returns 200 (content filtering, reasoning exhaustion, etc.)
        if not content or not content.strip():
            print(f"[ROM_LLM] WARNING: API returned empty content (finish_reason={response.choices[0].finish_reason})")
            raise Exception(f"API returned empty content (finish_reason={response.choices[0].finish_reason})")
        
        # Extract reasoning tokens if available
        reasoning_tokens = None
        if usage and hasattr(usage, 'completion_tokens_details'):
            details = usage.completion_tokens_details
            reasoning_tokens = getattr(details, 'reasoning_tokens', None)
        
        result = {
            "content": content,
            "success": bool(content and content.strip()),
            "reasoning_effort": reasoning_effort,
            "reasoning_tokens": reasoning_tokens,
            "tokens": {
                "prompt": usage.prompt_tokens if usage else None,
                "completion": usage.completion_tokens if usage else None,
                "total": usage.total_tokens if usage else None,
            },
            "model": self.deployment,
            "finish_reason": response.choices[0].finish_reason,
        }
        
        # Parse JSON if expected
        if expect_json:
            result["json"] = self._parse_json_response(content)
        
        return result
    
    def _invoke_plain(
        self,
        messages: List[Dict[str, str]],
        max_tokens: int,
        temperature: float,
        expect_json: bool,
    ) -> Dict[str, Any]:
        """Plain Azure SDK call without reasoning_effort — used as fallback."""
        api_messages = [
            m if isinstance(m, dict) else {"role": "user", "content": str(m)}
            for m in messages
        ]
        # Plain call (no reasoning) — honour the caller's requested max_tokens.
        # Tasks like extract_details and generate_rom produce large structured JSON.
        response = self.azure_client.chat.completions.create(
            model=self.deployment,
            messages=api_messages,
            max_tokens=min(max_tokens, 16000),
            temperature=temperature if temperature is not None else 0,
        )
        content = response.choices[0].message.content
        usage = response.usage
        result = {
            "content": content,
            "success": bool(content),
            "model": self.deployment,
            "finish_reason": response.choices[0].finish_reason,
            "tokens": {
                "prompt": usage.prompt_tokens if usage else None,
                "completion": usage.completion_tokens if usage else None,
                "total": usage.total_tokens if usage else None,
            },
        }
        if expect_json:
            result["json"] = self._parse_json_response(content)
        return result
    
    def _parse_json_response(self, content: str) -> Optional[Dict]:
        """Parse JSON from LLM response, handling markdown code blocks."""
        if not content:
            return None
        
        try:
            # Clean markdown code blocks
            cleaned = content.strip()
            if cleaned.startswith('```json'):
                cleaned = cleaned[7:]
            elif cleaned.startswith('```'):
                cleaned = cleaned[3:]
            if cleaned.endswith('```'):
                cleaned = cleaned[:-3]
            cleaned = cleaned.strip()
            
            # Find JSON object boundaries (quote-aware brace matching)
            start_idx = cleaned.find('{')
            if start_idx != -1:
                brace_count = 0
                end_idx = start_idx
                in_string = False
                escaped = False
                for i in range(start_idx, len(cleaned)):
                    ch = cleaned[i]
                    if escaped:
                        escaped = False
                        continue
                    if ch == '\\':
                        escaped = True
                        continue
                    if ch == '"':
                        in_string = not in_string
                        continue
                    if not in_string:
                        if ch == '{':
                            brace_count += 1
                        elif ch == '}':
                            brace_count -= 1
                            if brace_count == 0:
                                end_idx = i
                                break
                
                if end_idx > start_idx:
                    cleaned = cleaned[start_idx:end_idx + 1]
            
            return json.loads(cleaned)
        except json.JSONDecodeError as e:
            logger.warning(f"ROM LLM: Failed to parse JSON response: {e}")
            return None
    
    def get_stats(self) -> Dict[str, Any]:
        """Get usage statistics."""
        stats = self.stats.copy()
        if stats["total_calls"] > 0:
            stats["avg_latency_s"] = round(stats["total_latency_s"] / stats["total_calls"], 2)
            stats["reasoning_ratio"] = round(stats["reasoning_calls"] / stats["total_calls"], 2)
        return stats


# ---------------------------------------------------------------------------
# Global Instance (singleton for the ROM module)
# ---------------------------------------------------------------------------

_rom_llm_instance: Optional[ROMIntelligentLLM] = None


def get_rom_llm() -> ROMIntelligentLLM:
    """Get or create the singleton ROM LLM instance."""
    global _rom_llm_instance
    if _rom_llm_instance is None:
        _rom_llm_instance = ROMIntelligentLLM(
            use_reasoning_model=True,
            default_reasoning_effort="medium",
        )
    return _rom_llm_instance


def invoke_rom_llm(
    system_prompt: str,
    user_prompt: str,
    task_type: str = "general",
    input_text: str = "",
    context_size: int = 0,
    has_similar_roms: bool = False,
    num_regions: int = 1,
    reasoning_effort: str = None,
    max_tokens: int = 16000,
    temperature: float = None,
    expect_json: bool = False,
) -> Dict[str, Any]:
    """
    Convenience function to invoke ROM LLM with system/user prompts.
    
    Args:
        system_prompt: System message content
        user_prompt: User message content
        task_type: Task type for complexity detection
        ... (other args passed to ROMIntelligentLLM.invoke)
    
    Returns:
        Dict with content, success, and metadata
    """
    print(f"[invoke_rom_llm] Called with task_type={task_type}, expect_json={expect_json}")
    llm = get_rom_llm()
    print(f"[invoke_rom_llm] Got LLM instance: azure_client={llm.azure_client is not None}")
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]
    result = llm.invoke(
        messages=messages,
        task_type=task_type,
        input_text=input_text,
        context_size=context_size,
        has_similar_roms=has_similar_roms,
        num_regions=num_regions,
        reasoning_effort=reasoning_effort,
        max_tokens=max_tokens,
        temperature=temperature,
        expect_json=expect_json,
    )
    print(f"[invoke_rom_llm] Result: success={result.get('success')}, content_len={len(result.get('content', '') or '')}")
    return result
