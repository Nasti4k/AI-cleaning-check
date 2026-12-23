"""Идемпотентный демо-сид: workspace «Чистота» и три роли с паролем demo12345."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.enums import UserRole
from app.models import User, Workspace
from app.security import hash_password

DEMO_PASSWORD = "demo12345"
DEMO_USERS = (
    ("owner@demo.local", "Ольга", UserRole.OWNER),
    ("inspector@demo.local", "Ирина", UserRole.INSPECTOR),
    ("worker@demo.local", "Мария", UserRole.WORKER),
)


def seed_demo(db: Session) -> bool:
    """Создаёт демо-workspace и пользователей, если их ещё нет. True — если создал."""
    if db.scalar(select(User).where(User.email == DEMO_USERS[0][0])) is not None:
        return False

    workspace = Workspace(name="Чистота")
    db.add(workspace)
    db.flush()

    password_hash = hash_password(DEMO_PASSWORD)
    for email, name, role in DEMO_USERS:
        db.add(
            User(
                workspace_id=workspace.id,
                email=email,
                password_hash=password_hash,
                name=name,
                role=role,
            )
        )
    db.commit()
    return True


def main() -> None:
    with SessionLocal() as db:
        created = seed_demo(db)
    print("seed: демо-данные созданы" if created else "seed: демо-данные уже есть")


if __name__ == "__main__":
    main()
