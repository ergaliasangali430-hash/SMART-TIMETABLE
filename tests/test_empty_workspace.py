import tempfile
import unittest
from pathlib import Path

from server import initialize, connect
from tools.clear_schedule import clear_schedule


class EmptyWorkspaceTests(unittest.TestCase):
    def test_new_workspace_is_empty_and_restart_preserves_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'new.db'
            initialize(path)
            with connect(path) as db:
                self.assertEqual(db.execute('SELECT COUNT(*) FROM lessons').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM classrooms').fetchone()[0], 0)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM users').fetchone()[0], 2)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM teachers').fetchone()[0], 0)
                db.execute("INSERT INTO classrooms(name,capacity) VALUES ('101',25)")
            initialize(path)
            with connect(path) as db:
                self.assertEqual(db.execute('SELECT name FROM classrooms').fetchone()[0], '101')

    def test_explicit_reset_backs_up_and_keeps_reference_data(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'demo.db'
            initialize(path, demo=True)
            backup = clear_schedule(path)
            with connect(backup) as db:
                self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                self.assertEqual(db.execute('SELECT COUNT(*) FROM lessons').fetchone()[0], 120)
                self.assertEqual(db.execute('SELECT COUNT(*) FROM classrooms').fetchone()[0], 8)
            with connect(path) as db:
                for table in ('lessons','classrooms','absences','notifications'):
                    self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], 0)
                for table, count in [('users',3),('teachers',12),('groups',6),('subjects',8)]:
                    self.assertEqual(db.execute(f'SELECT COUNT(*) FROM {table}').fetchone()[0], count)

if __name__ == '__main__':
    unittest.main()
