# 🎓 TutorPlatform

Platforma korepetycji online, łącząca uczniów z nauczycielami. Uczniowie przeglądają oferty, rezerwują terminy w interaktywnym kalendarzu, płacą z wirtualnego portfela i oceniają lekcje. Nauczyciele zarządzają cennikiem, specjalizacjami, grafikiem tygodniowym i dniami wolnymi. Całość uzupełnia prosty asystent (chatbot) polecający korepetytorów i układający tygodniowy plan nauki.

Aplikacja jest zbudowana w architekturze **Event Sourcing + CQRS**: każda zmiana stanu to niezmienne zdarzenie zapisane w tabeli `events`, a modele odczytu (saldo, grafik, profile, opinie) są budowane automatycznie przez wyzwalacze PL/pgSQL w PostgreSQL.

---

## ✨ Funkcje

### Uczeń
- Rejestracja i logowanie (sesja w podpisanym ciasteczku)
- Portfel: doładowanie (BLIK, karta, szybki przelew) i bieżące saldo
- Rezerwacja lekcji: wybór korepetytora, typu lekcji (cena, czas trwania, opis), dnia i godziny (sloty co 30 min), własnego zakresu materiału
- Walidacje: termin z przeszłości, kolizje w grafiku ucznia i nauczyciela, dzień wolny nauczyciela, wystarczające saldo, cena pobierana z oferty nauczyciela (a nie z formularza)
- Harmonogram zajęć i wystawianie opinii po odbytej lekcji
- Katalog i wyszukiwarka korepetytorów (imię, nazwisko, specjalizacja)
- **Asystent nauki**: „Poleć nauczyciela z matematyki”, „Zaplanuj mi tydzień nauki”

### Nauczyciel
- Profil: specjalizacje, średnia ocen, liczba opinii
- Typy lekcji z cennikiem i czasem trwania (45/60/90/120 min)
- Grafik tygodniowy (godziny pracy wg dni tygodnia)
- Dni wolne (wyjątki od grafiku)
- Lista nadchodzących zajęć i oznaczanie ich jako odbyte
- Podgląd opinii od uczniów

---

## 🧱 Stos technologiczny

| Warstwa | Technologia |
|---|---|
| Backend | Python, FastAPI, Uvicorn |
| Baza danych | PostgreSQL 15 (asyncpg), JSONB, wyzwalacze PL/pgSQL |
| Frontend | Jinja2, HTMX 1.9, Tailwind CSS (CDN) |
| Konfiguracja | pydantic-settings, `.env` |
| Infrastruktura | Docker Compose (baza danych) |

---

## 🏗️ Architektura

```
Formularz HTMX ──► endpoint FastAPI ──► EventRepository.append_event()
                                              │
                                              ▼
                                     tabela `events` (append-only)
                                              │  AFTER INSERT (trigger)
                                              ▼
              read_model_wallets · read_model_schedule ·
              read_model_teacher_profiles · read_model_reviews
                                              │
                                              ▼
                         zapytania (QUERY) ──► fragmenty HTML (HTMX)
```

### Zdarzenia

| aggregate_type | event_type | Skutek |
|---|---|---|
| `USER` | `USER_REGISTERED` | zapis historii rejestracji |
| `WALLET` | `WALLET_TOPUP` | zwiększa saldo w `read_model_wallets` |
| `WALLET` | `LESSON_BOOKED` | pomniejsza saldo o koszt lekcji |
| `LESSON` | `LESSON_BOOKED` | nowy wpis w `read_model_schedule` |
| `LESSON` | `LESSON_COMPLETED` | status → `COMPLETED` |
| `LESSON` | `LESSON_REVIEWED` | nowa opinia, przeliczenie średniej ocen nauczyciela |
| `TEACHER` | `SPECIALIZATION_ADDED` | aktualizacja specjalizacji w profilu |
| `TEACHER` | `LESSON_TYPE_ADDED` | oferta/cennik (odczyt bezpośrednio z `events`) |
| `TEACHER` | `WEEKLY_AVAILABILITY_SET` | grafik tygodniowy (odczyt z `events`) |
| `TEACHER` | `EXCEPTION_DATE_ADDED` | dzień wolny (odczyt z `events`) |

