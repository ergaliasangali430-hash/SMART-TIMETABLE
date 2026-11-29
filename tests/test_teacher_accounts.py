import tempfile
import unittest
from pathlib import Path
from server import initialize, connect, save_teacher_account, check_password, Problem


class TeacherAccountsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / 'accounts.db'
        initialize(self.path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_creation_hash_and_session_revocation(self):
        with connect(self.path) as db:
            teacher = save_teacher_account(db, {'full_name':'Test Teacher','email':'teacher.test','password':'TestPassword123'})
            account = db.execute('SELECT * FROM users WHERE teacher_id=?', (teacher['id'],)).fetchone()
            self.assertEqual(account['role'], 'teacher')
            self.assertTrue(check_password('TestPassword123', account['password_hash']))
            self.assertNotIn('password', teacher)
            db.execute("INSERT INTO sessions VALUES ('test',?,9999999999,'csrf')", (account['id'],))
            save_teacher_account(db, {'full_name':'Renamed','email':'new.login','password':'NewPassword123'}, teacher['id'])
            changed = db.execute('SELECT * FROM users WHERE id=?', (account['id'],)).fetchone()
            self.assertEqual(changed['email'], 'new.login')
            self.assertTrue(check_password('NewPassword123', changed['password_hash']))
            self.assertFalse(check_password('TestPassword123', changed['password_hash']))
            self.assertEqual(db.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)

    def test_invalid_or_duplicate_login_does_not_create_teacher(self):
        with connect(self.path) as db:
            for login,password in [('admin@demo.kz','ValidPassword'),('bad login','ValidPassword'),('new.teacher','short'),('new.teacher',None)]:
                with self.assertRaises(Problem):
                    save_teacher_account(db, {'full_name':'Test','email':login,'password':password})
            self.assertEqual(db.execute('SELECT COUNT(*) FROM teachers').fetchone()[0], 0)

    def test_blank_password_on_edit_preserves_hash(self):
        with connect(self.path) as db:
            t = save_teacher_account(db, {'full_name':'Test','email':'teacher.one','password':'ValidPassword'})
            save_teacher_account(db, {'full_name':'Updated','email':'teacher.one','password':''}, t['id'])
            self.assertTrue(check_password('ValidPassword', db.execute('SELECT password_hash FROM users WHERE teacher_id=?',(t['id'],)).fetchone()[0]))
