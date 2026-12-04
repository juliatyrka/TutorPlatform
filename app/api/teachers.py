from typing import Optional, List
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from app.events.repository import event_repo
from app.db.session import db

router = APIRouter(prefix="/api/teachers", tags=["Teachers"])


class AddSpecializationRequest(BaseModel):
    teacher_id: int = Field(..., description="ID nauczyciela (np. 2)")
    specialization: str = Field(..., min_length=2, example="Matura Rozszerzona", description="Nazwa specjalizacji/przedmiotu")


@router.post("/specialization")
async def add_specialization(request: AddSpecializationRequest):
    """
    COMMAND: Dodanie nowej specjalizacji przez nauczyciela.
    """
    # 1. Sprawdzamy czy użytkownik istnieje i jest nauczycielem
    teacher = await db.fetchrow("SELECT id, role, full_name FROM users WHERE id = $1 AND role = 'teacher'", request.teacher_id)
    if not teacher:
        raise HTTPException(status_code=404, detail="Nauczyciel o podanym ID nie istnieje.")

    # 2. Emitujemy zdarzenie w architekturze Event Sourcing
    event = await event_repo.append_event(
        aggregate_id=request.teacher_id,
        aggregate_type="TEACHER",
        event_type="SPECIALIZATION_ADDED",
        payload={"specialization": request.specialization.strip()}
    )

    return {
        "message": f"Specjalizacja '{request.specialization}' została dodana do profilu nauczyciela {teacher['full_name']}.",
        "event_id": event["id"],
        "created_at": event["created_at"]
    }


@router.get("")
async def get_teachers(specialization: Optional[str] = Query(None, description="Filtruj wg specjalizacji (np. Matura Rozszerzona)")):
    """
    QUERY: Pobranie listy wszystkich nauczycieli wraz z ich ocenami i specjalizacjami.
    """
    if specialization:
        query = """
            SELECT u.id as teacher_id, u.full_name, u.email, 
                   COALESCE(p.specializations, '{}') as specializations,
                   COALESCE(p.average_rating, 0.00) as average_rating,
                   COALESCE(p.review_count, 0) as review_count
            FROM users u
            LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
            WHERE u.role = 'teacher' AND $1 = ANY(p.specializations)
            ORDER BY p.average_rating DESC, u.full_name ASC;
        """
        rows = await db.pool.fetch(query, specialization)
    else:
        query = """
            SELECT u.id as teacher_id, u.full_name, u.email, 
                   COALESCE(p.specializations, '{}') as specializations,
                   COALESCE(p.average_rating, 0.00) as average_rating,
                   COALESCE(p.review_count, 0) as review_count
            FROM users u
            LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
            WHERE u.role = 'teacher'
            ORDER BY p.average_rating DESC, u.full_name ASC;
        """
        rows = await db.pool.fetch(query)

    results = []
    for r in rows:
        item = dict(r)
        item["average_rating"] = float(item["average_rating"])
        item["specializations"] = list(item["specializations"]) if item["specializations"] else []
        results.append(item)

    return {"count": len(results), "teachers": results}


@router.get("/{teacher_id}")
async def get_teacher_profile(teacher_id: int):
    """
    QUERY: Pobranie szczegółowego profilu wybranego nauczyciela wraz z listą opinii.
    """
    teacher = await db.fetchrow("""
        SELECT u.id as teacher_id, u.full_name, u.email, 
               COALESCE(p.specializations, '{}') as specializations,
               COALESCE(p.average_rating, 0.00) as average_rating,
               COALESCE(p.review_count, 0) as review_count
        FROM users u
        LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
        WHERE u.id = $1 AND u.role = 'teacher';
    """, teacher_id)

    if not teacher:
        raise HTTPException(status_code=404, detail="Nauczyciel nie został znaleziony.")

    # Pobranie opinii dla danego nauczyciela
    reviews_rows = await db.pool.fetch("""
        SELECT r.review_id, r.lesson_id, r.rating, r.comment, r.created_at, u.full_name as student_name
        FROM read_model_reviews r
        JOIN users u ON r.student_id = u.id
        WHERE r.teacher_id = $1
        ORDER BY r.created_at DESC;
    """, teacher_id)

    reviews = []
    for r in reviews_rows:
        rev = dict(r)
        rev["created_at"] = str(rev["created_at"])
        reviews.append(rev)

    profile = dict(teacher)
    profile["average_rating"] = float(profile["average_rating"])
    profile["specializations"] = list(profile["specializations"]) if profile["specializations"] else []
    profile["reviews"] = reviews

    return profile