#!/bin/sh
set -eu

psql --no-psqlrc --set=ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\set app_password `cat /run/gatehouse/app-password`
BEGIN;
CREATE ROLE gatehouse_app LOGIN PASSWORD :'app_password';
REVOKE ALL ON DATABASE gatehouse FROM PUBLIC;
GRANT CONNECT ON DATABASE gatehouse TO gatehouse_app;
REVOKE ALL ON SCHEMA public FROM PUBLIC;
CREATE SCHEMA gatehouse AUTHORIZATION gatehouse_app;
ALTER ROLE gatehouse_app IN DATABASE gatehouse SET search_path = gatehouse;
COMMIT;
SQL
