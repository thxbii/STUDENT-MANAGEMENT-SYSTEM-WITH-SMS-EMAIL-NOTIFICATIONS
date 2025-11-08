"""
Student Management System (single-file, end-to-end)
- GUI: Tkinter
- DB: SQLite (via sqlite3)
- Email: SendGrid, Mailgun, or SMTP (choose via config)
- SMS: Twilio, Africa's Talking, or Vonage (choose via config)

Note:
- This is a comprehensive starter in one file. It’s structured to be clear and extendable.
- Install optional libs if you use certain providers:
    pip install requests twilio vonage africastalking
- Replace placeholder API keys in CONFIG.
- Run: python sms_app.py
"""

import os
import sys
import json
import sqlite3
import threading
import queue
import datetime
import smtplib
import ssl
from email.mime.text import MIMEText
from tkinter import (
    Tk, Toplevel, Menu, Frame, Label, Entry, Button, StringVar, IntVar, ttk, messagebox,
    filedialog, Text, END
)

# Optional provider SDK imports (guarded)
try:
    from twilio.rest import Client as TwilioClient
except Exception:
    TwilioClient = None

try:
    from vonage import Client as VonageClient, Sms as VonageSms
except Exception:
    VonageClient = None
    VonageSms = None

try:
    import africastalking
except Exception:
    africastalking = None

try:
    import requests
except Exception:
    requests = None


# CONFIG
CONFIG = {
    "DB_PATH": os.path.join(os.path.dirname(__file__), "sms_app.db"),

    # Email provider: "sendgrid" | "mailgun" | "smtp"
    "EMAIL_PROVIDER": "smtp",
    "EMAIL_FROM": "noreply@school.za",
    # SMTP
    "SMTP_HOST": "smtp.gmail.com",
    "SMTP_PORT": 465,
    "SMTP_USER": os.getenv("SMTP_USER", "your_gmail_user"),
    "SMTP_PASS": os.getenv("SMTP_PASS", "your_gmail_app_password"),
    # SendGrid
    "SENDGRID_API_KEY": os.getenv("SENDGRID_API_KEY", ""),
    # Mailgun
    "MAILGUN_DOMAIN": os.getenv("MAILGUN_DOMAIN", ""),
    "MAILGUN_API_KEY": os.getenv("MAILGUN_API_KEY", ""),

    # SMS provider: "twilio" | "africastalking" | "vonage"
    "SMS_PROVIDER": "africastalking",
    # Twilio
    "TWILIO_SID": os.getenv("TWILIO_SID", ""),
    "TWILIO_TOKEN": os.getenv("TWILIO_TOKEN", ""),
    "TWILIO_FROM": os.getenv("TWILIO_FROM", ""),
    # Africa's Talking
    "AT_USERNAME": os.getenv("AT_USERNAME", ""),
    "AT_API_KEY": os.getenv("AT_API_KEY", ""),
    "AT_SENDER_ID": os.getenv("AT_SENDER_ID", ""),
    # Vonage
    "VONAGE_KEY": os.getenv("VONAGE_KEY", ""),
    "VONAGE_SECRET": os.getenv("VONAGE_SECRET", ""),

    # App
    "SCHOOL_NAME": "Example Academy",
    "PHOTO_DIR": os.path.join(os.path.dirname(__file__), "photos"),
}

os.makedirs(CONFIG["PHOTO_DIR"], exist_ok=True)


# DB LAYER
class Database:
    def __init__(self, db_path):
        self.db_path = db_path
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self):
        cur = self.conn.cursor()
        cur.executescript("""
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS student (
            student_id INTEGER PRIMARY KEY AUTOINCREMENT,
            external_id TEXT UNIQUE,
            first_name TEXT NOT NULL,
            last_name TEXT NOT NULL,
            email TEXT UNIQUE,
            phone TEXT,
            dob TEXT,
            gender TEXT,
            address TEXT,
            photo_path TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS guardian (
            guardian_id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            name TEXT NOT NULL,
            email TEXT,
            phone TEXT,
            relationship TEXT,
            FOREIGN KEY(student_id) REFERENCES student(student_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS course (
            course_id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT UNIQUE NOT NULL,
            title TEXT NOT NULL,
            description TEXT,
            credits INTEGER NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS enrollment (
            enrollment_id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            course_id INTEGER NOT NULL,
            status TEXT NOT NULL DEFAULT 'enrolled',
            enrolled_at TEXT NOT NULL,
            UNIQUE(student_id, course_id),
            FOREIGN KEY(student_id) REFERENCES student(student_id) ON DELETE CASCADE,
            FOREIGN KEY(course_id) REFERENCES course(course_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS grade (
            grade_id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            course_id INTEGER NOT NULL,
            term TEXT NOT NULL,
            assessment TEXT NOT NULL,
            score REAL NOT NULL,
            letter TEXT,
            gpa_points REAL,
            recorded_at TEXT NOT NULL,
            UNIQUE(student_id, course_id, term, assessment),
            FOREIGN KEY(student_id) REFERENCES student(student_id) ON DELETE CASCADE,
            FOREIGN KEY(course_id) REFERENCES course(course_id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS notification (
            notification_id INTEGER PRIMARY KEY AUTOINCREMENT,
            type TEXT NOT NULL,               -- email|sms
            template_key TEXT NOT NULL,       -- welcome_email|grade_update|exam_reminder|transcript
            subject TEXT,
            to_email TEXT,
            to_phone TEXT,
            payload TEXT NOT NULL,            -- JSON string
            status TEXT NOT NULL DEFAULT 'queued', -- queued|sent|failed
            error_message TEXT,
            created_at TEXT NOT NULL,
            sent_at TEXT
        );
        """)
        self.conn.commit()

    def execute(self, sql, params=()):
        cur = self.conn.cursor()
        cur.execute(sql, params)
        self.conn.commit()
        return cur

    def query(self, sql, params=()):
        cur = self.conn.cursor()
        cur.execute(sql, params)
        rows = cur.fetchall()
        return rows

    def close(self):
        self.conn.close()


# SERVICES
GRADE_RUBRIC = [
    (90, "A", 4.0),
    (85, "A-", 3.7),
    (80, "B+", 3.3),
    (75, "B", 3.0),
    (70, "B-", 2.7),
    (65, "C+", 2.3),
    (60, "C", 2.0),
    (55, "C-", 1.7),
    (50, "D", 1.0),
    (0, "F", 0.0),
]

def score_to_letter_points(score):
    for threshold, letter, points in GRADE_RUBRIC:
        if score >= threshold:
            return letter, points
    return "F", 0.0

