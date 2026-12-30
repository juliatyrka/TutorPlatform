import json
import time
import html
from datetime import datetime, timedelta
from typing import Optional
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request, Form
from fastapi.templating import Jinja2Templates
from fastapi.responses import HTMLResponse, RedirectResponse

from app.core.security import hash_password, verify_password, create_session_token, get_current_user
from app.core.config import settings
from app.db.session import db
from app.events.repository import event_repo

from app.api.wallet import router as wallet_router
from app.api.lessons import router as lessons_router
from app.api.teachers import router as teachers_router

from app.services.chatbot import process_chat_message

templates = Jinja2Templates(directory="app/templates")

DAYS_NAMES = ["Poniedziałek", "Wtorek", "Środa", "Czwartek", "Piątek", "Sobota", "Niedziela"]


def parse_payload(payload):
    """Pomocnicza funkcja bezpiecznie parsująca payload z bazy (obsługuje dict, JSON string oraz podwójne kodowanie)."""
    if payload is None:
        return {}
    while isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            break
    return payload if isinstance(payload, dict) else {}


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Zarządzanie cyklem życia aplikacji i pulą połączeń asyncpg."""
    try:
        await db.connect()
    except Exception as e:
        print(f"BŁĄD POŁĄCZENIA Z BAZĄ DANYCH: {e}")
    yield
    await db.disconnect()


app = FastAPI(
    title=settings.PROJECT_NAME,
    lifespan=lifespan
)

app.include_router(wallet_router)
app.include_router(lessons_router)
app.include_router(teachers_router)


# ==========================================
# TRASY GŁÓWNYCH WIDOKÓW HTML (Jinja2)
# ==========================================

@app.get("/")
async def render_home(request: Request):
    user = await get_current_user(request)
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"title": "Strona Główna - TutorPlatform", "user": user}
    )


@app.get("/wallet-view")
async def render_wallet_view(request: Request):
    user = await get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="wallet.html",
        context={"title": "Portfel Ucznia - TutorPlatform", "user": user}
    )


@app.get("/teachers-view")
async def render_teachers_view(request: Request):
    user = await get_current_user(request)
    return templates.TemplateResponse(
        request=request,
        name="teachers.html",
        context={"title": "Katalog Korepetytorów - TutorPlatform", "user": user}
    )


@app.get("/schedule-view")
async def render_schedule_view(request: Request):
    user = await get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    return templates.TemplateResponse(
        request=request,
        name="schedule.html",
        context={"title": "Harmonogram Zajęć - TutorPlatform", "user": user}
    )


@app.get("/student-panel")
async def render_student_panel(request: Request):
    user = await get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    if user["role"] != "student":
        return RedirectResponse(url="/teacher-panel", status_code=302)

    teachers = await db.pool.fetch("SELECT id, full_name FROM users WHERE role = 'teacher' ORDER BY full_name ASC;")
    today_str = datetime.now().strftime("%Y-%m-%d")

    return templates.TemplateResponse(
        request=request,
        name="student_panel.html",
        context={
            "title": "Panel Ucznia - TutorPlatform",
            "user": user,
            "teachers": teachers,
            "today_date": today_str
        }
    )


@app.get("/teacher-panel")
async def render_teacher_panel(request: Request):
    user = await get_current_user(request)
    if not user:
        return RedirectResponse(url="/login", status_code=302)
    if user["role"] != "teacher":
        return RedirectResponse(url="/student-panel", status_code=302)

    return templates.TemplateResponse(
        request=request,
        name="teacher_panel.html",
        context={
            "title": "Panel Nauczyciela - TutorPlatform",
            "user": user
        }
    )


# ==========================================
# MODUŁ AUTORYZACJI (LOGOWANIE I REJESTRACJA)
# ==========================================

@app.get("/login")
async def render_login(request: Request):
    user = await get_current_user(request)
    if user:
        return RedirectResponse(url="/student-panel" if user["role"] == "student" else "/teacher-panel",
                                status_code=302)
    return templates.TemplateResponse(request=request, name="login.html", context={"title": "Logowanie", "user": None})


@app.get("/register")
async def render_register(request: Request):
    user = await get_current_user(request)
    if user:
        return RedirectResponse(url="/student-panel" if user["role"] == "student" else "/teacher-panel",
                                status_code=302)
    return templates.TemplateResponse(request=request, name="register.html",
                                      context={"title": "Rejestracja", "user": None})


@app.post("/auth/register", response_class=HTMLResponse)
async def register_user(
        full_name: str = Form(...),
        email: str = Form(...),
        password: str = Form(...),
        role: str = Form(...)
):
    try:
        clean_email = email.strip().lower()
        clean_name = full_name.strip()

        if len(password) < 6:
            return "<div class='bg-amber-100 border border-amber-400 text-amber-800 p-3 rounded text-xs'>⚠️ Hasło musi mieć co najmniej 6 znaków.</div>"

        if role not in ("student", "teacher"):
            return "<div class='bg-red-100 border border-red-400 text-red-700 p-3 rounded text-xs'>❌ Nieprawidłowa rola użytkownika.</div>"

        existing = await db.fetchrow("SELECT id FROM users WHERE email = $1", clean_email)
        if existing:
            return "<div class='bg-amber-100 border border-amber-400 text-amber-800 p-3 rounded text-xs'>⚠️ Konto z tym adresem e-mail już istnieje. <a href='/login' class='underline font-bold'>Zaloguj się</a>.</div>"

        # Synchronizacja sekwencji ID na wypadek ręcznych wpisów w bazie
        await db.pool.execute("""
                              SELECT setval(pg_get_serial_sequence('users', 'id'),
                                            COALESCE((SELECT MAX(id) FROM users), 0) + 1, false);
                              """)

        pw_hash = hash_password(password)

        # 1. Zapis użytkownika w tabeli users
        new_user = await db.fetchrow("""
                                     INSERT INTO users (full_name, email, role, password_hash)
                                     VALUES ($1, $2, $3, $4) RETURNING id, role;
                                     """, clean_name, clean_email, role, pw_hash)

        user_id = new_user["id"]

        # 2. Emisja zdarzenia USER_REGISTERED do Event Store
        await event_repo.append_event(
            aggregate_id=user_id,
            aggregate_type="USER",
            event_type="USER_REGISTERED",
            payload={"full_name": clean_name, "email": clean_email, "role": role}
        )

        # 3. Inicjalizacja odpowiedniego Read Modelu
        if role == "student":
            await db.pool.execute(
                "INSERT INTO read_model_wallets (user_id, balance) VALUES ($1, 0.00) ON CONFLICT DO NOTHING;",
                user_id
            )
        else:
            await db.pool.execute(
                "INSERT INTO read_model_teacher_profiles (teacher_id, specializations, average_rating, review_count) VALUES ($1, '{}', 0.00, 0) ON CONFLICT DO NOTHING;",
                user_id
            )

        # 4. Ustawienie ciasteczka sesji i wyświetlenie potwierdzenia z przyciskiem przejścia do panelu
        token = create_session_token(user_id, role)
        panel_url = "/student-panel" if role == "student" else "/teacher-panel"
        role_label = "Ucznia" if role == "student" else "Nauczyciela"

        html_msg = f"""
        <div class="bg-emerald-100 border border-emerald-400 text-emerald-900 p-4 rounded-lg text-xs space-y-3">
            <p class="font-bold text-sm">✅ Konto zostało pomyślnie utworzone!</p>
            <p>Zarejestrowano jako <strong>{clean_name}</strong> (ID: {user_id}, rola: {role_label}).</p>
            <a href="{panel_url}" class="inline-block w-full text-center bg-emerald-600 hover:bg-emerald-700 text-white font-bold py-2 px-4 rounded transition">
                Przejdź do Panelu {role_label} →
            </a>
        </div>
        """

        response = HTMLResponse(content=html_msg)
        response.set_cookie(key="session_token", value=token, httponly=True, max_age=86400 * 7, samesite="lax")
        return response

    except Exception as e:
        return f"""
        <div class="bg-red-100 border border-red-400 text-red-800 p-3 rounded text-xs">
            ❌ <strong>Nie udało się utworzyć konta:</strong> {str(e)}
        </div>
        """


@app.post("/auth/login", response_class=HTMLResponse)
async def login_user(email: str = Form(...), password: str = Form(...)):
    try:
        user = await db.fetchrow("SELECT id, full_name, role, password_hash FROM users WHERE email = $1",
                                 email.strip().lower())

        if not user or not verify_password(password, user["password_hash"]):
            return "<div class='bg-red-100 border border-red-400 text-red-700 p-3 rounded text-xs'>❌ Nieprawidłowy adres e-mail lub hasło.</div>"

        token = create_session_token(user["id"], user["role"])
        redirect_url = "/student-panel" if user["role"] == "student" else "/teacher-panel"

        response = HTMLResponse(
            content="<div class='bg-emerald-100 border border-emerald-400 text-emerald-800 p-3 rounded text-xs'>✅ Zalogowano pomyślnie! Przekierowanie do panelu...</div>")
        response.set_cookie(key="session_token", value=token, httponly=True, max_age=86400 * 7, samesite="lax")
        response.headers["HX-Redirect"] = redirect_url
        return response

    except Exception as e:
        return f"<div class='bg-red-100 border border-red-400 text-red-800 p-3 rounded text-xs'>❌ Błąd logowania: {str(e)}</div>"


@app.get("/auth/logout")
async def logout_user():
    response = RedirectResponse(url="/login", status_code=302)
    response.delete_cookie("session_token")
    return response


# ==========================================
# ENDPOINTY HTMX (PARTIAL HTML RENDERING)
# ==========================================

# --- MODUŁ PORTFELA ---

@app.get("/views/wallet/balance/{user_id}", response_class=HTMLResponse)
async def get_wallet_balance_html(request: Request, user_id: int):
    row = await db.fetchrow("SELECT balance FROM read_model_wallets WHERE user_id = $1", user_id)
    balance = float(row["balance"]) if row else 0.00
    return f"""
    <div id="wallet-balance" class="bg-indigo-50 border border-indigo-200 rounded-lg p-6 text-center mb-6">
        <span class="text-sm text-indigo-700 font-medium uppercase tracking-wider">Aktualne Saldo</span>
        <div class="text-4xl font-extrabold text-indigo-900 mt-2">{balance:.2f} PLN</div>
    </div>
    """


@app.post("/views/wallet/topup", response_class=HTMLResponse)
async def topup_wallet_html(request: Request, user_id: int = Form(...), amount: float = Form(..., gt=0, allow_inf_nan=False), payment_method: str = Form(...)):
    await event_repo.append_event(
        aggregate_id=user_id, aggregate_type="WALLET", event_type="WALLET_TOPUP", payload={"amount": amount, "payment_method": payment_method}
    )
    row = await db.fetchrow("SELECT balance FROM read_model_wallets WHERE user_id = $1", user_id)
    new_balance = float(row["balance"]) if row else amount
    return f"""
    <div id="wallet-balance" class="bg-indigo-50 border border-indigo-200 rounded-lg p-6 text-center mb-6 relative">
        <div class="bg-emerald-500 text-white text-xs font-semibold px-3 py-1 rounded-full absolute top-2 right-2 animate-bounce">
            + {amount:.2f} PLN ({payment_method})
        </div>
        <span class="text-sm text-indigo-700 font-medium uppercase tracking-wider">Aktualne Saldo</span>
        <div class="text-4xl font-extrabold text-indigo-900 mt-2">{new_balance:.2f} PLN</div>
    </div>
    """


# --- MODUŁ OFERTY NAUCZYCIELA, GRAFIKU I WYJĄTKÓW ---

@app.post("/views/teachers/offers", response_class=HTMLResponse)
async def add_teacher_offer_html(
    teacher_id: int = Form(...),
    title: str = Form(...),
    price: float = Form(...),
    duration_minutes: int = Form(60),
    description: str = Form("")
):
    await event_repo.append_event(
        aggregate_id=teacher_id,
        aggregate_type="TEACHER",
        event_type="LESSON_TYPE_ADDED",
        payload={
            "title": title.strip(),
            "price": price,
            "duration_minutes": duration_minutes,
            "description": description.strip()
        }
    )
    return await get_teacher_offers_html(teacher_id=teacher_id)


@app.get("/views/teachers/offers/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_offers_html(teacher_id: int):
    rows = await db.pool.fetch("""
        SELECT payload FROM events 
        WHERE aggregate_id = $1 AND event_type = 'LESSON_TYPE_ADDED'
        ORDER BY id DESC;
    """, teacher_id)

    if not rows:
        return "<p class='text-xs text-gray-400 italic'>Brak zdefiniowanych typów lekcji w cenniku.</p>"

    offers_html = []
    for r in rows:
        p = parse_payload(r["payload"])
        duration = p.get("duration_minutes", 60)
        offers_html.append(f"""
        <div class="border-b py-2 last:border-b-0">
            <div class="flex justify-between items-center">
                <span class="font-bold text-xs text-gray-800">{p.get("title")} <span class="text-[10px] text-gray-500 font-normal">({duration} min)</span></span>
                <span class="text-xs font-bold text-emerald-700 bg-emerald-50 px-2 py-0.5 rounded">{float(p.get("price")):.2f} PLN</span>
            </div>
            <p class="text-[11px] text-gray-500 mt-0.5">{p.get("description", "")}</p>
        </div>
        """)

    return "".join(offers_html)


@app.get("/views/teachers/offers-select/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_offers_select_html(teacher_id: int = 2):
    rows = await db.pool.fetch("""
        SELECT payload FROM events 
        WHERE aggregate_id = $1 AND event_type = 'LESSON_TYPE_ADDED'
        ORDER BY id DESC;
    """, teacher_id)

    # Brak zdefiniowanych ofert u tego nauczyciela — blokujemy możliwość wyboru
    if not rows:
        return """
        <div>
            <label class="block text-xs font-semibold text-gray-600 mb-1">Typ Lekcji, Czas & Cennik</label>
            <div class="bg-amber-50 border border-amber-300 text-amber-900 p-3 rounded-md text-xs">
                ⚠️ <strong>Brak dostępnej oferty:</strong> Ten korepetytor nie ustalił jeszcze typów lekcji ani cennika. Rezerwacja jest tymczasowo niedostępna.
            </div>
            <input type="hidden" name="lesson_type" value="">
            <script>
                (function() {
                    const costInput = document.getElementById('cost-input');
                    if (costInput) costInput.value = "0";
                })();
            </script>
        </div>
        """

    options = []
    first_payload = parse_payload(rows[0]["payload"])
    first_price = first_payload.get("price", 0)
    first_desc = html.escape(str(first_payload.get("description", "")))
    default_info = f"<strong>Czas trwania:</strong> {first_payload.get('duration_minutes', 60)} min | {first_desc}"

    for r in rows:
        p = parse_payload(r["payload"])
        duration = p.get("duration_minutes", 60)
        safe_title = html.escape(str(p.get("title", "")), quote=True)
        safe_desc = html.escape(str(p.get("description", "")), quote=True)
        price_val = p.get("price", 0)

        options.append(f"""
        <option value="{safe_title}" data-price="{price_val}" data-duration="{duration}" data-description="{safe_desc}">
            {safe_title} — {duration} min ({float(price_val):.2f} PLN)
        </option>
        """)

    return f"""
    <div>
        <label class="block text-xs font-semibold text-gray-600 mb-1">Typ Lekcji, Czas & Cennik</label>
        <select name="lesson_type" onchange="updateLessonDetails(this)" class="w-full px-3 py-2 border rounded-md text-sm focus:ring-2 focus:ring-indigo-500 focus:outline-none">
            {"".join(options)}
        </select>
        <p id="offer-description-box" class="text-xs text-indigo-700 bg-indigo-50 border border-indigo-100 p-2 rounded mt-2 italic">
            {default_info}
        </p>
        <script>
            (function() {{
                const costInput = document.getElementById('cost-input');
                if (costInput) costInput.value = "{first_price}";
            }})();
        </script>
    </div>
    """

@app.get("/views/teachers/offers-select", response_class=HTMLResponse)
async def get_teacher_offers_select_query_html(teacher_id: Optional[int] = None):
    if not teacher_id:
        row = await db.fetchrow("SELECT id FROM users WHERE role = 'teacher' ORDER BY full_name ASC LIMIT 1;")
        teacher_id = row["id"] if row else 2
    return await get_teacher_offers_select_html(teacher_id=teacher_id)


@app.post("/views/teachers/weekly-availability", response_class=HTMLResponse)
async def set_teacher_weekly_availability_html(
    teacher_id: int = Form(...),
    day_of_week: int = Form(...),
    start_time: str = Form(...),
    end_time: str = Form(...)
):
    await event_repo.append_event(
        aggregate_id=teacher_id,
        aggregate_type="TEACHER",
        event_type="WEEKLY_AVAILABILITY_SET",
        payload={
            "day_of_week": int(day_of_week),
            "day_name": DAYS_NAMES[int(day_of_week)],
            "start_time": start_time,
            "end_time": end_time
        }
    )
    return await get_teacher_weekly_availability_html(teacher_id=teacher_id)


@app.get("/views/teachers/weekly-availability/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_weekly_availability_html(teacher_id: int):
    rows = await db.pool.fetch("""
        SELECT payload FROM events 
        WHERE aggregate_id = $1 AND event_type = 'WEEKLY_AVAILABILITY_SET'
        ORDER BY id ASC;
    """, teacher_id)

    if not rows:
        return "<p class='text-xs text-gray-400 italic'>Brak zdefiniowanego grafiku tygodniowego (brak ustalonych dni wolnych/pracy).</p>"

    schedule_map = {}
    for r in rows:
        p = parse_payload(r["payload"])
        schedule_map[int(p["day_of_week"])] = f"{p['start_time']} - {p['end_time']}"

    items = []
    for day_idx, name in enumerate(DAYS_NAMES):
        if day_idx in schedule_map:
            items.append(f"""
            <div class="flex justify-between items-center text-xs py-1 border-b last:border-b-0">
                <span class="font-semibold text-gray-700">{name}:</span>
                <span class="text-indigo-600 font-bold">{schedule_map[day_idx]}</span>
            </div>
            """)

    return "".join(items)


@app.post("/views/teachers/exceptions", response_class=HTMLResponse)
async def add_teacher_exception_html(
    teacher_id: int = Form(...),
    exception_date: str = Form(...),
    reason: str = Form("")
):
    await event_repo.append_event(
        aggregate_id=teacher_id,
        aggregate_type="TEACHER",
        event_type="EXCEPTION_DATE_ADDED",
        payload={
            "exception_date": exception_date.strip(),
            "reason": reason.strip()
        }
    )
    return await get_teacher_exceptions_html(teacher_id=teacher_id)


@app.get("/views/teachers/exceptions/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_exceptions_html(teacher_id: int):
    rows = await db.pool.fetch("""
        SELECT payload FROM events 
        WHERE aggregate_id = $1 AND event_type = 'EXCEPTION_DATE_ADDED'
        ORDER BY id DESC;
    """, teacher_id)

    if not rows:
        return "<p class='text-xs text-gray-400 italic'>Brak zgłoszonych dni wolnych.</p>"

    items = []
    for r in rows:
        p = parse_payload(r["payload"])
        reason_str = f" ({p['reason']})" if p.get("reason") else ""
        items.append(f"""
        <div class="flex justify-between items-center text-xs py-1 border-b last:border-b-0 text-amber-800">
            <span class="font-bold">🚫 {p['exception_date']}</span>
            <span class="text-[11px] text-gray-500">{reason_str}</span>
        </div>
        """)

    return "".join(items)


@app.get("/views/teachers/slots", response_class=HTMLResponse)
async def get_teacher_available_slots(teacher_id: int = 2, selected_date: Optional[str] = None):
    """
    Generuje sloty co 30 minut z uwzględnieniem tygodniowej dostępności i dni wyjątków.
    Filtruje i odrzuca daty oraz godziny z przeszłości (relative to datetime.now()).
    """
    now = datetime.now()
    if not selected_date or not selected_date.strip():
        selected_date = now.strftime("%Y-%m-%d")

    # Standaryzacja parsowania daty
    try:
        parsed_dt = datetime.strptime(selected_date.strip(), "%Y-%m-%d")
    except ValueError:
        try:
            parsed_dt = datetime.strptime(selected_date.strip(), "%d.%m.%Y")
        except ValueError:
            return "<p class='text-xs text-red-500 text-center py-2'>Niepoprawny format daty.</p>"

    # 0. Blokada dat z przeszłości
    if parsed_dt.date() < now.date():
        return """
        <div class="bg-gray-100 border border-gray-300 text-gray-500 p-3 rounded text-xs text-center">
            ⏳ Nie można rezerwować terminów z przeszłości. Wybierz dzisiejszą lub przyszłą datę.
        </div>
        """

    weekday = parsed_dt.weekday()  # 0 = Poniedziałek, ..., 6 = Niedziela
    clean_date_str = parsed_dt.strftime("%Y-%m-%d")

    # 1. Sprawdzamy czy dany dzień to Dzień Wolny (Exception)
    exception_rows = await db.pool.fetch("""
                                         SELECT payload
                                         FROM events
                                         WHERE aggregate_id = $1
                                           AND event_type = 'EXCEPTION_DATE_ADDED'
                                         ORDER BY id DESC;
                                         """, teacher_id)

    for r in exception_rows:
        p_exc = parse_payload(r["payload"])
        if p_exc.get("exception_date") == clean_date_str:
            reason = p_exc.get("reason", "Dzień wolny") or "Dzień wolny"
            return f"""
            <div class="bg-amber-50 border border-amber-300 text-amber-900 p-3 rounded text-xs text-center">
                🚫 <strong>Dzień niepracujący:</strong> Nauczyciel zgłosił ten dzień jako wolny ({reason}). Wybierz inną datę.
            </div>
            """

    # 2. Pobieramy grafik dla wskazanego Dnia Tygodnia
    weekly_rows = await db.pool.fetch("""
                                      SELECT payload
                                      FROM events
                                      WHERE aggregate_id = $1
                                        AND event_type = 'WEEKLY_AVAILABILITY_SET'
                                      ORDER BY id DESC;
                                      """, teacher_id)

    weekly_payload = None
    for r in weekly_rows:
        p = parse_payload(r["payload"])
        day_val = p.get("day_of_week")
        if day_val is not None:
            try:
                if int(day_val) == weekday:
                    weekly_payload = p
                    break
            except (ValueError, TypeError):
                continue

    if not weekly_payload:
        return """
        <div class="bg-gray-100 border border-gray-300 text-gray-600 p-3 rounded text-xs text-center">
            ℹ️ Nauczyciel nie określił jeszcze godzin dostępności dla tego dnia tygodnia.
        </div>
        """

    start_str = str(weekly_payload.get("start_time", "09:00")).strip()
    end_str = str(weekly_payload.get("end_time", "17:00")).strip()

    if start_str.count(":") == 2:
        start_str = start_str.rsplit(":", 1)[0]
    if end_str.count(":") == 2:
        end_str = end_str.rsplit(":", 1)[0]

    try:
        start_dt = datetime.strptime(f"{clean_date_str} {start_str}", "%Y-%m-%d %H:%M")
        end_dt = datetime.strptime(f"{clean_date_str} {end_str}", "%Y-%m-%d %H:%M")
    except ValueError:
        start_dt = datetime.strptime(f"{clean_date_str} 09:00", "%Y-%m-%d %H:%M")
        end_dt = datetime.strptime(f"{clean_date_str} 17:00", "%Y-%m-%d %H:%M")

    # Zaokrąglenie w górę do najbliższego slotu 30-minutowego
    curr = start_dt
    if curr.minute % 30 != 0:
        curr += timedelta(minutes=(30 - curr.minute % 30))

    working_hours = []
    while curr + timedelta(minutes=60) <= end_dt:
        # Wykluczenie minionych godzin w dzisiejszym dniu
        if curr >= now:
            working_hours.append(curr.strftime("%H:%M:%S"))
        curr += timedelta(minutes=30)

    if not working_hours:
        return """
        <div class="bg-gray-100 border border-gray-300 text-gray-600 p-3 rounded text-xs text-center">
            ⏰ Brak wolnych godzin na wybrany dzień (minęły zadeklarowane godziny pracy).
        </div>
        """

    # 3. Wykluczamy zajęte sloty z bazy
    rows = await db.pool.fetch("""
                               SELECT lesson_time::time::text as occupied_time
                               FROM read_model_schedule
                               WHERE teacher_id = $1
                                 AND lesson_time::date = $2::text:: date
                                 AND status = 'SCHEDULED';
                               """, teacher_id, clean_date_str)

    occupied_set = {r["occupied_time"] for r in rows}

    buttons = []
    for hour in working_hours:
        full_datetime = f"{clean_date_str} {hour}"
        display_hour = hour[:5]

        if hour in occupied_set:
            buttons.append(f"""
            <button type="button" disabled class="px-2 py-1.5 text-xs font-semibold rounded border border-gray-200 bg-gray-100 text-gray-400 cursor-not-allowed line-through">
                {display_hour} (Zajęte)
            </button>
            """)
        else:
            buttons.append(f"""
            <button type="button" 
                    onclick="selectSlot(this, '{full_datetime}')" 
                    class="slot-btn px-2 py-1.5 text-xs font-semibold rounded border border-gray-200 bg-gray-50 text-gray-700 hover:border-indigo-500 hover:bg-indigo-50 transition">
                {display_hour}
            </button>
            """)

    return f"""
    <div class="grid grid-cols-3 sm:grid-cols-4 gap-2">
        {"".join(buttons)}
    </div>
    """

# --- KATALOG NAUCZYCIELI ---

@app.get("/views/teachers/list", response_class=HTMLResponse)
async def get_teachers_list_html(specialization: Optional[str] = None):
    if specialization and specialization.strip():
        search_pattern = f"%{specialization.strip()}%"
        rows = await db.pool.fetch("""
            SELECT u.id as teacher_id, u.full_name, u.email, 
                   COALESCE(p.specializations, '{}') as specializations,
                   COALESCE(p.average_rating, 0.00) as average_rating,
                   COALESCE(p.review_count, 0) as review_count
            FROM users u
            LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
            WHERE u.role = 'teacher' AND (
                u.full_name ILIKE $1 
                OR EXISTS (
                    SELECT 1 FROM unnest(p.specializations) elem 
                    WHERE elem ILIKE $1
                )
            )
            ORDER BY p.average_rating DESC, u.full_name ASC;
        """, search_pattern)
    else:
        rows = await db.pool.fetch("""
            SELECT u.id as teacher_id, u.full_name, u.email, 
                   COALESCE(p.specializations, '{}') as specializations,
                   COALESCE(p.average_rating, 0.00) as average_rating,
                   COALESCE(p.review_count, 0) as review_count
            FROM users u
            LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
            WHERE u.role = 'teacher'
            ORDER BY p.average_rating DESC, u.full_name ASC;
        """)

    if not rows:
        return "<p class='text-gray-500 text-center py-4 text-sm'>Brak nauczycieli spełniających kryteria.</p>"

    cards = []
    for r in rows:
        specs = list(r["specializations"]) if r["specializations"] else []
        specs_tags = "".join([f'<span class="bg-indigo-100 text-indigo-800 text-xs px-2.5 py-1 rounded-full mr-1">{s}</span>' for s in specs])
        avg_rating = float(r["average_rating"])
        cards.append(f"""
        <div class="border rounded-lg p-4 shadow-sm hover:shadow-md transition bg-gray-50 mb-3">
            <div class="flex justify-between items-start">
                <div>
                    <h3 class="text-base font-bold text-gray-800">{r["full_name"]} <span class="text-xs text-gray-500 font-normal">(ID: {r["teacher_id"]})</span></h3>
                    <p class="text-xs text-gray-600 mb-2">{r["email"]}</p>
                    <div class="flex flex-wrap gap-1 mb-1">{specs_tags if specs_tags else '<span class="text-xs text-gray-400">Brak specjalizacji</span>'}</div>
                </div>
                <div class="text-right">
                    <span class="text-lg font-extrabold text-amber-500">⭐ {avg_rating:.2f}</span>
                    <p class="text-[10px] text-gray-500">Opinie: {r["review_count"]}</p>
                </div>
            </div>
        </div>
        """)
    return "".join(cards)


@app.post("/views/teachers/specialization", response_class=HTMLResponse)
async def add_teacher_specialization_html(teacher_id: int = Form(...), specialization: str = Form(...)):
    await event_repo.append_event(
        aggregate_id=teacher_id, aggregate_type="TEACHER", event_type="SPECIALIZATION_ADDED", payload={"specialization": specialization.strip()}
    )
    return await get_teacher_profile_widget_html(teacher_id=teacher_id)


@app.get("/views/teachers/profile-widget/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_profile_widget_html(teacher_id: int):
    row = await db.fetchrow("""
        SELECT u.full_name, u.email,
               COALESCE(p.specializations, '{}') as specializations,
               COALESCE(p.average_rating, 0.00) as average_rating,
               COALESCE(p.review_count, 0) as review_count
        FROM users u
        LEFT JOIN read_model_teacher_profiles p ON u.id = p.teacher_id
        WHERE u.id = $1;
    """, teacher_id)

    if not row:
        return "<p class='text-xs text-red-500'>Profil nie odnaleziony.</p>"

    specs = list(row["specializations"]) if row["specializations"] else []
    specs_tags = "".join([f'<span class="bg-emerald-100 text-emerald-800 text-xs px-2 py-0.5 rounded-full mr-1">{s}</span>' for s in specs])

    return f"""
    <div class="space-y-3">
        <div class="flex justify-between items-center">
            <span class="text-sm font-semibold text-gray-700">Średnia ocen:</span>
            <span class="text-lg font-bold text-amber-500">⭐ {float(row['average_rating']):.2f} <span class="text-xs text-gray-400">({row['review_count']} opinii)</span></span>
        </div>
        <div>
            <span class="text-xs text-gray-500 block mb-1">Moje specjalizacje:</span>
            <div class="flex flex-wrap gap-1">{specs_tags if specs_tags else '<span class="text-xs text-gray-400">Brak specjalizacji</span>'}</div>
        </div>
    </div>
    """


@app.get("/views/teachers/reviews-list/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_reviews_list_html(teacher_id: int):
    rows = await db.pool.fetch("""
        SELECT r.rating, r.comment, r.created_at, u.full_name as student_name
        FROM read_model_reviews r
        JOIN users u ON r.student_id = u.id
        WHERE r.teacher_id = $1
        ORDER BY r.created_at DESC;
    """, teacher_id)

    if not rows:
        return "<p class='text-gray-500 text-center py-4 text-sm'>Brak opinii od uczniów.</p>"

    reviews = []
    for r in rows:
        reviews.append(f"""
        <div class="border-b py-3 last:border-b-0">
            <div class="flex justify-between items-center mb-1">
                <span class="font-semibold text-xs text-gray-800">{r["student_name"]}</span>
                <span class="text-amber-500 text-xs font-bold">{"⭐" * r["rating"]} ({r["rating"]}/5)</span>
            </div>
            <p class="text-xs text-gray-600 italic">"{r["comment"]}"</p>
            <span class="text-[10px] text-gray-400 mt-1 block">{r["created_at"].strftime('%Y-%m-%d %H:%M')}</span>
        </div>
        """)

    return "".join(reviews)


# --- MODUŁ REZERWACJI I HARMONOGRAMÓW ---

@app.post("/views/lessons/book", response_class=HTMLResponse)
async def book_lesson_html(
    student_id: int = Form(...),
    teacher_id: int = Form(...),
    lesson_time: str = Form(None),
    cost: float = Form(0.0),
    lesson_type: str = Form(""),
    student_note: str = Form("")
):
    """Rezerwacja lekcji z walidacją oferty nauczyciela, przyszłego terminu, kolizji i salda."""
    try:
        # 1. Weryfikacja czy nauczyciel posiada skonfigurowaną ofertę i cennik
        offer_rows = await db.pool.fetch("""
            SELECT payload FROM events 
            WHERE aggregate_id = $1 AND event_type = 'LESSON_TYPE_ADDED'
            ORDER BY id DESC;
        """, teacher_id)

        if not offer_rows:
            return """
            <div class="bg-red-100 border border-red-400 text-red-800 px-4 py-3 rounded text-sm">
                ❌ <strong>Brak cennika:</strong> Wybrany nauczyciel nie udostępnił jeszcze żadnego typu lekcji. Nie można dokonać rezerwacji.
            </div>
            """

        clean_lesson_type = (lesson_type or "").strip()
        if not clean_lesson_type:
            return """
            <div class="bg-amber-100 border border-amber-400 text-amber-800 px-4 py-3 rounded text-sm">
                ⚠️ <strong>Wybierz typ lekcji:</strong> Musisz wskazać zajęcia z oferty nauczyciela.
            </div>
            """

        # Dopasowanie wybranego typu lekcji do rzeczywistej oferty nauczyciela z bazy
        matched_offer = None
        for r in offer_rows:
            p = parse_payload(r["payload"])
            if str(p.get("title", "")).strip() == clean_lesson_type:
                matched_offer = p
                break

        if not matched_offer:
            return """
            <div class="bg-red-100 border border-red-400 text-red-800 px-4 py-3 rounded text-sm">
                ❌ <strong>Nieprawidłowa oferta:</strong> Wybrany typ lekcji nie należy do oferty tego korepetytora.
            </div>
            """

        # Pobieramy autorytatywną cenę z oferty nauczyciela (zabezpieczenie przed modyfikacją pola cost w HTML)
        verified_cost = float(matched_offer.get("price", 0))
        if verified_cost <= 0:
            return """
            <div class="bg-red-100 border border-red-400 text-red-800 px-4 py-3 rounded text-sm">
                ❌ <strong>Błędna stawka:</strong> Cena wybranej lekcji musi być większa od 0 PLN.
            </div>
            """

        # 2. Weryfikacja wyboru godziny i formatu daty
        if not lesson_time or not lesson_time.strip():
            return """
            <div class="bg-amber-100 border border-amber-400 text-amber-800 px-4 py-3 rounded text-sm">
                ⚠️ <strong>Wybierz godzinę:</strong> Kliknij jedną z wolnych godzin przed zarezerwowaniem.
            </div>
            """

        try:
            parsed_time = datetime.strptime(lesson_time.strip(), "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return """
            <div class="bg-amber-100 border border-amber-400 text-amber-800 px-4 py-3 rounded text-sm">
                ⚠️ <strong>Niepoprawny format daty:</strong> Wybierz termin z widocznego kalendarza.
            </div>
            """

        # 3. Blokada terminów z przeszłości
        if parsed_time < datetime.now():
            return """
            <div class="bg-amber-100 border border-amber-400 text-amber-800 px-4 py-3 rounded text-sm">
                ⚠️ <strong>Termin z przeszłości:</strong> Nie możesz zarezerwować lekcji, która już minęła. Wybierz przyszły termin.
            </div>
            """

        # 4. Weryfikacja salda portfela ucznia
        wallet = await db.fetchrow("SELECT balance FROM read_model_wallets WHERE user_id = $1", student_id)
        current_balance = float(wallet["balance"]) if wallet else 0.0

        if current_balance < verified_cost:
            return f"""
            <div class="bg-red-100 border border-red-400 text-red-700 px-4 py-3 rounded text-sm">
                ❌ <strong>Niewystarczające środki:</strong> Masz {current_balance:.2f} PLN, a lekcja kosztuje {verified_cost:.2f} PLN.
            </div>
            """

        # 5. Detekcja kolizji po stronie nauczyciela i ucznia
        teacher_busy = await db.fetchrow("""
            SELECT lesson_id FROM read_model_schedule 
            WHERE teacher_id = $1 AND lesson_time = $2 AND status = 'SCHEDULED'
        """, teacher_id, parsed_time)

        if teacher_busy:
            return f"""
            <div class="bg-amber-100 border border-amber-400 text-amber-800 px-4 py-3 rounded text-sm">
                ⚠️ <strong>Nauczyciel zajęty:</strong> Wybrany korepetytor ma już zajęcia o {lesson_time}.
            </div>
            """

        student_busy = await db.fetchrow("""
            SELECT lesson_id FROM read_model_schedule 
            WHERE student_id = $1 AND lesson_time = $2 AND status = 'SCHEDULED'
        """, student_id, parsed_time)

        if student_busy:
            return f"""
            <div class="bg-amber-100 border border-amber-400 text-amber-800 px-4 py-3 rounded text-sm">
                ⚠️ <strong>Kolizja w Twoim grafiku:</strong> Masz już zarezerwowaną inną lekcję o {lesson_time}.
            </div>
            """

        # 6. Zapis zdarzeń do Event Store
        lesson_id = int(time.time() * 1000) % 10000000

        await event_repo.append_event(
            aggregate_id=student_id,
            aggregate_type="WALLET",
            event_type="LESSON_BOOKED",
            payload={"amount": verified_cost, "lesson_id": lesson_id}
        )
        await event_repo.append_event(
            aggregate_id=lesson_id,
            aggregate_type="LESSON",
            event_type="LESSON_BOOKED",
            payload={
                "student_id": student_id,
                "teacher_id": teacher_id,
                "lesson_time": str(parsed_time),
                "cost": verified_cost,
                "lesson_type": clean_lesson_type,
                "student_note": student_note.strip()
            }
        )

        return f"""
        <div class="bg-emerald-100 border border-emerald-400 text-emerald-800 px-4 py-3 rounded text-sm">
            ✅ <strong>Zarezerwowano!</strong> Lekcja #{lesson_id} ({clean_lesson_type}). Pobrano {verified_cost:.2f} PLN z portfela ucznia.
        </div>
        """

    except Exception:
        return """
        <div class="bg-red-100 border border-red-400 text-red-700 px-4 py-3 rounded text-sm">
            💥 <strong>Wystąpił nieoczekiwany błąd serwera.</strong> Spróbuj ponownie za chwilę.
        </div>
        """

@app.get("/views/schedule/student/{student_id}", response_class=HTMLResponse)
async def get_student_schedule_html(student_id: int):
    rows = await db.pool.fetch("""
        SELECT s.lesson_id, s.teacher_id, s.lesson_time, s.cost, s.status, s.is_reviewed,
               tu.full_name as teacher_name,
               (e.payload->>'student_note') as student_note,
               (e.payload->>'lesson_type') as lesson_type
        FROM read_model_schedule s
        JOIN users tu ON s.teacher_id = tu.id
        LEFT JOIN events e ON e.aggregate_id = s.lesson_id AND e.event_type = 'LESSON_BOOKED'
        WHERE s.student_id = $1
        ORDER BY s.lesson_time DESC;
    """, student_id)

    if not rows:
        return "<p class='text-gray-500 text-center py-4 text-sm'>Nie masz jeszcze zarezerwowanych żadnych zajęć.</p>"

    items = []
    for r in rows:
        status_badge = '<span class="bg-amber-100 text-amber-800 text-xs px-2.5 py-1 rounded-full font-semibold">SCHEDULED</span>' if r["status"] == "SCHEDULED" else '<span class="bg-emerald-100 text-emerald-800 text-xs px-2.5 py-1 rounded-full font-semibold">COMPLETED</span>'
        note_box = f'<p class="text-xs text-indigo-700 bg-indigo-50 border border-indigo-100 p-2 rounded mt-2">📝 <strong>Zakres:</strong> {r["student_note"]}</p>' if r["student_note"] else ""

        review_section = ""
        if r["status"] == "COMPLETED" and not r["is_reviewed"]:
            review_section = f"""
            <div class="mt-3 pt-3 border-t bg-emerald-50 p-3 rounded-md">
                <p class="text-xs font-semibold text-emerald-900 mb-1">✍️ Lekcja odbyta — Wystaw opinię korepetytorowi:</p>
                <form hx-post="/views/lessons/{r['lesson_id']}/review" hx-target="#student-schedule" class="flex flex-col sm:flex-row gap-2 items-center">
                    <input type="hidden" name="student_id" value="{student_id}">
                    <select name="rating" class="border rounded text-xs p-1.5 focus:outline-none">
                        <option value="5">⭐⭐⭐⭐⭐ (5/5)</option>
                        <option value="4">⭐⭐⭐⭐ (4/5)</option>
                        <option value="3">⭐⭐⭐ (3/5)</option>
                    </select>
                    <input type="text" name="comment" placeholder="Napisz opinię..." required class="border rounded text-xs px-2 py-1.5 flex-grow w-full sm:w-auto focus:outline-none">
                    <button type="submit" class="bg-emerald-600 hover:bg-emerald-700 text-white text-xs px-3 py-1.5 rounded font-semibold transition">Wyślij opinię</button>
                </form>
            </div>
            """
        elif r["is_reviewed"]:
            review_section = '<div class="mt-2 text-xs text-emerald-600 font-semibold flex items-center gap-1"><span>✓</span> Wystawiono opinię do tej lekcji</div>'

        items.append(f"""
        <div class="border rounded-lg p-4 mb-3 bg-gray-50 hover:shadow-sm transition">
            <div class="flex justify-between items-start">
                <div>
                    <span class="font-bold text-gray-900 text-sm">Lekcja #{r["lesson_id"]}</span>
                    <span class="text-xs text-gray-500 ml-2">({r["lesson_time"]})</span>
                    <p class="text-xs text-gray-600 mt-1">Nauczyciel: <strong>{r["teacher_name"]}</strong> | Typ: <strong>{r["lesson_type"] or 'Korepetycje'}</strong> | Koszt: <strong>{float(r["cost"]):.2f} PLN</strong></p>
                </div>
                <div>{status_badge}</div>
            </div>
            {note_box}
            {review_section}
        </div>
        """)

    return "".join(items)


@app.get("/views/schedule/teacher/{teacher_id}", response_class=HTMLResponse)
async def get_teacher_schedule_html(teacher_id: int):
    rows = await db.pool.fetch("""
        SELECT s.lesson_id, s.student_id, s.lesson_time, s.cost, s.status,
               su.full_name as student_name,
               (e.payload->>'student_note') as student_note,
               (e.payload->>'lesson_type') as lesson_type
        FROM read_model_schedule s
        JOIN users su ON s.student_id = su.id
        LEFT JOIN events e ON e.aggregate_id = s.lesson_id AND e.event_type = 'LESSON_BOOKED'
        WHERE s.teacher_id = $1
        ORDER BY s.lesson_time DESC;
    """, teacher_id)

    if not rows:
        return "<p class='text-gray-500 text-center py-4 text-sm'>Brak zaplanowanych lekcji w Twoim grafiku.</p>"

    items = []
    for r in rows:
        status_badge = '<span class="bg-amber-100 text-amber-800 text-xs px-2.5 py-1 rounded-full font-semibold">SCHEDULED</span>' if r["status"] == "SCHEDULED" else '<span class="bg-emerald-100 text-emerald-800 text-xs px-2.5 py-1 rounded-full font-semibold">COMPLETED</span>'
        complete_button = f'<button hx-post="/views/lessons/{r["lesson_id"]}/complete?teacher_id={teacher_id}" hx-target="#teacher-schedule" class="bg-blue-600 hover:bg-blue-700 text-white text-xs px-3 py-1.5 rounded font-semibold transition">✓ Oznacz jako odbyte</button>' if r["status"] == "SCHEDULED" else ""
        note_box = f'<p class="text-xs text-indigo-700 bg-indigo-50 border border-indigo-100 p-2 rounded mt-2">📝 <strong>Temat od ucznia:</strong> {r["student_note"]}</p>' if r["student_note"] else ""

        items.append(f"""
        <div class="border rounded-lg p-4 mb-3 bg-gray-50">
            <div class="flex justify-between items-center">
                <div>
                    <span class="font-bold text-gray-900 text-sm">Lekcja #{r["lesson_id"]}</span>
                    <span class="text-xs text-gray-500 ml-2">({r["lesson_time"]})</span>
                    <p class="text-xs text-gray-600 mt-1">Uczeń: <strong>{r["student_name"]}</strong> | Typ: <strong>{r["lesson_type"] or 'Korepetycje'}</strong> | Wynagrodzenie: <strong>{float(r["cost"]):.2f} PLN</strong></p>
                </div>
                <div class="flex items-center gap-3">
                    {status_badge}
                    {complete_button}
                </div>
            </div>
            {note_box}
        </div>
        """)

    return "".join(items)


@app.get("/views/schedule/list", response_class=HTMLResponse)
async def get_schedule_list_html(user_id: int = 1):
    rows = await db.pool.fetch("""
        SELECT s.lesson_id, s.teacher_id, s.student_id, s.lesson_time, s.cost, s.status,
               tu.full_name as teacher_name, su.full_name as student_name
        FROM read_model_schedule s
        LEFT JOIN users tu ON s.teacher_id = tu.id
        LEFT JOIN users su ON s.student_id = su.id
        WHERE s.student_id = $1 OR s.teacher_id = $1
        ORDER BY s.lesson_time DESC;
    """, user_id)

    if not rows:
        return f"<p class='text-gray-500 text-center py-4 text-sm'>Brak lekcji dla ID {user_id}.</p>"

    items = []
    for r in rows:
        status_color = "bg-amber-100 text-amber-800" if r["status"] == "SCHEDULED" else "bg-emerald-100 text-emerald-800"
        items.append(f"""
        <div class="border-b py-3 flex justify-between items-center">
            <div>
                <span class="font-bold text-gray-800 text-sm">Lekcja #{r["lesson_id"]}</span> 
                <span class="text-xs text-gray-500">({r["lesson_time"]})</span>
                <p class="text-xs text-gray-600">Nauczyciel: {r["teacher_name"]} | Uczeń: {r["student_name"]} | Koszt: <strong>{float(r["cost"]):.2f} PLN</strong></p>
            </div>
            <span class="text-xs font-semibold px-2.5 py-1 rounded-full {status_color}">{r["status"]}</span>
        </div>
        """)

    return f'<div class="divide-y">{"".join(items)}</div>'


@app.post("/views/lessons/{lesson_id}/complete", response_class=HTMLResponse)
async def complete_lesson_html(lesson_id: int, teacher_id: int):
    await event_repo.append_event(
        aggregate_id=lesson_id, aggregate_type="LESSON", event_type="LESSON_COMPLETED", payload={"teacher_id": teacher_id}
    )
    return await get_teacher_schedule_html(teacher_id=teacher_id)


@app.post("/views/lessons/{lesson_id}/review", response_class=HTMLResponse)
async def review_lesson_html(lesson_id: int, student_id: int = Form(...), rating: int = Form(...), comment: str = Form(...)):
    lesson = await db.fetchrow("SELECT teacher_id FROM read_model_schedule WHERE lesson_id = $1", lesson_id)
    await event_repo.append_event(
        aggregate_id=lesson_id, aggregate_type="LESSON", event_type="LESSON_REVIEWED", payload={
            "student_id": student_id, "teacher_id": lesson["teacher_id"], "rating": rating, "comment": comment
        }
    )
    return await get_student_schedule_html(student_id=student_id)

# ==========================================
# MODUŁ CHATBOTA (REKOMENDACJE I PLAN NAUKI)
# ==========================================

@app.post("/views/chatbot/ask", response_class=HTMLResponse)
async def chatbot_ask_html(
    student_id: int = Form(...),
    message: str = Form(...)
):
    clean_msg = message.strip()
    if not clean_msg:
        return ""

    safe_user_msg = html.escape(clean_msg)

    try:
        result = await process_chat_message(student_id=student_id, message=clean_msg)
        blocks = []

        # 0. Odpowiedź dla wiadomości ogólnych / nierozpoznanych
        if result.get("fallback_reply"):
            blocks.append(f"""
            <p class="text-sm text-gray-700 leading-relaxed">
                {result['fallback_reply']}
            </p>
            """)

        # 1. Sekcja rekomendacji nauczycieli
        if result["wants_teacher"]:
            teachers = result["teachers"]
            if not teachers:
                blocks.append("""
                <div class="bg-amber-50 border border-amber-200 text-amber-900 p-3.5 rounded-xl text-xs leading-relaxed">
                    Nie znalazłem nauczyciela z dokładnie taką specjalizacją w opisie. Sprawdź wszystkich dostępnych korepetytorów na liście po lewej lub wpisz nazwę przedmiotu (np. <em>Matematyka</em>, <em>Historia</em>).
                </div>
                """)
            else:
                cards = []
                for idx, t in enumerate(teachers, start=1):
                    specs_str = ", ".join(t["specializations"]) if t["specializations"] else "Oferta ogólna"
                    rating_badge = (
                        f"⭐ {t['average_rating']:.2f} ({t['review_count']} opinii)"
                        if t["review_count"] > 0
                        else "🆕 Nowy korepetytor"
                    )
                    min_price = min((float(o.get("price", 0)) for o in t["offers"]), default=0)
                    price_info = f"od {min_price:.0f} PLN" if min_price > 0 else "brak cennika"
                    safe_name = html.escape(t["full_name"], quote=True)

                    cards.append(f"""
                    <div class="bg-slate-50 border border-gray-200 rounded-xl p-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3">
                        <div class="space-y-1">
                            <div class="flex items-center gap-2 flex-wrap">
                                <span class="font-bold text-indigo-950 text-sm">#{idx} {safe_name}</span>
                                <span class="text-xs font-semibold text-amber-700 bg-amber-50 border border-amber-200 px-2 py-0.5 rounded-full">{rating_badge}</span>
                            </div>
                            <p class="text-xs text-gray-600">
                                Specjalizacje: <strong class="text-gray-800">{html.escape(specs_str)}</strong> • Stawka: <strong class="text-gray-800">{price_info}</strong>
                            </p>
                        </div>
                        <button type="button"
                                onclick="applyRecommendedTeacher({t['id']}, '{safe_user_msg}')"
                                class="text-xs bg-indigo-600 hover:bg-indigo-700 text-white font-semibold px-3.5 py-2 rounded-lg transition shadow-sm shrink-0">
                            Wybierz korepetytora →
                        </button>
                    </div>
                    """)

                blocks.append(f"""
                <div class="space-y-2.5">
                    <p class="text-xs font-bold uppercase tracking-wider text-indigo-900">🏆 Najlepiej dopasowani korepetytorzy</p>
                    {"".join(cards)}
                </div>
                """)

        # 2. Sekcja tygodniowego planu nauki
        if result["wants_plan"] and result["plan"]:
            plan_data = result["plan"]
            day_items = []
            for d in plan_data["days"]:
                if d["type"] == "booked":
                    badge_cls = "bg-emerald-50 text-emerald-800 border-emerald-200"
                    icon = "✅"
                elif d["type"] == "tutor":
                    badge_cls = "bg-indigo-50 text-indigo-800 border-indigo-200"
                    icon = "👨‍🏫"
                else:
                    badge_cls = "bg-gray-100 text-gray-700 border-gray-200"
                    icon = "📖"

                day_items.append(f"""
                <li class="flex flex-col sm:flex-row sm:items-baseline gap-1.5 py-2 border-b border-gray-100 last:border-b-0">
                    <span class="inline-flex items-center gap-1 text-xs font-bold px-2.5 py-0.5 rounded-md border {badge_cls} shrink-0">
                        {icon} {d['day']}
                    </span>
                    <span class="text-xs text-gray-700 leading-relaxed">{html.escape(d['task'])}</span>
                </li>
                """)

            blocks.append(f"""
            <div class="space-y-2">
                <p class="text-xs font-bold uppercase tracking-wider text-emerald-800">📅 Proponowany plan nauki na najbliższe 7 dni</p>
                <ul class="bg-slate-50/80 border border-gray-200 rounded-xl px-3.5 py-1">
                    {"".join(day_items)}
                </ul>
            </div>
            """)

        bot_content = "".join(blocks)

    except Exception as e:
        bot_content = f"""
        <div class="bg-red-50 border border-red-200 text-red-700 p-3 rounded-xl text-xs">
            ⚠️ Wystąpił błąd podczas generowania odpowiedzi: {html.escape(str(e))}
        </div>
        """

    return f"""
    <div class="space-y-4">
        <!-- Dymek ucznia -->
        <div class="flex justify-end">
            <div class="bg-indigo-600 text-white text-sm px-4 py-2.5 rounded-2xl rounded-tr-none max-w-[80%] shadow-sm leading-relaxed">
                {safe_user_msg}
            </div>
        </div>

        <!-- Dymek asystenta z awatarem -->
        <div class="flex items-start gap-3">
            <div class="w-8 h-8 rounded-full bg-indigo-100 text-indigo-700 flex items-center justify-center text-sm font-bold shrink-0 border border-indigo-200">
                🤖
            </div>
            <div class="bg-white border border-gray-200 text-gray-800 p-4 rounded-2xl rounded-tl-none max-w-[90%] space-y-4 shadow-sm">
                {bot_content}
            </div>
        </div>
    </div>
    """

# ==========================================
# DIAGNOSTYKA I MONITORING
# ==========================================

@app.get("/health")
async def health_check():
    if db.pool is None:
        raise HTTPException(status_code=503, detail="Pula połączeń nie została zainicjalizowana.")

    row = await db.fetchrow("SELECT NOW() as current_time, COUNT(*) as user_count FROM users;")
    return {
        "status": "healthy",
        "db_time": str(row["current_time"]),
        "users_in_db": row["user_count"]
    }