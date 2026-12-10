"""Copy both SQLite stores through the Backup API; run after stopping all workers."""
import argparse
from contextlib import closing
from datetime import datetime,timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
from urllib.parse import quote

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))


def backup_data(sources,destination):
    sources=[Path(source).resolve() for source in sources]
    if len(set(sources))!=len(sources) or len({source.name for source in sources})!=len(sources):
        raise ValueError('State source paths and filenames must be distinct')
    for source in sources:
        if not Path(str(source)+'.sqlite3').is_file():
            raise FileNotFoundError('Database missing: '+str(source)+'.sqlite3')
    names=[source.name+'.sqlite3' for source in sources]+[source.name for source in sources if source.is_file()]+['manifest.json']
    if len(set(names))!=len(names):
        raise ValueError('Backup filenames collide with another artifact or manifest.json')
    destination=Path(destination)
    destination.mkdir(parents=True,exist_ok=False,mode=0o700)
    files=[]
    for source in sources:
        database=Path(str(source)+'.sqlite3')
        target=destination/database.name
        with closing(sqlite3.connect('file:'+quote(str(database))+'?mode=ro',uri=True)) as src,closing(sqlite3.connect(target)) as dst:
            src.backup(dst)
            if dst.execute('PRAGMA quick_check').fetchone()[0]!='ok':
                raise RuntimeError('Invalid database backup: '+database.name)
        os.chmod(target,0o600)
        copied=[target]
        if source.is_file():
            seed=destination/source.name
            shutil.copyfile(source,seed);os.chmod(seed,0o600);copied.append(seed)
        for path in copied:
            with path.open('rb') as copied:
                digest=hashlib.file_digest(copied,'sha256').hexdigest()
            files.append({'file':path.name,'sha256':digest})
    manifest={'created_at':datetime.now(timezone.utc).isoformat(),'complete':True,
              'sources':[str(source) for source in sources],'files':files}
    target=destination/'manifest.json'
    target.write_text(json.dumps(manifest,ensure_ascii=False,indent=2)+'\n')
    os.chmod(target,0o600)
    return manifest


def main():
    from app.config import STORAGE_FILE,BACKUP_DIR
    from app.planner import FILE
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stopped',action='store_true',required=True,help='Confirm all service workers were stopped; required for a consistent pair of stores')
    parser.add_argument('--output',type=Path,default=BACKUP_DIR/('before-update-'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')))
    args=parser.parse_args()
    os.umask(0o077)
    backup_data([FILE,STORAGE_FILE],args.output)
    print(args.output.resolve())


if __name__=='__main__':main()
