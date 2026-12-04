import asyncpg
from app.core.config import settings


class Database:
    def __init__(self):
        self.pool: asyncpg.Pool | None = None

    async def connect(self):
        print(f"Łączenie z bazą danych na porcie {settings.POSTGRES_PORT}...")
        self.pool = await asyncpg.create_pool(
            dsn=settings.DATABASE_URL,
            min_size=2,
            max_size=10,
            command_timeout=10  # Przerywa wiszące zapytania po 10 sekundach
        )
        print("Połączenie z bazą PostgreSQL zostało pomyślnie nawiązane!")

    async def disconnect(self):
        if self.pool:
            await self.pool.close()
            print("Połączenie z bazą danych zostało zamknięte.")

    #poniżej metody pomocnicze, które pobierają wolne połączenie z puli, wykonują zapytanie SQL i automatycznie oddają połączenie z powrotem do puli.

    async def fetchrow(self, query: str, *args):
        async with self.pool.acquire() as conn:
            return await conn.fetchrow(query, *args)

    async def execute(self, query: str, *args):
        async with self.pool.acquire() as conn:
            return await conn.execute(query, *args)


db = Database()