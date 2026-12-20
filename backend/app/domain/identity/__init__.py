"""Application users, as distinct from identity-provider principals.

A `Principal` (app.core.auth) is what a verified token says. A `User` is our own
record, which owns experiments and provider connections. Keeping them separate
means our foreign keys point at a stable local UUID, not at a vendor's subject
string, so changing identity providers later is a data migration, not a schema change.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class User:
    id: uuid.UUID
    auth_subject: str
    created_at: datetime


class UserRepository(Protocol):
    async def get_or_create_by_subject(self, auth_subject: str) -> User:
        """Return the user for this identity-provider subject, creating it on first sight.

        Must be safe under concurrency: two first requests racing must not
        create two users or fail.
        """
        ...
