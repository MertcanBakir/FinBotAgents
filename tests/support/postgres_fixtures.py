"""Disposable loopback PostgreSQL fixtures for integration tests."""

import os
import shutil
import socket
import subprocess
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from deploy.personal import migrate
from tests.support.migration_helpers import SOURCE


@pytest.fixture(scope="module")
def cluster(tmp_path_factory):
    supplied = os.environ.get("TEST_MIGRATION_DATABASE_URL")
    if supplied:
        info = conninfo_to_dict(supplied)
        assert info.get("host") in {"127.0.0.1", "localhost", "::1"}, "Disposable loopback DB only"
        assert not info.get("hostaddr") or info["hostaddr"] in {"127.0.0.1", "::1"}
        yield supplied
        return
    assert not os.environ.get("CI"), "CI must supply its disposable PostgreSQL service"
    binaries = Path(os.environ.get("TEST_PG_BIN", "/opt/homebrew/opt/postgresql@17/bin"))
    if not (binaries / "initdb").is_file():
        executable = shutil.which("initdb")
        if not executable:
            pytest.skip("Set TEST_PG_BIN or TEST_MIGRATION_DATABASE_URL for disposable PostgreSQL")
        binaries = Path(executable).parent
    root = tmp_path_factory.mktemp("migration-postgres")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    subprocess.run([str(binaries / "initdb"), "-D", str(root / "db"), "-U", "postgres",
                    "-A", "trust", "--no-locale", "-E", "UTF8"], check=True, capture_output=True)
    subprocess.run([str(binaries / "pg_ctl"), "-D", str(root / "db"), "-l", str(root / "pg.log"),
                    "-o", f"-h 127.0.0.1 -p {port} -c unix_socket_directories=''", "-w", "start"],
                   check=True, capture_output=True)
    try:
        yield f"postgresql://postgres@127.0.0.1:{port}/postgres"
    finally:
        subprocess.run([str(binaries / "pg_ctl"), "-D", str(root / "db"), "-m", "fast", "-w", "stop"],
                       check=True, capture_output=True)


@contextmanager
def disposable_database(cluster):
    name = "migration_" + uuid4().hex
    with psycopg.connect(cluster, autocommit=True) as admin:
        for role in ("anon", "authenticated", "service_role"):
            if not admin.execute("SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)).fetchone():
                admin.execute(sql.SQL("CREATE ROLE {} NOLOGIN").format(sql.Identifier(role)))
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0").format(sql.Identifier(name)))
    try:
        yield make_conninfo(cluster, dbname=name)
    finally:
        with psycopg.connect(cluster, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(name)))


def bootstrap_platform(conn):
    conn.execute("""CREATE SCHEMA auth; CREATE TABLE auth.users(id uuid PRIMARY KEY);
        CREATE FUNCTION auth.uid() RETURNS uuid LANGUAGE sql STABLE AS
        $$ SELECT nullif(current_setting('request.jwt.claim.sub',true),'')::uuid $$;
        GRANT USAGE ON SCHEMA auth TO anon,authenticated;
        CREATE SCHEMA storage;
        CREATE TABLE storage.buckets(id text PRIMARY KEY,name text,public boolean,
                                    file_size_limit bigint,allowed_mime_types text[]);
        CREATE TABLE storage.objects(id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
            bucket_id text,name text,created_at timestamptz DEFAULT now());
        ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;""", prepare=False)


def install_backend_schema(conn):
    conn.execute(Path(__file__).with_name("backend_schema.sql").read_text(), prepare=False)


@pytest.fixture
def database(cluster):
    with disposable_database(cluster) as dsn, psycopg.connect(
        dsn, autocommit=True, prepare_threshold=None
    ) as conn:
        bootstrap_platform(conn)
        conn.execute("""CREATE TABLE public.instruments(id uuid PRIMARY KEY,market text,asset_type text);
            ALTER TABLE public.instruments ENABLE ROW LEVEL SECURITY;
            CREATE SCHEMA supabase_migrations;
            CREATE TABLE supabase_migrations.schema_migrations (
                version text PRIMARY KEY,statements text[],name text);""", prepare=False)
        install_backend_schema(conn)
        for m in migrate.load(SOURCE):
            if not m.baseline:
                continue
            conn.execute(f"INSERT INTO {migrate.HISTORY}(version,name,statements) VALUES (%s,%s,%s)",
                         (m.version, m.name, list(m.statements)))
        yield conn, dsn
