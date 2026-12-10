PRAGMA foreign_keys = ON;
CREATE TABLE IF NOT EXISTS teachers (id INTEGER PRIMARY KEY, full_name TEXT NOT NULL, email TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS groups (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, course INTEGER NOT NULL CHECK(course BETWEEN 1 AND 12));
CREATE TABLE IF NOT EXISTS subjects (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE);
CREATE TABLE IF NOT EXISTS teacher_subjects (
 subject_id INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
 teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE,
 PRIMARY KEY(subject_id, teacher_id)
);
CREATE TABLE IF NOT EXISTS classrooms (id INTEGER PRIMARY KEY, name TEXT NOT NULL UNIQUE, capacity INTEGER NOT NULL CHECK(capacity > 0));
CREATE TABLE IF NOT EXISTS users (id INTEGER PRIMARY KEY, email TEXT NOT NULL UNIQUE, password_hash TEXT NOT NULL, role TEXT NOT NULL CHECK(role IN ('admin','teacher','student')), teacher_id INTEGER REFERENCES teachers(id) ON DELETE RESTRICT, group_id INTEGER REFERENCES groups(id) ON DELETE RESTRICT);
CREATE TABLE IF NOT EXISTS sessions (token_hash TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), expires REAL NOT NULL, csrf TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS students (
 id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
 full_name TEXT NOT NULL,
 subgroup INTEGER NOT NULL DEFAULT 0 CHECK(subgroup BETWEEN 0 AND 2)
);
CREATE TABLE IF NOT EXISTS availability (id INTEGER PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id) ON DELETE CASCADE, day INTEGER NOT NULL CHECK(day BETWEEN 0 AND 4), start_time TEXT NOT NULL, end_time TEXT NOT NULL, UNIQUE(teacher_id,day,start_time,end_time), CHECK(start_time < end_time));
CREATE TABLE IF NOT EXISTS lessons (id INTEGER PRIMARY KEY, teacher_id INTEGER NOT NULL REFERENCES teachers(id), group_id INTEGER NOT NULL REFERENCES groups(id), subject_id INTEGER NOT NULL REFERENCES subjects(id), classroom_id INTEGER NOT NULL REFERENCES classrooms(id), day INTEGER NOT NULL CHECK(day BETWEEN 0 AND 4), start_time TEXT NOT NULL, end_time TEXT NOT NULL, CHECK(start_time < end_time));
CREATE INDEX IF NOT EXISTS lessons_day_time ON lessons(day,start_time,end_time);
CREATE TABLE IF NOT EXISTS activity (id INTEGER PRIMARY KEY, message TEXT NOT NULL, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP);
CREATE TABLE IF NOT EXISTS absences (
 id INTEGER PRIMARY KEY, lesson_id INTEGER NOT NULL REFERENCES lessons(id) ON DELETE RESTRICT,
 lesson_date TEXT NOT NULL, original_teacher_id INTEGER NOT NULL REFERENCES teachers(id),
 group_id INTEGER NOT NULL REFERENCES groups(id), snapshot TEXT NOT NULL,
 reason TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','resolved','cancelled')),
 replacement_teacher_id INTEGER REFERENCES teachers(id), replacement_subject_id INTEGER REFERENCES subjects(id),
 created_by INTEGER NOT NULL REFERENCES users(id), created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE UNIQUE INDEX IF NOT EXISTS active_absence ON absences(lesson_id,lesson_date) WHERE status != 'cancelled';
CREATE TABLE IF NOT EXISTS notifications (
 id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), absence_id INTEGER REFERENCES absences(id),
 message TEXT NOT NULL, is_read INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS notifications_user ON notifications(user_id,id);
