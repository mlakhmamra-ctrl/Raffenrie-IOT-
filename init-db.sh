#!/bin/sh
set -eu

psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=admin_username="$APP_ADMIN_USERNAME" \
  --set=admin_password="$APP_ADMIN_PASSWORD" \
  --command "INSERT INTO users (username, password, role) VALUES (:'admin_username', :'admin_password', 'admin') ON CONFLICT (username) DO NOTHING;"
