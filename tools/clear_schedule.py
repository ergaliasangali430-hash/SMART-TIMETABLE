"""Explicit one-time schedule reset with a verified SQLite backup."""
import argparse
from datetime import datetime
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from server import connect

def clear_schedule(path):
    path = Path(path).resolve()
    if not path.is_file():
        raise ValueError('Database does not exist')
    backup_dir = path.parent / 'backups'
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / ('before-empty-schedule-'+datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.db')
    with connect(path) as source:
        with connect(backup) as target:
            source.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Backup verification failed')
        source.execute('BEGIN IMMEDIATE')
        source.execute('DELETE FROM notifications WHERE absence_id IS NOT NULL')
        source.execute('DELETE FROM absences')
        source.execute('DELETE FROM lessons')
        source.execute('DELETE FROM classrooms')
        source.execute('DELETE FROM activity')
        source.execute('INSERT INTO activity(message) VALUES (?)',('Кесте мен аудиториялар тазартылды. Деректерді өзіңіз енгізіңіз.',))
    return backup

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--db',default=str(ROOT/'data'/'timetable.db'))
    parser.add_argument('--clear',action='store_true',required=True)
    args=parser.parse_args()
    print(clear_schedule(args.db))
