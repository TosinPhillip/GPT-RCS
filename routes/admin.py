# routes/admin.py
from flask import Blueprint, render_template, request, redirect, url_for, flash, session as sesh, jsonify
from extensions import mongo
from utils.auth import admin_required, hash_password
from utils.sessions import get_current_context, get_active_enrollments, find_student_by_admission, get_active_session
from bson import ObjectId
from werkzeug.utils import secure_filename
import bcrypt
import os
import csv
from io import StringIO
from datetime import datetime

admin_bp = Blueprint('admin', __name__, url_prefix='/admin')

# Hardcoded admin (consider moving to DB later)
ADMIN_USERNAME = "admin"
ADMIN_PASSWORD_HASH = bcrypt.hashpw("gptschool2025".encode('utf-8'), bcrypt.gensalt()).decode('utf-8')

UPLOAD_FOLDER = 'uploads/'
ALLOWED_EXTENSIONS = {'xlsx', 'csv'}

# Ensure upload folder exists
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

def allowed_file(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# Global class list (can be moved to collection later)
classes = [doc['name'] for doc in mongo.classes.find().sort('name', 1)]


@admin_bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form['username']
        password = request.form['password'].encode('utf-8')
        if username == ADMIN_USERNAME and bcrypt.checkpw(password, ADMIN_PASSWORD_HASH.encode('utf-8')):
            sesh['admin_logged_in'] = True
            sesh['role'] = 'admin'
            return redirect(url_for('admin.dashboard'))
        flash('Invalid credentials', 'error')
    return render_template('admin/login.html', sesh=sesh)


@admin_bp.route('/logout')
def logout():
    sesh.pop('admin_logged_in', None)
    return redirect(url_for('student.search'))


@admin_bp.route('/dashboard')
@admin_required
def dashboard():
    return render_template('admin/dashboard.html')


# ==================== SESSIONS MANAGEMENT ====================
@admin_bp.route('/sessions')
@admin_required
def sessions_list():
    sessions = list(mongo.sessions.find().sort("name", -1))
    return render_template('admin/sessions.html', sessions=sessions)


@admin_bp.route('/sessions/create', methods=['GET', 'POST'])
@admin_required
def create_session():
    if request.method == 'POST':
        name = request.form['name'].strip()
        if mongo.sessions.find_one({"name": name}):
            flash('Session already exists', 'error')
        else:
            mongo.sessions.insert_one({
                "name": name,
                "active": False,
                "terms": [
                    {"name": "First", "active": False},
                    {"name": "Second", "active": False},
                    {"name": "Third", "active": False}
                ]
            })
            flash(f'Session {name} created', 'success')
            return redirect(url_for('admin.sessions_list'))
    return render_template('admin/create_session.html')


@admin_bp.route('/sessions/<session_id>/activate', methods=['POST'])
@admin_required
def activate_session(session_id):
    mongo.sessions.update_many({}, {"$set": {"active": False}})
    mongo.sessions.update_one({"_id": ObjectId(session_id)}, {"$set": {"active": True}})
    flash('Session activated', 'success')
    return redirect(url_for('admin.sessions_list'))


@admin_bp.route('/sessions/<session_id>/term/<term_name>/activate', methods=['POST'])
@admin_required
def activate_term(session_id, term_name):
    # Global rule: only ONE active term across ALL sessions
    mongo.sessions.update_many({}, {"$set": {"terms.$[].active": False}})
    mongo.sessions.update_one(
        {"_id": ObjectId(session_id), "terms.name": term_name},
        {"$set": {"terms.$.active": True}}
    )
    flash(f'{term_name} Term activated globally', 'success')
    return redirect(url_for('admin.sessions_list'))


# ==================== STUDENT ENROLLMENT ====================

@admin_bp.route('/enroll-students')
@admin_required
def enroll_students():
    ctx = get_current_context()

    # Only active students
    active_students = list(mongo.students.find(
        {'status': {'$in': ['active', None]}},   # treat missing status as active
        {'admission_number': 1, 'name': 1, 'status': 1}
    ).sort('name', 1))

    current_enrollments = get_active_enrollments()

    return render_template(
        'admin/term_enrollment.html',
        current_enrollments=current_enrollments,
        active_students=active_students,
        ctx=ctx,
        # classes=['Primary 1','Primary 2','Primary 3','Primary 4','Primary 5','Primary 6',         'JSS1','JSS2','JSS3','SSS1','SSS2','SSS3']
        classes = sorted([c['name'] for c in mongo.classes.find({}, {'name': 1})])
    )


@admin_bp.route('/enroll-students/add', methods=['POST'])
@admin_required
def add_student_enrollment():
    ctx = get_current_context()
    adm_no = request.form['admission_number'].strip().upper()
    class_ = request.form['class_']
    subjects = request.form.getlist('subjects')
    student_name = request.form.get('student_name', '').strip()

    if not adm_no or not class_:
        flash('Admission number and class are required', 'error')
        return redirect(url_for('admin.enroll_students'))

    student = mongo.students.find_one({'admission_number': adm_no})

    if not student:
        if not student_name:
            flash('Student name required for new student', 'error')
            return redirect(url_for('admin.enroll_students'))

        # Create new active student
        student_id = mongo.students.insert_one({
            "admission_number": adm_no,
            "name": student_name,
            "status": "active",
            "results_visible": True,
            "created_at": datetime.utcnow()
        }).inserted_id
        flash(f'New student {student_name} created', 'success')
    else:
        # Only allow enrollment if student is active
        if student.get('status') in ['graduated', 'left']:
            flash(f'Student is marked as {student.get("status")} and cannot be enrolled', 'error')
            return redirect(url_for('admin.enroll_students'))

        student_id = student['_id']
        flash(f'Existing student {student["name"]} enrolled', 'success')

    # Prevent duplicate enrollment this term
    existing = mongo.enrollments.find_one({
        "student_id": student_id,
        "session": ctx["session_name"],
        "term": ctx["term"]
    })

    if existing:
        flash('Student already enrolled this term', 'warning')
    else:
        mongo.enrollments.insert_one({
            "student_id": student_id,
            "admission_number": adm_no,
            "session": ctx["session_name"],
            "term": ctx["term"],
            "class_": class_,
            "subjects": subjects,
            "status": "active",
            "enrolled_at": datetime.utcnow()
        })
        flash(f'Enrolled in {class_}', 'success')

    return redirect(url_for('admin.enroll_students'))

# ==================== LEGACY ROUTES (kept for compatibility or future use) ====================
# You can gradually migrate these to use session context
@admin_bp.route('/students')
@admin_required
def manage_students():
    search = request.args.get('search', '').strip()
    query = {}
    if search:
        query['$or'] = [
            {'name': {'$regex': search, '$options': 'i'}},
            {'admission_number': {'$regex': search, '$options': 'i'}}
        ]
    students = list(mongo.students.find(query).sort('name', 1))
    sessions = list(mongo.sessions.find({}, {'name': 1}).sort('name', -1))
    return render_template('admin/students.html', students=students, sessions=sessions, classes=classes, search=search)


@admin_bp.route('/student/<student_id>', methods=['GET', 'POST'])
@admin_required
def student_detail(student_id):
    student = mongo.students.find_one({'_id': ObjectId(student_id)})
    if not student:
        flash('Student not found', 'error')
        return redirect(url_for('admin.manage_students'))

    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'toggle_visibility':
            new_vis = not student.get('results_visible', True)
            mongo.students.update_one({'_id': ObjectId(student_id)}, {'$set': {'results_visible': new_vis}})
            flash(f'Results visibility {"blocked" if not new_vis else "allowed"}', 'success')
        elif action == 'promote':
            new_class = request.form.get('new_class')
            if new_class:
                mongo.students.update_one({'_id': ObjectId(student_id)}, {'$set': {'class_': new_class}})
                flash(f'Promoted to {new_class}', 'success')
        return redirect(url_for('admin.student_detail', student_id=student_id))

    results = list(mongo.results.find({'student_id': ObjectId(student_id)}).sort([('session', -1), ('term', 1)]))
    grouped_results = {}
    for res in results:
        key = (res.get('session', 'Unknown'), res.get('term', 'Unknown'))
        grouped_results.setdefault(key, []).append(res)

    return render_template('admin/student_detail.html', student=student, grouped_results=grouped_results, classes=classes)


@admin_bp.route('/toggle_visibility', methods=['POST'])
@admin_required
def toggle_visibility():
    adm_no = request.form.get('adm_no')
    current_visible = request.form.get('current_visible') == 'true'
    new_visible = not current_visible

    ctx = get_current_context()
    session_name = ctx['session_name']
    term = ctx['term']

    print(f"Toggling visibility for {adm_no} | {session_name} | {term} → {new_visible}")

    result = mongo.term_enrollments.update_one(
        {
            'admission_number': adm_no,
            'session': session_name,
            'term': term
        },
        {'$set': {'results_visible': new_visible}}
    )

    print(f"Matched: {result.matched_count}, Modified: {result.modified_count}")

    if result.matched_count == 0:
        return jsonify({
            'success': False,
            'error': 'No enrollment found for this student in the current term'
        }), 404

    return jsonify({
        'success': True,
        'new_visible': new_visible,
        'label': 'Visible' if new_visible else 'Hidden'
    })

@admin_bp.route('/promote', methods=['GET', 'POST'])
@admin_required
def promote_students():
    ctx = get_current_context()
    next_session_name = request.args.get('next_session')

    all_sessions = list(mongo.sessions.find().sort("name", 1))
    current_session = ctx['session_name']

    # Auto-suggest next session
    if not next_session_name and all_sessions:
        current_idx = next((i for i, s in enumerate(all_sessions) if s['name'] == current_session), -1)
        if current_idx < len(all_sessions) - 1:
            next_session_name = all_sessions[current_idx + 1]['name']

    # Get current active enrollments
    current_enrollments = list(mongo.enrollments.find({
        "session": current_session,
        "status": "active"
    }))

    # Pre-enrich with student core data
    enriched_groups = {}
    for e in current_enrollments:
        student = mongo.students.find_one({"_id": e["student_id"]})
        student_data = {
            "enrollment_id": e["_id"],
            "class_": e["class_"],
            "name": student["name"] if student else "Unknown",
            "admission_number": student["admission_number"] if student else "N/A"
        }
        enriched_groups.setdefault(e["class_"], []).append(student_data)

    if request.method == 'POST':
        next_session = request.form['next_session']
        if not mongo.sessions.find_one({"name": next_session}):
            flash('Next session does not exist — create it first', 'error')
            return redirect(url_for('admin.promote_students'))

        promoted_count = 0
        promotion_map = {
            'Nursery 2': 'Primary 1',
            'Primary 6': 'JSS1',
            'JSS1': 'JSS2',
            'JSS2': 'JSS3',
            'JSS3': 'SSS1',
            'SSS1': 'SSS2',
            'SSS2':'SSS3',
            'SSS3': 'Graduated'
        }

        for enrollment_id in request.form.getlist('promote'):
            enrollment = mongo.enrollments.find_one({"_id": ObjectId(enrollment_id)})
            if not enrollment:
                continue

            current_class = enrollment['class_']
            new_class = promotion_map.get(current_class)

            if current_class == 'SSS3':
                mongo.enrollments.update_one(
                    {"_id": ObjectId(enrollment_id)},
                    {"$set": {"status": "alumni"}}
                )
                promoted_count += 1
                continue

            if not new_class:
                continue

            mongo.enrollments.insert_one({
                "student_id": enrollment["student_id"],
                "session": next_session,
                "term": get_current_context()['term'],
                "class_": new_class,
                "subjects": enrollment.get("subjects", []),
                "status": "active",
                "promoted_from": current_class,
                "promoted_at": datetime.utcnow()
            })
            promoted_count += 1

        flash(f'{promoted_count} students promoted to {next_session}', 'success')
        return redirect(url_for('admin.promote_students'))

    return render_template(
        'admin/promote.html',
        class_groups=enriched_groups,  # Pre-enriched
        current_session=current_session,
        next_session_name=next_session_name,
        all_sessions=all_sessions
    )


@admin_bp.route('/students/register', methods=['GET', 'POST'])
@admin_required
def register_students():
    if request.method == 'POST':
        action = request.form.get('action')

        # ===================== SINGLE STUDENT =====================
        if action == 'single':
            try:
                adm_no = request.form['admission_number'].strip()
                if mongo.students.find_one({'admission_number': adm_no}):
                    flash('Admission number already exists', 'danger')
                    return redirect(url_for('admin.register_students'))

                # dob = datetime.strptime(request.form['date_of_birth'], '%Y-%m-%d').date()

                student_data = {
                    'name': request.form['name'].strip().title(),
                    'class': request.form['class'].strip().upper(),
                    'gender': request.form['gender'].strip().title(),
                    'admission_number': adm_no,
                    # 'date_of_birth': dob,
                    'password': hash_password(request.form['password'].strip()),
                    'results_visible': request.form.get('results_visible') == 'on',
                    'date_registered': datetime.utcnow()
                }

                mongo.students.insert_one(student_data)
                flash(f'Student "{student_data["name"]}" registered successfully!', 'success')

            except ValueError:
                flash('Invalid date format', 'danger')
            except Exception as e:
                flash(f'Error: {str(e)}', 'danger')

            return redirect(url_for('admin.register_students'))

        # ===================== BULK CSV UPLOAD =====================
        elif action == 'bulk':
            if 'file' not in request.files:
                flash('No file selected', 'danger')
                return redirect(url_for('admin.register_students'))

            file = request.files['file']
            if file.filename == '':
                flash('No file selected', 'danger')
                return redirect(url_for('admin.register_students'))

            if not file.filename.lower().endswith('.csv'):
                flash('Only CSV files are allowed', 'danger')
                return redirect(url_for('admin.register_students'))

            try:
                # Read entire content safely
                raw_content = file.read().decode('utf-8-sig')
                if not raw_content.strip():
                    flash('Uploaded CSV file is empty', 'danger')
                    return redirect(url_for('admin.register_students'))

                stream = StringIO(raw_content)
                reader = csv.DictReader(stream)

                if reader.fieldnames is None:
                    flash('Invalid CSV format – no headers found', 'danger')
                    return redirect(url_for('admin.register_students'))

                # Normalize header names
                headers = [h.strip() for h in reader.fieldnames]
                required = ['name', 'class', 'gender', 'admission_number', 'date_of_birth', 'password']
                missing = [col for col in required if col not in headers]
                if missing:
                    flash(f'Missing required columns: {", ".join(missing)}', 'danger')
                    return redirect(url_for('admin.register_students'))

                success_count = 0
                errors = []
                row_number = 1  # Start after header

                for row in reader:
                    row_number += 1
                    try:
                        # Safe access with stripped keys
                        get_val = lambda key: row.get(key.strip(), '').strip() if row else ''

                        adm_no = get_val('admission_number')
                        if not adm_no:
                            errors.append(f"Row {row_number}: Admission number missing")
                            continue
                        if mongo.students.find_one({'admission_number': adm_no}):
                            errors.append(f"Row {row_number}: Admission {adm_no} already exists")
                            continue

                        name = get_val('name')
                        if not name:
                            errors.append(f"Row {row_number}: Name missing")
                            continue

                        password = get_val('password')
                        if not password:
                            errors.append(f"Row {row_number}: Password missing")
                            continue

                        dob_str = get_val('date_of_birth')
                        try:
                            dob = datetime.strptime(dob_str, '%Y-%m-%d').date()
                        except ValueError:
                            errors.append(f"Row {row_number}: Invalid date '{dob_str}' (use YYYY-MM-DD)")
                            continue

                        student_data = {
                            'name': name.title(),
                            'class': get_val('class').upper(),
                            'gender': get_val('gender').title(),
                            'admission_number': adm_no,
                            'date_of_birth': dob,
                            'password': hash_password(password),
                            'results_visible': get_val('results_visible').upper() in ['TRUE', '1', 'YES', 'ON', 'Y'],
                            'date_registered': datetime.utcnow()
                        }

                        mongo.students.insert_one(student_data)
                        success_count += 1

                    except Exception as e:
                        errors.append(f"Row {row_number}: {str(e)}")

                # === Final Flash Messages ===
                if success_count:
                    flash(f'✅ Successfully registered {success_count} student(s)!', 'success')

                if errors:
                    error_msg = f'⚠️ {len(errors)} row(s) failed:<br>' + '<br>'.join(errors[:12])
                    flash(error_msg, 'warning')

                if not success_count and not errors:
                    flash('No valid student records found in CSV', 'warning')

            except UnicodeDecodeError:
                flash('File must be saved as UTF-8 CSV', 'danger')
            except csv.Error as e:
                flash(f'CSV parsing error: {str(e)}', 'danger')
            except Exception as e:
                flash(f'Unexpected error processing file: {str(e)}', 'danger')

            return redirect(url_for('admin.register_students'))

    # GET — show registration page
    return render_template('admin/register_students.html')

# Create teacher profile
@admin_bp.route('/teachers/create', methods=['GET', 'POST'])
@admin_required
def create_teacher():
    # Get current active session and term
    current_context = mongo.current_context.find_one({'active': True}) or {}
    current_session = get_current_context()['session_name'] or "2025/2026"
    current_term = get_current_context()['term'] or "First"

    if request.method == 'POST':
        name = request.form['name'].strip().title()
        email = request.form['email'].strip().lower()
        phone = request.form['phone'].strip()
        is_primary = request.form.get('is_primary') == 'on'

        if not all([name, email, phone]):
            flash('Name, Email and Phone are required', 'danger')
            return redirect(url_for('admin.create_teacher'))

        existing = mongo.teachers.find_one({
            'email': email,
            'session': current_session,
            'term': current_term
        })
        if existing:
            flash(f'Teacher with this email already exists for this term.', 'danger')
            return redirect(url_for('admin.create_teacher'))

        teacher_data = {
            'name': name,
            'email': email,
            'phone': phone,
            'session': current_session,
            'term': current_term,
            'is_primary': is_primary,
            'date_created': datetime.utcnow()
        }

        mongo.teachers.insert_one(teacher_data)
        flash(f'Teacher "{name}" created successfully for {current_term} Term, {current_session}!', 'success')
        return redirect(url_for('admin.create_teacher'))

    # GET request
    return render_template('admin/create_teacher.html',
                           current_session=current_session,
                           current_term=current_term)


@admin_bp.route('/teachers/assign', methods=['GET', 'POST'])
@admin_required
def assign_teachers():
    # Get current or selected term context
    current_session = get_current_context()['session_name']  # Make dynamic later
    terms = ['First', 'Second', 'Third']
    selected_term = request.form.get('term') or request.args.get('term') or get_current_context()['term']

    # Fetch all active teachers for this term
    teachers = list(mongo.teachers.find({
        'session': current_session,
        'term': selected_term
    }).sort('name', 1))

    # Fetch all classes (assume you have a classes collection or hardcode)
    classes = [doc['name'] for doc in mongo.classes.find().sort('name', 1)]  # Update as needed

    # Available subjects
    subjects = [doc['name'] for doc in mongo.subjects.find().sort('name', 1)]

    if request.method == 'POST':
        action = request.form.get('action')
        teacher_email = request.form.get('teacher_email')
        term = request.form.get('term')
        session_val = current_session

        if action == 'assign_subject':
            subject = request.form.get('subject')
            class_name = request.form.get('class')

            if not all([teacher_email, subject, class_name]):
                flash('All fields required for subject assignment', 'danger')
            else:
                # Check if already assigned
                existing = mongo.subject_assignments.find_one({
                    'teacher_email': teacher_email,
                    'subject': subject,
                    'class': class_name,
                    'session': session_val,
                    'term': term
                })
                if existing:
                    flash(f'{subject} already assigned to this teacher in {class_name}', 'warning')
                else:
                    mongo.subject_assignments.insert_one({
                        'teacher_email': teacher_email,
                        'subject': subject,
                        'class': class_name,
                        'session': session_val,
                        'term': term,
                        'date_assigned': datetime.utcnow()
                    })
                    flash(f'{subject} assigned successfully in {class_name}', 'success')

        elif action == 'assign_class_teacher':
            class_name = request.form.get('class')

            if not all([teacher_email, class_name]):
                flash('Select teacher and class', 'danger')
            else:
                # Remove any previous class teacher for this class/term
                mongo.class_assignments.delete_many({
                    'class': class_name,
                    'session': session_val,
                    'term': term
                })
                # Assign new
                mongo.class_assignments.insert_one({
                    'class': class_name,
                    'teacher_email': teacher_email,
                    'session': session_val,
                    'term': term,
                    'date_assigned': datetime.utcnow()
                })
                flash(f'Class teacher assigned for {class_name}', 'success')

        return redirect(url_for('admin.assign_teachers', term=term))

    # GET — show assignment page
    # Fetch current assignments for display
    subject_assignments = list(mongo.subject_assignments.find({
        'session': current_session,
        'term': selected_term
    }))

    class_assignments = list(mongo.class_assignments.find({
        'session': current_session,
        'term': selected_term
    }))
    class_teacher_map = {ca['class']: ca['teacher_email'] for ca in class_assignments}

    return render_template(
        'admin/assign_teachers.html',
        teachers=teachers,
        classes=classes,
        subjects=subjects,
        current_session=current_session,
        selected_term=selected_term,
        terms=terms,
        subject_assignments=subject_assignments,
        class_teacher_map=class_teacher_map
    )

@admin_bp.route('/term_enrollment', methods=['GET', 'POST'])
@admin_required
def term_enrollment():
    current_session = get_current_context()['session_name']  # Make dynamic later
    terms = ['First', 'Second', 'Third']
    classes = [doc['name'] for doc in mongo.classes.find().sort('name', 1)]

    selected_term = request.form.get('term') or request.args.get('term') or get_current_context()['term']

    if request.method == 'POST':
        selected_students = request.form.getlist('student_select')  # admission numbers
        selected_class = request.form['class']

        enrolled_count = 0
        for adm_no in selected_students:
            student = mongo.students.find_one({'admission_number': adm_no})
            if student:
                # Upsert into term_enrollments
                mongo.term_enrollments.update_one(
                    {
                        'admission_number': adm_no,
                        'session': current_session,
                        'term': selected_term
                    },
                    {'$set': {
                        'name': student['name'],
                        'class': selected_class,
                        'session': current_session,
                        'term': selected_term,
                        'date_enrolled': datetime.utcnow()
                    }},
                    upsert=True
                )
                enrolled_count += 1

        flash(f'Successfully enrolled {enrolled_count} students in {selected_class} for {selected_term} Term!', 'success')
        return redirect(url_for('admin.term_enrollment', term=selected_term))

    # GET — show all students from master list
    all_students = list(mongo.students.find().sort('name', 1))

    # Currently enrolled in selected term
    enrolled_adms = set(
        doc['admission_number'] for doc in mongo.term_enrollments.find({
            'session': current_session,
            'term': selected_term
        })
    )

    return render_template(
        'admin/term_enrollment.html',
        students=all_students,
        enrolled_adms=enrolled_adms,
        classes=classes,
        current_session=current_session,
        selected_term=selected_term,
        terms=terms
    )

@admin_bp.route('/class_students/<class_name>')
@admin_required
def class_students(class_name):
    current_session = get_current_context()['session_name']
    current_term = get_current_context()['term']

    # Get enrollments for this class + term
    enrollments = list(mongo.term_enrollments.find({
        'class': class_name,
        'session': current_session,
        'term': current_term
    }).sort('name', 1))

    students = []
    for enr in enrollments:
        student = mongo.students.find_one({'admission_number': enr.get('admission_number')})
        if student:
            # Merge enrollment + student data
            students.append({
                'admission_number': student['admission_number'],
                'name': student.get('name', enr.get('name', '—')),
                'status': student.get('status', 'active'),
                'results_visible': enr.get('results_visible', True)
            })

    return render_template(
        'admin/class_students.html',
        class_name=class_name,
        students=students,
        current_session=current_session,
        current_term=current_term
    )

@admin_bp.route('/save_student_results', methods=['POST'])
@admin_required
def save_student_results():
    adm_no = request.form.get('adm_no')
    current_session = get_current_context()['session_name']
    current_term = get_current_context()['term']

    # === Save Subject Results (unchanged) ===
    for key in request.form:
        if key.startswith('ca1_'):
            subject = key.split('_')[1]
            ca1 = float(request.form.get(f'ca1_{subject}', 0))
            ca2 = float(request.form.get(f'ca2_{subject}', 0))
            exam = float(request.form.get(f'exam_{subject}', 0))
            total = ca1 + ca2 + exam

            if current_term == 'Third':
                cum1 = float(request.form.get(f'cum1_{subject}', 0))
                cum2 = float(request.form.get(f'cum2_{subject}', 0))
                total = round((cum1 + cum2 + total) / 3, 2)

            mongo.results.update_one(
                {
                    'admission_number': adm_no, 
                    'subject': subject, 
                    'session': current_session, 
                    'term': current_term
                },
                {'$set': {'ca1': ca1, 'ca2': ca2, 'exam': exam, 'total': total}},
                upsert=True
            )

    # === Save Teacher & Principal Comments in student_term_profiles ===
    teacher_comment = request.form.get('teacher_comment', '').strip()
    principal_comment = request.form.get('principal_comment', '').strip()

    mongo.student_term_profiles.update_one(
        {
            'admission_number': adm_no,
            'session': current_session,
            'term': current_term
        },
        {'$set': {
            'class_teacher_comment': teacher_comment,
            'principal_comment': principal_comment,
            'date_updated': datetime.utcnow()
        }},
        upsert=True
    )

    flash('Student results and comments updated successfully!', 'success')
    return redirect(url_for('admin.edit_student', adm_no=adm_no))




@admin_bp.route('/edit_student/<regex:adm_no>')
@admin_required
def edit_student(adm_no):
    current_session = get_current_context()['session_name']
    current_term = get_current_context()['term']

    # Core student data
    student = mongo.students.find_one({'admission_number': adm_no})
    if not student:
        flash('Student not found', 'error')
        return redirect(url_for('admin.manage_students'))

    # Current term enrollment (this is the source of truth for class)
    enrollment = mongo.term_enrollments.find_one({
        'admission_number': adm_no,
        'session': current_session,
        'term': current_term
    })

    # Current term results
    results = list(mongo.results.find({
        'admission_number': adm_no,
        'session': current_session,
        'term': current_term
    }).sort('subject', 1))

    # Comments
    profile = mongo.student_term_profiles.find_one({
        'admission_number': adm_no,
        'session': current_session,
        'term': current_term
    }) or {}

    return render_template(
        'admin/edit_student.html',
        student=student,
        enrollment=enrollment,
        results=results,
        current_session=current_session,
        current_term=current_term,
        teacher_comment=profile.get('class_teacher_comment', ''),
        principal_comment=profile.get('principal_comment', '')
    )
    
@admin_bp.route('/classes')
@admin_required
def classes_overview():
    current_session = get_current_context()['session_name'] # Make dynamic if needed
    current_term = get_current_context()['term']  # Make dynamic

    # Get all distinct classes that have students enrolled this term
    classes = mongo.term_enrollments.distinct('class', {
        'session': current_session,
        'term': current_term
    })

    classes.sort()  # Nice alphabetical order

    return render_template(
        'admin/classes_overview.html',
        classes=classes,
        current_session=current_session,
        current_term=current_term
    )

@admin_bp.route('/subjects/create', methods=['GET', 'POST'])
@admin_required
def create_subject():
    if request.method == 'POST':
        name = request.form.get('name', '').strip()
        code = request.form.get('code', '').strip().upper()
        description = request.form.get('description', '').strip()
        is_active = request.form.get('is_active') == 'on'

        if not name or not code:
            flash('Subject name and code are required', 'danger')
            return redirect(url_for('admin.create_subject'))

        # Check for duplicate code (unique identifier)
        if mongo.db.subjects.find_one({'code': code}):
            flash(f'Subject code "{code}" already exists', 'danger')
            return redirect(url_for('admin.create_subject'))

        mongo.subjects.insert_one({
            'name': name.title(),
            'code': code,
            'description': description,
            'is_active': is_active,
            'date_created': datetime.utcnow()
        })

        flash(f'Subject "{name}" ({code}) created successfully!', 'success')
        return redirect(url_for('admin.subjects_list'))

    return render_template('admin/create_subject.html')

@admin_bp.route('/subjects')
@admin_required
def subjects_list():
    subjects = list(mongo.subjects.find().sort('name', 1))
    return render_template('admin/subjects_list.html', subjects=subjects)


@admin_bp.route('/broadsheet', methods=['GET', 'POST'])
@admin_required
def broadsheet():
    current_session = get_current_context()['session_name']

    if request.method == 'POST':
        class_name = request.form.get('class')
        term = request.form.get('term')
        assessment = request.form.get('assessment')
    
        if not all([class_name, term, assessment]):
            flash('All fields are required', 'danger')
            return redirect(url_for('admin.broadsheet'))
    
        # Students
        students = list(mongo.term_enrollments.find({
            'class': class_name,
            'session': current_session,
            'term': term
        }).sort('name', 1))
    
        if not students:
            flash(f'No students in {class_name} for {term} Term', 'info')
            return redirect(url_for('admin.broadsheet'))
    
        # Subjects that actually have results (important fix)
        subjects = sorted(mongo.results.distinct('subject', {
            'class': class_name,
            'session': current_session,
            'term': term
        }))
    
        # Subject codes
        subject_docs = list(mongo.subjects.find({'name': {'$in': subjects}}, {'name': 1, 'code': 1}))
        subject_map = {doc['name']: doc.get('code', doc['name'][:4].upper()) for doc in subject_docs}
    
        data = []
        subject_totals = {sub: 0 for sub in subjects}
        row_totals = []
    
        for student in students:
            adm_no = student['admission_number']
            row = {'name': student['name'], 'admission_number': adm_no, 'scores': {}}
            row_sum = 0.0
    
            for sub in subjects:
                if assessment == 'cumulative':
                    totals = []
                    for t in ['First', 'Second', 'Third']:
                        r = mongo.results.find_one({
                            'admission_number': adm_no,
                            'subject': sub,
                            'session': current_session,
                            'term': t
                        })
                        if r and r.get('total') is not None:
                            totals.append(r['total'])
                    score = round(sum(totals) / len(totals), 2) if totals else 0
                else:
                    result = mongo.results.find_one({
                        'admission_number': adm_no,
                        'subject': sub,
                        'session': current_session,
                        'term': term
                    })
                    score = result.get(assessment, 0) if result else 0
    
                row['scores'][sub] = score
                row_sum += score
                subject_totals[sub] += score
    
            row['row_total'] = round(row_sum, 2)
            data.append(row)
            row_totals.append(row_sum)
    
        class_averages = {sub: round(subject_totals[sub] / len(data), 2) if data else 0 for sub in subjects}
        overall_class_avg = round(sum(row_totals) / len(row_totals), 2) if row_totals else 0
    
        return render_template(
            'admin/broadsheet.html',
            class_name=class_name,
            term=term,
            assessment=assessment.upper(),
            subjects=subjects,
            subject_map=subject_map,
            students=data,
            class_averages=class_averages,
            overall_class_avg=overall_class_avg,
            current_session=current_session
        )

    # GET - Show form
    classes = sorted(mongo.term_enrollments.distinct('class', {'session': current_session}))
    terms = ['First', 'Second', 'Third']
    assessments = [
        ('ca1', 'CA1'),
        ('ca2', 'CA2'),
        ('exam', 'Exam'),
        ('total', 'Total Score'),
        ('cumulative', 'Cumulative Average')
    ]

    return render_template(
        'admin/broadsheet_form.html',
        classes=classes,
        terms=terms,
        assessments=assessments,
        current_session=current_session
    )


    
# Admin can select subjects for primary schools here
@admin_bp.route('/manage_primary_subjects', methods=['GET', 'POST'])
@admin_required
def manage_primary_subjects():
    if request.method == 'POST':
        class_name = request.form.get('class_name')
        selected_subjects = request.form.getlist('subjects')

        mongo.primary_class_subjects.update_one(
            {'class_name': class_name},
            {'$set': {'subjects': selected_subjects, 'updated_at': datetime.utcnow()}},
            upsert=True
        )
        flash(f'Subjects updated for {class_name}', 'success')
        return redirect(url_for('admin.manage_primary_subjects'))

    primary_classes = ["KG 1", "KG 2", "Nursery 1", "Nursery 2", "Primary 1", "Primary 2", "Primary 3", "Primary 4"]
    all_subjects = sorted([doc['name'] for doc in mongo.subjects.find().sort('name', 1)])

    # Get current subjects per class
    current_settings = {}
    for cls in primary_classes:
        doc = mongo.primary_class_subjects.find_one({'class_name': cls})
        current_settings[cls] = doc['subjects'] if doc else []

    return render_template('admin/manage_primary_subjects.html',
                           primary_classes=primary_classes,
                           all_subjects=all_subjects,
                           current_settings=current_settings)