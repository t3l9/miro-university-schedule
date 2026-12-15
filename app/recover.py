"""Read-only recovery from academic history into a NEW migration-source JSON.

Stop all workers before switching the service to the new source path. The damaged
DB is never modified; the destination must not already exist.
"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote


def recover(database, revision, output):
    database, output = Path(database).resolve(), Path(output).absolute()
    with closing(sqlite3.connect('file:'+quote(str(database))+'?mode=ro',uri=True)) as connection:
        if connection.execute('PRAGMA quick_check').fetchone()[0] != 'ok':
            raise ValueError('SQLite повреждена физически; используйте полную резервную копию БД.')
        version = connection.execute('PRAGMA user_version').fetchone()[0]
        if version not in (1,2,3,4):
            raise ValueError('Неподдерживаемая версия SQLite или история еще не создана.')
        row = connection.execute('SELECT document FROM academic_history WHERE revision=?',(revision,)).fetchone()
        if row is None:
            raise LookupError('Ревизия отсутствует в сохраненной истории.')
        state = json.loads(row[0])
    if state.get('revision') != revision:
        raise ValueError('Ревизия снимка не совпадает с ключом истории.')
    if 'settings' in state:
        from . import planner
        state['publication'] = None  # never resurrect an old job or publication pointer
        state=planner.migrate_state(state)
        planner.validate_state(state)
        planner.validate_restorable(state)
    else:
        from .weekly_state import validate,migrate
        state=migrate(state)
        validate(state)
    encoded = json.dumps(state,ensure_ascii=False,indent=2)
    with output.open('x',encoding='utf-8') as destination:
        destination.write(encoded+'\n')
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database',required=True)
    parser.add_argument('--revision',required=True,type=int)
    parser.add_argument('--output',required=True)
    args = parser.parse_args()
    try:
        print(recover(args.database,args.revision,args.output))
    except (ValueError,LookupError,OSError,sqlite3.Error) as exc:
        parser.exit(1,'Восстановление отменено: '+str(exc)+'\n')


if __name__ == '__main__':
    main()
