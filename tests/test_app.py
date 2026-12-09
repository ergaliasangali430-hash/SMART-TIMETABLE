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
        self.db.execute("UPDATE availability SET end_time='19:00'")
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

    def test_auto_generator_uses_assigned_free_teachers_and_rooms(self):
        self.db.execute('DELETE FROM lessons')
        self.db.execute("UPDATE availability SET end_time='19:00'")
        save_record(self.db,'subjects',{'name':'Auto subject','teacher_ids':[1,2]},1)
        # The first assigned teacher and first room are occupied at 08:30.
        save_record(self.db,'lessons',{'teacher_id':1,'group_id':2,'subject_id':2,'classroom_id':1,'day':0,'start_time':'08:30','end_time':'10:00'})
        result=generate(self.db,{'requests':[{'group_id':1,'subject_id':1,'count':6}]})
        self.assertEqual(result['unplaced'],[])
        self.assertEqual(len(result['lessons']),6)
        self.assertEqual(result['lessons'][0]['teacher_id'],2)
        self.assertNotEqual(result['lessons'][0]['classroom_id'],1)
        self.assertEqual(result['lessons'][0]['start_time'],'08:30')
        for lesson in result['lessons']:
            self.assertIn(lesson['teacher_id'],[1,2])
            self.assertTrue(lesson['auto_assigned'])
            save_record(self.db,'lessons',lesson)

    def test_auto_generator_requires_assignment_and_respects_availability(self):
        self.db.execute('DELETE FROM lessons')
        request={'group_id':1,'subject_id':1,'count':1}
        with self.assertRaisesRegex(Problem,'бекітілмеген'):
            generate(self.db,{'requests':[request]})
        save_record(self.db,'subjects',{'name':'Auto unavailable','teacher_ids':[1]},1)
        self.db.execute('DELETE FROM availability WHERE teacher_id=1')
        result=generate(self.db,{'requests':[request]})
        self.assertEqual(result['lessons'],[])
        self.assertEqual(len(result['unplaced']),1)

    def test_subject_assignment_validation_and_persistence(self):
        save_record(self.db,'subjects',{'name':'Mapped','teacher_ids':[1,1,2]},1)
        save_record(self.db,'subjects',{'name':'Renamed'},1)
        self.assertEqual([r[0] for r in self.db.execute('SELECT teacher_id FROM teacher_subjects WHERE subject_id=1 ORDER BY teacher_id')],[1,2])
        for value in [None,'1',[True],[99999]]:
            with self.assertRaises(Problem):
                save_record(self.db,'subjects',{'name':'Invalid','teacher_ids':value},1)
        self.assertEqual(self.db.execute('SELECT name FROM subjects WHERE id=1').fetchone()[0],'Renamed')
        save_record(self.db,'subjects',{'name':'Renamed','teacher_ids':[]},1)
        self.assertEqual(self.db.execute('SELECT COUNT(*) FROM teacher_subjects').fetchone()[0],0)

    def test_generator_limits_inputs(self):
        for body in [{'requests':[]}, {'requests':[{'teacher_id':1,'group_id':1,'subject_id':1,'count':999}]}]:
            with self.assertRaises(Problem):
                generate(self.db, body)

    def test_generator_fills_six_pairs_with_exact_bell_times(self):
        self.db.execute('DELETE FROM lessons')
        self.db.execute("UPDATE availability SET end_time='19:00'")
        result = generate(self.db, {'requests':[{'teacher_id':1,'group_id':1,'subject_id':1,'count':30}]})
        self.assertEqual(result['unplaced'], [])
        self.assertEqual([sum(l['day']==d for l in result['lessons']) for d in range(5)], [6]*5)
        for lesson in result['lessons']:
            start,end = [int(t[:2])*60+int(t[3:]) for t in (lesson['start_time'],lesson['end_time'])]
            self.assertEqual(end-start,60 if lesson['start_time']=='11:50' else 70 if lesson['start_time']=='16:50' else 90)
            save_record(self.db,'lessons',lesson)

    def test_generator_fills_first_day_then_next_and_counts_existing(self):
        self.db.execute('DELETE FROM lessons')
        self.db.execute("UPDATE availability SET end_time='19:00'")
        request={'teacher_id':1,'group_id':1,'subject_id':1,'count':7}
        result=generate(self.db,{'requests':[request]})
        self.assertEqual([l['day'] for l in result['lessons']], [0]*6+[1])
        for lesson in result['lessons'][:6]:
            save_record(self.db,'lessons',lesson)
        extra=generate(self.db,{'requests':[{**request,'count':1}]})
        self.assertEqual(extra['lessons'][0]['day'],1)

    def test_generator_respects_short_teacher_availability(self):
        self.db.execute('DELETE FROM lessons')
        self.db.execute('DELETE FROM availability WHERE teacher_id=1 AND day!=0')
        result=generate(self.db,{'requests':[{'teacher_id':1,'group_id':1,'subject_id':1,'count':6}]})
        self.assertEqual(len(result['lessons']),5)
        self.assertEqual(len(result['unplaced']),1)
        self.assertTrue(all(l['end_time']<='17:00' for l in result['lessons']))

    def test_generator_shifts_and_breaks(self):
        self.db.execute('DELETE FROM lessons')
        self.db.execute("UPDATE availability SET end_time='23:59'")
        request={'teacher_id':1,'group_id':1,'subject_id':1,'count':6}
        expected=[('08:30','10:00'),('10:05','11:35'),('11:50','12:50'),('13:30','15:00'),('15:05','16:35'),('16:50','18:00')]
        morning=[('08:30','10:00'),('10:05','11:35'),('11:50','13:00')]
        for shift,slots in [(0,expected),(1,morning),(2,expected[3:])]:
            result=generate(self.db,{'requests':[{**request,'shift':str(shift)}]})
            lessons=result['lessons']
            self.assertEqual(result['unplaced'],[])
            self.assertEqual(len(lessons),6)
            monday=[l for l in lessons if l['day']==0]
            self.assertEqual([(l['start_time'],l['end_time']) for l in monday],slots)
            self.assertTrue(all((l['start_time'],l['end_time']) in slots for l in lessons))
            self.assertEqual([l['day'] for l in lessons],[0]*6 if shift==0 else [0]*3+[1]*3)
        minutes=lambda t:int(t[:2])*60+int(t[3:])
        self.assertEqual([minutes(expected[i+1][0])-minutes(expected[i][1]) for i in range(5)],[5,15,40,5,15])
        for shift in [-1,3,True,'bad',None]:
            with self.assertRaises(Problem):
                generate(self.db,{'requests':[{**request,'shift':shift}]})

    def test_shift_two_respects_availability_and_shift_one_conflicts(self):
        self.db.execute('DELETE FROM lessons')
        self.db.execute("UPDATE availability SET end_time='23:59'")
        request={'teacher_id':1,'group_id':1,'subject_id':1,'classroom_id':1,'count':1}
        save_record(self.db,'lessons',{'teacher_id':2,'group_id':2,'subject_id':1,'classroom_id':1,'day':0,'start_time':'14:00','end_time':'15:30'})
        result=generate(self.db,{'requests':[{**request,'shift':2}]})
        self.assertEqual(result['lessons'][0]['start_time'],'16:50')
        self.db.execute("UPDATE availability SET end_time='17:00' WHERE teacher_id=1")
        self.db.execute('DELETE FROM availability WHERE teacher_id=1 AND day!=0')
        result=generate(self.db,{'requests':[{**request,'shift':2}]})
        self.assertEqual(result['lessons'],[])
        self.assertEqual(len(result['unplaced']),1)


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

    def test_auto_generation_subject_assignment_and_commit_recheck(self):
        self.login()
        teacher=self.call('/teachers','POST',{'full_name':'Auto teacher','email':'auto.teacher','password':'AutoTeacher123'})[1]
        group=self.call('/groups','POST',{'name':'AUTO-GROUP','course':1})[1]
        room=self.call('/classrooms','POST',{'name':'AUTO-ROOM','capacity':25})[1]
        self.assertEqual(self.call('/availability','POST',{'teacher_id':teacher['id'],'day':0,'start_time':'08:00','end_time':'19:00'})[0],201)
        code,subject=self.call('/subjects','POST',{'name':'Auto integration','teacher_ids':[teacher['id']]})
        self.assertEqual(code,201)
        self.assertEqual(self.call('/subjects/'+str(subject['id']))[1]['teacher_ids'],[teacher['id']])
        code,preview=self.call('/timetable/generate','POST',{'requests':[{'group_id':group['id'],'subject_id':subject['id'],'count':1}]})
        self.assertEqual(code,200)
        lesson=preview['lessons'][0]
        self.assertEqual(lesson['teacher_id'],teacher['id'])
        self.assertIn('classroom_id',lesson)
        self.assertEqual(self.call('/subjects/'+str(subject['id']),'PUT',{'name':'Auto integration','teacher_ids':[]})[0],200)
        self.assertEqual(self.call('/timetable/commit','POST',{'lessons':preview['lessons']})[0],409)
        self.assertEqual(self.call('/lessons?group_id='+str(group['id']))[1],[])
        self.call('/subjects/'+str(subject['id']),'PUT',{'name':'Auto integration','teacher_ids':[teacher['id']]})
        self.assertEqual(self.call('/timetable/commit','POST',{'lessons':preview['lessons']})[0],201)
        saved=self.call('/lessons?group_id='+str(group['id']))[1][0]
        self.assertEqual(saved['teacher_id'],teacher['id'])
        self.assertEqual(saved['classroom_id'],lesson['classroom_id'])

    def test_group_deletion_detaches_students_and_protects_lessons(self):
        self.login()
        group = self.call('/groups','POST',{'name':'DELETE-GROUP','course':1})[1]
        gid = group['id']
        with connect(self.path) as db:
            uid = db.execute("INSERT INTO users(email,password_hash,role,group_id) SELECT 'group-delete@test.kz',password_hash,'student',? FROM users WHERE role='admin' LIMIT 1", (gid,)).lastrowid
            db.execute("INSERT INTO sessions VALUES ('group-delete-session',?,9999999999,'test-csrf')", (uid,))
        lesson = self.call('/lessons','POST',{'teacher_id':1,'group_id':gid,'subject_id':1,'classroom_id':1,'day':0,'start_time':'16:00','end_time':'16:45'})[1]
        self.assertEqual(self.call('/groups/'+str(gid),'DELETE')[0],409)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT group_id FROM users WHERE id=?',(uid,)).fetchone()[0],gid)
            self.assertIsNotNone(db.execute("SELECT 1 FROM sessions WHERE token_hash='group-delete-session'").fetchone())
        self.assertEqual(self.call('/lessons/'+str(lesson['id']),'DELETE')[0],200)
        self.assertEqual(self.call('/groups/'+str(gid),'DELETE')[0],200)
        with connect(self.path) as db:
            self.assertIsNone(db.execute('SELECT group_id FROM users WHERE id=?',(uid,)).fetchone()[0])
            self.assertIsNone(db.execute("SELECT 1 FROM sessions WHERE token_hash='group-delete-session'").fetchone())
        self.call('/auth/logout','POST',{})
        code,session=self.call('/auth/login','POST',{'email':'group-delete@test.kz','password':'Demo2026!'})
        self.assertEqual(code,200)
        self.csrf=session['csrf']
        self.assertEqual(self.call('/lessons')[1],[])
        self.assertEqual(self.call('/groups/1','DELETE')[0],403)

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