def calculate_gpa(db: Database, student_id: int):
    rows = db.query("""
    SELECT g.gpa_points AS gp, c.credits AS cr
    FROM grade g
    JOIN course c ON c.course_id = g.course_id
    WHERE g.student_id = ?
    """, (student_id,))
    total_qp = 0.0
    total_cr = 0
    for r in rows:
        gp = r["gp"] or 0.0
        cr = r["cr"] or 0
        total_qp += gp * cr
        total_cr += cr
    return round(total_qp / total_cr, 2) if total_cr > 0 else 0.0

def now_str():
    return datetime.datetime.now().isoformat(timespec="seconds")


# EMAIL SENDER
def send_email(provider, to_email, subject, html_content):
    if provider == "smtp":
        msg = MIMEText(html_content, "html")
        msg["Subject"] = subject
        msg["From"] = CONFIG["EMAIL_FROM"]
        msg["To"] = to_email
        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(CONFIG["SMTP_HOST"], CONFIG["SMTP_PORT"], context=ctx) as server:
            server.login(CONFIG["SMTP_USER"], CONFIG["SMTP_PASS"])
            server.sendmail(msg["From"], [to_email], msg.as_string())
        return {"ok": True}
    elif provider == "sendgrid":
        if not requests or not CONFIG["SENDGRID_API_KEY"]:
            raise RuntimeError("SendGrid not available or API key missing")
        url = "https://api.sendgrid.com/v3/mail/send"
        payload = {
            "personalizations": [{"to": [{"email": to_email}]}],
            "from": {"email": CONFIG["EMAIL_FROM"]},
            "subject": subject,
            "content": [{"type": "text/html", "value": html_content}],
        }
        headers = {"Authorization": f"Bearer {CONFIG['SENDGRID_API_KEY']}", "Content-Type": "application/json"}
        r = requests.post(url, headers=headers, json=payload, timeout=15)
        r.raise_for_status()
        return {"ok": True}
    elif provider == "mailgun":
        if not requests or not CONFIG["MAILGUN_API_KEY"] or not CONFIG["MAILGUN_DOMAIN"]:
            raise RuntimeError("Mailgun not available or creds missing")
        url = f"https://api.mailgun.net/v3/{CONFIG['MAILGUN_DOMAIN']}/messages"
        data = {
            "from": CONFIG["EMAIL_FROM"],
            "to": [to_email],
            "subject": subject,
            "html": html_content,
        }
        r = requests.post(url, auth=("api", CONFIG["MAILGUN_API_KEY"]), data=data, timeout=15)
        r.raise_for_status()
        return {"ok": True}
    else:
        raise ValueError("Unsupported email provider")


# SMS SENDER
def send_sms(provider, to_phone, text):
    if provider == "twilio":
        if not TwilioClient or not CONFIG["TWILIO_SID"] or not CONFIG["TWILIO_TOKEN"] or not CONFIG["TWILIO_FROM"]:
            raise RuntimeError("Twilio not available or creds missing")
        client = TwilioClient(CONFIG["TWILIO_SID"], CONFIG["TWILIO_TOKEN"])
        msg = client.messages.create(body=text, from_=CONFIG["TWILIO_FROM"], to=to_phone)
        return {"ok": True, "sid": getattr(msg, "sid", None)}
    elif provider == "africastalking":
        if not africastalking or not CONFIG["AT_USERNAME"] or not CONFIG["AT_API_KEY"]:
            raise RuntimeError("Africa's Talking not available or creds missing")
        africastalking.initialize(CONFIG["AT_USERNAME"], CONFIG["AT_API_KEY"])
        sms = africastalking.SMS
        resp = sms.send(text, [to_phone], sender_id=CONFIG["AT_SENDER_ID"] or None)
        return {"ok": True, "response": resp}
    elif provider == "vonage":
        if not VonageClient or not VonageSms or not CONFIG["VONAGE_KEY"] or not CONFIG["VONAGE_SECRET"]:
            raise RuntimeError("Vonage not available or creds missing")
        client = VonageClient(key=CONFIG["VONAGE_KEY"], secret=CONFIG["VONAGE_SECRET"])
        sms = VonageSms(client)
        resp = sms.send_message({"from": CONFIG["SCHOOL_NAME"][:11], "to": to_phone, "text": text})
        return {"ok": True, "response": resp}
    else:
        raise ValueError("Unsupported SMS provider")


# NOTIFICATION QUEUE WORKER
class NotificationWorker(threading.Thread):
    def __init__(self, db: Database, status_queue: queue.Queue):
        super().__init__(daemon=True)
        self.db = db
        self.status_queue = status_queue
        self.running = True

    def stop(self):
        self.running = False

    def run(self):
        while self.running:
            try:
                notif = self.db.query("""
                    SELECT * FROM notification
                    WHERE status='queued'
                    ORDER BY notification_id ASC
                    LIMIT 1
                """)
                if not notif:
                    # Sleep lightly without blocking GUI
                    for _ in range(10):
                        if not self.running: break
                        threading.Event().wait(0.3)
                    continue

                n = notif[0]
                payload = json.loads(n["payload"])
                try:
                    if n["type"] == "email":
                        subject = n["subject"] or (payload.get("subject") or "Notification")
                        html = render_email_template(n["template_key"], payload)
                        send_email(CONFIG["EMAIL_PROVIDER"], n["to_email"], subject, html)
                        self.db.execute("UPDATE notification SET status='sent', sent_at=? WHERE notification_id=?",
                                        (now_str(), n["notification_id"]))
                        self.status_queue.put(("email", True))
                    elif n["type"] == "sms":
                        text = render_sms_template(n["template_key"], payload)
                        send_sms(CONFIG["SMS_PROVIDER"], n["to_phone"], text)
                        self.db.execute("UPDATE notification SET status='sent', sent_at=? WHERE notification_id=?",
                                        (now_str(), n["notification_id"]))
                        self.status_queue.put(("sms", True))
                    else:
                        raise ValueError("Unknown notification type")
                except Exception as e:
                    self.db.execute("UPDATE notification SET status='failed', error_message=? WHERE notification_id=?",
                                    (str(e), n["notification_id"]))
                    self.status_queue.put(("error", str(e)))
            except Exception as e:
                self.status_queue.put(("error", f"Worker: {e}"))
                threading.Event().wait(1.0)

