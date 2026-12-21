"""ORM table mappings. Importing this package registers every table on Base.metadata.

Alembic's env.py imports it, so autogenerate and the drift test see all tables.
"""

from app.infrastructure.persistence.tables.catalogue import ModelRow
from app.infrastructure.persistence.tables.experiments import (
    ExecutionEventRow,
    ExecutionRow,
    ExperimentModelConfigRow,
    ExperimentRow,
    ModelRunRow,
)
from app.infrastructure.persistence.tables.identity import UserRow
from app.infrastructure.persistence.tables.provider_connections import (
    CredentialAuditEventRow,
    ProviderConnectionRow,
)

__all__ = [
    "CredentialAuditEventRow",
    "ExecutionEventRow",
    "ExecutionRow",
    "ExperimentModelConfigRow",
    "ExperimentRow",
    "ModelRow",
    "ModelRunRow",
    "ProviderConnectionRow",
    "UserRow",
]
