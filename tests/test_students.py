import json
import unittest

import test_app
from server import (save_student_account, student_list, student_sort_key,
                    save_record, conflict, generate, Problem, initialize,
                    student_can_see, notify_absence, dated_conflict)


def add_student(db, name, login, group=1):
    return save_student_account(db, {'full_name':name,'email':login,
        'password':'Student2026!', 'group_id':group})


class StudentLogicTests(unittest.TestCase):
    setUpClass = classmethod(test_app.TimetableTests.setUpClass.__func__)
    tearDownClass = classmethod(test_app.TimetableTests.tearDownClass.__func__)
    setUp = test_app.TimetableTests.setUp
    tearDown = test_app.TimetableTests.tearDown

    def test_alphabet_halves_odd_even_rename_and_move(self):
        for i,name in enumerate(['Өмір Әлия','Әбіл Дана','Асан Ерлан','Омар Айгүл','Бек Айша']):
            add_student(self.db,name,'student'+str(i))
        result=student_list(self.db)
        self.assertEqual([s['full_name'] for s in result],['Асан Ерлан','Әбіл Дана','Бек Айша','Омар Айгүл','Өмір Әлия'])
        self.assertEqual([s['subgroup'] for s in result],[1,1,1,2,2])
        add_student(self.db,'Яков Иван','student6')
        self.assertEqual([s['subgroup'] for s in student_list(self.db)],[1,1,1,2,2,2])
        first=student_list(self.db)[0]
        save_student_account(self.db,{**first,'full_name':'Ясин Ерлан','password':'','group_id':2},first['id'])
        self.assertEqual([s['subgroup'] for s in student_list(self.db) if s['group_id']==1],[1,1,1,2,2])
        self.assertEqual([s['subgroup'] for s in student_list(self.db) if s['group_id']==2],[1])
        self.db.commit()
        initialize(self.path)
        self.assertEqual(len(student_list(self.db)),6)

    def test_kazakh_letters_and_duplicate_names_have_stable_order(self):
        names=['Ілия','Ырыс','Үміт','Ұлан','Уәли','Өмір','Омар','Ңұр','Нұр','Қанат','Камал','Ғалым','Гүл','Әсел','Асан']
        result=sorted([{'id':i,'full_name':name} for i,name in enumerate(names)],key=student_sort_key)
        self.assertEqual([s['full_name'] for s in result],list(reversed(names)))
        result=sorted([{'id':3,'full_name':'Әсел'},{'id':2,'full_name':'әсел'}],key=student_sort_key)
        self.assertEqual([s['id'] for s in result],[2,3])

    def test_parallel_subgroups_and_shared_conflicts(self):
        a={**self.lesson,'subgroup':1}
        save_record(self.db,'lessons',a)
        b={**a,'subgroup':2,'teacher_id':2,'classroom_id':2}
        self.assertIsNone(conflict(self.db,b))
        save_record(self.db,'lessons',b)
        for patch in [{'subgroup':0,'teacher_id':3,'classroom_id':3}, {'teacher_id':1}, {'classroom_id':1}]:
            self.assertIsNotNone(conflict(self.db,{**b,**patch}))
        with self.assertRaises(Problem):
            save_record(self.db,'lessons',{**a,'subgroup':3})

    def test_subgroup_absences_and_visibility_follow_rebalance(self):
        first=add_student(self.db,'Асан Айша','first.pupil')
        second=add_student(self.db,'Омар Гүл','second.pupil')
        lesson=save_record(self.db,'lessons',{**self.lesson,'subgroup':1})
        other={**self.lesson,'subgroup':2,'teacher_id':2,'classroom_id':2}
        self.assertIsNone(dated_conflict(self.db,other,'2026-12-14'))
        self.assertIsNotNone(dated_conflict(self.db,{**other,'subgroup':0},'2026-12-14'))
        admin=self.db.execute("SELECT id FROM users WHERE role='admin'").fetchone()[0]
        absence_id=self.db.execute('INSERT INTO absences(lesson_id,lesson_date,original_teacher_id,group_id,snapshot,created_by) VALUES (?,?,?,?,?,?)',(lesson['id'],'2026-12-14',1,1,json.dumps(lesson),admin)).lastrowid
        notify_absence(self.db,{'id':absence_id,'original_teacher_id':1,'group_id':1,'snapshot':json.dumps(lesson)},'Test message')
        recipients={r[0] for r in self.db.execute('SELECT user_id FROM notifications WHERE absence_id=?',(absence_id,))}
        self.assertIn(first['id'],recipients)
        self.assertNotIn(second['id'],recipients)
        user=dict(self.db.execute('SELECT * FROM users WHERE id=?',(second['id'],)).fetchone())
        self.assertFalse(student_can_see(self.db,user,lesson))
        add_student(self.db,'Яков Иван','last.pupil')
        self.assertTrue(student_can_see(self.db,user,lesson))

    def test_generator_limits_each_subgroup_and_preserves_common_lessons(self):
        self.db.execute('DELETE FROM lessons')
        for teacher in (1,2):
            self.db.execute('UPDATE availability SET end_time=? WHERE teacher_id=?',('18:00',teacher))
        result=generate(self.db,{'requests':[{'group_id':1,'subject_id':1,'teacher_id':1,'subgroup':1,'count':6},
            {'group_id':1,'subject_id':1,'teacher_id':2,'subgroup':2,'count':6}]})
        self.assertEqual(len(result['lessons']),12)
        self.assertTrue(all(l['day']==0 for l in result['lessons']))
        for lesson in result['lessons']:
            save_record(self.db,'lessons',lesson)
        extra=generate(self.db,{'requests':[{'group_id':1,'subject_id':1,'teacher_id':3,'count':1}]})
        self.assertEqual(extra['lessons'][0]['day'],1)