# ----------------------------
# TEMPLATE RENDERING
# ----------------------------
def render_email_template(key, ctx):
    if key == "welcome_email":
        return f"""
        <p>Hi {ctx.get('first_name','Student')},</p>
        <p>Welcome to {CONFIG['SCHOOL_NAME']}. Your student ID is {ctx.get('external_id','')}.</p>
        <p>We’re excited to have you with us.</p>
        """
    if key == "grade_update":
        return f"""
        <p>Dear {ctx.get('first_name','Student')},</p>
        <p>Your grade for {ctx.get('course_title','Course')} ({ctx.get('assessment','Assessment')})
        has been updated to {ctx.get('letter','-')} ({ctx.get('score','-')}%).</p>
        <p>Current GPA: {ctx.get('gpa','-')}.</p>
        """
    if key == "transcript":
        lines = "".join(f"<li>{c['code']} - {c['title']}: {c['letter']} ({c['score']}%)</li>"
                        for c in ctx.get("courses", []))
        return f"""
        <h3>Transcript: {ctx.get('first_name','')} {ctx.get('last_name','')}</h3>
        <ul>{lines}</ul>
        <p>Cumulative GPA: {ctx.get('gpa','-')}</p>
        """
    if key == "announcement":
        return f"<p>{ctx.get('message', '')}</p>"
    return f"<p>{ctx}</p>"

def render_sms_template(key, ctx):
    if key == "grade_update":
        return (f"{ctx.get('first_name','Student')}, your {ctx.get('course_code','Course')} "
                f"{ctx.get('assessment','Assessment')} grade is {ctx.get('letter','-')} "
                f"({ctx.get('score','-')}%). GPA: {ctx.get('gpa','-')}.")
    if key == "exam_reminder":
        return (f"Reminder: {ctx.get('course_code','Course')} exam on {ctx.get('exam_date','')} "
                f"at {ctx.get('venue','')}. Bring student card.")
    if key == "emergency":
        return (f"Emergency notice for {ctx.get('student_name','Student')}: {ctx.get('message','')}")
    if key == "announcement":
        return ctx.get("message", "")
    return str(ctx)


# GUI HELPERS
def validate_student_form(data):
    errors = []
    if not data["first_name"].strip():
        errors.append("First name is required.")
    if not data["last_name"].strip():
        errors.append("Last name is required.")
    email = data["email"].strip()
    if email and "@" not in email:
        errors.append("Invalid email format.")
    phone = data["phone"].strip()
    if phone and not (phone.startswith("+") or phone.isdigit()):
        errors.append("Phone must start with + or be numeric.")
    return errors


