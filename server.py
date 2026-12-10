"""SMART TIMETABLE: dependency-free local Python application."""
import argparse
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

ROOT = Path(__file__).resolve().parent
FIELDS = {'teachers': ('full_name', 'email'), 'groups': ('name', 'course'), 'subjects': ('name',), 'classrooms': ('name', 'capacity'), 'availability': ('teacher_id', 'day', 'start_time', 'end_time'), 'lessons': ('teacher_id', 'group_id', 'subject_id', 'classroom_id', 'day', 'start_time', 'end_time')}
LABELS = {'teachers': 'Мұғалім', 'groups': 'Топ', 'subjects': 'Пән', 'classrooms': 'Аудитория', 'lessons': 'Сабақ', 'availability': 'Қолжетімді уақыт'}
SLOTS = [('08:30', '09:15'), ('09:25', '10:10'), ('10:20', '11:05'), ('11:20', '12:05'), ('12:15', '13:00'), ('14:00', '14:45'), ('14:55', '15:40')]
GENERATOR_SLOTS = [('08:30', '10:00'), ('10:05', '11:35'), ('11:50', '12:50'), ('13:30', '15:00'), ('15:05', '16:35'), ('16:50', '18:00')]
GENERATOR_SHIFT_SLOTS = {
    0: GENERATOR_SLOTS,
    1: [('08:30', '10:00'), ('10:05', '11:35'), ('11:50', '13:00')],
    2: GENERATOR_SLOTS[3:],
}
DAILY_PAIR_LIMIT = 6

def today():
    return datetime.now(timezone(timedelta(hours=5))).date()

def parse_date(value):
    try:
        if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError()
        return date.fromisoformat(value)
    except ValueError:
        raise Problem('Күнді ЖЖЖЖ-АА-КК пішімінде көрсетіңіз.')

def week_lessons(db, value=None):
    start = parse_date(value) if value else today()
    start -= timedelta(days=start.weekday())
    exceptions = {(a['lesson_id'], a['lesson_date']): a for a in rows(db, "SELECT * FROM absences WHERE lesson_date BETWEEN ? AND ? AND status!='cancelled'", (start.isoformat(), (start+timedelta(days=4)).isoformat()))}
    result = rows(db, 'SELECT * FROM lessons ORDER BY day,start_time')
    for lesson in result:
        lesson['lesson_date'] = (start+timedelta(days=lesson['day'])).isoformat()
        absence = exceptions.get((lesson['id'], lesson['lesson_date']))
        if absence:
            lesson['absence_id'] = absence['id']
            lesson['absence_status'] = absence['status']
            lesson['original_teacher_id'] = absence['original_teacher_id']
            if absence['status'] == 'resolved':
                lesson['teacher_id'] = absence['replacement_teacher_id']
                lesson['subject_id'] = absence['replacement_subject_id']
    return result

def dated_conflict(db, lesson, lesson_date, exclude=None):
    if not db.execute('SELECT id FROM availability WHERE teacher_id=? AND day=? AND start_time<=? AND end_time>=?', (lesson['teacher_id'], lesson['day'], lesson['start_time'], lesson['end_time'])).fetchone():
        return 'Мұғалім бұл уақытта қолжетімді емес.'
    for absence in rows(db, "SELECT * FROM absences WHERE lesson_date=? AND original_teacher_id=? AND status!='cancelled'", (lesson_date, lesson['teacher_id'])):
        original = json.loads(absence['snapshot'])
        if original['start_time'] < lesson['end_time'] and original['end_time'] > lesson['start_time']:
            return 'Мұғалім осы күні бұл уақытқа келе алмайтынын хабарлаған.'
    for other in week_lessons(db, lesson_date):
        if other['id']==exclude or other['lesson_date']!=lesson_date or other['start_time']>=lesson['end_time'] or other['end_time']<=lesson['start_time']:
            continue
        for field, label in [('teacher_id','Мұғалім'),('group_id','Топ'),('classroom_id','Аудитория')]:
            if (same_audience(lesson, other) if field=='group_id' else lesson[field]==other[field]):
                return f'{label} бұл уақытта бос емес.'
    return None

def absence_record(db, absence_id):
    record = db.execute('SELECT * FROM absences WHERE id=?', (absence_id,)).fetchone()
    if not record:
        raise Problem('Өтініш табылмады.', 404)
    return dict(record)

def notify_absence(db, absence, message, admins_only=False):
    recipients = rows(db, 'SELECT * FROM users WHERE role=\'admin\'' if admins_only else "SELECT * FROM users WHERE role='admin' OR teacher_id IN (?,?) OR group_id=?", () if admins_only else (absence['original_teacher_id'], absence.get('replacement_teacher_id'), absence['group_id']))
    for recipient in recipients:
        if recipient['role']=='student' and not student_can_see(db, recipient, json.loads(absence['snapshot'])):
            continue
        db.execute('INSERT INTO notifications(user_id,absence_id,message) VALUES (?,?,?)', (recipient['id'], absence['id'], message))

def absence_summary(db, absence):
    lesson = json.loads(absence['snapshot'])
    teacher = db.execute('SELECT full_name FROM teachers WHERE id=?', (absence['original_teacher_id'],)).fetchone()[0]
    group = db.execute('SELECT name FROM groups WHERE id=?', (absence['group_id'],)).fetchone()[0]
    return f'{absence["lesson_date"]} · {lesson["start_time"]}–{lesson["end_time"]} · {group} · {teacher}'

