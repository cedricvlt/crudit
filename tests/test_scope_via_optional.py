"""``_scope_via_optional``: a child whose parent is optional.

Without it, a row whose ``_scope_via`` foreign key is NULL matches no
``has()`` and is hidden from everyone. With it, such a row is visible to anyone
the route lets through, while a row that has a parent still follows it — in
lists, by-id lookups, and the grandchildren scoped through it.

Models live on their own ``Base`` so the shared fixtures stay untouched.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, String, Table
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

from crudit import crud_router


class Base(DeclarativeBase):
    pass


site_users = Table(
    "so_site_users",
    Base.metadata,
    Column("site_id", Integer, ForeignKey("so_sites.id"), primary_key=True),
    Column("user_id", Integer, ForeignKey("so_users.id"), primary_key=True),
)


class User(Base):
    __tablename__ = "so_users"
    id: Mapped[int] = mapped_column(primary_key=True)


class Site(Base):
    __tablename__ = "so_sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    allowed_users: Mapped[list[User]] = relationship(secondary=site_users)


class Ticket(Base):
    """Optionally about a site: follows it when set, visible to all otherwise."""

    __tablename__ = "so_tickets"
    _scope_via = "site"
    _scope_via_optional = True
    id: Mapped[int] = mapped_column(primary_key=True)
    title: Mapped[str] = mapped_column(String(50), default="")
    site_id: Mapped[int | None] = mapped_column(ForeignKey("so_sites.id"))
    site: Mapped[Site | None] = relationship()


class Comment(Base):
    """A grandchild: scoped through its ticket, then the ticket's site (if any)."""

    __tablename__ = "so_comments"
    _scope_via = "ticket"
    id: Mapped[int] = mapped_column(primary_key=True)
    ticket_id: Mapped[int] = mapped_column(ForeignKey("so_tickets.id"))
    ticket: Mapped[Ticket] = relationship()


class Task(Base):
    """Same shape as Ticket without the opt-in: a NULL parent hides the row."""

    __tablename__ = "so_tasks"
    _scope_via = "site"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int | None] = mapped_column(ForeignKey("so_sites.id"))
    site: Mapped[Site | None] = relationship()


class Out(BaseModel):
    id: int


class TicketPatch(BaseModel):
    title: str | None = None


MEMBER = 1
LISTED, UNLISTED = 1, 2
# Ticket / comment / task ids: one per case.
ON_LISTED, ON_UNLISTED, NO_SITE = 1, 2, 3


@pytest_asyncio.fixture
async def engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        member = User(id=MEMBER)
        session.add_all(
            [
                member,
                Site(id=LISTED, allowed_users=[member]),
                Site(id=UNLISTED, allowed_users=[]),
                Ticket(id=ON_LISTED, site_id=LISTED),
                Ticket(id=ON_UNLISTED, site_id=UNLISTED),
                Ticket(id=NO_SITE, site_id=None),
                Comment(id=ON_LISTED, ticket_id=ON_LISTED),
                Comment(id=ON_UNLISTED, ticket_id=ON_UNLISTED),
                Comment(id=NO_SITE, ticket_id=NO_SITE),
                Task(id=ON_LISTED, site_id=LISTED),
                Task(id=NO_SITE, site_id=None),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


def _app(engine) -> FastAPI:
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    async def current_user() -> User:
        async with factory() as session:
            return await session.get(User, MEMBER)

    common = dict(get_db=get_db, login_dep=current_user, mcp_expose=False)
    app = FastAPI()
    app.include_router(
        crud_router(
            Ticket,
            list_item_schema=Out,
            read_schema=Out,
            update_schema=TicketPatch,
            crud_endpoints=["list", "read", "update"],
            **common,
        ),
        prefix="/tickets",
    )
    for model, prefix in ((Comment, "/comments"), (Task, "/tasks")):
        app.include_router(
            crud_router(
                model,
                list_item_schema=Out,
                read_schema=Out,
                crud_endpoints=["list", "read"],
                **common,
            ),
            prefix=prefix,
        )
    return app


def _client(engine) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=_app(engine)), base_url="http://t")


def _ids(response) -> list[int]:
    return sorted(r["id"] for r in response.json()["data"])


async def test_rows_without_parent_are_visible(engine):
    async with _client(engine) as client:
        assert _ids(await client.get("/tickets")) == [ON_LISTED, NO_SITE]
        assert (await client.get(f"/tickets/{NO_SITE}")).status_code == 200
        patched = await client.patch(f"/tickets/{NO_SITE}", json={"title": "x"})
        assert patched.status_code == 200


async def test_rows_with_a_parent_still_follow_it(engine):
    async with _client(engine) as client:
        assert (await client.get(f"/tickets/{ON_UNLISTED}")).status_code == 404
        patched = await client.patch(f"/tickets/{ON_UNLISTED}", json={"title": "x"})
        assert patched.status_code == 404


async def test_grandchildren_follow_through_the_optional_parent(engine):
    async with _client(engine) as client:
        assert _ids(await client.get("/comments")) == [ON_LISTED, NO_SITE]
        assert (await client.get(f"/comments/{ON_UNLISTED}")).status_code == 404


async def test_without_the_opt_in_a_null_parent_hides_the_row(engine):
    async with _client(engine) as client:
        assert _ids(await client.get("/tasks")) == [ON_LISTED]
        assert (await client.get(f"/tasks/{NO_SITE}")).status_code == 404
