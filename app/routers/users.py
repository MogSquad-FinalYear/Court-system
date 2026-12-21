from fastapi import APIRouter, Depends, HTTPException

from app.db import query_all
from app.security import Principal, Role, current_principal

router = APIRouter(prefix="/api/users", tags=["Users"])


@router.get("")
def list_users(
    role: Role | None = None,
    principal: Principal = Depends(current_principal),
) -> dict:
    if "filing:submit" not in principal.permissions:
        raise HTTPException(403, "Permission 'filing:submit' is required to list users.")

    fields = "id, display_name, role, bar_council_id, jurisdiction, status"
    if role is None:
        users = query_all(f"SELECT {fields} FROM users ORDER BY display_name, id")
    else:
        users = query_all(
            f"SELECT {fields} FROM users WHERE role = ? ORDER BY display_name, id",
            (role.value,),
        )
    return {
        "users": [
            {**user, "active": user["status"] == "active"}
            for user in users
        ]
    }
