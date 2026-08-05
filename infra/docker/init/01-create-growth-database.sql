SELECT 'CREATE DATABASE showra_growth OWNER showra'
WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = 'showra_growth')\gexec
