#!/usr/bin/env bash
# Run with bash from a fresh checkout. Local demo only, no real email.
set -Eeuo pipefail
umask 077
cd -- "$(dirname -- "${BASH_SOURCE[0]}")"
if [[ -e .env || -e secrets/delivery.json ]]; then
  echo "Existing configuration detected. No files changed."; exit 1
fi
if [[ $(id -u) -eq 0 ]]; then echo "Run as a non-root user."; exit 1; fi
mkdir -p data models rclone secrets
chmod 700 data models rclone secrets
python3 - <<'PY'
from pathlib import Path
import os,secrets
v=Path('.env.example').read_text()
for key,value in {
 'APP_UID':str(os.getuid()),'APP_GID':str(os.getgid()),
 'GUEST_CODE':secrets.token_hex(10).upper(),
 'SESSION_SECRET':secrets.token_hex(32)
}.items():
 v='\n'.join(f'{key}={value}' if line.startswith(key+'=') else line for line in v.splitlines())+'\n'
Path('.env').write_text(v)
Path('secrets/delivery.json').write_text('{"demo":true}\n')
PY
docker compose up -d --build
echo "Local-only demo: http://127.0.0.1:8787"
printf 'Invitation code: '; sed -n 's/^GUEST_CODE=//p' .env