---

## 📁 Struktura projektu

```
.
├── app/
│   ├── main.py                 # aplikacja FastAPI, widoki HTML i endpointy HTMX
│   ├── api/
│   │   ├── wallet.py           # REST: doładowanie i saldo
│   │   ├── lessons.py          # REST: rezerwacja, zakończenie, opinie, harmonogram
│   │   └── teachers.py         # REST: specjalizacje, lista i profil nauczycieli
│   ├── core/
│   │   ├── config.py           # ustawienia z .env
│   │   └── security.py         # hashowanie haseł (PBKDF2), podpisane tokeny sesji
│   ├── db/
│   │   └── session.py          # pula połączeń asyncpg
│   ├── events/
│   │   └── repository.py       # Event Store (append-only)
│   ├── services/
│   │   └── chatbot.py          # rekomendacje nauczycieli i plan nauki
│   └── templates/              # szablony Jinja2 (base, index, login, register,
│                               #   student_panel, teacher_panel, wallet, ...)
├── docker/
│   └── docker-compose.yml      # PostgreSQL
├── schema.sql                  # tabele, modele odczytu i wyzwalacze
├── requirements.txt
└── .env.example
```

---

## 🚀 Uruchomienie lokalne

### Wymagania
- Python 3.10+
- Docker i Docker Compose

### 1. Klonowanie i środowisko wirtualne

