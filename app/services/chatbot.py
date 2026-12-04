import json
import re
from datetime import datetime, timedelta
from app.db.session import db

DAYS_PL = ["Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek", "Sobota", "Niedziela"]

STOPWORDS = {
    "znajdz", "znajdź", "mi", "nauczyciela", "korepetytora", "ktory", "który", "jest",
    "najlepiej", "oceniany", "w", "dziale", "z", "ze", "do", "na", "i", "lub", "albo",
    "pomoz", "pomóż", "ustalic", "ustalić", "plan", "nauki", "zaplanowac", "zaplanować",
    "tydzien", "tydzień", "chce", "chcę", "sie", "się", "nauczyc", "nauczyć", "lekcje",
    "lekcji", "powtorka", "powtórka", "matura", "podstawowa", "rozszerzona", "dla", "mnie",
    "mam", "tym", "tygodniu", "kartkowke", "kartkówkę", "sprawdzian", "pomoze", "pomoże",
    "polec", "poleć", "dobrego", "najlepszego"
}


def _parse_payload(payload) -> dict:
    if payload is None:
        return {}
    while isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            break
    return payload if isinstance(payload, dict) else {}


def _extract_topic_keywords(text: str) -> list[str]:
    """Wyciąga słowa kluczowe i skraca je do rdzeni na potrzeby wyszukiwania w bazie."""
    #Oczyszcza pytanie ze znaków interpunkcyjnych, odrzuca tzw. stopwords (słowa nic nieznaczące, np. „znajdź”) i przycina pozostałe wyrazy do rdzeni aby je dopasować.
    clean = re.sub(r"[^\w\sąćęłńóśźżĄĆĘŁŃÓŚŹŻ]", " ", text.lower())
    tokens = [t for t in clean.split() if len(t) >= 3 and t not in STOPWORDS]
    stems = []
    for t in tokens:
        stem = t[:7] if len(t) > 7 else (t[:5] if len(t) > 5 else t)
        if stem not in stems:
            stems.append(stem)
    return stems


async def find_best_teachers(topic_query: str) -> list[dict]:
    """
    Przeszukuje specjalizacje, nazwy lekcji i opisy ofert nauczycieli,
    a następnie sortuje wyniki według średniej oceny i liczby opinii.
    """
    stems = _extract_topic_keywords(topic_query)

    rows = await db.pool.fetch("""
        SELECT 
            u.id,
            u.full_name,
            COALESCE(p.specializations, '{}') AS specializations,
            COALESCE(p.average_rating, 0.0) AS average_rating,
            COALESCE(p.review_count, 0) AS review_count
        FROM users u
        LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
        WHERE u.role = 'teacher'
        ORDER BY COALESCE(p.average_rating, 0.0) DESC, COALESCE(p.review_count, 0) DESC;
    """)

    offer_rows = await db.pool.fetch("""
        SELECT aggregate_id AS teacher_id, payload
        FROM events
        WHERE event_type = 'LESSON_TYPE_ADDED'
        ORDER BY id DESC;
    """)

    offers_by_teacher: dict[int, list[dict]] = {}
    for r in offer_rows:
        tid = r["teacher_id"]
        offers_by_teacher.setdefault(tid, []).append(_parse_payload(r["payload"]))

    matched = []
    for r in rows:
        tid = r["id"]
        specs = list(r["specializations"] or [])
        teacher_offers = offers_by_teacher.get(tid, [])

        offer_texts = [f"{o.get('title', '')} {o.get('description', '')}" for o in teacher_offers]
        searchable_blob = f"{' '.join(specs)} {' '.join(offer_texts)}".lower()

        if not stems:
            score = 1
        else:
            score = sum(1 for s in stems if s in searchable_blob)

        if score > 0:
            matched.append({
                "id": tid,
                "full_name": r["full_name"],
                "specializations": specs,
                "average_rating": float(r["average_rating"]),
                "review_count": int(r["review_count"]),
                "offers": teacher_offers,
                "relevance": score,
            })

    matched.sort(key=lambda x: (x["relevance"], x["average_rating"], x["review_count"]), reverse=True)
    return matched


