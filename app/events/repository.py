import json
from typing import Any, Dict, List
from app.db.session import db


class EventRepository:
    """
    Repozytorium Zdarzeń (Event Store) odpowiadające za zapisywanie
    niezmiennych zdarzeń (Append-Only Log) do PostgreSQL.
    """

    async def append_event(
            self,
            aggregate_id: int,
            aggregate_type: str,
            event_type: str,
            payload: Dict[str, Any]
    ) -> dict:
        """
        Zapisuje nowe zdarzenie w bazie.
        Po wykonaniu INSERT baza danych automatycznie uruchamia wyzwalacz PL/pgSQL,
        który materializuje odpowiednie modele odczytu (Read Models).
        """
        query = """
                INSERT INTO events (aggregate_id, aggregate_type, event_type, payload)
                VALUES ($1, $2, $3, \
                        $4::jsonb) RETURNING id, aggregate_id, aggregate_type, event_type, payload, created_at; \
                """

        # Konwertujemy słownik Pythona do formatu JSON String dla postgresowego JSONB
        payload_json = json.dumps(payload)

        row = await db.fetchrow(
            query,
            aggregate_id,
            aggregate_type,
            event_type,
            payload_json
        )

        result = dict(row)
        # Konwersja pola JSONB z bazy powrotnie na słownik Pythona
        result["payload"] = json.loads(result["payload"]) if isinstance(result["payload"], str) else result["payload"]
        return result

    async def get_events_for_aggregate(self, aggregate_id: int, aggregate_type: str) -> List[dict]:
        """
        Pobiera pełną historię zdarzeń dla danego agregatu (np. dla konkretnego portfela lub lekcji).
        """
        query = """
                SELECT id, aggregate_id, aggregate_type, event_type, payload, created_at
                FROM events
                WHERE aggregate_id = $1 \
                  AND aggregate_type = $2
                ORDER BY id ASC; \
                """
        async with db.pool.acquire() as conn:
            rows = await conn.fetch(query, aggregate_id, aggregate_type)
            results = []
            for r in rows:
                item = dict(r)
                if isinstance(item["payload"], str):
                    item["payload"] = json.loads(item["payload"])
                results.append(item)
            return results


event_repo = EventRepository()