"""Create a private local configuration without overwriting existing settings."""

import secrets
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
port = int(sys.argv[1]) if len(sys.argv) > 1 else 5433
if not 1024 <= port <= 65535:
    raise SystemExit("Choose an available port from 1024 to 65535.")
lines = []
for line in (root / ".env.example").read_text(encoding="utf-8").splitlines():
    key, _, value = line.partition("=")
    if value == "change-me" or key == "SEED_USER_PASSWORD":
        line = f"{key}={secrets.token_urlsafe(48 if key == 'DJANGO_SECRET_KEY' else 16)}"
    if key == "POSTGRES_PORT":
        line = f"{key}={port}"
    lines.append(line)
dest = root / ".env"
if dest.exists():
    raise SystemExit("Existing .env left unchanged.")
with dest.open("x", encoding="utf-8") as stream:
    dest.chmod(0o600)
    stream.write("\n".join(lines) + "\n")
print(f"Created .env for local PostgreSQL on port {port}. See SEED_USER_PASSWORD for login.")
