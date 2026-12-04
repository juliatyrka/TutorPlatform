import hashlib
import hmac
import secrets
from typing import Optional
from fastapi import Request
from app.core.config import settings
from app.db.session import db

SECRET_KEY = getattr(settings, "SECRET_KEY", "tutorplatform-super-secret-key-2026")
#Przy każdym żądaniu serwer przelicza podpis kluczem SECRET_KEY


def hash_password(password: str, salt: Optional[str] = None) -> str:
    """Tworzy bezpieczny skrót hasła za pomocą PBKDF2-HMAC-SHA256."""
    if salt is None:
        salt = secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return f"{salt}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Weryfikuje poprawność podanego hasła względem skrótu z bazy."""
    if not stored_hash or "$" not in stored_hash:
        return False
    salt, _ = stored_hash.split("$", 1)
    return hmac.compare_digest(hash_password(password, salt), stored_hash)


def create_session_token(user_id: int, role: str) -> str:
    """Generuje podpisany token sesyjny (user_id:role:signature)."""
    payload = f"{user_id}:{role}"
    signature = hmac.new(SECRET_KEY.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}:{signature}"


def verify_session_token(token: str) -> Optional[dict]:
    """Sprawdza autentyczność ciasteczka sesyjnego."""
    # jeśli użytkownik spróbuje ręcznie zmienić w przeglądarce swoje id lub rolę ze student na teacher, podpis przestanie się zgadzać i sesja zostanie odrzucona.
    if not token or token.count(":") != 2:
        return None
    user_id_str, role, signature = token.split(":")
    expected_payload = f"{user_id_str}:{role}"
    expected_sig = hmac.new(SECRET_KEY.encode("utf-8"), expected_payload.encode("utf-8"), hashlib.sha256).hexdigest()

    if hmac.compare_digest(signature, expected_sig):
        return {"user_id": int(user_id_str), "role": role}
    return None


async def get_current_user(request: Request) -> Optional[dict]:
    """Pobiera aktualnie zalogowanego użytkownika z ciasteczka 'session_token'."""
    token = request.cookies.get("session_token")
    session_data = verify_session_token(token)
    if not session_data:
        return None

    row = await db.fetchrow(
        "SELECT id, full_name, email, role FROM users WHERE id = $1",
        session_data["user_id"]
    )
    return dict(row) if row else None