async def generate_weekly_study_plan(student_id: int, topic_query: str) -> dict:
    """
    Tworzy 7-dniowy plan nauki na podstawie zaplanowanych lekcji ucznia
    oraz dostępności tygodniowej najlepiej dopasowanego korepetytora.
    """
    now = datetime.now()
    week_end = now + timedelta(days=7)

    # 1. Istniejące lekcje ucznia w najbliższych 7 dniach
    scheduled_rows = await db.pool.fetch("""
        SELECT s.lesson_id, s.lesson_time, u.full_name AS teacher_name
        FROM read_model_schedule s
        JOIN users u ON s.teacher_id = u.id
        WHERE s.student_id = $1
          AND s.status = 'SCHEDULED'
          AND s.lesson_time >= $2
          AND s.lesson_time <= $3
        ORDER BY s.lesson_time ASC;
    """, student_id, now, week_end)

    lesson_types_map: dict[int, str] = {}
    if scheduled_rows:
        lesson_ids = [r["lesson_id"] for r in scheduled_rows]
        ev_rows = await db.pool.fetch("""
            SELECT aggregate_id, payload FROM events
            WHERE aggregate_type = 'LESSON' AND event_type = 'LESSON_BOOKED' AND aggregate_id = ANY($1::bigint[]);
        """, lesson_ids)
        for ev in ev_rows:
            p = _parse_payload(ev["payload"])
            lesson_types_map[ev["aggregate_id"]] = p.get("lesson_type", "Korepetycje")

    busy_dates = {}
    for r in scheduled_rows:
        lt = r["lesson_time"]
        d_key = lt.date() if hasattr(lt, "date") else datetime.strptime(str(lt)[:10], "%Y-%m-%d").date()
        t_str = lt.strftime("%H:%M") if hasattr(lt, "strftime") else str(lt)[11:16]
        busy_dates[d_key] = {
            "time": t_str,
            "teacher_name": r["teacher_name"],
            "lesson_type": lesson_types_map.get(r["lesson_id"], "Korepetycje"),
        }

    # 2. Szukamy rekomendowanego nauczyciela i jego dni pracy
    teachers = await find_best_teachers(topic_query)
    best_teacher = teachers[0] if teachers else None
    teacher_days: dict[int, str] = {}

    if best_teacher:
        avail_rows = await db.pool.fetch("""
            SELECT payload FROM events
            WHERE aggregate_id = $1 AND event_type = 'WEEKLY_AVAILABILITY_SET'
            ORDER BY id DESC;
        """, best_teacher["id"])
        for r in avail_rows:
            p = _parse_payload(r["payload"])
            dow = p.get("day_of_week")
            if dow is not None:
                try:
                    dow_int = int(dow)
                    if dow_int not in teacher_days:
                        teacher_days[dow_int] = f"{p.get('start_time', '10:00')}–{p.get('end_time', '16:00')}"
                except (ValueError, TypeError):
                    continue

    # 3. Rozpisanie planu na 7 dni (czyste komunikaty bez surowych rdzeni słów)
    plan_days = []
    tutoring_proposed = 0

    for offset in range(1, 8):
        day_dt = now + timedelta(days=offset)
        d_date = day_dt.date()
        dow = day_dt.weekday()
        day_name = f"{DAYS_PL[dow]} ({d_date.strftime('%d.%m')})"

        if d_date in busy_dates:
            existing = busy_dates[d_date]
            plan_days.append({
                "day": day_name,
                "type": "booked",
                "task": f"Masz już zaplanowaną lekcję o {existing['time']}: {existing['lesson_type']} z {existing['teacher_name']}."
            })
        elif best_teacher and dow in teacher_days and tutoring_proposed < 2:
            tutoring_proposed += 1
            session_num = "cz. 1 — teoria i podstawy" if tutoring_proposed == 1 else "cz. 2 — zadania egzaminacyjne"
            plan_days.append({
                "day": day_name,
                "type": "tutor",
                "task": f"Korepetycje (60 min) z {best_teacher['full_name']} ({session_num}). Nauczyciel dostępny w godz. {teacher_days[dow]}."
            })
        elif dow in (5, 6):
            plan_days.append({
                "day": day_name,
                "type": "review",
                "task": "Powtórka własna (45 min): zestaw zadań podsumowujących i utrwalenie najważniejszych zagadnień."
            })
        else:
            plan_days.append({
                "day": day_name,
                "type": "practice",
                "task": "Praca własna (30–45 min): powtórzenie notatek z zajęć i rozwiązanie 5–8 zadań praktycznych."
            })

    return {
        "best_teacher": best_teacher,
        "days": plan_days,
        "existing_count": len(scheduled_rows),
    }


async def process_chat_message(student_id: int, message: str) -> dict:
    """Główny router intencji chatbota — rozdziela rekomendacje od planu nauki."""
    msg_lower = message.lower().strip()

    # Wyzwalacze wyłącznie dla planu nauki / harmonogramu (bez podciągu 'uczyc' z 'nauczyciela')
    wants_plan = any(k in msg_lower for k in [
        "plan", "zaplanuj", "zaplanować", "zaplanowac", "rozpisz",
        "podzial", "podział", "harmonogram", "plan nauki", "tydzień nauki", "tydzien nauki"
    ])

    wants_teacher = any(k in msg_lower for k in [
        "nauczyciel", "korepetytor", "ocenian", "polec", "poleć",
        "znajdz", "znajdź", "kto", "kartkowk", "kartkówk", "sprawdzian", "matur"
    ])

    fallback_reply = None
    if not wants_plan and not wants_teacher:
        fallback_reply = (
            "Nie jestem pewien, czy chodzi o wybór korepetytora, czy o ułożenie harmonogramu. "
            "Spróbuj napisać np.: <strong>„Poleć nauczyciela z matematyki”</strong> albo "
            "<strong>„Zaplanuj mi tydzień nauki z trygonometrii”</strong>."
        )

    teachers = await find_best_teachers(message) if wants_teacher else []
    plan = await generate_weekly_study_plan(student_id, message) if wants_plan else None

    return {
        "wants_teacher": wants_teacher,
        "wants_plan": wants_plan,
        "teachers": teachers[:3],
        "plan": plan,
        "fallback_reply": fallback_reply,
    }