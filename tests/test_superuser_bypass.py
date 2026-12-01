"""Opt-in ``superuser_bypasses_allowed_users`` and
``allowed_users_bypass_attribute`` settings.

Off (the default), an access list binds superusers like anyone else. On, a
superuser passes the ``allowed_users`` rule everywhere: list, read, update,
delete, options, and the ``_scope_via`` children of such a model. Regular users
are unaffected either way. ``allowed_users_bypass_attribute`` names a user
attribute that grants the same pass to whoever has it truthy.

Models live on their own ``Base`` so the shared fixtures stay untouched.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
from pydantic import BaseModel
from sqlalchemy import Column, ForeignKey, Integer, String, Table
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

import crudit
from crudit import crud_router
from crudit.settings import settings


class Base(DeclarativeBase):
    pass


site_users = Table(
    "sb_site_users",
    Base.metadata,
    Column("site_id", Integer, ForeignKey("sb_sites.id"), primary_key=True),
    Column("user_id", Integer, ForeignKey("sb_users.id"), primary_key=True),
)


class User(Base):
    __tablename__ = "sb_users"
    id: Mapped[int] = mapped_column(primary_key=True)
    is_superuser: Mapped[bool] = mapped_column(default=False)
    sees_all: Mapped[bool] = mapped_column(default=False)


class Site(Base):
    __tablename__ = "sb_sites"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50), default="")
    allowed_users: Mapped[list[User]] = relationship(secondary=site_users)


class Page(Base):
    """A child of a site: visible iff its site is."""

    __tablename__ = "sb_pages"
    _scope_via = "site"
    id: Mapped[int] = mapped_column(primary_key=True)
    site_id: Mapped[int] = mapped_column(ForeignKey("sb_sites.id"))
    site: Mapped[Site] = relationship()


class SiteOut(BaseModel):
    id: int
    name: str


class SiteIn(BaseModel):
    name: str | None = None


class PageOut(BaseModel):
    id: int
    site_id: int


MEMBER, SUPERUSER, SEES_ALL = 1, 9, 5
LISTED, UNLISTED = 1, 2


@pytest.fixture(autouse=True)
def _restore_setting():
    yield
    settings.superuser_bypasses_allowed_users = False
    settings.allowed_users_bypass_attribute = None


@pytest_asyncio.fixture
async def engine():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as session:
        member = User(id=MEMBER)
        superuser = User(id=SUPERUSER, is_superuser=True)
        sees_all = User(id=SEES_ALL, sees_all=True)
        session.add_all(
            [
                member,
                superuser,
                sees_all,
                # Only the member is on site 1's list; nobody is on site 2's.
                Site(id=LISTED, name="listed", allowed_users=[member]),
                Site(id=UNLISTED, name="unlisted", allowed_users=[]),
                Page(id=LISTED, site_id=LISTED),
                Page(id=UNLISTED, site_id=UNLISTED),
            ]
        )
        await session.commit()
    yield engine
    await engine.dispose()


def _app(engine, user_id: int) -> FastAPI:
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async def get_db() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    async def current_user() -> User:
        async with factory() as session:
            return await session.get(User, user_id)

    common = dict(get_db=get_db, login_dep=current_user, mcp_expose=False)
    app = FastAPI()
    app.include_router(
        crud_router(
            Site,
            list_item_schema=SiteOut,
            read_schema=SiteOut,
            update_schema=SiteIn,
            crud_endpoints=["list", "read", "update", "delete"],
            extra_endpoints=["options"],
            **common,
        ),
        prefix="/sites",
    )
    app.include_router(
        crud_router(
            Page,
            list_item_schema=PageOut,
            read_schema=PageOut,
            crud_endpoints=["list", "read"],
            **common,
        ),
        prefix="/pages",
    )
    return app


async def _client(engine, user_id: int) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=_app(engine, user_id)), base_url="http://t")


def _ids(response) -> list[int]:
    return sorted(r["id"] for r in response.json()["data"])


async def test_off_by_default_superusers_follow_the_list(engine):
    assert settings.superuser_bypasses_allowed_users is False
    async with await _client(engine, SUPERUSER) as client:
        assert _ids(await client.get("/sites")) == []
        assert (await client.get(f"/sites/{LISTED}")).status_code == 403
        assert _ids(await client.get("/pages")) == []


async def test_on_superusers_see_every_row(engine):
    crudit.configure(superuser_bypasses_allowed_users=True)
    async with await _client(engine, SUPERUSER) as client:
        assert _ids(await client.get("/sites")) == [LISTED, UNLISTED]
        assert (await client.get(f"/sites/{UNLISTED}")).status_code == 200
        assert (await client.patch(f"/sites/{UNLISTED}", json={"name": "x"})).status_code == 200
        options = (await client.get("/sites/options")).json()["data"]
        assert sorted(o["id"] for o in options) == [LISTED, UNLISTED]
        assert (await client.delete(f"/sites/{UNLISTED}")).status_code == 204


async def test_on_scope_via_children_follow(engine):
    crudit.configure(superuser_bypasses_allowed_users=True)
    async with await _client(engine, SUPERUSER) as client:
        assert _ids(await client.get("/pages")) == [LISTED, UNLISTED]
        assert (await client.get(f"/pages/{UNLISTED}")).status_code == 200


async def test_on_regular_users_are_unaffected(engine):
    crudit.configure(superuser_bypasses_allowed_users=True)
    async with await _client(engine, MEMBER) as client:
        assert _ids(await client.get("/sites")) == [LISTED]
        assert (await client.get(f"/sites/{UNLISTED}")).status_code == 403
        assert _ids(await client.get("/pages")) == [LISTED]
        assert (await client.get(f"/pages/{UNLISTED}")).status_code == 404


async def test_bypass_attribute_off_by_default(engine):
    assert settings.allowed_users_bypass_attribute is None
    async with await _client(engine, SEES_ALL) as client:
        assert _ids(await client.get("/sites")) == []
        assert (await client.get(f"/sites/{UNLISTED}")).status_code == 403


async def test_bypass_attribute_lets_its_holders_see_every_row(engine):
    crudit.configure(allowed_users_bypass_attribute="sees_all")
    async with await _client(engine, SEES_ALL) as client:
        assert _ids(await client.get("/sites")) == [LISTED, UNLISTED]
        assert (await client.get(f"/sites/{UNLISTED}")).status_code == 200
        options = (await client.get("/sites/options")).json()["data"]
        assert sorted(o["id"] for o in options) == [LISTED, UNLISTED]
        assert _ids(await client.get("/pages")) == [LISTED, UNLISTED]
        assert (await client.get(f"/pages/{UNLISTED}")).status_code == 200


async def test_bypass_attribute_leaves_others_and_superusers_alone(engine):
    # Superusers keep following their own setting (off here).
    crudit.configure(allowed_users_bypass_attribute="sees_all")
    async with await _client(engine, MEMBER) as client:
        assert _ids(await client.get("/sites")) == [LISTED]
        assert (await client.get(f"/pages/{UNLISTED}")).status_code == 404
    async with await _client(engine, SUPERUSER) as client:
        assert _ids(await client.get("/sites")) == []


def test_configure_rejects_unknown_settings():
    with pytest.raises(TypeError):
        crudit.configure(no_such_setting=True)
