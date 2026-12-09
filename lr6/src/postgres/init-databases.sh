#!/bin/sh
# Separate database and owner for each service that keeps state in PostgreSQL.
set -e
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres <<EOSQL
CREATE USER gallery WITH PASSWORD '$GALLERY_DB_PASSWORD';
CREATE DATABASE gallery OWNER gallery;
CREATE USER sharing WITH PASSWORD '$SHARING_DB_PASSWORD';
CREATE DATABASE sharing OWNER sharing;
CREATE USER processing WITH PASSWORD '$PROCESSING_DB_PASSWORD';
CREATE DATABASE processing OWNER processing;
CREATE USER keycloak WITH PASSWORD '$KEYCLOAK_DB_PASSWORD';
CREATE DATABASE keycloak OWNER keycloak;
EOSQL
