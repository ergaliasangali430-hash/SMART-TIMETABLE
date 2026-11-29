"""Remove original demo teachers, with backup; refuse if lessons reference them."""
from datetime import datetime
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from server import connect

def remove_demo_teachers(path):
    path = Path(path).resolve()
    backup_dir = path.parent / 'backups'
    backup_dir.mkdir(exist_ok=True)
    backup = backup_dir / ('before-remove-demo-teachers-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.db')
    with connect(path) as db:
        with connect(backup) as target:
            db.backup(target)
            if target.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise RuntimeError('Backup verification failed')
        db.execute('BEGIN IMMEDIATE')
        ids = [r[0] for r in db.execute('SELECT id FROM teachers WHERE email IN ('+','.join('?' for _ in range(12))+')', tuple(f'teacher{i}@demo.kz' for i in range(1,13)))]
        for teacher_id in ids:
            if db.execute('SELECT id FROM lessons WHERE teacher_id=?', (teacher_id,)).fetchone() or db.execute('SELECT id FROM absences WHERE original_teacher_id=? OR replacement_teacher_id=?', (teacher_id,teacher_id)).fetchone():
                raise RuntimeError('A demo teacher has lessons or substitutions; reassign them before removal.')
        for teacher_id in ids:
            db.execute('DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE teacher_id=?)', (teacher_id,))
            db.execute('DELETE FROM notifications WHERE user_id IN (SELECT id FROM users WHERE teacher_id=?)', (teacher_id,))
            db.execute('DELETE FROM users WHERE teacher_id=?', (teacher_id,))
            db.execute('DELETE FROM teachers WHERE id=?', (teacher_id,))
        db.execute('INSERT INTO activity(message) VALUES (?)', ('Демо мұғалімдер жойылды. Мұғалімдерді әкімші қосады.',))
    return backup, len(ids)

if __name__ == '__main__':
    backup, count = remove_demo_teachers(ROOT / 'data' / 'timetable.db')
    print(f'Removed {count} demo teachers. Backup: {backup}')
