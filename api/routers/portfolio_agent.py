from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from controllers import portfolio_agent_questions as questions
from middleware.auth import require_auth
from utils.database import get_db

router = APIRouter(prefix="/portfolio/agent", tags=["Portfolio Agent"])


class Question(BaseModel):
    question: str = Field(min_length=1, max_length=questions.MAX_LEN, pattern=r"\S")
    after_id: int | None = None  # the question before it, for "and June?"


@router.post("/ask")
async def ask(body: Question, db: AsyncSession = Depends(get_db), user: dict = Depends(require_auth)):
    """One question about the settlement. Changes nothing but its own log."""
    who = str(user.get("username") or user.get("email") or user.get("user_id") or "unknown")[:200]
    out = await questions.ask(db, body.question, who, body.after_id)
    await db.commit()
    return out
