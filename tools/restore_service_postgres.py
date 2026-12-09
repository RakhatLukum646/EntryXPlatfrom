"""Restore application schemas from a Supabase archive into an EMPTY PostgreSQL DB.
The original archive remains unchanged. Supabase platform schemas/extensions are
not recreated: public, auth, storage and their records are preserved.
Admin connection uses PGHOST/PGPORT/PGUSER/PGPASSWORD; never put passwords in argv.
"""
import argparse
import os
import subprocess
from pathlib import Path
import psycopg
from psycopg import sql

SCHEMAS=('public','auth','storage')
ROLES=('anon','authenticated','service_role','supabase_admin','supabase_auth_admin','supabase_storage_admin')
TABLES=('requests','profiles','complexes','apartments','request_history','media')

def restore(archive, database, pg_restore='pg_restore', runtime_password=None, work_dir=None):
    if not Path(archive).is_file(): raise ValueError('Archive not found')
    work=Path(work_dir) if work_dir else Path(archive).parent
    work.mkdir(parents=True,exist_ok=True)
    # Create a new database; refuse an existing one so no user data is overwritten.
    with psycopg.connect(dbname='postgres',autocommit=True) as admin:
        if admin.execute('SELECT 1 FROM pg_database WHERE datname=%s',[database]).fetchone():
            raise ValueError('Target database already exists; choose a NEW database name')
        for role in ROLES:
            if not admin.execute('SELECT 1 FROM pg_roles WHERE rolname=%s',[role]).fetchone():
                admin.execute(sql.SQL('CREATE ROLE {} NOLOGIN').format(sql.Identifier(role)))
        admin.execute(sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8'").format(sql.Identifier(database)))
    print('New target database created',flush=True)
    with psycopg.connect(dbname=database,autocommit=True) as target:
        for schema in SCHEMAS:
            target.execute(sql.SQL('CREATE SCHEMA IF NOT EXISTS {}').format(sql.Identifier(schema)))
        target.execute('CREATE SCHEMA IF NOT EXISTS extensions')
        target.execute('CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA extensions')
        target.execute('CREATE EXTENSION IF NOT EXISTS "uuid-ossp" WITH SCHEMA extensions')
    command=[str(pg_restore),'--no-password','--exit-on-error','--no-owner','--no-acl','--dbname',database]
    listing=subprocess.run([str(pg_restore),'--list',str(archive)],capture_output=True,text=True,encoding='utf-8',errors='replace',check=True)
    toc=work/(database+'-restore.list')
    # Realtime publication membership belongs to managed Supabase infrastructure.
    toc.write_text('\n'.join(line for line in listing.stdout.splitlines() if ' PUBLICATION ' not in line and ' SUBSCRIPTION ' not in line)+'\n',encoding='utf-8')
    command+=['--use-list',str(toc)]
    for schema in SCHEMAS:command+=['--schema',schema]
    # Keep pg_dump's original ordering: pre-data, records, then constraints/triggers.
    result=subprocess.run(command+[str(archive)],env={**os.environ,'PGOPTIONS':''},capture_output=True,text=True,encoding='utf-8',errors='replace')
    if result.returncode:
        # Native errors can include private rows. Store a private log, do not print them.
        log=work/(database+'-restore-private.log');log.write_text(result.stderr,encoding='utf-8')
        raise RuntimeError('Restore failed; partial target retained for inspection. Private log: '+str(log))
    with psycopg.connect(dbname=database,autocommit=True) as target:
        if runtime_password:
            exists=target.execute("SELECT 1 FROM pg_roles WHERE rolname='entryx_service'").fetchone()
            if not exists:
                target.execute(sql.SQL('CREATE ROLE entryx_service LOGIN PASSWORD {} NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS').format(sql.Literal(runtime_password)))
            # Do not change an existing account's password or privilege attributes.
            target.execute('GRANT USAGE ON SCHEMA public TO entryx_service')
            for table in TABLES:
                target.execute(sql.SQL('GRANT SELECT ON public.{} TO entryx_service').format(sql.Identifier(table)))
                writable=table in ('requests','apartments','media','request_history')
                if writable:
                    target.execute(sql.SQL('GRANT INSERT,UPDATE ON public.{} TO entryx_service').format(sql.Identifier(table)))
                target.execute(sql.SQL('CREATE POLICY entryx_service_access ON public.{} FOR {} TO entryx_service USING (true) {}').format(
                    sql.Identifier(table),sql.SQL('ALL' if writable else 'SELECT'),sql.SQL('WITH CHECK (true)' if writable else '')))
        counts={table:target.execute(sql.SQL('SELECT count(*) FROM public.{}').format(sql.Identifier(table))).fetchone()[0] for table in TABLES}
        counts['storage_objects']=target.execute('SELECT count(*) FROM storage.objects').fetchone()[0]
    print('Restore completed; row counts: '+str(counts),flush=True)
    return counts

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive');parser.add_argument('--database',required=True)
    parser.add_argument('--pg-restore',default='pg_restore')
    parser.add_argument('--work-dir',help='Private writable directory for restore list and errors')
    args=parser.parse_args()
    restore(args.archive,args.database,args.pg_restore,os.getenv('SERVICE_RUNTIME_PASSWORD'),args.work_dir)
