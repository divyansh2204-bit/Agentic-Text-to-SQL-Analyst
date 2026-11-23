-- =====================================================================
-- Read-only role for model-generated SQL.  Run as an administrator with psql:
--   psql -d agmarknet -v ro_role=agmarknet_reader -v ro_password='...' \
--        -v db_name=agmarknet -v timeout='5s' -f sql/roles.sql
-- scripts/init_db.py executes the same statements (src/text2sql/db/setup.py).
-- =====================================================================
SELECT format('CREATE ROLE %I LOGIN', :'ro_role')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'ro_role') \gexec

ALTER ROLE :"ro_role" WITH LOGIN PASSWORD :'ro_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 20;

-- Session defaults enforced by the server for every connection of this role.
ALTER ROLE :"ro_role" IN DATABASE :"db_name" SET default_transaction_read_only = on;
ALTER ROLE :"ro_role" IN DATABASE :"db_name" SET statement_timeout = :'timeout';
ALTER ROLE :"ro_role" IN DATABASE :"db_name" SET idle_in_transaction_session_timeout = '15s';
ALTER ROLE :"ro_role" IN DATABASE :"db_name" SET search_path = public;

-- Database / schema level: connect + usage only, no CREATE, no TEMP.
REVOKE ALL ON DATABASE :"db_name" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"db_name" TO :"ro_role";
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO :"ro_role";

-- Table level: SELECT on the six application tables only.
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM :"ro_role";
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM :"ro_role";
GRANT SELECT ON states, districts, markets, commodities, varieties, price_records TO :"ro_role";
