import asyncio
import logging
from abc import ABC, abstractmethod
from typing import Dict, Any, List, Optional
try:
    from google import genai
    from google.genai import types
except ImportError:
    genai = None
    types = None

from src.settings import settings

logger = logging.getLogger(__name__)


class BaseAgent(ABC):
    """Barcha AI agentlar uchun bazaviy klass. Multi-API Fallback bilan."""

    def __init__(
        self,
        agent_id: str,
        system_prompt: str,
        api_keys: Dict[str, str],
        executor: Optional[Any] = None,
        db: Optional[Any] = None,
    ):
        self.agent_id = agent_id
        self.system_prompt = system_prompt
        self.api_keys = api_keys
        self.executor = executor
        self.db = db
        self.memories: Dict[int, List[Dict[str, Any]]] = {}

        # Default model settings
        self.model_configs = {
            "gemini": {"model": settings.GEMINI_CALL_MODEL, "client": None},
            "groq": {"model": "llama-3.1-70b-versatile", "client": None},
        }

        # Clients initialization
        gemini_key = (api_keys.get("gemini") or "").strip()
        if gemini_key:
            self.model_configs["gemini"]["client"] = genai.Client(
                api_key=gemini_key
            )

        # Bedrock (Claude) initialization
        aws_key = (api_keys.get("aws_access_key") or "").strip()
        aws_secret = (api_keys.get("aws_secret_key") or "").strip()
        aws_region = (api_keys.get("aws_region") or "us-east-1").strip()
        
        if aws_key and aws_secret and aws_key != "your_aws_access_key":
            try:
                import boto3
                self.model_configs["bedrock"] = {
                    "model": api_keys.get("bedrock_model_id", "anthropic.claude-3-5-sonnet-20240620-v1:0"),
                    "client": boto3.client(
                        service_name="bedrock-runtime",
                        aws_access_key_id=aws_key,
                        aws_secret_access_key=aws_secret,
                        region_name=aws_region,
                    )
                }
                logger.info(f"[{self.agent_id}] AWS Bedrock (Claude) initialized.")
            except Exception as e:
                logger.warning(f"[{self.agent_id}] Failed to initialize Bedrock: {e}")

    @abstractmethod
    async def process_task(
        self,
        user_id: int,
        task_description: str,
        context: Optional[Dict[str, Any]] = None,
    ) -> str:
        """Vazifani bajarish."""
        pass

    async def call_ai_with_fallback(
        self, contents: Any, current_user_id: int, enable_tools: bool = True
    ) -> str:
        """Claude obuna (toolsiz rejimda) -> Gemini tool-calling -> fallback."""
        from src.agents.tools import TOOL_DECLARATIONS

        if not enable_tools:
            claude_reply = await self._try_claude_max(contents)
            if claude_reply:
                return claude_reply

        # 1. Gemini (Primary) with Tool Calling
        if self.model_configs["gemini"]["client"]:
            try:
                # Tool calling loop (max 5 iterations to avoid infinite loops)
                for _ in range(5):
                    # Robust async call with retry logic
                    response = await self.safe_ai_call(
                        contents=contents,
                        tools=(
                            [{"function_declarations": TOOL_DECLARATIONS}]
                            if (enable_tools and TOOL_DECLARATIONS)
                            else None
                        ),
                    )

                    if not response:
                        break

                    # Tool call bormi?
                    tool_calls = []
                    if response.candidates and response.candidates[0].content.parts:
                        for part in response.candidates[0].content.parts:
                            if part.function_call:
                                tool_calls.append(part.function_call)
                            elif part.text:
                                logger.info(
                                    f"[{self.agent_id}] Gemini text response: {part.text[:100]}..."
                                )

                    if not tool_calls:
                        return response.text if response.text else "Javob bo'sh qaytdi."

                    # Tool larni bajarish
                    logger.info(
                        f"[{self.agent_id}] Gemini requested {len(tool_calls)} tools."
                    )
                    contents.append(response.candidates[0].content)

                    tool_responses = []
                    for tc in tool_calls:
                        if self.executor:
                            result = await self.executor.execute(
                                tc.name, tc.args, context_user_id=current_user_id
                            )
                        else:
                            result = {
                                "success": False,
                                "error": "Executor not initialized.",
                            }

                        tool_responses.append(
                            types.Part.from_function_response(
                                name=tc.name, response=result
                            )
                        )

                    contents.append(types.Content(role="user", parts=tool_responses))

            except Exception as e:
                logger.error(f"[{self.agent_id}] Gemini Agentic Error: {e}")

        # 2. Fallback to Bedrock (Claude) if Gemini fails or is missing
        if self.model_configs.get("bedrock") and self.model_configs["bedrock"]["client"]:
            try:
                logger.info(f"[{self.agent_id}] Falling back to AWS Bedrock (Claude)...")
                reply = await self.call_bedrock(contents)
                if reply:
                    return reply
            except Exception as e:
                logger.error(f"[{self.agent_id}] Bedrock Fallback Error: {e}")

        # All AI backends failed — return empty string so callers skip sending to client
        logger.warning(f"[{self.agent_id}] All AI backends unavailable; suppressing reply.")
        return ""

    async def _try_claude_max(self, contents: Any) -> Optional[str]:
        """Toolsiz soʻrovlarda birinchi navbatda Claude obuna tokenini ishlatish."""
        try:
            from src.services.utils.free_ai_router import get_free_ai_router

            router = get_free_ai_router()
            if not router.available("claude_max"):
                return None
            turns: List[str] = []
            for item in contents if isinstance(contents, list) else []:
                role = "Mijoz" if isinstance(item, dict) and item.get("role") == "user" else "Javob"
                parts = item.get("parts", []) if isinstance(item, dict) else []
                txt = " ".join(
                    (p.get("text", "") if isinstance(p, dict) else getattr(p, "text", ""))
                    for p in parts
                ).strip()
                if txt:
                    turns.append(f"{role}: {txt}")
            prompt = "\n".join(turns) if turns else str(contents or "").strip()
            if not prompt:
                return None
            res = await router.generate_text(
                prompt, system=self.system_prompt, max_tokens=600,
                providers=("claude_max",), timeout_seconds=60.0,
            )
            return (res.text or "").strip() or None
        except Exception as exc:
            logger.warning("[%s] Claude Max fallback to Gemini: %s", self.agent_id, exc)
            return None

    async def call_bedrock(self, contents: List[Dict[str, Any]]) -> Optional[str]:
        """AWS Bedrock (Claude) orqali AI chaqiruvi."""
        client = self.model_configs["bedrock"]["client"]
        model_id = self.model_configs["bedrock"]["model"]
        messages = []
        for item in contents:
            role = "user" if item["role"] == "user" else "assistant"
            text_parts = [
                part.text if hasattr(part, "text") else part["text"]
                for part in item.get("parts", [])
                if hasattr(part, "text") or (isinstance(part, dict) and "text" in part)
            ]
            if text_parts:
                messages.append({"role": role, "content": [{"text": " ".join(text_parts)}]})
        try:
            response = await asyncio.to_thread(
                client.converse, modelId=model_id, messages=messages, system=[{"text": self.system_prompt}]
            )
            return response["output"]["message"]["content"][0]["text"]
        except Exception as e:
            logger.error(f"[{self.agent_id}] Bedrock API Error: {e}")
            return None

    async def safe_ai_call(
        self,
        contents: Any,
        tools: Optional[List[Dict[str, Any]]] = None,
        retries: int = 5,
    ):
        """Call Gemini with model failover for temporary provider outages."""
        from src.services.utils.gemini_fallback import (
            generate_content_with_fallback,
            is_transient_error,
        )

        client = self.model_configs["gemini"]["client"]
        model = self.model_configs["gemini"]["model"]

        try:
            response, _ = await generate_content_with_fallback(
                client,
                primary_model=model,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=self.system_prompt,
                    tools=tools,
                ),
                env_name="GEMINI_AGENT_FALLBACK_MODELS",
                log_prefix=f"[{self.agent_id}]",
            )
            return response
        except Exception as exc:
            if not is_transient_error(exc):
                raise
            logger.warning(
                "[%s] Gemini models temporarily unavailable; provider fallback will continue.",
                self.agent_id,
            )
            return None

    async def load_session_history(
        self, user_id: int, limit: int = 20
    ) -> List[Dict[str, Any]]:
        """User uchun chat tarixini yuklash (Xulosa bilan birga)."""
        if user_id in self.memories and self.memories[user_id]:
            return self.memories[user_id]

        self.memories[user_id] = []

        # 1. Avval saqlangan xulosani yuklash
        summary = None
        if self.db and hasattr(self.db, "get_chat_summary"):
            summary = await self.db.get_chat_summary(user_id)

        if summary:
            self.memories[user_id].append(
                {
                    "role": "user",
                    "content": f"[ESLATMA/CONTEXT: Avvalgi suhbatlar xulosasi: {summary}]",
                }
            )
            logger.info(
                f"[{self.agent_id}] Long-term summary loaded for user {user_id}"
            )

        # 2. Oxirgi xabarlarni yuklash
        if self.db and hasattr(self.db, "get_recent_messages"):
            try:
                recent = await self.db.get_recent_messages(user_id, limit=limit)
                if recent:
                    history = []
                    for item in recent:
                        role = item.get("role", "user")
                        parts = item.get("parts") or []
                        text = str(parts[0].get("text", "")) if parts else ""
                        if text:
                            history.append({"role": role, "content": text})

                    self.memories[user_id].extend(history)
                    logger.info(
                        f"[{self.agent_id}] Loaded {len(history)} messages from DB for user {user_id}"
                    )
            except Exception as e:
                logger.error(
                    f"[{self.agent_id}] Failed to load history for {user_id}: {e}"
                )

        return self.memories[user_id]

    async def check_and_summarize(self, user_id: int, threshold: int = 30):
        """Agar xabarlar soni thresholddan oshsa, xulosa qiladi."""
        if not self.db or not hasattr(self.db, "get_message_count"):
            return

        try:
            count = await self.db.get_message_count(user_id)
            if count >= threshold:
                logger.info(
                    f"[{self.agent_id}] Summarization triggered for user {user_id} (count: {count})"
                )

                recent_all = await self.db.get_recent_messages(user_id, limit=100)
                if not recent_all:
                    return

                history_str = "\n".join(
                    [
                        f"{'AI' if m['role']=='model' else 'User'}: {m['parts'][0]['text']}"
                        for m in recent_all
                    ]
                )
                new_summary = await self.summarize_history(user_id, history_str)

                if new_summary:
                    await self.db.set_chat_summary(user_id, new_summary)
                    # Muhim: Xotira keshini tozalaymiz, shunda keyingi safar yangi xulosa bilan yuklanadi
                    if user_id in self.memories:
                        del self.memories[user_id]
                    logger.info(
                        f"[{self.agent_id}] Updated chat summary and cleared cache for user {user_id}"
                    )
        except Exception as e:
            logger.error(f"[{self.agent_id}] Summarization error for {user_id}: {e}")

    async def summarize_history(self, user_id: int, history_text: str) -> Optional[str]:
        """Gemini yordamida suhbat tarixini qisqa va mazmuni xulosaga aylantiradi."""
        prompt = f"""
Siz profesional sales-assistent Oishasiz. Quyidagi suhbat tarixini tahlil qiling va mijoz haqidagi ENG MUHIM ma'lumotlarni qisqa (max 150-200 so'z) xulosa shaklida yozing.
Xulosada quyidagilar bo'lishi shart (agar bo'lsa):
1. Mijozning ismi va biznesi/sohasi.
2. Qaysi xizmat bilan qiziqyapti.
3. Asosiy ehtiyoji yoki muammosi.
4. Muhokama qilingan narx yoki budjet.
5. Hozirgi holat (qaysi bosqichda to'xtagan).
6. Mijozning xarakteri yoki muhim e'tirozlari.

Suhbat tarixi:
{history_text}

Xulosa (O'zbek tilida, profesional va lo'nda):
"""
        try:
            response = await self.safe_ai_call(
                contents=[{"role": "user", "parts": [{"text": prompt}]}], tools=None
            )
            if response and response.text:
                return response.text.strip()
        except Exception as e:
            logger.error(f"[{self.agent_id}] Gemini summarization API error: {e}")
        return None

    def get_session_history(self, user_id: int) -> List[Dict[str, Any]]:
        return self.memories.get(user_id, [])

    def update_history(self, user_id: int, role: str, message: str):
        if user_id not in self.memories:
            self.memories[user_id] = []

        self.memories[user_id].append({"role": role, "content": message})
        if len(self.memories[user_id]) > 20:
            self.memories[user_id] = self.memories[user_id][-20:]


class AgentManager:
    """Agentlarni boshqarish va ularni orkestratsiya qilish."""

    def __init__(self, api_keys: Dict[str, str]):
        self.api_keys = api_keys
        self.agents: Dict[str, BaseAgent] = {}

    def register_agent(self, agent: BaseAgent):
        self.agents[agent.agent_id] = agent

    def get_agent(self, agent_id: str) -> Optional[BaseAgent]:
        return self.agents.get(agent_id)
