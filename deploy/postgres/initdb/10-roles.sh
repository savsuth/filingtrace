#!/usr/bin/env bash
# Runs once, on first start of an empty data volume (official postgres image behaviour).
# Creates the two application roles and their login users. Table grants are made by
# the Alembic migrations, which also create the roles if they are missing.
set -euo pipefail

: "${WI_PIPELINE_DB_PASSWORD:?WI_PIPELINE_DB_PASSWORD must be set}"
: "${WI_API_DB_PASSWORD:?WI_API_DB_PASSWORD must be set}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  -v pipeline_pw="$WI_PIPELINE_DB_PASSWORD" -v api_pw="$WI_API_DB_PASSWORD" <<'SQL'
CREATE ROLE weekly_intel_pipeline NOLOGIN;
CREATE ROLE weekly_intel_api NOLOGIN;
CREATE ROLE wi_pipeline LOGIN PASSWORD :'pipeline_pw' IN ROLE weekly_intel_pipeline;
CREATE ROLE wi_api LOGIN PASSWORD :'api_pw' IN ROLE weekly_intel_api;
SQL
