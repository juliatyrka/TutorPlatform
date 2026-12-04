import time
from datetime import datetime
from typing import Optional
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.events.repository import event_repo
from app.db.session import db

router = APIRouter(prefix="/api/lessons", tags=["Lessons"])

# Schematy Pydantic
class BookLessonRequest(BaseModel):
    student_id: int = Field(..., description="ID ucznia")
    teacher_id: int = Field(..., description="ID nauczyciela")
    lesson_time: str = Field(..., example="2026-11-01 16:00:00", description="Data i godzina lekcji")
    cost: float = Field(..., gt=0, description="Koszt lekcji w PLN")

class CompleteLessonRequest(BaseModel):
    teacher_id: int = Field(..., description="ID nauczyciela potwierdzającego wykonanie lekcji")

class ReviewLessonRequest(BaseModel):
    student_id: int = Field(..., description="ID ucznia oceniającego lekcję")
    rating: int = Field(..., ge=1, le=5, description="Ocena od 1 do 5")
    comment: str = Field(..., description="Treść opinii")


@router.post("/book")
async def book_lesson(request: BookLessonRequest):
    """
    COMMAND: Rezerwacja zajęć z walidacją terminów i salda.
    """
    # 1. Walidacja salda ucznia
    wallet = await db.fetchrow("SELECT balance FROM read_model_wallets WHERE user_id = $1", request.student_id)
    current_balance = float(wallet["balance"]) if wallet else 0.0

    if current_balance < request.cost:
        raise HTTPException(
            status_code=400,
            detail=f"Niewystarczające środki w portfelu. Aktualne saldo: {current_balance:.2f} PLN, koszt: {request.cost:.2f} PLN."
        )

    # 2. Walidacja dostępności nauczyciela w danym terminie
    teacher_busy = await db.fetchrow("""
        SELECT lesson_id FROM read_model_schedule 
        WHERE teacher_id = $1 AND lesson_time = $2 AND status = 'SCHEDULED'
    """, request.teacher_id, request.lesson_time)

    if teacher_busy:
        raise HTTPException(
            status_code=409,
            detail="Nauczyciel ma już zarezerwowaną lekcję w tym terminie."
        )

    # 3. Walidacja dostępności ucznia w danym terminie
    student_busy = await db.fetchrow("""
        SELECT lesson_id FROM read_model_schedule 
        WHERE student_id = $1 AND lesson_time = $2 AND status = 'SCHEDULED'
    """, request.student_id, request.lesson_time)

    if student_busy:
        raise HTTPException(
            status_code=409,
            detail="Masz już zarezerwowaną inną lekcję w tym samym czasie."
        )

    # 4. Generowanie ID i emisja zdarzeń (wykonuje się TYLKO gdy walidacja przejdzie pomyślnie)
    lesson_id = int(time.time() * 1000) % 10000000

    await event_repo.append_event(
        aggregate_id=request.student_id,
        aggregate_type="WALLET",
        event_type="LESSON_BOOKED",
        payload={"amount": request.cost, "lesson_id": lesson_id}
    )

    await event_repo.append_event(
        aggregate_id=lesson_id,
        aggregate_type="LESSON",
        event_type="LESSON_BOOKED",
        payload={
            "student_id": request.student_id,
            "teacher_id": request.teacher_id,
            "lesson_time": request.lesson_time,
            "cost": request.cost
        }
    )

    return {
        "message": "Lekcja została pomyślnie zarezerwowana!",
        "lesson_id": lesson_id,
        "remaining_balance": current_balance - request.cost
    }


@router.post("/{lesson_id}/complete")
async def complete_lesson(lesson_id: int, request: CompleteLessonRequest):
    """
    COMMAND: Oznaczenie lekcji jako odbytej przez nauczyciela.
    """
    lesson = await db.fetchrow("SELECT * FROM read_model_schedule WHERE lesson_id = $1", lesson_id)
    if not lesson:
        raise HTTPException(status_code=404, detail="Lekcja nie została znaleziona.")

    if lesson["teacher_id"] != request.teacher_id:
        raise HTTPException(status_code=403, detail="Tylko przypisany nauczyciel może oznaczyć lekcję jako odbyta.")

    if lesson["status"] == "COMPLETED":
        raise HTTPException(status_code=400, detail="Lekcja została już wcześniej oznaczona jako ukończona.")

    event = await event_repo.append_event(
        aggregate_id=lesson_id,
        aggregate_type="LESSON",
        event_type="LESSON_COMPLETED",
        payload={"teacher_id": request.teacher_id}
    )

    return {"message": "Lekcja została pomyślnie oznaczona jako ukończona.", "lesson_id": lesson_id}


@router.post("/{lesson_id}/review")
async def review_lesson(lesson_id: int, request: ReviewLessonRequest):
    """
    COMMAND: Wystawienie opinii po ukończonej lekcji przez ucznia.
    Automatycznie przelicza średnią ocen nauczyciela w profilu.
    """
    lesson = await db.fetchrow("SELECT * FROM read_model_schedule WHERE lesson_id = $1", lesson_id)
    if not lesson:
        raise HTTPException(status_code=404, detail="Lekcja nie została znaleziona.")

    if lesson["student_id"] != request.student_id:
        raise HTTPException(status_code=403, detail="Tylko uczeń uczestniczący w lekcji może wystawić opinię.")

    if lesson["status"] != "COMPLETED":
        raise HTTPException(status_code=400, detail="Można ocenić tylko lekcję ze statusem COMPLETED.")

    if lesson["is_reviewed"]:
        raise HTTPException(status_code=400, detail="Ta lekcja została już wcześniej oceniona.")

    event = await event_repo.append_event(
        aggregate_id=lesson_id,
        aggregate_type="LESSON",
        event_type="LESSON_REVIEWED",
        payload={
            "student_id": request.student_id,
            "teacher_id": lesson["teacher_id"],
            "rating": request.rating,
            "comment": request.comment
        }
    )

    return {"message": "Opinia została pomyślnie zapisana. Średnia ocen nauczyciela została zaktualizowana."}


@router.get("/schedule/{user_id}")
async def get_user_schedule(user_id: int):
    """
    QUERY: Pobranie harmonogramu zajęć dla danego użytkownika (ucznia lub nauczyciela).
    """
    rows = await db.pool.fetch("""
        SELECT lesson_id, teacher_id, student_id, lesson_time, cost, status, is_reviewed, created_at
        FROM read_model_schedule
        WHERE student_id = $1 OR teacher_id = $1
        ORDER BY lesson_time ASC;
    """, user_id)

    results = []
    for r in rows:
        item = dict(r)
        item["cost"] = float(item["cost"])
        item["lesson_time"] = str(item["lesson_time"])
        item["created_at"] = str(item["created_at"])
        results.append(item)

    return {"user_id": user_id, "schedule": results}