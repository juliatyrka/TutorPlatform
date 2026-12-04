from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from app.events.repository import event_repo
from app.db.session import db

router = APIRouter(prefix="/api/wallet", tags=["Wallet"])


class TopUpRequest(BaseModel):
    user_id: int = Field(..., description="ID ucznia (np. 1)")
    amount: float = Field(..., gt=0, description="Kwota doładowania w PLN (musi być > 0)")
    payment_method: str = Field(default="BLIK", description="Metoda płatności")


@router.post("/topup")
async def topup_wallet(request: TopUpRequest):
    """
    COMMAND: Doładowanie portfela ucznia.
    Zamiast aktualizować saldo bezpośrednio, dodajemy zdarzenie WALLET_TOPUP do tabeli events.
    Wyzwalacz bazy danych automatycznie przeliczy saldo w read_model_wallets.
    """
    # 1. Sprawdzamy czy użytkownik istnieje
    user = await db.fetchrow("SELECT id, role FROM users WHERE id = $1", request.user_id)
    if not user:
        raise HTTPException(status_code=444, detail="Użytkownik o podanym ID nie istnieje.")

    # 2. Emitujemy zdarzenie w architekturze Event Sourcing
    event = await event_repo.append_event(
        aggregate_id=request.user_id,
        aggregate_type="WALLET",
        event_type="WALLET_TOPUP",
        payload={
            "amount": request.amount,
            "payment_method": request.payment_method
        }
    )

    return {
        "message": f"Pomyślnie doładowano konto kwotą {request.amount} PLN",
        "event_id": event["id"],
        "created_at": event["created_at"]
    }


@router.get("/balance/{user_id}")
async def get_wallet_balance(user_id: int):
    """
    QUERY: Szybki odczyt salda z zmaterializowanego widoku read_model_wallets.
    """
    row = await db.fetchrow(
        "SELECT user_id, balance, last_updated FROM read_model_wallets WHERE user_id = $1",
        user_id
    )

    if not row:
        return {"user_id": user_id, "balance": 0.00, "message": "Portfel nie został jeszcze aktywowany."}

    return {
        "user_id": row["user_id"],
        "balance": float(row["balance"]),
        "last_updated": row["last_updated"]
    }