```bash
git clone <adres-repozytorium>
cd <katalog-projektu>

python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Baza danych

```bash
docker compose -f docker/docker-compose.yml up -d
```

Baza działa na porcie **5433** (mapowanie `5433:5432`).

### 3. Konfiguracja `.env`

Skopiuj `.env.example` do `.env` i uzupełnij. Aplikacja wymaga zmiennych `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_DB`. Przykład zgodny z `docker-compose.yml`:

```env
POSTGRES_USER=admin
POSTGRES_PASSWORD=secretpassword
POSTGRES_HOST=localhost
POSTGRES_PORT=5433
POSTGRES_DB=tutorplatform
SECRET_KEY=zmien_na_losowy_dlugi_ciag
```

> Wygeneruj klucz np. poleceniem: `python -c "import secrets; print(secrets.token_hex(32))"`

### 4. Schemat bazy

Plik `schema.sql` odwołuje się do tabeli `users`, której sam nie tworzy. Utwórz ją przed załadowaniem schematu:

```sql
CREATE TABLE IF NOT EXISTS users (
    id SERIAL PRIMARY KEY,
    full_name VARCHAR(255) NOT NULL,
    email VARCHAR(255) NOT NULL UNIQUE,
    role VARCHAR(20) NOT NULL CHECK (role IN ('student', 'teacher')),
    password_hash TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

Następnie:

```bash
# najpierw tabela users (zapisz powyższy SQL np. jako users.sql)
docker exec -i tutorplatform-db psql -U admin -d tutorplatform < users.sql
docker exec -i tutorplatform-db psql -U admin -d tutorplatform < schema.sql
```

### 5. Start aplikacji

```bash
uvicorn app.main:app --reload
```

- Aplikacja: http://127.0.0.1:8000
- Dokumentacja API (Swagger): http://127.0.0.1:8000/docs
- Health check: http://127.0.0.1:8000/health

### Szybki test

1. Zarejestruj konto **nauczyciela**, dodaj specjalizację, typ lekcji i grafik na wybrany dzień tygodnia.
2. Zarejestruj konto **ucznia** i doładuj portfel.
3. W panelu ucznia wybierz korepetytora, typ lekcji, dzień i godzinę, a następnie zarezerwuj lekcję.
4. Na koncie nauczyciela oznacz lekcję jako odbytą, a na koncie ucznia wystaw opinię.

---

## 🔌 Endpointy

### Strony
| Ścieżka | Opis |
|---|---|
| `/` | strona główna |
| `/login`, `/register`, `/auth/logout` | autoryzacja |
| `/student-panel` | panel ucznia |
| `/teacher-panel` | panel nauczyciela |
| `/wallet-view` | portfel |

### REST API (`/docs`)
| Metoda | Ścieżka | Opis |
|---|---|---|
| POST | `/api/wallet/topup` | doładowanie portfela |
| GET | `/api/wallet/balance/{user_id}` | saldo |
| POST | `/api/lessons/book` | rezerwacja lekcji |
| POST | `/api/lessons/{id}/complete` | zakończenie lekcji |
| POST | `/api/lessons/{id}/review` | opinia |
| GET | `/api/lessons/schedule/{user_id}` | harmonogram |
| POST | `/api/teachers/specialization` | dodanie specjalizacji |
| GET | `/api/teachers` | lista nauczycieli (filtr `specialization`) |
| GET | `/api/teachers/{id}` | profil z opiniami |

### Fragmenty HTMX (`/views/...`)
Endpointy zwracające gotowy HTML dla paneli, m.in. `/views/teachers/slots`, `/views/teachers/offers-select`, `/views/schedule/student/{id}`, `/views/chatbot/ask`.

---

## 🤖 Asystent nauki

Prosty router intencji oparty na słowach kluczowych (bez zewnętrznego LLM):

- **Rekomendacja** – np. *„Poleć nauczyciela z matematyki”*. Z zapytania usuwane są stopwords, pozostałe słowa skracane do rdzeni i dopasowywane do specjalizacji oraz nazw/opisów lekcji. Wyniki sortowane wg trafności, średniej oceny i liczby opinii.
- **Plan tygodnia** – np. *„Zaplanuj mi tydzień nauki z trygonometrii”*. Plan na 7 dni uwzględnia już zarezerwowane lekcje, proponuje do 2 sesji z najlepiej dopasowanym korepetytorem (w jego dni pracy), a w pozostałe dni pracę własną i powtórki.

---

## 🔐 Bezpieczeństwo

- Hasła: PBKDF2-HMAC-SHA256 z solą, 100 000 iteracji
- Sesja: token `user_id:role:podpis` (HMAC-SHA256) w ciasteczku `httponly`, `samesite=lax`, ważnym 7 dni
- Cena lekcji pobierana po stronie serwera z oferty nauczyciela

---

## ⚠️ Znane ograniczenia i pomysły na rozwój

- Brak tabeli `users` w `schema.sql` (patrz krok 4)
- Domyślny `SECRET_KEY` w kodzie jest tylko awaryjny, w każdym środowisku ustaw własny
- Endpointy REST oraz `/views/*` nie sprawdzają sesji ani uprawnień (np. `user_id` pochodzi z formularza), wymagałoby to podpięcia `get_current_user`
- Część treści użytkownika (np. nazwy lekcji, opisy, opinie, notatki ucznia) jest wstawiana do HTML bez escapowania, warto użyć `html.escape` lub szablonów Jinja2
- Kolizje terminów sprawdzane są w aplikacji, bez blokady ani ograniczenia unikalności w bazie (możliwe wyścigi przy równoległych rezerwacjach)
- `lesson_id` generowany jest z czasu, co może powodować kolizje; lepsza byłaby sekwencja bazy
- Saldo może zostać zmniejszone w wyniku zdarzenia `LESSON_BOOKED` bez walidacji w samym wyzwalaczu
- Brak migracji (np. Alembic), testów automatycznych i obsługi realnych płatności (doładowanie jest symulowane)
- Opcjonalnie: anulowanie lekcji, zwroty środków, powiadomienia e-mail, kontener dla aplikacji w `docker-compose.yml`

---

## 👤 Autor

TutorPlatform © 2026 – Julia Tyrka
