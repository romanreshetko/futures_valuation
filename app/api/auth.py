from datetime import UTC, datetime, timedelta
from secrets import compare_digest
from typing import Annotated

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from .config import Settings, settings
from .schemas import Credentials, Token

Config = Annotated[Settings, Depends(settings)]
bearer = HTTPBearer(auto_error=False, description="Вставьте access_token из POST /token")


def unauthorized() -> HTTPException:
    return HTTPException(401, "Требуется авторизация", headers={"WWW-Authenticate": "Bearer"})


def issue_token(credentials: Credentials, config: Settings) -> Token:
    password_ok = compare_digest(
        credentials.password.get_secret_value().encode(),
        config.admin_password.get_secret_value().encode(),
    )
    if credentials.username != config.admin_username or not password_ok:
        raise unauthorized()
    expires = datetime.now(UTC) + timedelta(minutes=30)
    token = jwt.encode(
        {"sub": config.admin_username, "exp": expires},
        config.jwt_secret.get_secret_value(),
        algorithm="HS256",
    )
    return Token(access_token=token)


def require_admin(
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)],
    config: Config,
) -> None:
    if credentials is None:
        raise unauthorized()
    try:
        claims = jwt.decode(
            credentials.credentials,
            config.jwt_secret.get_secret_value(),
            algorithms=["HS256"],
            options={"require": ["sub", "exp"]},
        )
    except jwt.InvalidTokenError:
        raise unauthorized() from None
    if claims["sub"] != config.admin_username:
        raise HTTPException(403, "Требуются права администратора")
