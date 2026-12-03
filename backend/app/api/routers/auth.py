from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response, status
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_active_user
from app.config import settings
from app.core.security import create_access_token, hash_password, verify_password
from app.database import get_db
from app.models.user import RefreshToken, User, UserRole
from app.schemas.token import Token
from app.schemas.user import UserCreate, UserLogin, UserResponse

router = APIRouter(prefix="/auth", tags=["auth"])
COOKIE_NAME = "reliai_refresh"
COOKIE_PATH = "/api/v1/auth"
REFRESH_LIFETIME = timedelta(days=7)
RefreshCookie = Annotated[str | None, Cookie(alias=COOKIE_NAME)]


def digest_token(token: str) -> str:
    return sha256(token.encode()).hexdigest()


async def issue_session(user: User, db: AsyncSession, response: Response) -> Token:
    secret = token_urlsafe(32)
    db.add(RefreshToken(
        user_id=user.id, token_hash=digest_token(secret),
        expires_at=datetime.now(UTC) + REFRESH_LIFETIME,
    ))
    access_token = create_access_token(user_id=str(user.id))
    await db.commit()
    response.set_cookie(
        COOKIE_NAME, secret, max_age=int(REFRESH_LIFETIME.total_seconds()),
        path=COOKIE_PATH, httponly=True, samesite="strict",
        secure=settings.environment != "development",
    )
    return Token(access_token=access_token, token_type="bearer")

@router.post("/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED)
async def register(
    user_in: UserCreate,
    db: Annotated[AsyncSession, Depends(get_db)]
) -> User:
    email = user_in.email.lower().strip()
    
    # Check if email exists
    stmt = select(User).where(User.email == email)
    result = await db.execute(stmt)
    if result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
        
    user = User(
        email=email,
        password_hash=hash_password(user_in.password),
        role=UserRole.USER.value
    )
    
    db.add(user)
    try:
        await db.commit()
        await db.refresh(user)
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered"
        )
        
    return user

@router.post("/login", response_model=Token)
async def login(
    user_in: UserLogin,
    db: Annotated[AsyncSession, Depends(get_db)],
    response: Response,
) -> Token:
    email = user_in.email.lower().strip()
    
    # Find user by email
    stmt = select(User).where(User.email == email)
    result = await db.execute(stmt)
    user = result.scalar_one_or_none()
    
    if not user or not verify_password(user_in.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Incorrect email or password",
            headers={"WWW-Authenticate": "Bearer"},
        )
        
    if not user.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Inactive user"
        )
        
    return await issue_session(user, db, response)


@router.post("/refresh", response_model=Token)
async def refresh(
    db: Annotated[AsyncSession, Depends(get_db)],
    response: Response,
    refresh_cookie: RefreshCookie = None,
) -> Token:
    if refresh_cookie:
        result = await db.execute(
            update(RefreshToken).where(
                RefreshToken.token_hash == digest_token(refresh_cookie),
                RefreshToken.revoked.is_(False),
                RefreshToken.expires_at > datetime.now(UTC),
            ).values(revoked=True).returning(RefreshToken.user_id)
        )
        user_id = result.scalar_one_or_none()
        if user_id is not None:
            user = await db.get(User, user_id)
            if user is not None and user.is_active:
                return await issue_session(user, db, response)
            await db.commit()
    raise HTTPException(status_code=401, detail="Invalid or expired refresh token")


@router.post("/logout", status_code=204)
async def logout(
    db: Annotated[AsyncSession, Depends(get_db)],
    user: Annotated[User, Depends(get_current_active_user)],
    refresh_cookie: RefreshCookie = None,
) -> Response:
    if refresh_cookie:
        await db.execute(update(RefreshToken).where(
            RefreshToken.user_id == user.id,
            RefreshToken.token_hash == digest_token(refresh_cookie),
        ).values(revoked=True))
        await db.commit()
    response = Response(status_code=204)
    response.delete_cookie(
        COOKIE_NAME, path=COOKIE_PATH, httponly=True, samesite="strict",
        secure=settings.environment != "development",
    )
    return response

@router.get("/me", response_model=UserResponse)
async def read_users_me(
    current_user: Annotated[User, Depends(get_current_active_user)]
) -> User:
    return current_user
