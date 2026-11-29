import http.cookiejar
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPCookieProcessor

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from server import AppServer, initialize, connect, conflict, save_record, generate, Problem, check_password


class TimetableTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.template = Path(cls.tmp.name) / 'template.db'
        initialize(cls.template, demo=True)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def setUp(self):
        self.path = Path(self.tmp.name) / (self._testMethodName + '.db')
        self.path.write_bytes(self.template.read_bytes())
        self.db = connect(self.path)
        self.lesson = {'teacher_id':1, 'group_id':1, 'subject_id':1, 'classroom_id':1, 'day':0, 'start_time':'14:00', 'end_time':'14:45'}

    def tearDown(self):
        self.db.close()

    def test_demo_has_required_data_and_no_conflicts(self):
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM teachers').fetchone()[0], 12)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM groups').fetchone()[0], 6)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM classrooms').fetchone()[0], 8)
        for row in self.db.execute('SELECT * FROM lessons').fetchall():
            lesson = dict(row)
            self.assertIsNone(conflict(self.db, lesson, lesson['id']))

    def test_password_is_hashed(self):
        value = self.db.execute('SELECT password_hash FROM users LIMIT 1').fetchone()[0]
        self.assertNotEqual(value, 'Demo2026!')
        self.assertTrue(check_password('Demo2026!', value))
        self.assertFalse(check_password('wrong', value))

    def test_three_independent_conflicts_and_partial_overlap(self):
        save_record(self.db, 'lessons', self.lesson)
        for field, label in [('teacher_id','Мұғалімнің'),('group_id','Топтың'),('classroom_id','Аудиторияның')]:
            candidate = {**self.lesson, 'teacher_id':2, 'group_id':2, 'classroom_id':2, field:1, 'start_time':'14:30', 'end_time':'15:15'}
            with self.assertRaisesRegex(Problem, label):
                save_record(self.db, 'lessons', candidate)

    def test_adjacent_lessons_allowed_and_edit_excludes_self(self):
        row = save_record(self.db, 'lessons', self.lesson)
        save_record(self.db, 'lessons', self.lesson, row['id'])
        save_record(self.db, 'lessons', {**self.lesson, 'start_time':'14:45', 'end_time':'15:30'})

    def test_invalid_and_missing_values(self):
        for patch in [{'start_time':'25:00'}, {'end_time':'13:00'}, {'day':5}, {'day':1.2}, {'teacher_id':False}, {'teacher_id':9999}, {'subject_id':None}]:
            with self.assertRaises(Problem):
                save_record(self.db, 'lessons', {**self.lesson, **patch})
        with self.assertRaises(Problem):
            save_record(self.db, 'teachers', {'full_name':'  ', 'email':'invalid'})

    def test_teacher_availability_required(self):
        self.db.execute('DELETE FROM availability WHERE teacher_id=1 AND day=0')
        with self.assertRaisesRegex(Problem, 'қолжетімді емес'):
            save_record(self.db, 'lessons', self.lesson)

    def test_generator_is_preview_and_all_proposals_are_valid(self):
        count = self.db.execute('SELECT COUNT(*) FROM lessons').fetchone()[0]
        result = generate(self.db, {'requests':[{'teacher_id':1,'group_id':1,'subject_id':1,'count':8}]})
        self.assertEqual(len(result['lessons']), 8)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM lessons').fetchone()[0], count)
        for lesson in result['lessons']:
            save_record(self.db, 'lessons', lesson)

    def test_generator_reports_unplaced(self):
        self.db.execute('DELETE FROM availability WHERE teacher_id=1')
        result = generate(self.db, {'requests':[{'teacher_id':1,'group_id':1,'subject_id':1,'count':2}]})
        self.assertEqual(result['lessons'], [])
        self.assertEqual(len(result['unplaced']), 2)
        self.assertIn('қолжетімді', result['unplaced'][0]['reason'])

    def test_generator_limits_inputs(self):
        for body in [{'requests':[]}, {'requests':[{'teacher_id':1,'group_id':1,'subject_id':1,'count':999}]}]:
            with self.assertRaises(Problem):
                generate(self.db, body)


class ApiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.path = Path(cls.tmp.name) / 'api.db'
        initialize(cls.path, demo=True)
        cls.server = AppServer(('127.0.0.1', 0), cls.path)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:' + str(cls.server.server_address[1])

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.tmp.cleanup()

    def setUp(self):
        self.client = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf = ''
        self.server.login_attempts.clear()

    def call(self, path, method='GET', body=None, csrf=True):
        headers={'Content-Type':'application/json'}
        if csrf:
            headers['X-CSRF-Token'] = self.csrf
        req = Request(self.base+'/api'+path, method=method, data=json.dumps(body).encode() if body is not None else None, headers=headers)
        try:
            result = self.client.open(req)
        except HTTPError as error:
            result = error
        return result.status, json.loads(result.read())

    def login(self, role='admin'):
        status, data = self.call('/auth/login','POST',{'email':role+'@demo.kz','password':'Demo2026!'})
        self.assertEqual(status, 200)
        self.csrf = data['csrf']

    def test_anonymous_denied_and_wrong_password(self):
        self.assertEqual(self.call('/lessons')[0],401)
        self.assertEqual(self.call('/auth/login','POST',{'email':'admin@demo.kz','password':'wrong'})[0],401)

    def test_created_teacher_can_login_and_cannot_create_accounts(self):
        self.login()
        self.assertEqual(self.call('/teachers','POST',{'full_name':'Missing password','email':'missing.password'})[0],400)
        code, teacher = self.call('/teachers','POST',{'full_name':'Login test','email':'login.test','password':'NewTeacher123!'})
        self.assertEqual(code,201)
        self.assertNotIn('password_hash',teacher)
        self.assertEqual(self.call('/teachers','POST',{'full_name':'Duplicate','email':'LOGIN.TEST','password':'NewTeacher123!'})[0],409)
        self.call('/auth/logout','POST',{})
        code, session = self.call('/auth/login','POST',{'email':'LOGIN.TEST','password':'NewTeacher123!'})
        self.assertEqual(code,200)
        self.csrf=session['csrf']
        self.assertEqual(self.call('/auth/me')[1]['teacher_id'],teacher['id'])
        self.assertEqual(self.call('/lessons')[1],[])
        self.assertEqual(self.call('/teachers','POST',{'full_name':'Forbidden','email':'forbidden','password':'NewTeacher123!'})[0],403)

    def test_admin_crud_for_all_reference_tables(self):
        self.login()
        for table, record, changed in [('teachers',{'full_name':'Test teacher','email':'test@example.kz','password':'TestPass2026!'},{'full_name':'Updated teacher','email':'test@example.kz'}),('groups',{'name':'TEST-1','course':1},{'name':'TEST-2','course':2}),('subjects',{'name':'Test subject'},{'name':'Updated subject'}),('classrooms',{'name':'Test room','capacity':20},{'name':'Updated room','capacity':30})]:
            code, row = self.call('/'+table,'POST',record)
            self.assertEqual(code,201)
            rid = str(row['id'])
            self.assertEqual(self.call('/'+table+'/'+rid)[0],200)
            self.assertEqual(self.call('/'+table+'/'+rid,'PUT',changed)[0],200)
            self.assertEqual(self.call('/'+table+'/'+rid,'DELETE')[0],200)
            self.assertEqual(self.call('/'+table+'/'+rid)[0],404)

    def test_student_role_and_scope(self):
        self.login('student')
        code, lessons = self.call('/lessons')
        self.assertEqual(code,200)
        self.assertTrue(all(l['group_id']==1 for l in lessons))
        self.assertEqual(self.call('/subjects','POST',{'name':'Forbidden'})[0],403)
        self.assertEqual(self.call('/timetable/generate','POST',{'requests':[]})[0],403)
        self.assertEqual(self.call('/lessons?group_id=2')[1],[])

    def test_teacher_role_and_scope(self):
        self.login('teacher')
        self.assertTrue(all(l['teacher_id']==1 for l in self.call('/lessons')[1]))
        self.assertTrue(all(a['teacher_id']==1 for a in self.call('/availability')[1]))
        self.assertTrue(all('email' not in t for t in self.call('/teachers')[1]))
        self.assertEqual(self.call('/lessons/1','DELETE')[0],403)

    def test_csrf_and_logout(self):
        self.login()
        self.assertEqual(self.call('/subjects','POST',{'name':'No csrf'},csrf=False)[0],403)
        self.assertEqual(self.call('/auth/logout','POST',{})[0],200)
        self.assertEqual(self.call('/auth/me')[0],401)

    def test_lesson_crud_and_availability_crud(self):
        self.login()
        teacher=self.call('/teachers','POST',{'full_name':'Availability test','email':'availability@example.kz','password':'TestPass2026!'})[1]
        body={'teacher_id':teacher['id'],'day':0,'start_time':'15:00','end_time':'17:00'}
        code,available=self.call('/availability','POST',body)
        self.assertEqual(code,201)
        lesson={'teacher_id':teacher['id'],'group_id':2,'subject_id':1,'classroom_id':2,'day':0,'start_time':'16:00','end_time':'16:45'}
        code,row=self.call('/lessons','POST',lesson)
        self.assertEqual(code,201)
        self.assertEqual(self.call('/lessons/'+str(row['id']),'PUT',{**lesson,'start_time':'15:00','end_time':'15:45'})[0],200)
        self.assertEqual(self.call('/lessons/'+str(row['id']),'DELETE')[0],200)
        self.assertEqual(self.call('/availability/'+str(available['id']),'PUT',{**body,'start_time':'14:00'})[0],200)
        self.assertEqual(self.call('/availability/'+str(available['id']),'DELETE')[0],200)
        self.assertEqual(self.call('/teachers/'+str(teacher['id']),'DELETE')[0],200)

    def test_atomic_commit_rechecks_conflicts(self):
        self.login()
        lesson={'teacher_id':1,'group_id':1,'subject_id':1,'classroom_id':1,'day':0,'start_time':'16:00','end_time':'16:45'}
        before=len(self.call('/lessons')[1])
        self.assertEqual(self.call('/timetable/commit','POST',{'lessons':[lesson,lesson]})[0],409)
        self.assertEqual(len(self.call('/lessons')[1]),before)

    def test_availability_change_cannot_break_existing_lessons(self):
        self.login()
        self.assertEqual(self.call('/availability/1','DELETE')[0],409)
        self.assertEqual(self.call('/availability/1')[0],200)
        self.assertEqual(self.call('/availability/1','PUT',{'teacher_id':1,'day':0,'start_time':'16:00','end_time':'17:00'})[0],409)
        self.assertEqual(self.call('/availability/1')[1]['start_time'],'08:00')

    def test_duplicate_and_referenced_deletion(self):
        self.login()
        self.assertEqual(self.call('/groups','POST',{'name':'IT-101','course':1})[0],409)
        self.assertEqual(self.call('/teachers/1','DELETE')[0],409)

    def test_static_security_and_missing_file(self):
        result=self.client.open(self.base+'/')
        self.assertEqual(result.status,200)
        self.assertIn("frame-ancestors 'none'",result.headers['Content-Security-Policy'])
        self.assertIn(b'lang="kk"',result.read())
        with self.assertRaises(HTTPError) as err:
            self.client.open(self.base+'/server.py')
        self.assertEqual(err.exception.code,404)

    def test_login_rate_limit(self):
        for _ in range(10):
            self.assertEqual(self.call('/auth/login','POST',{'email':'none@demo.kz','password':'wrong'})[0],401)
        self.assertEqual(self.call('/auth/login','POST',{'email':'none@demo.kz','password':'wrong'})[0],429)

if __name__ == '__main__':
    unittest.main()