def report_absence(db, body, user):
    lesson_id = integer(body.get('lesson_id'), 'Сабақ')
    record = db.execute('SELECT * FROM lessons WHERE id=?', (lesson_id,)).fetchone()
    if not record:
        raise Problem('Сабақ табылмады.', 404)
    lesson = dict(record)
    if user['role']!='admin' and not (user['role']=='teacher' and user['teacher_id']==lesson['teacher_id']):
        raise Problem('Тек өз сабағыңызға өтініш бере аласыз.', 403)
    on_date = parse_date(body.get('lesson_date'))
    if on_date < today() or on_date > today()+timedelta(days=366) or on_date.weekday()!=lesson['day']:
        raise Problem('Бүгіннен бастап бір жыл ішіндегі, сабақтың апта күніне сәйкес күнді таңдаңыз.')
    reason = body.get('reason', '')
    if not isinstance(reason, str) or len(reason.strip()) > 500:
        raise Problem('Ескерту 500 таңбадан аспауы керек.')
    if db.execute("SELECT id FROM absences WHERE lesson_id=? AND lesson_date=? AND status!='cancelled'", (lesson_id, on_date.isoformat())).fetchone():
        raise Problem('Бұл сабаққа өтініш бұрын жіберілген.', 409)
    cursor = db.execute('INSERT INTO absences(lesson_id,lesson_date,original_teacher_id,group_id,snapshot,reason,created_by) VALUES (?,?,?,?,?,?,?)', (lesson_id,on_date.isoformat(),lesson['teacher_id'],lesson['group_id'],json.dumps(lesson),reason.strip(),user['id']))
    absence = absence_record(db, cursor.lastrowid)
    notify_absence(db, absence, absence_summary(db,absence)+' — мұғалім келе алмайды. Ауыстыру қажет.', admins_only=True)
    return absence

def replacement_options(db, absence):
    if absence['status']!='pending':
        raise Problem('Бұл өтініш өңделген.', 409)
    lesson = json.loads(absence['snapshot'])
    # Subjects are drawn from actual teaching assignments, not invented qualifications.
    pairs = rows(db, '''SELECT DISTINCT l.teacher_id,l.subject_id,t.full_name,s.name AS subject_name
        FROM lessons l JOIN teachers t ON t.id=l.teacher_id JOIN subjects s ON s.id=l.subject_id
        WHERE l.teacher_id!=? AND l.subject_id IN (SELECT subject_id FROM lessons WHERE group_id=?)
        ORDER BY t.full_name,s.name''', (absence['original_teacher_id'],absence['group_id']))
    return [p for p in pairs if not dated_conflict(db,{**lesson,'teacher_id':p['teacher_id'],'subject_id':p['subject_id']},absence['lesson_date'],lesson['id'])]

def resolve_absence(db, absence_id, body):
    absence = absence_record(db,absence_id)
    if parse_date(absence['lesson_date']) < today():
        raise Problem('Өткен күннің сабағын ауыстыруға болмайды.')
    teacher_id = integer(body.get('teacher_id'),'Мұғалім')
    subject_id = integer(body.get('subject_id'),'Пән')
    options = replacement_options(db,absence)
    if not any(p['teacher_id']==teacher_id and p['subject_id']==subject_id for p in options):
        raise Problem('Мұғалім/пән енді қолжетімді емес. Тізімді жаңартыңыз.',409)
    db.execute("UPDATE absences SET status='resolved',replacement_teacher_id=?,replacement_subject_id=? WHERE id=?", (teacher_id,subject_id,absence_id))
    absence = absence_record(db,absence_id)
    chosen = next(p for p in options if p['teacher_id']==teacher_id and p['subject_id']==subject_id)
    message = absence_summary(db,absence)+f' — сабақ ауыстырылды: {chosen["subject_name"]}, {chosen["full_name"]}. Тек осы күнге.'
    notify_absence(db,absence,message)
    db.execute('INSERT INTO activity(message) VALUES (?)',(message,))
    return absence

class Problem(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status

def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt.encode(), 260000).hex()
    return salt + '$' + digest

def check_password(password, stored):
    return hmac.compare_digest(password_hash(password, stored.split('$')[0]), stored)

class Connection(sqlite3.Connection):
    def __exit__(self, *args):
        try:
            return super().__exit__(*args)
        finally:
            self.close()

def connect(path):
    db = sqlite3.connect(path, timeout=15, factory=Connection)
    db.row_factory = sqlite3.Row
    db.execute('PRAGMA foreign_keys = ON')
    return db

