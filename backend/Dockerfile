# One image, two process types (ADR-001): the API and the worker run the same
# code with different commands. See docker-compose.yml.

# ---- build stage: resolve and install locked dependencies --------------------
FROM python:3.13-slim AS build

COPY --from=ghcr.io/astral-sh/uv:0.12.22 /uv /bin/uv

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /src

# Dependencies first, in their own layer: editing app code doesn't invalidate
# the (slow) dependency install, so rebuilds take seconds.
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project

COPY app ./app
RUN uv sync --locked --no-dev --no-editable

# ---- runtime stage: no compiler, no uv, no dev tools -------------------------
FROM python:3.13-slim AS runtime

# Never run as root: a compromised process shouldn't own the container.
RUN useradd --create-home --uid 10001 workbench

ENV PATH=/opt/venv/bin:$PATH \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /srv
COPY --from=build /opt/venv /opt/venv
# Migrations ship in the image so the same artifact that runs the code also
# runs its schema changes (the compose `migrate` service).
COPY alembic.ini ./
COPY migrations ./migrations
# The reviewed catalogue ships with the code that validates it (ADR-012).
COPY catalogue ./catalogue

USER workbench
EXPOSE 8000

# Exec form: the Python process is PID 1 and receives SIGTERM directly, so the
# graceful-shutdown handlers actually run. Shell form would put `sh` in between.
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000"]
