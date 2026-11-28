import http.cookiejar
import json
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from urllib.request import build_opener, HTTPCookieProcessor
from datetime import timedelta

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from server import AppServer, initialize, connect, today
import test_app


class SubstitutionTests(unittest.TestCase):
    call = test_app.ApiTests.call
    login = test_app.ApiTests.login

    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.path=Path(self.tmp.name)/'test.db'
        initialize(self.path, demo=True)
        self.server=AppServer(('127.0.0.1',0),self.path)
        self.thread=threading.Thread(target=self.server.serve_forever,daemon=True)
        self.thread.start()
        self.base='http://127.0.0.1:'+str(self.server.server_address[1])
        self.client=build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.csrf=''
        self.on_date=(today()+timedelta(days=(7-today().weekday())%7)).isoformat()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        self.tmp.cleanup()

    def report(self, lesson_id=1):
        code,result=self.call('/absences','POST',{'lesson_id':lesson_id,'lesson_date':self.on_date,'reason':'Private note'})
        self.assertEqual(code,201,result)
        return result

    def resolve(self, absence):
        code,candidates=self.call(f'/absences/{absence["id"]}/candidates')
        self.assertEqual(code,200,candidates)
        self.assertTrue(candidates)
        candidate=candidates[0]
        code,result=self.call(f'/absences/{absence["id"]}/resolve','POST',candidate)
        self.assertEqual(code,200,result)
        return candidate

    def test_teacher_report_admin_notification_and_no_duplicate(self):
        self.login('teacher')
        absence=self.report()
        self.assertEqual(absence['status'],'pending')
        self.assertEqual(self.call('/absences','POST',{'lesson_id':1,'lesson_date':self.on_date})[0],409)
        self.assertEqual(self.call('/absences','POST',{'lesson_id':2,'lesson_date':self.on_date})[0],403)
        self.login()
        notices=self.call('/notifications')[1]
        self.assertEqual(len(notices),1)
        self.assertIn('келе алмайды',notices[0]['message'])
        self.assertNotIn('Private note',notices[0]['message'])

    def test_date_only_replacement_and_all_recipients(self):
        self.login()
        absence=self.report()
        choice=self.resolve(absence)
        current=self.call('/lessons?week='+self.on_date)[1]
        changed=next(l for l in current if l['id']==1)
        self.assertEqual(changed['teacher_id'],choice['teacher_id'])
        self.assertEqual(changed['subject_id'],choice['subject_id'])
        self.assertEqual(changed['absence_status'],'resolved')
        next_week=(today()+timedelta(days=(7-today().weekday())%7+7)).isoformat()
        unchanged=next(l for l in self.call('/lessons?week='+next_week)[1] if l['id']==1)
        self.assertEqual(unchanged['teacher_id'],1)
        self.assertNotIn('absence_status',unchanged)
        with connect(self.path) as db:
            self.assertEqual(db.execute('SELECT teacher_id FROM lessons WHERE id=1').fetchone()[0],1)
            recipient_ids={r[0] for r in db.execute('SELECT DISTINCT user_id FROM notifications')}
            self.assertEqual(recipient_ids,{1,2,3})
        self.login('student')
        self.assertEqual(len(self.call('/notifications')[1]),1)
        self.assertNotIn('reason',self.call('/absences')[1][0])
        self.assertTrue(all(l['group_id']==1 for l in self.call('/lessons?week='+self.on_date)[1]))

    def test_candidate_rechecks_availability_and_other_absences(self):
        self.login()
        absence=self.report()
        candidate=self.call(f'/absences/{absence["id"]}/candidates')[1][0]
        self.assertNotEqual(candidate['teacher_id'],1)
        with connect(self.path) as db:
            db.execute('DELETE FROM availability WHERE teacher_id=? AND day=0',(candidate['teacher_id'],))
        self.assertEqual(self.call(f'/absences/{absence["id"]}/resolve','POST',candidate)[0],409)
        self.assertEqual(self.call('/absences')[1][0]['status'],'pending')
        self.assertEqual(len(self.call('/notifications')[1]),1)

    def test_busy_teacher_and_unrelated_subject_rejected(self):
        self.login()
        absence=self.report()
        for body in [{'teacher_id':2,'subject_id':2},{'teacher_id':1,'subject_id':1},{'teacher_id':12,'subject_id':8}]:
            self.assertEqual(self.call(f'/absences/{absence["id"]}/resolve','POST',body)[0],409)

    def test_roles_cannot_resolve_or_read_candidates(self):
        self.login('teacher')
        absence=self.report()
        self.assertEqual(self.call(f'/absences/{absence["id"]}/candidates')[0],403)
        self.assertEqual(self.call(f'/absences/{absence["id"]}/resolve','POST',{'teacher_id':8,'subject_id':1})[0],403)
        self.login('student')
        self.assertEqual(self.call('/absences','POST',{'lesson_id':1,'lesson_date':self.on_date})[0],403)
        self.assertEqual(self.call('/notifications')[1],[])
        self.assertEqual(self.call('/absences')[1],[])
        self.assertEqual(self.call(f'/absences/{absence["id"]}/cancel','POST',{})[0],403)

    def test_cancel_restores_original_and_notifies(self):
        self.login()
        absence=self.report()
        self.resolve(absence)
        self.assertEqual(self.call(f'/absences/{absence["id"]}/cancel','POST',{})[0],200)
        lesson=next(l for l in self.call('/lessons?week='+self.on_date)[1] if l['id']==1)
        self.assertEqual(lesson['teacher_id'],1)
        self.assertNotIn('absence_status',lesson)
        self.login('student')
        self.assertEqual(len(self.call('/notifications')[1]),2)

    def test_read_status_is_per_user_and_persistent(self):
        self.login()
        absence=self.report()
        self.resolve(absence)
        self.assertEqual(self.call('/notifications/read','POST',{})[0],200)
        self.assertTrue(all(n['is_read'] for n in self.call('/notifications')[1]))
        self.login('teacher')
        self.assertTrue(all(not n['is_read'] for n in self.call('/notifications')[1]))
        self.assertEqual(self.call('/notifications/read','POST',{},csrf=False)[0],403)
        initialize(self.path, demo=True)
        self.login()
        self.assertTrue(all(n['is_read'] for n in self.call('/notifications')[1]))

    def test_invalid_dates_and_future_edit_protection(self):
        self.login()
        for value in ['bad','2020-01-01','2099-01-01',(today()+timedelta(days=(7-today().weekday())%7+1)).isoformat()]:
            self.assertEqual(self.call('/absences','POST',{'lesson_id':1,'lesson_date':value})[0],400)
        self.report()
        lesson=self.call('/lessons/1?week='+self.on_date)[1]
        self.assertEqual(self.call('/lessons/1','PUT',lesson)[0],409)
        self.assertEqual(self.call('/lessons/1','DELETE')[0],409)

    def test_replacement_double_booking_guard(self):
        self.login()
        first=self.report(1)
        candidate=self.resolve(first)
        second=self.report(2)
        options=self.call(f'/absences/{second["id"]}/candidates')[1]
        self.assertTrue(all(c['teacher_id']!=candidate['teacher_id'] for c in options))
        self.assertEqual(self.call(f'/absences/{second["id"]}/resolve','POST',candidate)[0],409)

    def test_teacher_can_cancel_own_pending(self):
        self.login('teacher')
        absence=self.report()
        self.assertEqual(self.call(f'/absences/{absence["id"]}/cancel','POST',{})[0],200)
        self.assertEqual(self.call('/absences')[1][0]['status'],'cancelled')


if __name__=='__main__':
    unittest.main()