def initialize(path, seed=True, demo=False):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with connect(path) as db:
        db.executescript((ROOT / 'schema.sql').read_text(encoding='utf-8'))
        if 'subgroup' not in {r['name'] for r in db.execute('PRAGMA table_info(lessons)')}:
            db.execute('ALTER TABLE lessons ADD COLUMN subgroup INTEGER NOT NULL DEFAULT 0 CHECK(subgroup BETWEEN 0 AND 2)')
        if not seed or db.execute('SELECT COUNT(*) FROM users').fetchone()[0]:
            return
        names = ['Айгүл Сәрсенова', 'Ерлан Мұратов', 'Дана Әбілова', 'Асқар Омаров', 'Мадина Қасымова', 'Нұрлан Әлиев', 'Салтанат Ермекова', 'Дәурен Жұмабаев', 'Әлия Төлегенова', 'Бауыржан Сейітов', 'Жанар Ахметова', 'Руслан Беков']
        for i, name in enumerate(names if demo else [], 1):
            db.execute('INSERT INTO teachers VALUES (?,?,?)', (i, name, f'teacher{i}@demo.kz'))
            for day in range(5):
                db.execute('INSERT INTO availability(teacher_id,day,start_time,end_time) VALUES (?,?,?,?)', (i, day, '08:00', '17:00'))
        for i, name in enumerate(['IT-101', 'IT-102', 'IT-201', 'IT-202', 'ДЗ-101', 'ЭК-201'], 1):
            db.execute('INSERT INTO groups VALUES (?,?,?)', (i, name, 2 if '2' in name[:4] else 1))
        for i, name in enumerate(['Математика', 'Информатика', 'Қазақ тілі', 'Ағылшын тілі', 'Физика', 'Қазақстан тарихы', 'Дене шынықтыру', 'Web бағдарламалау'], 1):
            db.execute('INSERT INTO subjects VALUES (?,?)', (i, name))
        pwd = password_hash(os.environ.get('DEMO_PASSWORD', 'Demo2026!'))
        db.execute('INSERT INTO users(email,password_hash,role) VALUES (?,?,?)', ('admin@demo.kz', pwd, 'admin'))
        if demo:
            db.execute('INSERT INTO users(email,password_hash,role,teacher_id) VALUES (?,?,?,?)', ('teacher@demo.kz', pwd, 'teacher', 1))
        db.execute('INSERT INTO users(email,password_hash,role,group_id) VALUES (?,?,?,?)', ('student@demo.kz', pwd, 'student', 1))
        if not demo:
            db.execute('INSERT INTO activity(message) VALUES (?)', ('Жұмыс кеңістігі дайын. Аудиториялар мен сабақтарды қосыңыз.',))
            return
        for i in range(1, 9):
            db.execute('INSERT INTO classrooms VALUES (?,?,?)', (i, f'{100+i} аудитория', 24 + i * 2))
        for day in range(5):
            for slot in range(4):
                for group in range(1, 7):
                    teacher = ((group + slot + day - 1) % 12) + 1
                    db.execute('INSERT INTO lessons(teacher_id,group_id,subject_id,classroom_id,day,start_time,end_time) VALUES (?,?,?,?,?,?,?)', (teacher, group, ((group + slot - 1) % 8) + 1, group, day, *SLOTS[slot]))
        db.execute('INSERT INTO activity(message) VALUES (?)', ('Демонстрациялық оқу аптасы дайындалды',))

def rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args)]


KAZAKH_ALPHABET = 'аәбвгғдеёжзийкқлмнңоөпрстуұүфхһцчшщъыіьэюя'

def student_sort_key(student):
    name = unicodedata.normalize('NFC', student['full_name']).casefold()
    ranks = {letter: i for i, letter in enumerate(KAZAKH_ALPHABET)}
    return (tuple((0, ranks[c]) if c in ranks else (1, ord(c)) for c in name), student['id'])

def student_list(db):
    return sorted(rows(db, "SELECT s.id,s.full_name,s.subgroup,u.email,u.group_id FROM students s JOIN users u ON u.id=s.id WHERE u.role='student'"), key=student_sort_key)

def rebalance_students(db, group_id):
    if group_id is None:
        return
    students = [s for s in student_list(db) if s['group_id'] == group_id]
    midpoint = (len(students) + 1) // 2
    for index, student in enumerate(students):
        db.execute('UPDATE students SET subgroup=? WHERE id=?', (1 if index < midpoint else 2, student['id']))

def save_student_account(db, body, record_id=None):
    data = validate('teachers', body)  # Same name/login rules as teacher accounts.
    group_id = integer(body.get('group_id'), 'Топ')
    if not db.execute('SELECT id FROM groups WHERE id=?', (group_id,)).fetchone():
        raise Problem('Топ табылмады.', 404)
    previous = next((s for s in student_list(db) if s['id']==record_id), None)
    if record_id is not None and previous is None:
        raise Problem('Студент табылмады.', 404)
    password = body.get('password', '')
    if not isinstance(password, str) or ((record_id is None or password) and (not 8 <= len(password) <= 128 or not password.strip())):
        raise Problem('Құпиясөз ұзындығы 8–128 таңба болуы керек.')
    if db.execute('SELECT id FROM users WHERE email=? AND id!=?', (data['email'], record_id or 0)).fetchone():
        raise Problem('Бұл логин қолданылып жатыр.', 409)
    if previous:
        db.execute('UPDATE users SET email=?,group_id=? WHERE id=?', (data['email'],group_id,record_id))
        if password:
            db.execute('UPDATE users SET password_hash=? WHERE id=?', (password_hash(password),record_id))
        db.execute('DELETE FROM sessions WHERE user_id=?', (record_id,))
        db.execute('UPDATE students SET full_name=? WHERE id=?', (data['full_name'],record_id))
        if previous['group_id'] != group_id:
            db.execute('DELETE FROM notifications WHERE user_id=?', (record_id,))
            rebalance_students(db, previous['group_id'])
    else:
        record_id = db.execute("INSERT INTO users(email,password_hash,role,group_id) VALUES (?,?,'student',?)", (data['email'],password_hash(password),group_id)).lastrowid
        db.execute('INSERT INTO students(id,full_name) VALUES (?,?)', (record_id,data['full_name']))
    rebalance_students(db, group_id)
    return next(s for s in student_list(db) if s['id']==record_id)

def same_audience(first, second):
    return first['group_id']==second['group_id'] and (not first.get('subgroup',0) or not second.get('subgroup',0) or first['subgroup']==second['subgroup'])

def student_can_see(db, user, lesson):
    profile = db.execute('SELECT subgroup FROM students WHERE id=?', (user['id'],)).fetchone()
    return lesson['group_id']==user['group_id'] and (not lesson.get('subgroup',0) or (profile and profile['subgroup']==lesson['subgroup']))

def integer(value, label, low=1, high=1000000):
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).isdigit():
        raise Problem(f'{label}: бүтін сан енгізіңіз.')
    value = int(value)
    if not low <= value <= high:
        raise Problem(f'{label}: мәні {low}–{high} аралығында болуы керек.')
    return value

