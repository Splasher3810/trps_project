from datetime import datetime, timedelta
from functools import wraps

from flask import (
    Flask,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import (
    LoginManager,
    UserMixin,
    current_user,
    login_required,
    login_user,
    logout_user,
)
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash


app = Flask(__name__)
app.config["SECRET_KEY"] = "change-this-secret-key"
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///tests.db"
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Войдите в систему для доступа к этой странице."


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(20), nullable=False)  # teacher | student

    attempts = db.relationship("Attempt", back_populates="student", cascade="all, delete-orphan")

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)


class Test(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(200), nullable=False)
    description = db.Column(db.Text, nullable=True)
    time_limit_minutes = db.Column(db.Integer, default=0, nullable=False)
    max_attempts = db.Column(db.Integer, default=1, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    questions = db.relationship(
        "Question", back_populates="test", cascade="all, delete-orphan", order_by="Question.id"
    )
    attempts = db.relationship("Attempt", back_populates="test", cascade="all, delete-orphan")


class Question(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    test_id = db.Column(db.Integer, db.ForeignKey("test.id"), nullable=False)
    text = db.Column(db.Text, nullable=False)
    qtype = db.Column(db.String(30), nullable=False)  # single_choice | multiple_choice | text
    points = db.Column(db.Float, default=1.0, nullable=False)
    correct_text = db.Column(db.String(255), nullable=True)

    test = db.relationship("Test", back_populates="questions")
    options = db.relationship(
        "Option", back_populates="question", cascade="all, delete-orphan", order_by="Option.id"
    )
    answers = db.relationship("Answer", back_populates="question", cascade="all, delete-orphan")


class Option(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    question_id = db.Column(db.Integer, db.ForeignKey("question.id"), nullable=False)
    text = db.Column(db.String(255), nullable=False)
    is_correct = db.Column(db.Boolean, default=False, nullable=False)

    question = db.relationship("Question", back_populates="options")


class Attempt(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    test_id = db.Column(db.Integer, db.ForeignKey("test.id"), nullable=False)
    student_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False)
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    score = db.Column(db.Float, default=0.0, nullable=False)
    total = db.Column(db.Float, default=0.0, nullable=False)

    test = db.relationship("Test", back_populates="attempts")
    student = db.relationship("User", back_populates="attempts")
    answers = db.relationship("Answer", back_populates="attempt", cascade="all, delete-orphan")

    @property
    def is_completed(self) -> bool:
        return self.completed_at is not None


class Answer(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    attempt_id = db.Column(db.Integer, db.ForeignKey("attempt.id"), nullable=False)
    question_id = db.Column(db.Integer, db.ForeignKey("question.id"), nullable=False)
    text_answer = db.Column(db.Text, nullable=True)
    selected_option_ids = db.Column(db.String(255), nullable=True)  # CSV для single/multiple
    is_correct = db.Column(db.Boolean, default=False, nullable=False)
    points_awarded = db.Column(db.Float, default=0.0, nullable=False)

    attempt = db.relationship("Attempt", back_populates="answers")
    question = db.relationship("Question", back_populates="answers")


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def teacher_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not current_user.is_authenticated:
            return login_manager.unauthorized()
        if current_user.role != "teacher":
            flash("Доступ запрещён: только для учителя.", "danger")
            return redirect(url_for("index"))
        return view_func(*args, **kwargs)

    return wrapped_view


def student_required(view_func):
    @wraps(view_func)
    def wrapped_view(*args, **kwargs):
        if not current_user.is_authenticated:
            return login_manager.unauthorized()
        if current_user.role != "student":
            flash("Доступ запрещён: только для учащегося.", "danger")
            return redirect(url_for("index"))
        return view_func(*args, **kwargs)

    return wrapped_view


def calculate_total_points(test: Test) -> float:
    return sum(q.points for q in test.questions)


def parse_option_ids(raw_values):
    values = []
    for value in raw_values:
        try:
            values.append(int(value))
        except (TypeError, ValueError):
            continue
    return values


def grade_attempt(attempt: Attempt, form_data):
    if attempt.is_completed:
        return

    test = attempt.test
    total_points = calculate_total_points(test)
    score = 0.0

    Answer.query.filter_by(attempt_id=attempt.id).delete()

    for question in test.questions:
        answer = Answer(attempt=attempt, question=question)
        points_awarded = 0.0
        is_correct = False
        field_name = f"q_{question.id}"

        if question.qtype == "single_choice":
            selected_raw = form_data.get(field_name)
            selected_ids = parse_option_ids([selected_raw] if selected_raw else [])
            answer.selected_option_ids = ",".join(map(str, selected_ids))

            correct_ids = [opt.id for opt in question.options if opt.is_correct]
            is_correct = len(selected_ids) == 1 and selected_ids == correct_ids
            if is_correct:
                points_awarded = question.points

        elif question.qtype == "multiple_choice":
            selected_raw = form_data.getlist(field_name)
            selected_ids = sorted(parse_option_ids(selected_raw))
            answer.selected_option_ids = ",".join(map(str, selected_ids))

            correct_ids = sorted([opt.id for opt in question.options if opt.is_correct])
            is_correct = selected_ids == correct_ids
            if is_correct:
                points_awarded = question.points

        elif question.qtype == "text":
            user_text = (form_data.get(field_name) or "").strip()
            expected_text = (question.correct_text or "").strip()
            answer.text_answer = user_text
            is_correct = user_text.lower() == expected_text.lower() and expected_text != ""
            if is_correct:
                points_awarded = question.points

        answer.is_correct = is_correct
        answer.points_awarded = points_awarded
        score += points_awarded
        db.session.add(answer)

    attempt.score = score
    attempt.total = total_points
    attempt.completed_at = datetime.utcnow()
    db.session.commit()


@app.route("/")
def index():
    if current_user.is_authenticated:
        if current_user.role == "teacher":
            return redirect(url_for("teacher_dashboard"))
        return redirect(url_for("student_dashboard"))
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""
        role = request.form.get("role") or "student"

        if role not in {"teacher", "student"}:
            flash("Некорректная роль.", "danger")
            return redirect(url_for("register"))

        if not username or not password:
            flash("Имя пользователя и пароль обязательны.", "danger")
            return redirect(url_for("register"))

        existing_user = User.query.filter_by(username=username).first()
        if existing_user:
            flash("Пользователь с таким именем уже существует.", "danger")
            return redirect(url_for("register"))

        user = User(username=username, role=role)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        flash("Регистрация успешна. Теперь войдите в систему.", "success")
        return redirect(url_for("login"))

    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = (request.form.get("username") or "").strip()
        password = request.form.get("password") or ""

        user = User.query.filter_by(username=username).first()
        if user and user.check_password(password):
            login_user(user)
            flash("Вы вошли в систему.", "success")
            return redirect(url_for("index"))

        flash("Неверное имя пользователя или пароль.", "danger")
        return redirect(url_for("login"))

    return render_template("login.html")


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Вы вышли из системы.", "info")
    return redirect(url_for("login"))


@app.route("/teacher/dashboard")
@login_required
@teacher_required
def teacher_dashboard():
    tests = Test.query.order_by(Test.created_at.desc()).all()
    return render_template("teacher_dashboard.html", tests=tests)


@app.route("/teacher/tests/create", methods=["GET", "POST"])
@login_required
@teacher_required
def create_test():
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        description = (request.form.get("description") or "").strip()
        time_limit_minutes = request.form.get("time_limit_minutes") or "0"
        max_attempts = request.form.get("max_attempts") or "1"

        if not title:
            flash("Название теста обязательно.", "danger")
            return redirect(url_for("create_test"))

        try:
            time_limit_minutes = int(time_limit_minutes)
            max_attempts = int(max_attempts)
        except ValueError:
            flash("Ограничение времени и число попыток должны быть целыми числами.", "danger")
            return redirect(url_for("create_test"))

        if time_limit_minutes < 0 or max_attempts < 1:
            flash("Проверьте значения: время >= 0, попытки >= 1.", "danger")
            return redirect(url_for("create_test"))

        new_test = Test(
            title=title,
            description=description,
            time_limit_minutes=time_limit_minutes,
            max_attempts=max_attempts,
        )
        db.session.add(new_test)
        db.session.commit()
        flash("Тест создан.", "success")
        return redirect(url_for("teacher_dashboard"))

    return render_template("create_test.html")


@app.route("/teacher/tests/<int:test_id>/edit", methods=["GET", "POST"])
@login_required
@teacher_required
def edit_test(test_id):
    test = Test.query.get_or_404(test_id)
    if request.method == "POST":
        title = (request.form.get("title") or "").strip()
        description = (request.form.get("description") or "").strip()
        time_limit_minutes = request.form.get("time_limit_minutes") or "0"
        max_attempts = request.form.get("max_attempts") or "1"

        if not title:
            flash("Название теста обязательно.", "danger")
            return redirect(url_for("edit_test", test_id=test.id))

        try:
            time_limit_minutes = int(time_limit_minutes)
            max_attempts = int(max_attempts)
        except ValueError:
            flash("Ограничение времени и число попыток должны быть целыми числами.", "danger")
            return redirect(url_for("edit_test", test_id=test.id))

        if time_limit_minutes < 0 or max_attempts < 1:
            flash("Проверьте значения: время >= 0, попытки >= 1.", "danger")
            return redirect(url_for("edit_test", test_id=test.id))

        test.title = title
        test.description = description
        test.time_limit_minutes = time_limit_minutes
        test.max_attempts = max_attempts
        db.session.commit()
        flash("Тест обновлён.", "success")
        return redirect(url_for("teacher_dashboard"))

    return render_template("edit_test.html", test=test)


@app.route("/teacher/tests/<int:test_id>/delete", methods=["POST"])
@login_required
@teacher_required
def delete_test(test_id):
    test = Test.query.get_or_404(test_id)
    db.session.delete(test)
    db.session.commit()
    flash("Тест удалён вместе со всеми связанными данными.", "warning")
    return redirect(url_for("teacher_dashboard"))


def _validate_question_payload(form_data):
    text = (form_data.get("text") or "").strip()
    qtype = form_data.get("qtype")
    points_raw = form_data.get("points") or "1"

    if qtype not in {"single_choice", "multiple_choice", "text"}:
        return None, "Некорректный тип вопроса."
    if not text:
        return None, "Текст вопроса обязателен."

    try:
        points = float(points_raw)
    except ValueError:
        return None, "Баллы должны быть числом."
    if points <= 0:
        return None, "Баллы должны быть больше 0."

    payload = {
        "text": text,
        "qtype": qtype,
        "points": points,
        "correct_text": None,
        "options": [],
    }

    if qtype == "text":
        correct_text = (form_data.get("correct_text") or "").strip()
        if not correct_text:
            return None, "Для текстового вопроса нужен эталонный ответ."
        payload["correct_text"] = correct_text
    else:
        option_texts = form_data.getlist("option_text[]")
        correct_indices = set(form_data.getlist("option_correct[]"))

        prepared = []
        for idx, option_text in enumerate(option_texts):
            clean_text = option_text.strip()
            if clean_text:
                prepared.append((idx, clean_text))

        if len(prepared) < 2:
            return None, "Для вариантов выбора добавьте минимум 2 непустых варианта."

        options = []
        for idx, clean_text in prepared:
            options.append({"text": clean_text, "is_correct": str(idx) in correct_indices})

        correct_count = sum(1 for opt in options if opt["is_correct"])
        if qtype == "single_choice" and correct_count != 1:
            return None, "Для одиночного выбора должен быть ровно 1 правильный вариант."
        if qtype == "multiple_choice" and correct_count < 1:
            return None, "Для множественного выбора должен быть хотя бы 1 правильный вариант."

        payload["options"] = options

    return payload, None


@app.route("/teacher/tests/<int:test_id>/questions/add", methods=["GET", "POST"])
@login_required
@teacher_required
def add_question(test_id):
    test = Test.query.get_or_404(test_id)
    if request.method == "POST":
        payload, error = _validate_question_payload(request.form)
        if error:
            flash(error, "danger")
            return redirect(url_for("add_question", test_id=test.id))

        question = Question(
            test=test,
            text=payload["text"],
            qtype=payload["qtype"],
            points=payload["points"],
            correct_text=payload["correct_text"],
        )
        db.session.add(question)
        db.session.flush()

        for option_data in payload["options"]:
            db.session.add(
                Option(
                    question=question,
                    text=option_data["text"],
                    is_correct=option_data["is_correct"],
                )
            )

        db.session.commit()
        flash("Вопрос добавлен.", "success")
        return redirect(url_for("edit_test", test_id=test.id))

    return render_template("add_question.html", test=test)


@app.route("/teacher/questions/<int:question_id>/edit", methods=["GET", "POST"])
@login_required
@teacher_required
def edit_question(question_id):
    question = Question.query.get_or_404(question_id)
    test = question.test

    if request.method == "POST":
        payload, error = _validate_question_payload(request.form)
        if error:
            flash(error, "danger")
            return redirect(url_for("edit_question", question_id=question.id))

        question.text = payload["text"]
        question.qtype = payload["qtype"]
        question.points = payload["points"]
        question.correct_text = payload["correct_text"]

        for old_opt in list(question.options):
            db.session.delete(old_opt)
        db.session.flush()

        for option_data in payload["options"]:
            db.session.add(
                Option(
                    question=question,
                    text=option_data["text"],
                    is_correct=option_data["is_correct"],
                )
            )

        db.session.commit()
        flash("Вопрос обновлён.", "success")
        return redirect(url_for("edit_test", test_id=test.id))

    return render_template("edit_question.html", test=test, question=question)


@app.route("/teacher/questions/<int:question_id>/delete", methods=["POST"])
@login_required
@teacher_required
def delete_question(question_id):
    question = Question.query.get_or_404(question_id)
    test_id = question.test_id
    db.session.delete(question)
    db.session.commit()
    flash("Вопрос удалён.", "warning")
    return redirect(url_for("edit_test", test_id=test_id))


@app.route("/student/dashboard")
@login_required
@student_required
def student_dashboard():
    all_tests = Test.query.order_by(Test.created_at.desc()).all()
    available_tests = []
    for test in all_tests:
        completed_count = Attempt.query.filter_by(
            test_id=test.id,
            student_id=current_user.id,
        ).filter(Attempt.completed_at.isnot(None)).count()
        if completed_count < test.max_attempts:
            available_tests.append(test)
    return render_template("student_dashboard.html", tests=available_tests)


@app.route("/tests/<int:test_id>/start", methods=["POST"])
@login_required
@student_required
def start_test(test_id):
    test = Test.query.get_or_404(test_id)

    completed_count = Attempt.query.filter_by(
        test_id=test.id, student_id=current_user.id
    ).filter(Attempt.completed_at.isnot(None)).count()
    if completed_count >= test.max_attempts:
        flash("Количество попыток исчерпано.", "danger")
        return redirect(url_for("student_dashboard"))

    in_progress = Attempt.query.filter_by(
        test_id=test.id,
        student_id=current_user.id,
        completed_at=None,
    ).first()
    if in_progress:
        flash("У вас уже есть незавершённая попытка этого теста.", "warning")
        return redirect(url_for("take_test", attempt_id=in_progress.id))

    attempt = Attempt(test=test, student=current_user)
    db.session.add(attempt)
    db.session.commit()
    return redirect(url_for("take_test", attempt_id=attempt.id))


@app.route("/attempts/<int:attempt_id>/take", methods=["GET", "POST"])
@login_required
@student_required
def take_test(attempt_id):
    attempt = Attempt.query.get_or_404(attempt_id)

    if attempt.student_id != current_user.id:
        flash("Доступ запрещён.", "danger")
        return redirect(url_for("student_dashboard"))

    if attempt.is_completed:
        return redirect(url_for("result", attempt_id=attempt.id))

    test = attempt.test
    if not test.questions:
        flash("Тест пока не содержит вопросов.", "warning")
        return redirect(url_for("student_dashboard"))

    expired = False
    end_time = None
    seconds_left = None
    if test.time_limit_minutes > 0:
        end_time = attempt.started_at + timedelta(minutes=test.time_limit_minutes)
        remaining = int((end_time - datetime.utcnow()).total_seconds())
        seconds_left = max(remaining, 0)
        expired = seconds_left == 0

    if request.method == "POST" or expired:
        grade_attempt(attempt, request.form)
        if expired and request.method != "POST":
            flash("Время вышло. Тест завершён автоматически.", "warning")
        else:
            flash("Тест завершён.", "success")
        return redirect(url_for("result", attempt_id=attempt.id))

    return render_template(
        "take_test.html",
        attempt=attempt,
        test=test,
        seconds_left=seconds_left,
        end_time=end_time,
    )


@app.route("/attempts/<int:attempt_id>/result")
@login_required
def result(attempt_id):
    attempt = Attempt.query.get_or_404(attempt_id)

    if current_user.role == "student" and attempt.student_id != current_user.id:
        flash("Доступ запрещён.", "danger")
        return redirect(url_for("student_dashboard"))
    if current_user.role not in {"student", "teacher"}:
        flash("Доступ запрещён.", "danger")
        return redirect(url_for("index"))

    percent = 0.0
    if attempt.total > 0:
        percent = (attempt.score / attempt.total) * 100
    return render_template("result.html", attempt=attempt, percent=percent)


@app.route("/teacher/tests/<int:test_id>/results")
@login_required
@teacher_required
def test_results(test_id):
    test = Test.query.get_or_404(test_id)
    attempts = (
        Attempt.query.filter_by(test_id=test.id)
        .filter(Attempt.completed_at.isnot(None))
        .order_by(Attempt.completed_at.desc())
        .all()
    )
    return render_template("test_results.html", test=test, attempts=attempts)


@app.route("/teacher/attempts")
@login_required
@teacher_required
def all_attempts():
    attempts = Attempt.query.filter(Attempt.completed_at.isnot(None)).order_by(Attempt.completed_at.desc()).all()
    return render_template("test_results.html", test=None, attempts=attempts)


@app.route("/teacher/attempts/<int:attempt_id>")
@login_required
@teacher_required
def attempt_details(attempt_id):
    attempt = Attempt.query.get_or_404(attempt_id)
    answers_map = {ans.question_id: ans for ans in attempt.answers}
    return render_template("attempt_details.html", attempt=attempt, answers_map=answers_map)


with app.app_context():
    db.create_all()


if __name__ == "__main__":
    app.run(debug=True)
