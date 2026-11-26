#!/bin/sh
# Runs once, when the bundled PostgreSQL starts with an empty data directory.
# Creates the Neutron and Stalwart databases and roles.
set -eu

: "${NEUTRON_DB_PASSWORD:?NEUTRON_DB_PASSWORD is not set}"
: "${STALWART_DB_PASSWORD:?STALWART_DB_PASSWORD is not set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" \
  -v neutron_pw="$NEUTRON_DB_PASSWORD" -v stalwart_pw="$STALWART_DB_PASSWORD" <<'SQL'
CREATE ROLE neutron LOGIN PASSWORD :'neutron_pw';
CREATE DATABASE neutron OWNER neutron;
CREATE ROLE stalwart LOGIN PASSWORD :'stalwart_pw';
CREATE DATABASE stalwart OWNER stalwart;
\c neutron
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
SQL