# MAIN APPLICATION (Tkinter)
class SMSApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Student Management System")
        self.db = Database(CONFIG["DB_PATH"])
        self.status_queue = queue.Queue()
        self.worker = NotificationWorker(self.db, self.status_queue)
        self.worker.start()

        self._make_menu()
        self._make_toolbar()
        self._make_statusbar()
        self._make_main_tabs()

        self._refresh_status()

    def _make_menu(self):
        menubar = Menu(self.root)
        # File
        file_menu = Menu(menubar, tearoff=0)
        file_menu.add_command(label="Exit", command=self.on_exit)
        menubar.add_cascade(label="File", menu=file_menu)

        # Student
        student_menu = Menu(menubar, tearoff=0)
        student_menu.add_command(label="Add Student", command=self.open_add_student)
        student_menu.add_command(label="View Students", command=self.show_students_tab)
        menubar.add_cascade(label="Student", menu=student_menu)

        # Course
        course_menu = Menu(menubar, tearoff=0)
        course_menu.add_command(label="Add Course", command=self.open_add_course)
        course_menu.add_command(label="View Courses", command=self.show_courses_tab)
        menubar.add_cascade(label="Course", menu=course_menu)

        # Reports
        reports_menu = Menu(menubar, tearoff=0)
        reports_menu.add_command(label="Transcript", command=self.open_transcript)
        reports_menu.add_command(label="Enrollment Report", command=self.open_enrollment_report)
        menubar.add_cascade(label="Reports", menu=reports_menu)

        # Notifications
        notif_menu = Menu(menubar, tearoff=0)
        notif_menu.add_command(label="Bulk Email", command=self.open_bulk_email)
        notif_menu.add_command(label="Bulk SMS", command=self.open_bulk_sms)
        menubar.add_cascade(label="Notifications", menu=notif_menu)

        # Help
        help_menu = Menu(menubar, tearoff=0)
        help_menu.add_command(label="About", command=self.open_about)
        menubar.add_cascade(label="Help", menu=help_menu)

        self.root.config(menu=menubar)

    def _make_toolbar(self):
        bar = Frame(self.root)
        Button(bar, text="New Student", command=self.open_add_student).pack(side="left", padx=4, pady=4)
        Button(bar, text="Enroll", command=self.open_enroll_student).pack(side="left", padx=4, pady=4)
        Button(bar, text="Record Grade", command=self.open_record_grade).pack(side="left", padx=4, pady=4)
        Button(bar, text="Reports", command=self.open_transcript).pack(side="left", padx=4, pady=4)
        Button(bar, text="Bulk Email", command=self.open_bulk_email).pack(side="left", padx=4, pady=4)
        Button(bar, text="Bulk SMS", command=self.open_bulk_sms).pack(side="left", padx=4, pady=4)
        bar.pack(fill="x")

    def _make_statusbar(self):
        self.status = StringVar(value="Ready")
        sb = Label(self.root, textvariable=self.status, anchor="w")
        sb.pack(fill="x")

    def _make_main_tabs(self):
        self.tabs = ttk.Notebook(self.root)
        # Students tab
        self.students_tab = Frame(self.tabs)
        self._setup_students_tab(self.students_tab)
        self.tabs.add(self.students_tab, text="Students")

        # Courses tab
        self.courses_tab = Frame(self.tabs)
        self._setup_courses_tab(self.courses_tab)
        self.tabs.add(self.courses_tab, text="Courses")

        # Grades tab
        self.grades_tab = Frame(self.tabs)
        self._setup_grades_tab(self.grades_tab)
        self.tabs.add(self.grades_tab, text="Grades")

        # Stats tab
        self.stats_tab = Frame(self.tabs)
        self._setup_stats_tab(self.stats_tab)
        self.tabs.add(self.stats_tab, text="Statistics")

        self.tabs.pack(fill="both", expand=True)

    def _refresh_status(self):
        # Poll worker queue to reflect status
        def poll():
            try:
                while True:
                    typ, info = self.status_queue.get_nowait()
                    if typ == "email":
                        self.status.set("Email sent")
                    elif typ == "sms":
                        self.status.set("SMS sent")
                    elif typ == "error":
                        self.status.set(f"Error: {info}")
            except queue.Empty:
                pass
            finally:
                self.root.after(500, self._refresh_status)
        poll()


    # Students tab setup
    def _setup_students_tab(self, container):
        top = Frame(container)
        Label(top, text="Search:").pack(side="left")
        self.student_search_var = StringVar()
        Entry(top, textvariable=self.student_search_var).pack(side="left", padx=5)
        Button(top, text="Find", command=self.search_students).pack(side="left", padx=5)
        Button(top, text="Refresh", command=self.load_students).pack(side="left", padx=5)
        top.pack(fill="x", pady=4)

        self.student_tree = ttk.Treeview(container, columns=("id", "name", "email", "phone"), show="headings")
        for col, w in [("id", 60), ("name", 180), ("email", 220), ("phone", 120)]:
            self.student_tree.heading(col, text=col.title())
            self.student_tree.column(col, width=w)
        self.student_tree.pack(fill="both", expand=True)

        bottom = Frame(container)
        Button(bottom, text="Add", command=self.open_add_student).pack(side="left", padx=4, pady=4)
        Button(bottom, text="Edit", command=self.open_edit_student).pack(side="left", padx=4, pady=4)
        Button(bottom, text="Delete", command=self.delete_student).pack(side="left", padx=4, pady=4)
        Button(bottom, text="Profile", command=self.open_student_profile).pack(side="left", padx=4, pady=4)
        bottom.pack(fill="x")

        self.load_students()

    def load_students(self):
        for i in self.student_tree.get_children():
            self.student_tree.delete(i)
        rows = self.db.query("SELECT student_id, first_name, last_name, email, phone FROM student ORDER BY created_at DESC")
        for r in rows:
            name = f"{r['first_name']} {r['last_name']}"
            self.student_tree.insert("", "end", values=(r["student_id"], name, r["email"], r["phone"]))

    def search_students(self):
        q = self.student_search_var.get().strip()
        for i in self.student_tree.get_children():
            self.student_tree.delete(i)
        if not q:
            self.load_students()
            return
        like = f"%{q}%"
        rows = self.db.query("""
            SELECT student_id, first_name, last_name, email, phone FROM student
            WHERE CAST(student_id AS TEXT) LIKE ?
               OR first_name LIKE ?
               OR last_name LIKE ?
               OR email LIKE ?
            ORDER BY created_at DESC
        """, (like, like, like, like))
        for r in rows:
            name = f"{r['first_name']} {r['last_name']}"
            self.student_tree.insert("", "end", values=(r["student_id"], name, r["email"], r["phone"]))

    def open_add_student(self):
        StudentForm(self.root, self.db, on_save=self.load_students)

    def open_edit_student(self):
        sel = self.student_tree.selection()
        if not sel:
            messagebox.showinfo("Info", "Select a student to edit.")
            return
        student_id = self.student_tree.item(sel[0])["values"][0]
        StudentForm(self.root, self.db, student_id=student_id, on_save=self.load_students)

    def delete_student(self):
        sel = self.student_tree.selection()
        if not sel:
            messagebox.showinfo("Info", "Select a student to delete.")
            return
        student_id = self.student_tree.item(sel[0])["values"][0]
        if messagebox.askyesno("Confirm", "Delete this student and all related records?"):
            self.db.execute("DELETE FROM student WHERE student_id=?", (student_id,))
            self.load_students()

    def open_student_profile(self):
        sel = self.student_tree.selection()
        if not sel:
            messagebox.showinfo("Info", "Select a student.")
            return
        student_id = self.student_tree.item(sel[0])["values"][0]
        StudentProfile(self.root, self.db, student_id)


    # Courses tab setup
    def _setup_courses_tab(self, container):
        top = Frame(container)
        Button(top, text="Add Course", command=self.open_add_course).pack(side="left", padx=4)
        Button(top, text="Refresh", command=self.load_courses).pack(side="left", padx=4)
        top.pack(fill="x", pady=4)

        self.course_tree = ttk.Treeview(container, columns=("id", "code", "title", "credits", "active"), show="headings")
        for col, w in [("id", 60), ("code", 100), ("title", 200), ("credits", 80), ("active", 80)]:
            self.course_tree.heading(col, text=col.title())
            self.course_tree.column(col, width=w)
        self.course_tree.pack(fill="both", expand=True)

        bottom = Frame(container)
        Button(bottom, text="Edit", command=self.open_edit_course).pack(side="left", padx=4, pady=4)
        Button(bottom, text="Delete", command=self.delete_course).pack(side="left", padx=4, pady=4)
        Button(bottom, text="Assign Students", command=self.open_enroll_student).pack(side="left", padx=4, pady=4)
        bottom.pack(fill="x")

        self.load_courses()

    def load_courses(self):
        for i in self.course_tree.get_children():
            self.course_tree.delete(i)
        rows = self.db.query("SELECT course_id, code, title, credits, active FROM course ORDER BY code ASC")
        for r in rows:
            self.course_tree.insert("", "end", values=(r["course_id"], r["code"], r["title"], r["credits"], "Yes" if r["active"] else "No"))

    def open_add_course(self):
        CourseForm(self.root, self.db, on_save=self.load_courses)

    def open_edit_course(self):
        sel = self.course_tree.selection()
        if not sel:
            messagebox.showinfo("Info", "Select a course to edit.")
            return
        course_id = self.course_tree.item(sel[0])["values"][0]
        CourseForm(self.root, self.db, course_id=course_id, on_save=self.load_courses)

    def delete_course(self):
        sel = self.course_tree.selection()
        if not sel:
            messagebox.showinfo("Info", "Select a course to delete.")
            return
        course_id = self.course_tree.item(sel[0])["values"][0]
        if messagebox.askyesno("Confirm", "Delete this course? Enrollments/grades will also be removed."):
            self.db.execute("DELETE FROM course WHERE course_id=?", (course_id,))
            self.load_courses()


    # Grades tab setup
    def _setup_grades_tab(self, container):
        top = Frame(container)
        Button(top, text="Record Grade", command=self.open_record_grade).pack(side="left", padx=4)
        Button(top, text="Refresh", command=self.load_grades).pack(side="left", padx=4)
        top.pack(fill="x", pady=4)

        self.grade_tree = ttk.Treeview(container, columns=("id", "student", "course", "term", "assessment", "score", "letter"), show="headings")
        for col, w in [("id", 60), ("student", 180), ("course", 180), ("term", 100), ("assessment", 120), ("score", 80), ("letter", 60)]:
            self.grade_tree.heading(col, text=col.title())
            self.grade_tree.column(col, width=w)
        self.grade_tree.pack(fill="both", expand=True)
        self.load_grades()

    def load_grades(self):
        for i in self.grade_tree.get_children():
            self.grade_tree.delete(i)
        rows = self.db.query("""
        SELECT g.grade_id, s.first_name||' '||s.last_name as student, c.title as course,
               g.term, g.assessment, g.score, g.letter
        FROM grade g
        JOIN student s ON s.student_id=g.student_id
        JOIN course c ON c.course_id=g.course_id
        ORDER BY g.recorded_at DESC
        """)
        for r in rows:
            self.grade_tree.insert("", "end", values=(r["grade_id"], r["student"], r["course"], r["term"], r["assessment"], r["score"], r["letter"]))


    # Stats tab setup
    def _setup_stats_tab(self, container):
        self.stats_text = Text(container, height=12)
        self.stats_text.pack(fill="both", expand=True)
        Button(container, text="Refresh Statistics", command=self.refresh_stats).pack(anchor="w", padx=6, pady=6)
        self.refresh_stats()

    def refresh_stats(self):
        total_students = self.db.query("SELECT COUNT(*) AS c FROM student")[0]["c"]
        total_courses = self.db.query("SELECT COUNT(*) AS c FROM course")[0]["c"]
        total_enrollments = self.db.query("SELECT COUNT(*) AS c FROM enrollment")[0]["c"]
        # avg GPA compute
        rows = self.db.query("SELECT student_id FROM student")
        gpas = [calculate_gpa(self.db, r["student_id"]) for r in rows]
        avg_gpa = round(sum(gpas) / len(gpas), 2) if gpas else 0.0

        self.stats_text.delete(1.0, END)
        self.stats_text.insert(END, f"Total students: {total_students}\n")
        self.stats_text.insert(END, f"Total courses: {total_courses}\n")
        self.stats_text.insert(END, f"Active enrollments: {total_enrollments}\n")
        self.stats_text.insert(END, f"Average GPA: {avg_gpa}\n")


    # Menu Commands
    def on_exit(self):
        try:
            self.worker.stop()
        except:
            pass
        self.root.destroy()

    def show_students_tab(self):
        self.tabs.select(self.students_tab)

    def show_courses_tab(self):
        self.tabs.select(self.courses_tab)

    def open_enroll_student(self):
        EnrollmentForm(self.root, self.db, on_save=lambda: (self.load_grades(), self.refresh_stats()))

    def open_record_grade(self):
        GradeForm(self.root, self.db, on_save=lambda: (self.load_grades(), self.refresh_stats()))

    def open_transcript(self):
        TranscriptWindow(self.root, self.db)

    def open_enrollment_report(self):
        EnrollmentReportWindow(self.root, self.db)

    def open_bulk_email(self):
        BulkEmailWindow(self.root, self.db)

    def open_bulk_sms(self):
        BulkSMSWindow(self.root, self.db)

    def open_about(self):
        messagebox.showinfo("About", f"Student Management System\nSchool: {CONFIG['SCHOOL_NAME']}\nSQLite + Tkinter\nEmail/SMS integrated")


