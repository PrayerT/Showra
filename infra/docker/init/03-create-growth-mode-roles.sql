\if :{?growth_database_name}
\else
\set growth_database_name showra_growth
\endif

SELECT 'CREATE ROLE showra_growth_dry_run LOGIN PASSWORD ''showra_growth_dry_run'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_growth_dry_run')\gexec

SELECT 'CREATE ROLE showra_growth_sandbox LOGIN PASSWORD ''showra_growth_sandbox'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_growth_sandbox')\gexec

SELECT 'CREATE ROLE showra_growth_live LOGIN PASSWORD ''showra_growth_live'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_growth_live')\gexec

SELECT 'CREATE ROLE showra_growth_live_shadow_network LOGIN PASSWORD ''showra_growth_live_shadow_network'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_growth_live_shadow_network')\gexec

SELECT 'CREATE ROLE showra_growth_live_shadow_ledger LOGIN PASSWORD ''showra_growth_live_shadow_ledger'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_growth_live_shadow_ledger')\gexec

SELECT 'CREATE ROLE showra_growth_live_shadow_broker LOGIN PASSWORD ''showra_growth_live_shadow_broker'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_growth_live_shadow_broker')\gexec

ALTER ROLE showra_growth_dry_run WITH
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE showra_growth_sandbox WITH
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE showra_growth_live WITH
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE showra_growth_live_shadow_network WITH
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE showra_growth_live_shadow_ledger WITH
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;
ALTER ROLE showra_growth_live_shadow_broker WITH
  LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT NOREPLICATION NOBYPASSRLS;

-- Close the cluster-wide PUBLIC database path.  Otherwise any future LOGIN
-- role (including unrelated reporting or Temporal roles) could CONNECT and
-- inherit PUBLIC schema visibility without appearing in the approved Growth
-- runtime set.  Only the owner and explicit mode/runtime roles may connect.
REVOKE CONNECT, CREATE, TEMPORARY ON DATABASE :"growth_database_name" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"growth_database_name" TO showra;

GRANT CONNECT ON DATABASE :"growth_database_name" TO
  showra_growth_dry_run,
  showra_growth_sandbox,
  showra_growth_live,
  showra_growth_live_shadow_network,
  showra_growth_live_shadow_ledger,
  showra_growth_live_shadow_broker;

GRANT showra_growth_dry_run,
  showra_growth_sandbox,
  showra_growth_live,
  showra_growth_live_shadow_network,
  showra_growth_live_shadow_ledger,
  showra_growth_live_shadow_broker
TO showra;

-- This file is both a fresh-cluster init asset and the replayable repair
-- contract used by scripts/growth/growth-mode-role-init.sh.  Keep a postcondition
-- here so an existing volume cannot silently miss a role added after initdb.
DO $$
DECLARE
  missing_roles text[];
  unsafe_roles text[];
BEGIN
  SELECT array_agg(expected.role_name ORDER BY expected.role_name)
    INTO missing_roles
    FROM (
      VALUES
        ('showra_growth_dry_run'),
        ('showra_growth_sandbox'),
        ('showra_growth_live'),
        ('showra_growth_live_shadow_network'),
        ('showra_growth_live_shadow_ledger'),
        ('showra_growth_live_shadow_broker')
    ) AS expected(role_name)
    LEFT JOIN pg_catalog.pg_roles AS actual
      ON actual.rolname = expected.role_name
   WHERE actual.rolname IS NULL;
  IF missing_roles IS NOT NULL THEN
    RAISE EXCEPTION 'Growth mode roles are missing after initialization: %', missing_roles;
  END IF;

  SELECT array_agg(role.rolname ORDER BY role.rolname)
    INTO unsafe_roles
    FROM pg_catalog.pg_roles AS role
   WHERE role.rolname IN (
     'showra_growth_dry_run',
     'showra_growth_sandbox',
     'showra_growth_live',
     'showra_growth_live_shadow_network',
     'showra_growth_live_shadow_ledger',
     'showra_growth_live_shadow_broker'
   )
     AND (
       role.rolsuper OR role.rolcreatedb OR role.rolcreaterole OR role.rolinherit OR
       role.rolreplication OR role.rolbypassrls OR NOT role.rolcanlogin
     );
  IF unsafe_roles IS NOT NULL THEN
    RAISE EXCEPTION 'Growth mode roles are unsafe after initialization: %', unsafe_roles;
  END IF;
END $$;
