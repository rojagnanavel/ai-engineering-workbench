from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.identity import User
from app.infrastructure.persistence.tables import UserRow


def _to_domain(row: UserRow) -> User:
    return User(id=row.id, auth_subject=row.auth_subject, created_at=row.created_at)


class SqlUserRepository:
    """UserRepository backed by PostgreSQL. Returns domain objects, never ORM rows.

    Doesn't commit: the caller owns the transaction (unit of work), so several
    repository calls can succeed or fail together.
    """

    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def get_or_create_by_subject(self, auth_subject: str) -> User:
        # Fast path: after a user's first request, this is a single indexed lookup.
        existing = await self._session.scalar(
            select(UserRow).where(UserRow.auth_subject == auth_subject)
        )
        if existing is not None:
            return _to_domain(existing)

        # First sight of this subject. Two parallel first requests can both reach
        # this point. ON CONFLICT DO NOTHING lets exactly one insert win without
        # raising; the loser gets no row back and re-reads the winner's row.
        # (A plain "SELECT then INSERT" would fail the loser with a unique violation.)
        inserted = await self._session.scalar(
            insert(UserRow)
            .values(auth_subject=auth_subject)
            .on_conflict_do_nothing(index_elements=[UserRow.auth_subject])
            .returning(UserRow)
        )
        if inserted is not None:
            return _to_domain(inserted)

        winner = await self._session.scalar(
            select(UserRow).where(UserRow.auth_subject == auth_subject)
        )
        if winner is None:  # pragma: no cover  (only if the row was deleted mid-request)
            raise RuntimeError("user vanished during get_or_create")
        return _to_domain(winner)