# FORMS AND WINDOWS
class StudentForm(Toplevel):
    def __init__(self, master, db, student_id=None, on_save=None):
        super().__init__(master)
        self.db = db
        self.student_id = student_id
        self.on_save = on_save
        self.title("Student Form")
        self.resizable(False, False)

        self.vars = {k: StringVar() for k in ["external_id","first_name","last_name","email","phone","dob","gender","address","photo_path"]}
        row = 0
        for label, key in [("External ID", "external_id"), ("First Name", "first_name"), ("Last Name","last_name"),
                           ("Email","email"), ("Phone","+Phone"), ("DOB (YYYY-MM-DD)","dob"),
                           ("Gender","gender"), ("Address","address")]:
            lbl = Label(self, text=label)
            lbl.grid(row=row, column=0, sticky="e", padx=6, pady=4)
            ent = Entry(self, textvariable=self.vars[key if key != "+Phone" else "phone"], width=32)
            ent.grid(row=row, column=1, sticky="w", padx=6, pady=4)
            row += 1

        Label(self, text="Photo").grid(row=row, column=0, sticky="e", padx=6, pady=4)
        Entry(self, textvariable=self.vars["photo_path"], width=24).grid(row=row, column=1, sticky="w", padx=6, pady=4)
        Button(self, text="Browse...", command=self.browse_photo).grid(row=row, column=2, padx=6, pady=4)
        row += 1

        Button(self, text="Save", command=self.save).grid(row=row, column=1, sticky="w", padx=6, pady=8)

        if self.student_id:
            self._load()

    def browse_photo(self):
        f = filedialog.askopenfilename(title="Choose photo", filetypes=[("Image files","*.png;*.jpg;*.jpeg")])
        if f:
            # Copy into PHOTO_DIR (simple way; production: validate size/type)
            basename = os.path.basename(f)
            dest = os.path.join(CONFIG["PHOTO_DIR"], basename)
            try:
                if f != dest:
                    with open(f, "rb") as src, open(dest, "wb") as dst:
                        dst.write(src.read())
                self.vars["photo_path"].set(dest)
            except Exception as e:
                messagebox.showerror("Error", f"Could not save photo: {e}")

    def _load(self):
        r = self.db.query("SELECT * FROM student WHERE student_id=?", (self.student_id,))
        if not r:
            messagebox.showerror("Error", "Student not found.")
            self.destroy()
            return
        s = r[0]
        for k in self.vars:
            self.vars[k].set(s[k] or "")

    def save(self):
        data = {k: v.get().strip() for k, v in self.vars.items()}
        errs = validate_student_form(data)
        if errs:
            messagebox.showerror("Validation", "\n".join(errs))
            return
        now = now_str()
        if self.student_id:
            self.db.execute("""
            UPDATE student SET external_id=?, first_name=?, last_name=?, email=?, phone=?, dob=?, gender=?, address=?, photo_path=?, updated_at=?
            WHERE student_id=?
            """, (data["external_id"], data["first_name"], data["last_name"], data["email"], data["phone"],
                  data["dob"], data["gender"], data["address"], data["photo_path"], now, self.student_id))
            messagebox.showinfo("Saved", "Student updated.")
        else:
            cur = self.db.execute("""
            INSERT INTO student (external_id, first_name, last_name, email, phone, dob, gender, address, photo_path, created_at, updated_at)
            VALUES (?,?,?,?,?,?,?,?,?,?,?)
            """, (data["external_id"], data["first_name"], data["last_name"], data["email"], data["phone"],
                  data["dob"], data["gender"], data["address"], data["photo_path"], now, now))
            new_id = cur.lastrowid
            # Queue welcome email if email present
            if data["email"]:
                payload = {
                    "first_name": data["first_name"],
                    "external_id": data["external_id"],
                }
                queue_notification(self.db, "email", "welcome_email", subject="Welcome to our school", to_email=data["email"], payload=payload)
            messagebox.showinfo("Saved", f"Student added (ID: {new_id}).")
        if self.on_save:
            self.on_save()
        self.destroy()

