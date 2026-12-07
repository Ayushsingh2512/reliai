#!/usr/bin/env python3
"""Create or bootstrap ReliAI users with explicit roles (admin, engineer, viewer, user).

Usage:
    python scripts/create_user.py --email engineer@reliai.local --password ChangeMe123! --role engineer
    python scripts/create_user.py --bootstrap
"""

import argparse
import asyncio
import sys
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1] / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from sqlalchemy import select

from app.config import settings
from app.core.security import hash_password
from app.database import AsyncSessionLocal, engine
from app.models.user import User, UserRole


async def ensure_user(email: str, password: str, role: UserRole) -> bool:
    """Idempotently create a user if ``email`` is absent. Returns True when created."""
    normalized = email.lower().strip()
    if not normalized or len(password) < 8 or len(password.encode("utf-8")) > 72:
        raise ValueError("Email must be non-empty and password must be 8..72 UTF-8 bytes")
    async with AsyncSessionLocal() as session:
        existing = (
            await session.execute(select(User).where(User.email == normalized))
        ).scalar_one_or_none()
        if existing is not None:
            return False
        session.add(
            User(
                email=normalized,
                password_hash=hash_password(password),
                role=role.value,
            )
        )
        await session.commit()
        return True


async def bootstrap_from_settings() -> list[tuple[str, str, bool]]:
    """Seed configured bootstrap admin/engineer users when env vars are set."""
    created: list[tuple[str, str, bool]] = []
    candidates = (
        (settings.bootstrap_admin_email, settings.bootstrap_admin_password, UserRole.ADMIN),
        (
            settings.bootstrap_engineer_email,
            settings.bootstrap_engineer_password,
            UserRole.ENGINEER,
        ),
    )
    for email, password, role in candidates:
        if email.strip() and password:
            was_created = await ensure_user(email, password, role)
            created.append((email.lower().strip(), role.value, was_created))
    return created


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bootstrap", action="store_true", help="Seed configured env bootstrap accounts")
    parser.add_argument("--email", help="User email address")
    parser.add_argument("--password", help="User password (min 8 chars)")
    parser.add_argument(
        "--role",
        choices=[role.value for role in UserRole],
        default=UserRole.ENGINEER.value,
        help="Assigned role",
    )
    return parser.parse_args()


async def _run(args: argparse.Namespace) -> int:
    try:
        if args.bootstrap:
            results = await bootstrap_from_settings()
            for email, role, created in results:
                status = "created" if created else "exists"
                print(f"bootstrap user {status}: {email} ({role})")
            return 0
        if not args.email or not args.password:
            raise SystemExit("--email and --password are required unless --bootstrap is passed")
        created = await ensure_user(args.email, args.password, UserRole(args.role))
        print(f"user {'created' if created else 'already exists'}: {args.email.lower().strip()} ({args.role})")
        return 0
    finally:
        await engine.dispose()


def main() -> int:
    return asyncio.run(_run(parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
