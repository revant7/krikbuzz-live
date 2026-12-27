from collections.abc import AsyncGenerator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from fastapi import Request
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool


def normalize_database_url(database_url: str) -> str:
    parsed = urlsplit(database_url)
    scheme = parsed.scheme
    if scheme not in {"postgres", "postgresql", "postgresql+asyncpg"}:
        return database_url
    if scheme in {"postgres", "postgresql"}:
        scheme = "postgresql+asyncpg"
    query = parse_qsl(parsed.query, keep_blank_values=True)
    if scheme == "postgresql+asyncpg":
        normalized = []
        ssl_value = None
        for key, value in query:
            if key == "sslmode":
                if ssl_value is None:
                    ssl_value = value
            elif key == "ssl":
                ssl_value = value
                normalized.append((key, value))
            else:
                normalized.append((key, value))
        if ssl_value is not None and not any(key == "ssl" for key, _ in normalized):
            normalized.append(("ssl", ssl_value))
        query = normalized
    return urlunsplit((scheme, parsed.netloc, parsed.path, urlencode(query), parsed.fragment))


def create_engine_and_sessionmaker(database_url: str):
    database_url = normalize_database_url(database_url)
    options = {"pool_pre_ping": True}
    if database_url.startswith("sqlite"):
        options["connect_args"] = {"check_same_thread": False}
        if ":memory:" in database_url:
            options["poolclass"] = StaticPool
    engine = create_async_engine(database_url, **options)
    return engine, async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)


async def get_session(request: Request) -> AsyncGenerator[AsyncSession, None]:
    maker = request.app.state.sessionmaker
    async with maker() as session:
        yield session