def queue_notification(db, typ, template_key, subject=None, to_email=None, to_phone=None, payload=None):
    db.execute("""
    INSERT INTO notification (type, template_key, subject, to_email, to_phone, payload, status, created_at)
    VALUES (?,?,?,?,?,?, 'queued', ?)
    """, (typ, template_key, subject, to_email, to_phone, json.dumps(payload or {}), now_str()))

class CourseForm(Toplevel):
    def __init__(self, master, db, course_id=None, on_save=None):
        super().__init__(master)
        self.db = db
        self.course_id = course_id
        self.on_save = on_save
        self.title("Course Form")
        self.resizable(False, False)

        self.code = StringVar()
        self.title_var = StringVar()
        self.credits = IntVar(value=16)
        self.active = IntVar(value=1)
        self.description = StringVar()

        row = 0
        for label, var in [("Code", self.code), ("Title", self.title_var), ("Credits", self.credits), ("Active (1/0)", self.active)]:
            Label(self, text=label).grid(row=row, column=0, sticky="e", padx=6, pady=4)
            Entry(self, textvariable=var, width=32).grid(row=row, column=1, sticky="w", padx=6, pady=4)
            row += 1
        Label(self, text="Description").grid(row=row, column=0, sticky="e", padx=6, pady=4)
        Entry(self, textvariable=self.description, width=32).grid(row=row, column=1, sticky="w", padx=6, pady=4)
        row += 1

        Button(self, text="Save", command=self.save).grid(row=row, column=1, sticky="w", padx=6, pady=8)

        if self.course_id:
            self._load()

    def _load(self):
        r = self.db.query("SELECT * FROM course WHERE course_id=?", (self.course_id,))
        if not r:
            messagebox.showerror("Error", "Course not found.")
            self.destroy()
            return
        c = r[0]
        self.code.set(c["code"])
        self.title_var.set(c["title"])
        self.credits.set(c["credits"])
        self.active.set(c["active"])
        self.description.set(c["description"] or "")

    def save(self):
        if not self.code.get().strip() or not self.title_var.get().strip():
            messagebox.showerror("Validation", "Code and Title are required.")
            return
        if self.credits.get() <= 0:
            messagebox.showerror("Validation", "Credits must be positive.")
            return
        if self.course_id:
            self.db.execute("""
            UPDATE course SET code=?, title=?, description=?, credits=?, active=?
            WHERE course_id=?
            """, (self.code.get().strip(), self.title_var.get().strip(), self.description.get().strip(),
                  self.credits.get(), self.active.get(), self.course_id))
            messagebox.showinfo("Saved", "Course updated.")
        else:
            self.db.execute("""
            INSERT INTO course (code, title, description, credits, active) VALUES (?,?,?,?,?)
            """, (self.code.get().strip(), self.title_var.get().strip(),
                  self.description.get().strip(), self.credits.get(), self.active.get()))
            messagebox.showinfo("Saved", "Course added.")
        if self.on_save:
            self.on_save()
        self.destroy()

class EnrollmentForm(Toplevel):
    def __init__(self, master, db, on_save=None):
        super().__init__(master)
        self.db = db
        self.on_save = on_save
        self.title("Assign Students to Courses")
        self.geometry("520x400")

        # Students list
        Label(self, text="Students").pack(anchor="w", padx=6, pady=4)
        self.students_lb = ttk.Treeview(self, columns=("id", "name"), show="headings", height=8)
        self.students_lb.heading("id", text="ID")
        self.students_lb.heading("name", text="Name")
        self.students_lb.column("id", width=60)
        self.students_lb.column("name", width=220)
        self.students_lb.pack(fill="x", padx=6)

        # Courses list
        Label(self, text="Courses").pack(anchor="w", padx=6, pady=4)
        self.courses_lb = ttk.Treeview(self, columns=("id", "code", "title"), show="headings", height=8)
        self.courses_lb.heading("id", text="ID")
        self.courses_lb.heading("code", text="Code")
        self.courses_lb.heading("title", text="Title")
        self.courses_lb.column("id", width=60)
        self.courses_lb.column("code", width=100)
        self.courses_lb.column("title", width=220)
        self.courses_lb.pack(fill="x", padx=6)

        Button(self, text="Enroll", command=self.enroll).pack(pady=8)

        self._load_lists()

    def _load_lists(self):
        for w in (self.students_lb, self.courses_lb):
            for i in w.get_children(): w.delete(i)
        srows = self.db.query("SELECT student_id, first_name||' '||last_name AS name FROM student ORDER BY created_at DESC")
        for r in srows:
            self.students_lb.insert("", "end", values=(r["student_id"], r["name"]))
        crows = self.db.query("SELECT course_id, code, title FROM course WHERE active=1 ORDER BY code ASC")
        for r in crows:
            self.courses_lb.insert("", "end", values=(r["course_id"], r["code"], r["title"]))

    def enroll(self):
        ssel = self.students_lb.selection()
        csel = self.courses_lb.selection()
        if not ssel or not csel:
            messagebox.showinfo("Info", "Select one student and one course.")
            return
        student_id = self.students_lb.item(ssel[0])["values"][0]
        course_id = self.courses_lb.item(csel[0])["values"][0]
        try:
            self.db.execute("""
            INSERT INTO enrollment (student_id, course_id, status, enrolled_at)
            VALUES (?,?, 'enrolled', ?)
            """, (student_id, course_id, now_str()))
            messagebox.showinfo("Enrolled", "Student enrolled to course.")
            if self.on_save: self.on_save()
        except sqlite3.IntegrityError:
            messagebox.showwarning("Warning", "Student already enrolled or invalid data.")

