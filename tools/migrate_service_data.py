"""Copy service-owned runtime data without modifying the existing bridge.
Dry-run by default. Stop service writes during the final --apply cutover.
"""
import argparse
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

DATABASES = ('service-tasks.db','service-business.db','service-source.db','service-commands.db','service-auth.db','service-core.db')
DIRECTORIES = ('service-media','service-contracts')

def migrate(source, target, apply=False, runtime_root=None):
    source, target = Path(source).resolve(), Path(target).resolve()
    if not source.is_dir(): raise ValueError('Source directory does not exist')
    if source==target or source in target.parents or target in source.parents:
        raise ValueError('Source and destination must be separate directories')
    items = [source/name for name in (*DATABASES,*DIRECTORIES) if (source/name).exists()]
    for item in items:
        if item.is_symlink(): raise ValueError('Symlinks are not allowed')
        if item.is_dir() and any(p.is_symlink() for p in item.rglob('*')): raise ValueError('Symlinks are not allowed')
        if (target/item.name).exists(): raise ValueError('Destination already contains '+item.name)
    for item in items:
        print(('COPY ' if apply else 'WOULD COPY ')+item.name)
    if not apply: return
    target.mkdir(parents=True,exist_ok=True)
    for item in items:
        dest=target/item.name
        if item.is_dir(): shutil.copytree(item,dest)
        else:
            # mode=ro and SQLite backup handle WAL consistently without mutating source.
            with closing(sqlite3.connect(item.as_uri()+'?mode=ro',uri=True)) as origin:
                with closing(sqlite3.connect(dest)) as copied:
                    origin.backup(copied)
    # Container paths must be rebased to the NEW worker mount, not the host path.
    contracts=target/'service-business.db'
    if contracts.exists():
        with closing(sqlite3.connect(contracts)) as db:
            tables={r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if 'service_contract_files' in tables:
                for identifier, old in db.execute('SELECT id,path FROM service_contract_files').fetchall():
                    old_path=Path(old)
                    if old_path.parent.name!='service-contracts' or not (target/'service-contracts'/old_path.name).is_file():
                        raise ValueError('Contract file missing or outside service-contracts: '+identifier)
                    new=str(Path(runtime_root or target)/'service-contracts'/old_path.name)
                    db.execute('UPDATE service_contract_files SET path=? WHERE id=?',[new,identifier])
                db.commit()

if __name__ == '__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--from',dest='source',required=True)
    parser.add_argument('--to',dest='target',required=True)
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--runtime-root',help='Worker mount path, e.g. /data for Docker')
    args=parser.parse_args()
    migrate(args.source,args.target,args.apply,args.runtime_root)
