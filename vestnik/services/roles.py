"""Роли и права. Проверяются на сервере при каждом действии."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from vestnik.db.models import Role, User

MODERATE = {"posts.view", "posts.decide", "chat.moderate"}
EDIT = {"posts.view", "posts.edit", "directory.edit"}
PERMISSIONS: dict[str, set[str]] = {
    Role.USER: set(),
    Role.EDITOR: EDIT,
    Role.MODERATOR: MODERATE | {"posts.edit"},
    Role.ADMIN: MODERATE
    | EDIT
    | {"sources", "topics", "queue", "stop", "ads", "stats", "log", "settings", "broadcast"},
}
ALL = PERMISSIONS[Role.ADMIN] | {"roles", "mode", "backup"}
PERMISSIONS[Role.OWNER] = ALL
RANK = [Role.USER, Role.EDITOR, Role.MODERATOR, Role.ADMIN, Role.OWNER]
TITLES = {
    "owner": "владелец",
    "admin": "админ",
    "moderator": "модератор",
    "editor": "редактор",
    "user": "житель",
}


class Forbidden(Exception):
    pass


def role_of(s: Session, user_id: int, owner_id: int) -> str:
    if owner_id and user_id == owner_id:
        return Role.OWNER
    user = s.get(User, user_id)
    # владелец один и задан в .env: запись в базе его прав не даёт
    return user.role if user and user.role in PERMISSIONS and user.role != Role.OWNER else Role.USER


def can(s: Session, user_id: int, owner_id: int, permission: str) -> bool:
    if permission not in ALL:
        raise ValueError(f"неизвестное право {permission}")
    return permission in PERMISSIONS[role_of(s, user_id, owner_id)]


def require(s: Session, user_id: int, owner_id: int, permission: str) -> None:
    if not can(s, user_id, owner_id, permission):
        raise Forbidden(permission)


def set_role(s: Session, actor_id: int, owner_id: int, user_id: int, role: str) -> None:
    require(s, actor_id, owner_id, "roles")
    if role not in PERMISSIONS or role == Role.OWNER:
        raise ValueError("такой роли нет")
    if user_id == owner_id:
        raise ValueError("роль владельца задаётся в .env")
    user = s.get(User, user_id)
    if user is None:
        user = User(id=user_id)
        s.add(user)
    user.role = role


def staff(s: Session, owner_id: int, permission: str) -> list[int]:
    """Кому слать карточки и сообщения о поломках."""
    ids = [owner_id] if owner_id else []
    for u in s.scalars(select(User).where(User.role != Role.USER)):
        if u.id not in ids and permission in PERMISSIONS.get(u.role, set()) and u.role != Role.OWNER:
            ids.append(u.id)
    return ids