class GradeForm(Toplevel):
    def __init__(self, master, db, on_save=None):
        super().__init__(master)
        self.db = db
        self.on_save = on_save
        self.title("Record / Update Grade")
        self.geometry("520x420")

        Label(self, text="Select Enrollment").pack(anchor="w", padx=6, pady=4)
        self.enroll_lb = ttk.Treeview(self, columns=("enroll_id", "student", "course"), show="headings", height=8)
        for col, w in [("enroll_id", 80), ("student", 180), ("course", 200)]:
            self.enroll_lb.heading(col, text=col.title())
            self.enroll_lb.column(col, width=w)
        self.enroll_lb.pack(fill="x", padx=6)

        form = Frame(self)
        Label(form, text="Term (e.g., 2025-S1)").grid(row=0, column=0, sticky="e", padx=6, pady=4)
        Label(form, text="Assessment (e.g., Final)").grid(row=1, column=0, sticky="e", padx=6, pady=4)
        Label(form, text="Score (0-100)").grid(row=2, column=0, sticky="e", padx=6, pady=4)
        self.term = StringVar(value="2025-S1")
        self.assessment = StringVar(value="Final")
        self.score = StringVar(value="75")
        Entry(form, textvariable=self.term, width=24).grid(row=0, column=1, sticky="w", padx=6, pady=4)
        Entry(form, textvariable=self.assessment, width=24).grid(row=1, column=1, sticky="w", padx=6, pady=4)
        Entry(form, textvariable=self.score, width=24).grid(row=2, column=1, sticky="w", padx=6, pady=4)
        form.pack(fill="x", padx=6, pady=6)

        Button(self, text="Save Grade", command=self.save_grade).pack(pady=8)

        self._load_enrollments()

    def _load_enrollments(self):
        for i in self.enroll_lb.get_children():
            self.enroll_lb.delete(i)
        rows = self.db.query("""
        SELECT e.enrollment_id, s.first_name||' '||s.last_name AS student, c.title AS course
        FROM enrollment e
        JOIN student s ON s.student_id=e.student_id
        JOIN course c ON c.course_id=e.course_id
        WHERE e.status='enrolled'
        ORDER BY e.enrolled_at DESC
        """)
        for r in rows:
            self.enroll_lb.insert("", "end", values=(r["enrollment_id"], r["student"], r["course"]))

    def save_grade(self):
        sel = self.enroll_lb.selection()
        if not sel:
            messagebox.showinfo("Info", "Select an enrollment.")
            return
        enroll_id = self.enroll_lb.item(sel[0])["values"][0]
        erow = self.db.query("SELECT * FROM enrollment WHERE enrollment_id=?", (enroll_id,))
        if not erow:
            messagebox.showerror("Error", "Enrollment not found.")
            return
        student_id = erow[0]["student_id"]
        course_id = erow[0]["course_id"]

        try:
            score_val = float(self.score.get())
        except ValueError:
            messagebox.showerror("Validation", "Score must be a number.")
            return
        if score_val < 0 or score_val > 100:
            messagebox.showerror("Validation", "Score must be between 0 and 100.")
            return

        letter, points = score_to_letter_points(score_val)
        now = now_str()
        try:
            self.db.execute("""
            INSERT INTO grade (student_id, course_id, term, assessment, score, letter, gpa_points, recorded_at)
            VALUES (?,?,?,?,?,?,?,?)
            """, (student_id, course_id, self.term.get().strip(), self.assessment.get().strip(),
                  score_val, letter, points, now))
        except sqlite3.IntegrityError:
            self.db.execute("""
            UPDATE grade SET score=?, letter=?, gpa_points=?, recorded_at=?
            WHERE student_id=? AND course_id=? AND term=? AND assessment=?
            """, (score_val, letter, points, now,
                  student_id, course_id, self.term.get().strip(), self.assessment.get().strip()))
        # Auto-notify (email + SMS) if contact exists
        srow = self.db.query("SELECT first_name, email, phone FROM student WHERE student_id=?", (student_id,))[0]
        crow = self.db.query("SELECT code, title, credits FROM course WHERE course_id=?", (course_id,))[0]
        gpa = calculate_gpa(self.db, student_id)
        payload = {
            "first_name": srow["first_name"],
            "course_code": crow["code"],
            "course_title": crow["title"],
            "assessment": self.assessment.get().strip(),
            "score": score_val,
            "letter": letter,
            "gpa": gpa,
        }
        if srow["email"]:
            queue_notification(self.db, "email", "grade_update", subject="Grade update", to_email=srow["email"], payload=payload)
        if srow["phone"]:
            queue_notification(self.db, "sms", "grade_update", to_phone=srow["phone"], payload=payload)

        messagebox.showinfo("Saved", f"Grade saved. GPA now {gpa}.")
        if self.on_save:
            self.on_save()
        self.destroy()

class StudentProfile(Toplevel):
    def __init__(self, master, db, student_id):
        super().__init__(master)
        self.db = db
        self.student_id = student_id
        self.title("Student Profile")
        self.geometry("580x520")

        self.info = Text(self, height=12)
        self.info.pack(fill="x", padx=6, pady=6)

        Label(self, text="Enrollments").pack(anchor="w", padx=6, pady=4)
        self.enroll_tree = ttk.Treeview(self, columns=("course", "status"), show="headings", height=6)
        self.enroll_tree.heading("course", text="Course")
        self.enroll_tree.heading("status", text="Status")
        self.enroll_tree.pack(fill="both", padx=6)

        Label(self, text="Grades").pack(anchor="w", padx=6, pady=4)
        self.grade_tree = ttk.Treeview(self, columns=("course", "term", "assessment", "score", "letter"), show="headings", height=8)
        for col in ("course","term","assessment","score","letter"):
            self.grade_tree.heading(col, text=col.title())
        self.grade_tree.pack(fill="both", padx=6)

        Button(self, text="Email Transcript", command=self.email_transcript).pack(pady=8)

        self._load()

    def _load(self):
        srows = self.db.query("SELECT * FROM student WHERE student_id=?", (self.student_id,))
        if not srows:
            messagebox.showerror("Error", "Student not found.")
            self.destroy()
            return
        s = srows[0]
        gpa = calculate_gpa(self.db, self.student_id)
        self.info.delete(1.0, END)
        self.info.insert(END, f"Student ID: {s['student_id']}\n")
        self.info.insert(END, f"Name: {s['first_name']} {s['last_name']}\n")
        self.info.insert(END, f"Email: {s['email']}\nPhone: {s['phone']}\n")
        self.info.insert(END, f"DOB: {s['dob']}\nGender: {s['gender']}\n")
        self.info.insert(END, f"Address: {s['address']}\n")
        self.info.insert(END, f"GPA: {gpa}\n")

        for i in self.enroll_tree.get_children(): self.enroll_tree.delete(i)
        erows = self.db.query("""
        SELECT c.title AS course, e.status
        FROM enrollment e JOIN course c ON c.course_id=e.course_id
        WHERE e.student_id=?
        """, (self.student_id,))
        for r in erows:
            self.enroll_tree.insert("", "end", values=(r["course"], r["status"]))

        for i in self.grade_tree.get_children(): self.grade_tree.delete(i)
        grows = self.db.query("""
        SELECT c.title AS course, g.term, g.assessment, g.score, g.letter
        FROM grade g JOIN course c ON c.course_id=g.course_id
        WHERE g.student_id=?
        ORDER BY g.recorded_at DESC
        """, (self.student_id,))
        for r in grows:
            self.grade_tree.insert("", "end", values=(r["course"], r["term"], r["assessment"], r["score"], r["letter"]))

    def email_transcript(self):
        srows = self.db.query("SELECT first_name,last_name,email FROM student WHERE student_id=?", (self.student_id,))
        s = srows[0]
        if not s["email"]:
            messagebox.showinfo("Info", "No email on file.")
            return
        grows = self.db.query("""
        SELECT c.code, c.title, g.score, g.letter
        FROM grade g JOIN course c ON c.course_id=g.course_id
        WHERE g.student_id=?
        """, (self.student_id,))
        courses = [{"code": r["code"], "title": r["title"], "score": r["score"], "letter": r["letter"]} for r in grows]
        gpa = calculate_gpa(self.db, self.student_id)
        payload = {
            "first_name": s["first_name"],
            "last_name": s["last_name"],
            "courses": courses,
            "gpa": gpa,
        }
        queue_notification(self.db, "email", "transcript", subject="Your transcript", to_email=s["email"], payload=payload)
        messagebox.showinfo("Queued", "Transcript email queued.")

