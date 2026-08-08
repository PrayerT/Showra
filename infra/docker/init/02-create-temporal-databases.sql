SELECT 'CREATE ROLE showra_temporal LOGIN PASSWORD ''showra_temporal'''
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'showra_temporal')\gexec

SELECT 'CREATE DATABASE showra_temporal OWNER showra_temporal'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = 'showra_temporal')\gexec

SELECT 'CREATE DATABASE showra_temporal_visibility OWNER showra_temporal'
WHERE NOT EXISTS (
  SELECT 1 FROM pg_database WHERE datname = 'showra_temporal_visibility'
)\gexec