class StudentApiTests(unittest.TestCase):
    setUpClass = classmethod(test_app.ApiTests.setUpClass.__func__)
    tearDownClass = classmethod(test_app.ApiTests.tearDownClass.__func__)
    setUp = test_app.ApiTests.setUp
    tearDown = test_app.ApiTests.tearDown
    call = test_app.ApiTests.call
    login = test_app.ApiTests.login

    def test_registration_scope_and_delete_rebalance(self):
        self.login()
        entries=[]
        for i,name in enumerate(['Асан Айша','Әбіл Дана','Омар Ерлан','Өмір Гүл']):
            status,student=self.call('/students','POST',{'full_name':name,'email':'pupil'+str(i),'password':'Student2026!','group_id':1})
            self.assertEqual(status,201)
            self.assertNotIn('password_hash',student)
            entries.append(student)
        self.assertEqual([s['subgroup'] for s in self.call('/students')[1]],[1,1,2,2])
        base={'teacher_id':1,'classroom_id':1,'group_id':1,'subject_id':1,'day':0,'start_time':'16:00','end_time':'16:45'}
        self.assertEqual(self.call('/lessons','POST',{**base,'subgroup':1})[0],201)
        self.assertEqual(self.call('/lessons','POST',{**base,'subgroup':2,'teacher_id':2,'classroom_id':2})[0],201)
        status,session=self.call('/auth/login','POST',{'email':'pupil3','password':'Student2026!'})
        self.assertEqual(status,200)
        self.csrf=session['csrf']
        self.assertEqual(self.call('/auth/me')[1]['subgroup'],2)
        self.assertEqual(self.call('/students')[0],403)
        self.assertTrue(all(l['subgroup'] in (0,2) for l in self.call('/lessons')[1]))
        self.assertTrue(any(l['subgroup']==2 for l in self.call('/lessons')[1]))
        self.assertEqual(self.call('/students','POST',{})[0],403)
        self.login()
        self.assertEqual(self.call('/students/'+str(entries[0]['id']),'DELETE')[0],200)
        self.assertEqual([s['subgroup'] for s in self.call('/students')[1]],[1,1,2])
        self.assertEqual(self.call('/students','POST',{'full_name':'Bad','email':'pupil3','password':'Student2026!','group_id':1})[0],409)
        self.assertEqual(len(self.call('/students')[1]),3)


if __name__=='__main__':
    unittest.main()
