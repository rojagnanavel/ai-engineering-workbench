"""Print a new random master key for CREDENTIAL_MASTER_KEYS (development only).

    uv run python -m app.generate_credential_key        # version 1
    uv run python -m app.generate_credential_key 2      # next version, for rotation

Append the output to CREDENTIAL_MASTER_KEYS (comma-separated) in your .env.
Never commit it, and never reuse a production key locally (TDD §9).
"""

import base64
import secrets
import sys


def main(argv: list[str]) -> int:
    version = int(argv[0]) if argv else 1
    if version < 1:
        print("version must be a positive integer", file=sys.stderr)
        return 2
    print(f"{version}:{base64.b64encode(secrets.token_bytes(32)).decode()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
