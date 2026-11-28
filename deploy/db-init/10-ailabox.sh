#!/bin/sh
# Runs once, when the bundled PostgreSQL starts with an empty data directory.
# Creates the Ailabox and Stalwart databases and roles.
set -eu

: "${AILABOX_DB_PASSWORD:?AILABOX_DB_PASSWORD is not set}"
: "${STALWART_DB_PASSWORD:?STALWART_DB_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" \
  -v ailabox_pw="$AILABOX_DB_PASSWORD" -v stalwart_pw="$STALWART_DB_PASSWORD" <<'SQL'
CREATE ROLE ailabox LOGIN PASSWORD :'ailabox_pw';
CREATE DATABASE ailabox OWNER ailabox;
CREATE ROLE stalwart LOGIN PASSWORD :'stalwart_pw';
CREATE DATABASE stalwart OWNER stalwart;
\c ailabox
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
