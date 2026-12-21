"""User directory endpoints — strictly permission-gated and never exposing hashes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.auth.authorization import Principal, Role, current_principal, has_permission
from app.db import query_all

router = APIRouter(prefix="/api/users", tags=["Users"])


@router.get("")
def list_users(
    role: Role | None = None,
    principal: Principal = Depends(current_principal),
) -> dict:
    if not has_permission(principal, "users:read"):
        raise HTTPException(403, "Permission 'users:read' is required to list users.")

    fields = "u.id, u.display_name, u.role, u.bar_council_id, u.jurisdiction, u.status"
    if role is None:
        users = query_all(f"SELECT {fields} FROM users u ORDER BY u.display_name, u.id")
    else:
        users = query_all(
            f"""SELECT DISTINCT {fields} FROM users u
                LEFT JOIN user_roles ur ON ur.user_id = u.id
                WHERE u.role = ? OR ur.role = ?
                ORDER BY u.display_name, u.id""",
            (role.value, role.value),
        )

    out = []
    for user in users:
        roles = [r["role"] for r in query_all("SELECT role FROM user_roles WHERE user_id = ? ORDER BY role", (user["id"],))]
        jurs = [j["jurisdiction"] for j in query_all("SELECT jurisdiction FROM user_jurisdictions WHERE user_id = ? ORDER BY jurisdiction", (user["id"],))]
        out.append({
            **user,
            "roles": roles or [user["role"]],
            "jurisdictions": jurs or [user["jurisdiction"]],
            "active": user["status"] == "active",
        })
    return {"users": out}