def validate(table, body):
    if not isinstance(body, dict):
        raise Problem('JSON нысаны қажет.')
    data = {}
    for key in FIELDS[table]:
        value = body.get(key)
        if key in ('course', 'capacity', 'day') or key.endswith('_id'):
            data[key] = integer(value, key, 0 if key == 'day' else 1, 4 if key == 'day' else 12 if key == 'course' else 1000000)
        else:
            if not isinstance(value, str) or not value.strip() or len(value.strip()) > 160:
                raise Problem(f'{key}: міндетті өрісті толтырыңыз (ең көбі 160 таңба).')
            data[key] = value.strip()
    if 'email' in data:
        data['email'] = data['email'].lower()
        if table == 'teachers':
            if not re.fullmatch(r'[a-z0-9][a-z0-9_.@+\-]{2,79}', data['email']):
                raise Problem('Логин: 3–80 таңба, латын әріптері, сандар, нүкте, @, +, - немесе _.')
        elif not re.fullmatch(r'[^\s@]+@[^\s@]+\.[^\s@]+', data['email']):
            raise Problem('Электрондық пошта пішімі қате.')
    if 'start_time' in data:
        if any(not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', data[k]) for k in ('start_time', 'end_time')):
            raise Problem('Уақытты СС:ММ пішімінде енгізіңіз.')
        if data['start_time'] >= data['end_time']:
            raise Problem('Аяқталу уақыты басталуынан кейін болуы керек.')
    if table == 'lessons':
        data['subgroup'] = integer(body.get('subgroup', 0), 'Топша', 0, 2)
    return data

def verify_refs(db, lesson):
    for field, table in [('teacher_id', 'teachers'), ('group_id', 'groups'), ('subject_id', 'subjects'), ('classroom_id', 'classrooms')]:
        if not db.execute(f'SELECT id FROM {table} WHERE id=?', (lesson[field],)).fetchone():
            raise Problem(f'{LABELS[table]} табылмады.')

def conflict(db, lesson, exclude=None, extra=()):
    verify_refs(db, lesson)
    available = db.execute('SELECT id FROM availability WHERE teacher_id=? AND day=? AND start_time<=? AND end_time>=?', (lesson['teacher_id'], lesson['day'], lesson['start_time'], lesson['end_time'])).fetchone()
    if not available:
        return 'Мұғалім бұл уақытта қолжетімді емес. Қолжетімді уақытын белгілеңіз.'
    existing = rows(db, 'SELECT * FROM lessons WHERE day=? AND start_time<? AND end_time>?', (lesson['day'], lesson['end_time'], lesson['start_time'])) + list(extra)
    for other in existing:
        if exclude is not None and other.get('id') == exclude:
            continue
        if other['day'] != lesson['day'] or other['start_time'] >= lesson['end_time'] or other['end_time'] <= lesson['start_time']:
            continue
        for field, label in [('teacher_id', 'Мұғалімнің'), ('group_id', 'Топтың'), ('classroom_id', 'Аудиторияның')]:
            if (same_audience(other, lesson) if field == 'group_id' else other[field] == lesson[field]):
                return f'{label} осы уақытта басқа сабағы бар ({other["start_time"]}–{other["end_time"]}).'
    return None

def save_teacher_account(db, body, record_id=None):
    """Save a teacher and their login in the caller's single transaction."""
    if not isinstance(body, dict):
        raise Problem('JSON нысаны қажет.')
    password = body.get('password', '')
    account = db.execute("SELECT id FROM users WHERE teacher_id=? AND role='teacher'", (record_id,)).fetchone() if record_id else None
    if not account or password:
        if not isinstance(password, str) or not 8 <= len(password) <= 128 or not password.strip():
            raise Problem('Құпиясөз ұзындығы 8–128 таңба болуы керек.')
    data = validate('teachers', body)
    duplicate = db.execute('SELECT id FROM users WHERE email=?', (data['email'],)).fetchone()
    if duplicate and (not account or duplicate['id'] != account['id']):
        raise Problem('Бұл логин қолданылып жатыр.', 409)
    teacher = save_record(db, 'teachers', data, record_id)
    if account:
        db.execute('UPDATE users SET email=? WHERE id=?', (data['email'], account['id']))
        if password:
            db.execute('UPDATE users SET password_hash=? WHERE id=?', (password_hash(password), account['id']))
        # A changed login or password invalidates existing teacher sessions.
        db.execute('DELETE FROM sessions WHERE user_id=?', (account['id'],))
    else:
        db.execute("INSERT INTO users(email,password_hash,role,teacher_id) VALUES (?,?,'teacher',?)", (data['email'], password_hash(password), teacher['id']))
    return teacher


def save_record(db, table, body, record_id=None):
    data = validate(table, body)
    assigned = None
    if table == 'subjects' and 'teacher_ids' in body:
        if not isinstance(body['teacher_ids'], list) or len(body['teacher_ids']) > 1000:
            raise Problem('Мұғалімдер тізімі қате.')
        assigned = sorted({integer(value, 'Мұғалім') for value in body['teacher_ids']})
        for teacher_id in assigned:
            if not db.execute('SELECT id FROM teachers WHERE id=?', (teacher_id,)).fetchone():
                raise Problem('Таңдалған мұғалім табылмады.', 404)
    if record_id is not None and not db.execute(f'SELECT id FROM {table} WHERE id=?', (record_id,)).fetchone():
        raise Problem('Жазба табылмады.', 404)
    if table == 'lessons':
        if record_id is not None and db.execute("SELECT id FROM absences WHERE lesson_id=? AND lesson_date>=? AND status!='cancelled'", (record_id,today().isoformat())).fetchone():
            raise Problem('Алдымен осы сабаққа берілген алдағы күндердің ауыстыру өтініштерін қайтарыңыз.',409)
        message = conflict(db, data, record_id)
        if message:
            raise Problem(message, 409)
        for item in rows(db, "SELECT DISTINCT lesson_date FROM absences WHERE lesson_date>=? AND status!='cancelled'", (today().isoformat(),)):
            if parse_date(item['lesson_date']).weekday()==data['day']:
                message = dated_conflict(db,data,item['lesson_date'],record_id)
                if message:
                    raise Problem(item['lesson_date']+': '+message,409)
    if table == 'availability' and record_id is not None:
        db.execute('DELETE FROM availability WHERE id=?', (record_id,))
    fields = ','.join(data)
    if record_id is None or table == 'availability':
        if record_id is not None:
            data['id'] = record_id
            fields = ','.join(data)
        cursor = db.execute(f'INSERT INTO {table}({fields}) VALUES ({",".join("?" for _ in data)})', tuple(data.values()))
        record_id = cursor.lastrowid
    else:
        db.execute(f'UPDATE {table} SET {",".join(k+"=?" for k in data)} WHERE id=?', (*data.values(), record_id))
    if table == 'availability':
        verify_availability(db)
    if assigned is not None:
        db.execute('DELETE FROM teacher_subjects WHERE subject_id=?', (record_id,))
        db.executemany('INSERT INTO teacher_subjects(subject_id,teacher_id) VALUES (?,?)', [(record_id, tid) for tid in assigned])
    db.execute('INSERT INTO activity(message) VALUES (?)', (f'{LABELS[table]} сақталды',))
    return dict(db.execute(f'SELECT * FROM {table} WHERE id=?', (record_id,)).fetchone())

def verify_availability(db):
    for lesson in rows(db, 'SELECT * FROM lessons'):
        if not db.execute('SELECT id FROM availability WHERE teacher_id=? AND day=? AND start_time<=? AND end_time>=?', (lesson['teacher_id'], lesson['day'], lesson['start_time'], lesson['end_time'])).fetchone():
            raise Problem('Бұл өзгеріс бар сабақтың қолжетімді уақытын алып тастайды. Алдымен сабақты ауыстырыңыз.', 409)
    for absence in rows(db, "SELECT * FROM absences WHERE status='resolved' AND lesson_date>=?", (today().isoformat(),)):
        lesson = json.loads(absence['snapshot'])
        if not db.execute('SELECT id FROM availability WHERE teacher_id=? AND day=? AND start_time<=? AND end_time>=?', (absence['replacement_teacher_id'],lesson['day'],lesson['start_time'],lesson['end_time'])).fetchone():
            raise Problem('Бұл уақытқа бір күндік ауыстыру бекітілген. Алдымен ауыстыруды қайтарыңыз.',409)

def generate(db, body):
    requests = body.get('requests') if isinstance(body, dict) else None
    if not isinstance(requests, list) or not 1 <= len(requests) <= 100:
        raise Problem('1–100 оқу жүктемесі қажет.')
    pending = []
    for request in requests:
        if not isinstance(request, dict):
            raise Problem('Оқу жүктемесі қате.')
        base = {k: integer(request.get(k), k) for k in ('group_id', 'subject_id')}
        base['subgroup'] = integer(request.get('subgroup',0), 'Топша', 0, 2)
        # Older API clients may specify a teacher; the UI uses subject assignments.
        auto_assign = not request.get('teacher_id')
        teacher_ids = [r['teacher_id'] for r in rows(db, 'SELECT teacher_id FROM teacher_subjects WHERE subject_id=? ORDER BY teacher_id', (base['subject_id'],))] if auto_assign else [integer(request['teacher_id'], 'teacher_id')]
        if not teacher_ids:
            subject = db.execute('SELECT name FROM subjects WHERE id=?', (base['subject_id'],)).fetchone()
            if not subject:
                raise Problem('Пән табылмады.', 404)
            raise Problem(f'«{subject["name"]}» пәніне мұғалім бекітілмеген. «Пәндер» бөлімінде мұғалімді таңдаңыз.')
        room_id = integer(request['classroom_id'], 'classroom_id') if request.get('classroom_id') else None
        count = integer(request.get('count'), 'Пара саны', 1, 30)
        shift = integer(request.get('shift', 0), 'Ауысым', 0, 2)
        rooms = [room_id] if room_id else [r['id'] for r in rows(db, 'SELECT id FROM classrooms')]
        if not rooms:
            raise Problem('Кемінде бір аудитория қосыңыз.')
        for teacher_id in teacher_ids:
            verify_refs(db, {**base, 'teacher_id': teacher_id, 'classroom_id': rooms[0]})
        availability_count = sum(db.execute('SELECT COUNT(*) FROM availability WHERE teacher_id=?', (tid,)).fetchone()[0] for tid in teacher_ids)
        pending.extend([(availability_count, base, rooms, shift, teacher_ids, auto_assign)] * count)
    if len(pending) > 350:
        raise Problem('Бір генерацияда ең көбі 350 сабақ жоспарланады.')
    pending.sort(key=lambda x: x[0])
    proposed, unplaced = [], []
    for _, base, rooms, shift, teacher_ids, auto_assign in pending:
        found = None
        reason = 'Бос уақыт табылмады.'
        # Fill each weekday up to six pairs, including the group's existing lessons.
        for day in range(5):
            daily = rows(db, 'SELECT * FROM lessons WHERE group_id=? AND day=?', (base['group_id'], day)) + [p for p in proposed if p['day']==day and p['group_id']==base['group_id']]
            day_count = max(sum(same_audience(p, {**base,'subgroup':subgroup}) for p in daily) for subgroup in ([base['subgroup']] if base['subgroup'] else [1,2]))
            if day_count >= DAILY_PAIR_LIMIT:
                reason = 'Топтың күндік 6 пара шегінде бос орын жоқ.'
                continue
            for start, end in GENERATOR_SHIFT_SLOTS[shift]:
                ordered_teachers = sorted(teacher_ids, key=lambda tid: (db.execute('SELECT COUNT(*) FROM lessons WHERE teacher_id=?', (tid,)).fetchone()[0] + sum(p['teacher_id']==tid for p in proposed), tid))
                for teacher_id in ordered_teachers:
                    for room in rooms:
                        candidate = {**base, 'teacher_id': teacher_id, 'classroom_id': room, 'day': day, 'start_time': start, 'end_time': end}
                        reason = conflict(db, candidate, extra=proposed)
                        if not reason:
                            found = {**candidate, 'auto_assigned': True} if auto_assign else candidate
                            break
                    if found:
                        break
                if found:
                    break
            if found:
                break
        if found:
            proposed.append(found)
        else:
            unplaced.append({**base, 'reason': reason or 'Бос уақыт табылмады.'})
    return {'lessons': proposed, 'unplaced': unplaced}

class AppServer(ThreadingHTTPServer):
    def __init__(self, address, db_path):
        self.db_path = str(db_path)
        self.login_attempts = {}
        self.attempt_lock = threading.Lock()
        super().__init__(address, Handler)

class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def reply(self, value, status=200, headers=None, mime='application/json; charset=utf-8'):
        payload = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', mime)
        self.send_header('Content-Length', str(len(payload)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'self'; script-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(payload)

    def body(self):
        try:
            length = int(self.headers.get('Content-Length', 0))
            if not 0 < length <= 200000:
                raise Problem('Сұраныс өлшемі қате.', 413)
            value = json.loads(self.rfile.read(length))
            if not isinstance(value, dict):
                raise ValueError()
            return value
        except (ValueError, UnicodeDecodeError):
            raise Problem('JSON деректері қате.')

    def user(self, db):
        cookie = SimpleCookie()
        try:
            cookie.load(self.headers.get('Cookie', ''))
            token = cookie['session'].value if 'session' in cookie else ''
        except Exception:
            token = ''
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        user = db.execute('SELECT users.*,sessions.csrf FROM sessions JOIN users ON users.id=sessions.user_id WHERE token_hash=? AND expires>?', (token_hash, time.time())).fetchone()
        if not user:
            raise Problem('Алдымен жүйеге кіріңіз.', 401)
        if self.command != 'GET' and not hmac.compare_digest(self.headers.get('X-CSRF-Token', ''), user['csrf']):
            raise Problem('Сессияны жаңартып, қайта көріңіз.', 403)
        self.token_hash = token_hash
        return dict(user)

    def handle_request(self):
        try:
            parsed = urlparse(self.path)
            path = parsed.path
            if self.command == 'GET' and not path.startswith('/api/'):
                files = {'/': ('index.html', 'text/html'), '/app.js': ('app.js', 'text/javascript'), '/styles.css': ('styles.css', 'text/css')}
                if path not in files:
                    raise Problem('Бет табылмады.', 404)
                filename, mime = files[path]
                return self.reply((ROOT / 'static' / filename).read_bytes(), mime=mime+'; charset=utf-8')
            with connect(self.server.db_path) as db:
                if self.command != 'GET':
                    db.execute('BEGIN IMMEDIATE')
                if path == '/api/auth/login' and self.command == 'POST':
                    body = self.body()
                    email, password = body.get('email'), body.get('password')
                    if not isinstance(email, str) or not isinstance(password, str) or len(password) > 256:
                        raise Problem('Пошта мен құпиясөзді енгізіңіз.')
                    ip = self.client_address[0]
                    now = time.time()
                    with self.server.attempt_lock:
                        attempts = [t for t in self.server.login_attempts.get(ip, []) if t > now - 60]
                        self.server.login_attempts[ip] = attempts
                        if len(attempts) >= 10:
                            raise Problem('Кіру әрекеті тым көп. Бір минут күтіңіз.', 429)
                        attempts.append(now)
                    user = db.execute('SELECT * FROM users WHERE email=?', (email.strip().lower(),)).fetchone()
                    if not user or not check_password(password, user['password_hash']):
                        raise Problem('Электрондық пошта немесе құпиясөз қате.', 401)
                    token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(24)
                    db.execute('DELETE FROM sessions WHERE expires<?', (now,))
                    db.execute('INSERT INTO sessions VALUES (?,?,?,?)', (hashlib.sha256(token.encode()).hexdigest(), user['id'], now+28800, csrf))
                    db.commit()
                    return self.reply({'role': user['role'], 'csrf': csrf}, headers={'Set-Cookie': f'session={token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=28800'})
                user = self.user(db)
                if path == '/api/auth/me' and self.command == 'GET':
                    profile = db.execute('SELECT full_name,subgroup FROM students WHERE id=?', (user['id'],)).fetchone()
                    return self.reply({**{k: user[k] for k in ('email', 'role', 'teacher_id', 'group_id', 'csrf')}, **(dict(profile) if profile else {})})
                if path == '/api/auth/logout' and self.command == 'POST':
                    db.execute('DELETE FROM sessions WHERE token_hash=?', (self.token_hash,))
                    db.commit()
                    return self.reply({'ok': True}, headers={'Set-Cookie': 'session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0'})
                if path == '/api/notifications' and self.command=='GET':
                    result = rows(db,'SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 200',(user['id'],))
                    if user['role']=='student':
                        result = [n for n in result if student_can_see(db,user,json.loads(absence_record(db,n['absence_id'])['snapshot']))]
                    return self.reply(result)
                if path == '/api/notifications/read' and self.command=='POST':
                    db.execute('UPDATE notifications SET is_read=1 WHERE user_id=?',(user['id'],))
                    db.commit()
                    return self.reply({'ok':True})
                if path == '/api/absences' and self.command=='POST':
                    result = report_absence(db,self.body(),user)
                    db.commit()
                    return self.reply(result,201)
                if path == '/api/absences' and self.command=='GET':
                    result = rows(db,'SELECT * FROM absences ORDER BY lesson_date DESC,id DESC')
                    if user['role']=='teacher':
                        result = [a for a in result if user['teacher_id'] in (a['original_teacher_id'],a['replacement_teacher_id'])]
                    elif user['role']=='student':
                        result = [a for a in result if student_can_see(db,user,json.loads(a['snapshot'])) and a['status']!='pending']
                    if user['role']!='admin':
                        result = [{k:v for k,v in a.items() if k not in ('reason','created_by')} for a in result]
                    return self.reply(result)
                absence_route = re.fullmatch(r'/api/absences/(\d+)/(candidates|resolve|cancel)',path)
                if absence_route:
                    absence_id, action = int(absence_route[1]),absence_route[2]
                    absence = absence_record(db,absence_id)
                    if user['role']!='admin':
                        if not (action=='cancel' and user['role']=='teacher' and user['teacher_id']==absence['original_teacher_id'] and absence['status']=='pending'):
                            raise Problem('Бұл әрекет тек әкімшіге қолжетімді.',403)
                    if action=='candidates' and self.command=='GET':
                        return self.reply(replacement_options(db,absence))
                    if action=='resolve' and self.command=='POST':
                        result = resolve_absence(db,absence_id,self.body())
                        db.commit()
                        return self.reply(result)
                    if action=='cancel' and self.command=='POST':
                        if absence['status']=='cancelled' or parse_date(absence['lesson_date'])<today():
                            raise Problem('Өтініш қайтарылған немесе күні өтіп кеткен.',409)
                        # Restoring a resolved lesson must not double-book the original teacher.
                        db.execute("UPDATE absences SET status='cancelled' WHERE id=?",(absence_id,))
                        lesson = json.loads(absence['snapshot'])
                        message = dated_conflict(db,lesson,absence['lesson_date'],lesson['id'])
                        if message:
                            raise Problem(message,409)
                        notify_absence(db,absence,absence_summary(db,absence)+' — өтініш қайтарылды, бастапқы сабақ сақталады.',admins_only=absence['status']=='pending')
                        db.commit()
                        return self.reply({'ok':True})
                    raise Problem('HTTP әдісі қолдау таппайды.',405)
                if self.command != 'GET' and user['role'] != 'admin':
                    raise Problem('Бұл әрекет тек әкімшіге қолжетімді.', 403)
                student_route = re.fullmatch(r'/api/students(?:/(\d+))?', path)
                if student_route:
                    if user['role'] != 'admin':
                        raise Problem('Бұл әрекет тек әкімшіге қолжетімді.', 403)
                    record_id = int(student_route[1]) if student_route[1] else None
                    if self.command == 'GET':
                        return self.reply(student_list(db))
                    if (self.command == 'POST' and record_id is None) or (self.command == 'PUT' and record_id is not None):
                        result = save_student_account(db, self.body(), record_id)
                        db.commit()
                        return self.reply(result, 201 if self.command=='POST' else 200)
                    if self.command == 'DELETE' and record_id is not None:
                        student = next((s for s in student_list(db) if s['id']==record_id), None)
                        if not student:
                            raise Problem('Студент табылмады.',404)
                        db.execute('DELETE FROM sessions WHERE user_id=?',(record_id,))
                        db.execute('DELETE FROM notifications WHERE user_id=?',(record_id,))
                        db.execute('DELETE FROM users WHERE id=?',(record_id,))
                        rebalance_students(db,student['group_id'])
                        db.commit()
                        return self.reply({'ok':True})
                    raise Problem('HTTP әдісі қолдау таппайды.',405)
                if path == '/api/timetable/generate' and self.command == 'POST':
                    return self.reply(generate(db, self.body()))
                if path == '/api/timetable/commit' and self.command == 'POST':
                    lessons = self.body().get('lessons')
                    if not isinstance(lessons, list) or not 1 <= len(lessons) <= 350:
                        raise Problem('Бекітілетін сабақтар тізімі қате.')
                    for lesson in lessons:
                        if isinstance(lesson, dict) and lesson.get('auto_assigned') and not db.execute('SELECT 1 FROM teacher_subjects WHERE teacher_id=? AND subject_id=?', (lesson.get('teacher_id'),lesson.get('subject_id'))).fetchone():
                            raise Problem('Пәнге бекітілген мұғалім өзгерген. Кестені қайта генерациялаңыз.', 409)
                    saved = [save_record(db, 'lessons', lesson) for lesson in lessons]
                    db.commit()
                    return self.reply({'saved': len(saved)}, 201)
                if path == '/api/analytics' and self.command == 'GET':
                    lessons = self.visible_lessons(db, user)
                    teachers = rows(db, 'SELECT id,full_name FROM teachers')
                    rooms = rows(db, 'SELECT id,name FROM classrooms')
                    def minutes(lesson):
                        h1,m1 = map(int, lesson['start_time'].split(':'))
                        h2,m2 = map(int, lesson['end_time'].split(':'))
                        return h2*60+m2-h1*60-m1
                    return self.reply({'lesson_count': len(lessons), 'teacher_count': len(teachers), 'group_count': db.execute('SELECT COUNT(*) FROM groups').fetchone()[0], 'room_count': len(rooms), 'teacher_load': [{**t, 'count': sum(l['teacher_id']==t['id'] for l in lessons), 'minutes': sum(minutes(l) for l in lessons if l['teacher_id']==t['id'])} for t in teachers if user['role']!='teacher' or t['id']==user['teacher_id']], 'room_usage': [{**r, 'count': sum(l['classroom_id']==r['id'] for l in lessons)} for r in rooms], 'activity': rows(db, 'SELECT * FROM activity ORDER BY id DESC LIMIT 8') if user['role']=='admin' else []})
                parts = path.strip('/').split('/')
                if len(parts) not in (2, 3) or parts[0] != 'api' or parts[1] not in FIELDS:
                    raise Problem('Маршрут табылмады.', 404)
                table = parts[1]
                record_id = integer(parts[2], 'id') if len(parts)==3 else None
                if self.command == 'GET':
                    result = self.visible_lessons(db, user) if table=='lessons' else rows(db, f'SELECT * FROM {table}')
                    if table == 'subjects':
                        for subject in result:
                            subject['teacher_ids'] = [r['teacher_id'] for r in rows(db, 'SELECT teacher_id FROM teacher_subjects WHERE subject_id=? ORDER BY teacher_id', (subject['id'],))]
                    if table == 'teachers' and user['role'] != 'admin':
                        result = [{k:v for k,v in r.items() if k!='email'} for r in result]
                    if table == 'availability' and user['role'] != 'admin':
                        result = [r for r in result if user['role']=='teacher' and r['teacher_id']==user['teacher_id']]
                    query = parse_qs(parsed.query)
                    for key in ('teacher_id', 'group_id', 'classroom_id', 'day'):
                        if table=='lessons' and key in query:
                            result = [r for r in result if str(r[key])==query[key][0]]
                    if record_id is not None:
                        result = next((r for r in result if r['id']==record_id), None)
                        if result is None:
                            raise Problem('Жазба табылмады.', 404)
                    return self.reply(result)
                if self.command in ('POST', 'PUT'):
                    if (self.command=='POST' and record_id is not None) or (self.command=='PUT' and record_id is None):
                        raise Problem('Маршрут әдісі қате.', 405)
                    result = save_teacher_account(db, self.body(), record_id) if table == 'teachers' else save_record(db, table, self.body(), record_id)
                    db.commit()
                    return self.reply(result, 201 if self.command=='POST' else 200)
                if self.command == 'DELETE' and record_id is not None:
                    if table == 'groups':
                        if db.execute('SELECT id FROM lessons WHERE group_id=?', (record_id,)).fetchone() or db.execute('SELECT id FROM absences WHERE group_id=?', (record_id,)).fetchone():
                            raise Problem('Топқа сабақтар немесе ауыстырулар байланыстырылған. Алдымен оларды басқа топқа ауыстырыңыз немесе жойыңыз.', 409)
                        # Keep student accounts, but detach their deleted group and end old sessions.
                        db.execute('DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE group_id=?)', (record_id,))
                        db.execute('UPDATE students SET subgroup=0 WHERE id IN (SELECT id FROM users WHERE group_id=?)', (record_id,))
                        db.execute('UPDATE users SET group_id=NULL WHERE group_id=?', (record_id,))
                    if table == 'teachers':
                        db.execute('DELETE FROM sessions WHERE user_id IN (SELECT id FROM users WHERE teacher_id=?)', (record_id,))
                        db.execute('DELETE FROM notifications WHERE user_id IN (SELECT id FROM users WHERE teacher_id=?)', (record_id,))
                        db.execute('DELETE FROM users WHERE teacher_id=?', (record_id,))
                    count = db.execute(f'DELETE FROM {table} WHERE id=?', (record_id,)).rowcount
                    if not count:
                        raise Problem('Жазба табылмады.', 404)
                    if table == 'availability':
                        verify_availability(db)
                    db.execute('INSERT INTO activity(message) VALUES (?)', (f'{LABELS[table]} жойылды',))
                    db.commit()
                    return self.reply({'ok': True})
                raise Problem('HTTP әдісі қолдау таппайды.', 405)
        except Problem as error:
            self.reply({'error': str(error)}, error.status)
        except sqlite3.IntegrityError as error:
            message = 'Бұл жазба сабақта немесе пайдаланушыда қолданылып тұр / байланысқан жазба табылмады.' if 'FOREIGN KEY' in str(error) else 'Мән қайталанады немесе деректер шектеуге сәйкес емес.'
            self.reply({'error': message}, 409)
        except Exception:
            import traceback
            traceback.print_exc()
            self.reply({'error': 'Сервер қатесі. Қайта көріңіз.'}, 500)

    def visible_lessons(self, db, user):
        query = parse_qs(urlparse(self.path).query)
        result = week_lessons(db,query.get('week',[None])[0])
        if user['role']=='teacher':
            return [l for l in result if l['teacher_id']==user['teacher_id']]
        if user['role']=='student':
            return [l for l in result if student_can_see(db,user,l)]
        return result

    do_GET = do_POST = do_PUT = do_DELETE = handle_request

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8000)
    parser.add_argument('--db', default=str(ROOT / 'data' / 'timetable.db'))
    parser.add_argument('--demo-data', action='store_true', help='Populate a NEW database with demo rooms and lessons for testing')
    args = parser.parse_args()
    initialize(args.db, demo=args.demo_data)
    server = AppServer(('127.0.0.1', args.port), args.db)
    print(f'SMART TIMETABLE: http://127.0.0.1:{args.port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        server.server_close()
