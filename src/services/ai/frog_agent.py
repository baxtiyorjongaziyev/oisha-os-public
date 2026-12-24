"""Eat That Frog AI Logic.
Identifies the most profitable task for the day.
"""
from typing import Any, Dict, List, Optional
import structlog
import os
from google import genai
from pydantic import BaseModel

from src.services.utils.gemini_fallback import generate_content_with_fallback

logger = structlog.get_logger()

class TaskPriorityAnalysis(BaseModel):
    most_important_task_id: int
    profit_estimate: int
    reason: str
    motivation_message: str

class FrogAgent:
    def __init__(self, api_key: str = None):
        if not api_key:
            try:
                from src.settings import settings
                self.api_key = settings.GEMINI_API_KEY.get_secret_value() or os.getenv("GEMINI_API_KEY")
            except Exception:
                self.api_key = os.getenv("GEMINI_API_KEY")
        else:
            self.api_key = api_key
        self.client = genai.Client(api_key=self.api_key)
        
    async def identify_frog(
        self, tasks: List[Dict[str, Any]], context: Optional[str] = None
    ) -> TaskPriorityAnalysis:
        if not tasks:
            return None
            
        prompt = "Siz Oisha-OS ning 'Eat That Frog' (Qurbaqani Yeyish) agentisiz.\n"
        prompt += "Vazifalar ro'yxatini ko'rib chiqing va eng katta foyda olib keladigan bitta vazifani tanlang.\n\n"
        if context:
            prompt += f"Biznes konteksti:\n{context[:1500]}\n\n"
        
        for t in tasks:
            prompt += f"ID: {t.get('id')} | Sarlavha: {t.get('title')} | Izoh: {t.get('description')} | Ustuvorlik: {t.get('priority')} | Kutilayotgan foyda: ${t.get('profit_estimate', 0)}\n"
            
        prompt += "\nJavobni JSON formatida qaytaring: {most_important_task_id: int, profit_estimate: int, reason: str, motivation_message: str}. "
        prompt += "motivation_message - bu telegram xabar matni bo'lib, o'zbek tilida, energiya beradigan, motivatsion bo'lsin. 'Xayrli tong, Bosing! Bugungi Qurbaqa...' kabi."
        
        try:
            response, _model = await generate_content_with_fallback(
                self.client,
                primary_model="gemini-3.8-flash",
                contents=prompt,
                config={
                    'response_mime_type': 'application/json',
                    'response_schema': TaskPriorityAnalysis,
                },
                log_prefix="[FROG_AGENT]",
            )
            parsed = getattr(response, "parsed", None)
            if parsed is not None:
                return parsed
            # Gemini boʻlmagan zaxira provayder faqat matn qaytaradi
            text = response.text or ""
            return TaskPriorityAnalysis.model_validate_json(text[text.find("{"): text.rfind("}") + 1])
        except Exception as e:
            logger.error(f"[FROG_AGENT] Error identifying frog: {e}")
            return None
