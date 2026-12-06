from collections.abc import Iterator
from typing import Annotated

from fastapi import Depends, HTTPException, Request
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.engine import URL, Engine, make_url
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool


def postgres_url(value: SecretStr) -> URL:
    url = make_url(value.get_secret_value())
    if url.drivername not in {"postgresql", "postgres", "postgresql+psycopg"}:
        raise ValueError("AMPI requires a PostgreSQL database URL")
    return url.set(drivername="postgresql+psycopg")


def create_db_engine(value: SecretStr) -> Engine:
    # The deployed database provider manages connection pooling.
    return create_engine(
        postgres_url(value),
        poolclass=NullPool,
        connect_args={"prepare_threshold": None, "connect_timeout": 5},
    )


def get_db(request: Request) -> Iterator[Session]:
    factory: sessionmaker[Session] | None = request.app.state.db_session_factory
    if factory is None:
        raise HTTPException(status_code=503, detail="database_not_configured")
    with factory() as db:
        yield db


Db = Annotated[Session, Depends(get_db)]