class TranscriptWindow(Toplevel):
    def __init__(self, master, db):
        super().__init__(master)
        self.db = db
        self.title("Generate Student Transcript")
        self.geometry("480x220")

        Label(self, text="Student ID").grid(row=0, column=0, sticky="e", padx=6, pady=6)
        self.sid = StringVar()
        Entry(self, textvariable=self.sid, width=24).grid(row=0, column=1, sticky="w", padx=6, pady=6)
        Button(self, text="Show", command=self.show_transcript).grid(row=1, column=1, sticky="w", padx=6, pady=6)
        self.out = Text(self, height=8)
        self.out.grid(row=2, column=0, columnspan=3, padx=6, pady=6, sticky="nsew")

    def show_transcript(self):
        try:
            sid = int(self.sid.get())
        except:
            messagebox.showerror("Error", "Enter a valid student ID.")
            return
        srows = self.db.query("SELECT first_name,last_name FROM student WHERE student_id=?", (sid,))
        if not srows:
            messagebox.showerror("Error", "Student not found.")
            return
        grows = self.db.query("""
        SELECT c.code, c.title, g.term, g.assessment, g.score, g.letter
        FROM grade g JOIN course c ON c.course_id=g.course_id
        WHERE g.student_id=?
        """, (sid,))
        gpa = calculate_gpa(self.db, sid)
        self.out.delete(1.0, END)
        self.out.insert(END, f"Transcript for {srows[0]['first_name']} {srows[0]['last_name']}\n")
        for r in grows:
            self.out.insert(END, f"{r['term']} {r['code']} {r['title']} {r['assessment']}: {r['letter']} ({r['score']}%)\n")
        self.out.insert(END, f"Cumulative GPA: {gpa}\n")

class EnrollmentReportWindow(Toplevel):
    def __init__(self, master, db):
        super().__init__(master)
        self.db = db
        self.title("Course Enrollment Report")
        self.geometry("520x420")

        Label(self, text="Course ID").pack(anchor="w", padx=6, pady=4)
        self.cid = StringVar()
        Entry(self, textvariable=self.cid, width=24).pack(anchor="w", padx=6)
        Button(self, text="Show", command=self.show_report).pack(anchor="w", padx=6, pady=6)
        self.out = Text(self, height=18)
        self.out.pack(fill="both", padx=6, pady=6)

    def show_report(self):
        try:
            cid = int(self.cid.get())
        except:
            messagebox.showerror("Error", "Enter a valid course ID.")
            return
        crows = self.db.query("SELECT code, title FROM course WHERE course_id=?", (cid,))
        if not crows:
            messagebox.showerror("Error", "Course not found.")
            return
        erows = self.db.query("""
        SELECT s.student_id, s.first_name||' '||s.last_name AS name, e.status
        FROM enrollment e JOIN student s ON s.student_id=e.student_id
        WHERE e.course_id=?
        """, (cid,))
        self.out.delete(1.0, END)
        self.out.insert(END, f"Roster for {crows[0]['code']} {crows[0]['title']}\n")
        for r in erows:
            self.out.insert(END, f"{r['student_id']}: {r['name']} - {r['status']}\n")

class BulkEmailWindow(Toplevel):
    def __init__(self, master, db):
        super().__init__(master)
        self.db = db
        self.title("Bulk Email Announcement")
        self.geometry("520x320")

        Label(self, text="Subject").pack(anchor="w", padx=6, pady=6)
        self.subject = StringVar(value=f"Announcement from {CONFIG['SCHOOL_NAME']}")
        Entry(self, textvariable=self.subject, width=48).pack(anchor="w", padx=6)

        Label(self, text="Message (HTML)").pack(anchor="w", padx=6, pady=6)
        self.msg = Text(self, height=10)
        self.msg.pack(fill="both", padx=6)

        Button(self, text="Queue to all students", command=self.queue_all).pack(pady=8)

    def queue_all(self):
        html = self.msg.get(1.0, END).strip()
        if not html:
            messagebox.showerror("Validation", "Message cannot be empty.")
            return
        rows = self.db.query("SELECT first_name, email FROM student WHERE email IS NOT NULL AND email <> ''")
        for r in rows:
            payload = {"message": html}
            queue_notification(self.db, "email", "announcement", subject=self.subject.get(), to_email=r["email"], payload=payload)
        messagebox.showinfo("Queued", f"Queued {len(rows)} emails.")

class BulkSMSWindow(Toplevel):
    def __init__(self, master, db):
        super().__init__(master)
        self.db = db
        self.title("Bulk SMS Announcement")
        self.geometry("520x320")

        Label(self, text="Message (plain text)").pack(anchor="w", padx=6, pady=6)
        self.msg = Text(self, height=10)
        self.msg.pack(fill="both", padx=6)

        Button(self, text="Queue to all students", command=self.queue_all).pack(pady=8)

    def queue_all(self):
        text = self.msg.get(1.0, END).strip()
        if not text:
            messagebox.showerror("Validation", "Message cannot be empty.")
            return
        rows = self.db.query("SELECT first_name, phone FROM student WHERE phone IS NOT NULL AND phone <> ''")
        for r in rows:
            payload = {"message": text}
            queue_notification(self.db, "sms", "announcement", to_phone=r["phone"], payload=payload)
        messagebox.showinfo("Queued", f"Queued {len(rows)} SMS.")


# ENTRY POINT
def main():
    root = Tk()
    app = SMSApp(root)
    root.protocol("WM_DELETE_WINDOW", app.on_exit)
    root.mainloop()

if __name__ == "__main__":
    main()
