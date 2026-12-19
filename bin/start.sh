#!/usr/bin/env bash
# Start script for Render (and anywhere else you run gunicorn).
set -e

python manage.py migrate --noinput

# Lean setup: the web service also runs the sender loop in the background.
# Set SENDER_IN_WEB=0 when a separate worker runs `manage.py send_queue --loop`.
if [ "${SENDER_IN_WEB:-1}" = "1" ]; then
  python manage.py send_queue --loop &
fi

exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${PORT:-8000}" \
  --workers "${WEB_CONCURRENCY:-2}" \
  --timeout 300
