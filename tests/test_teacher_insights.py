"""Teacher Full Analysis (teacher_insights_service + routes + the reference engine).

In-memory SQLite; no LLM, no network. Checks the dataset the page's engine reads
(population, blanks, first diagnostic attempt, learning-time periods), class
ownership, the "Done" ticks, that building the dataset writes nothing, the JSON
routes, and - when Node is installed - that the unchanged reference engine
computes the expected numbers from this dataset.
"""
import json
import os
import shutil
import subprocess
from datetime import datetime, timedelta

import pytest
from flask import Flask
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.models.database_models import User
from app.models.lms_models import (
    AIGPSession,
    AIGPSessionItem,
    Assessment,
    AssessmentAttempt,
    AssessmentQuestion,
    Assignment,
    AssignmentSubmission,
    AttemptAnswer,
    Base,
    ClassEnrollment,
    DeficiencyChatSession,
    GuidedPracticeAttempt,
    Question,
    QuestionTaxonomy,
    SchoolClass,
    Subtopic,
    TeacherActionStatus,
    Topic,
)

TEACHER, OTHER_TEACHER = 9301, 9302
A, B, C, D, OUTSIDER = 701, 702, 703, 704, 705
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENGINE = os.path.join(ROOT, "static", "teacher", "insights", "teacher-analytics-engine.js")


@pytest.fixture()
def s(monkeypatch):
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    session = sessionmaker(bind=engine)()
    import app.utils.db as db_mod

    monkeypatch.setattr(db_mod, "get_session_factory", lambda: (lambda: session))
    app = Flask(__name__)
    with app.app_context():
        yield session
    session.close()


def _questions(s, quiz, n, prefix):
    opts = json.dumps([{"label": L, "text": t} for L, t in zip("ABCD", ["1", "2", "3", "4"])])
    ids = []
    for i in range(n):
        q = Question(question_text=f"{prefix} question {i + 1}", options_json=opts, correct_option_index=0)
        s.add(q)
        s.flush()
        s.add(AssessmentQuestion(assessment_id=quiz.id, question_id=q.id, sort_order=i))
        ids.append(q.id)
    return ids


def _attempt(s, sid, quiz, qids, picks, when, assignment=None, minutes=10):
    correct = sum(1 for c in picks if c == 0)
    att = AssessmentAttempt(student_id=sid, assessment_id=quiz.id, assignment_id=assignment.id if assignment else None,
                            status="submitted", score=correct, max_score=len(qids),
                            started_at=when, submitted_at=when + timedelta(minutes=minutes))
    s.add(att)
    s.flush()
    for qid, c in zip(qids, picks):
        if c == "missing":
            continue  # no answer row at all
        s.add(AttemptAnswer(attempt_id=att.id, question_id=qid, selected_option_index=c,
                            is_correct=None if c is None else c == 0))
    if assignment is not None:
        s.add(AssignmentSubmission(assignment_id=assignment.id, student_id=sid, attempt_id=att.id,
                                   status="submitted", submitted_at=att.submitted_at))
    return att


def _seed(s):
    for uid, name, role in [(TEACHER, "teach", "teacher"), (OTHER_TEACHER, "other", "teacher"),
                            (A, "alia", "student"), (B, "bilal", "student"), (C, "chand", "student"),
                            (D, "dua", "student"), (OUTSIDER, "outsider", "student")]:
        s.add(User(id=uid, username=name, useremail=f"{name}@example.test", password="x", groq_api_key="",
                   class_standard="9", medium="English", role=role, full_name=name.title()))
    klass = SchoolClass(teacher_id=TEACHER, name="9 Blue", join_code="INS00001", grade_level="9")
    s.add(klass)
    s.flush()
    for sid in (A, B, C, D):
        s.add(ClassEnrollment(class_id=klass.id, student_id=sid))
    algebra = Topic(name="Algebra", slug="algebra", subject="Mathematics")
    s.add(algebra)
    s.flush()
    linear = Subtopic(domain_topic_id=algebra.id, grade_level="9", canonical_name="Linear Equations",
                      name_key="linear equations")
    s.add(linear)
    s.flush()

    # Diagnostic on 1 Nov (PK); A retakes it later - only the first attempt counts.
    diag = Assessment(title="Diagnostic test", assessment_type="diagnostic", status="published")
    s.add(diag)
    s.flush()
    dq = _questions(s, diag, 2, "Diag")
    nov1 = datetime(2026, 11, 1, 6, 0)
    _attempt(s, A, diag, dq, [0, 1], nov1)
    _attempt(s, A, diag, dq, [0, 0], nov1 + timedelta(days=3))
    _attempt(s, B, diag, dq, [1, 1], nov1)
    _attempt(s, OUTSIDER, diag, dq, [0, 0], nov1)

    # Quiz assignment on 1 Dec; C skips Q3 (no option) and has no row for Q4.
    quiz = Assessment(title="Algebra quiz", assessment_type="quiz", status="published", created_by=TEACHER)
    s.add(quiz)
    s.flush()
    qq = _questions(s, quiz, 4, "Quiz")
    for qid in qq[:2]:
        s.add(QuestionTaxonomy(question_id=qid, domain_topic_id=algebra.id, subtopic_id=linear.id,
                               mapping_status="resolved", grade_level="9"))
    assignment = Assignment(teacher_id=TEACHER, class_id=klass.id, quiz_id=quiz.id, title="Algebra quiz",
                            status="published")
    draft = Assignment(teacher_id=TEACHER, class_id=klass.id, quiz_id=quiz.id, title="Draft copy", status="draft")
    untaken = Assignment(teacher_id=TEACHER, class_id=klass.id, quiz_id=quiz.id, title="Not taken yet",
                         status="published")
    s.add_all([assignment, draft, untaken])
    s.flush()
    dec1 = datetime(2026, 12, 1, 6, 0)
    _attempt(s, A, quiz, qq, [0, 0, 0, 0], dec1, assignment)
    _attempt(s, B, quiz, qq, [0, 1, 2, 0], dec1, assignment)
    _attempt(s, C, quiz, qq, [1, 1, None, "missing"], dec1, assignment, minutes=1)
    s.add(AssignmentSubmission(assignment_id=assignment.id, student_id=D, status="not_started"))

    # Learning time: before the diagnostic, between the two, and after the quiz (not counted).
    s.add(DeficiencyChatSession(student_id=A, status="completed",
                                questions_json=json.dumps([{"time_spent_seconds": 600}, {"time_spent_seconds": 300}]),
                                updated_at=datetime(2026, 11, 20, 8, 0)))
    s.add(GuidedPracticeAttempt(student_id=A, bank_item_id=1, status="answered", answered_at=datetime(2026, 10, 30, 8, 0),
                                time_spent_seconds=120))
    sess = AIGPSession(student_id=B, version_id=1, topic_id=1)
    s.add(sess)
    s.flush()
    s.add(AIGPSessionItem(session_id=sess.id, question_id=1, position=1, answered_at=datetime(2026, 11, 25, 8, 0),
                          time_spent_seconds=1200))
    s.add(AIGPSessionItem(session_id=sess.id, question_id=2, position=2, answered_at=datetime(2026, 12, 5, 8, 0),
                          time_spent_seconds=900))
    s.commit()
    return klass, assignment, diag, dq, qq


def test_dataset_contract_and_numbers(s):
    from app.services.lms.teacher_insights_service import build_class_dataset

    klass, assignment, diag, dq, qq = _seed(s)
    d = build_class_dataset(klass.id, TEACHER)
    cid = str(klass.id)
    assert d["classes"] == [{"class_id": cid, "class_name": "9 Blue", "teacher_id": str(TEACHER)}]
    assert d["teachers"][0]["teacher_name"] == "Teach"
    assert sorted(x["student_id"] for x in d["students"]) == [str(x) for x in (A, B, C, D)]  # no outsider

    quizzes = {q["quiz_id"]: q for q in d["quizzes"]}
    qa, qd = f"A{assignment.id}", f"D{diag.id}"
    assert set(quizzes) == {qa, qd}  # the draft and the not-yet-taken assignments are left out
    assert quizzes[qd] == {"quiz_id": qd, "title": "Diagnostic test", "quiz_date": "2026-11-01",
                           "total_questions": 2, "is_diagnostic": True}
    assert quizzes[qa]["quiz_date"] == "2026-12-01" and quizzes[qa]["total_questions"] == 4
    assert {(x["quiz_id"], x["class_id"]) for x in d["quiz_assignments"]} == {(qa, cid), (qd, cid)}

    atts = {(a["quiz_id"], a["student_id"]): a for a in d["attempts"]}
    assert set(atts) == {(qa, str(A)), (qa, str(B)), (qa, str(C)), (qd, str(A)), (qd, str(B))}
    assert atts[(qd, str(A))]["reported_correct"] == 1  # the first diagnostic attempt, not the retake
    assert atts[(qa, str(C))]["time_taken_min"] == 1.0

    resp = [r for r in d["responses"] if r["attempt_id"] == atts[(qa, str(C))]["attempt_id"]]
    assert len(resp) == 4  # one row per question shown, even without an answer row
    assert [r["selected_option"] for r in resp] == ["B", "B", None, None]
    assert not any(r["is_correct"] for r in resp)

    qrows = {r["question_id"]: r for r in d["questions"] if r["quiz_id"] == qa}
    assert sorted(r["question_no"] for r in qrows.values()) == [1, 2, 3, 4]
    first = next(r for r in qrows.values() if r["question_no"] == 1)
    assert (first["domain"], first["topic"], first["correct_option"]) == (None, "Linear Equations", "A") or \
        (first["domain"], first["topic"], first["correct_option"]) == ("Algebra", "Linear Equations", "A")
    assert next(r for r in qrows.values() if r["question_no"] == 4)["topic"] is None

    use = {(u["student_id"], u["period_end_quiz_id"]): u for u in d["learning_usage"]}
    assert len(use) == 8  # 4 students x 2 quiz periods
    assert use[(str(A), qd)]["ai_practice_min"] == 2.0 and use[(str(A), qd)]["learning_chat_min"] == 0
    assert use[(str(A), qa)]["learning_chat_min"] == 15.0
    assert use[(str(B), qa)]["ai_practice_min"] == 20.0  # the 5 Dec practice is after the quiz
    assert use[(str(D), qa)] == {"student_id": str(D), "period_end_quiz_id": qa, "period_end_date": "2026-12-01",
                                 "learning_chat_min": 0, "ai_practice_min": 0}
    assert d["action_status"] == []


def test_dataset_is_read_only_and_owner_only(s):
    from app.services.lms.exceptions import LMSValidationError
    from app.services.lms.teacher_insights_service import build_class_dataset, list_classes

    klass, *_ = _seed(s)
    counts = [s.query(m).count() for m in (AssessmentAttempt, AttemptAnswer, AssignmentSubmission, QuestionTaxonomy,
                                           TeacherActionStatus)]
    build_class_dataset(klass.id, TEACHER)
    assert counts == [s.query(m).count() for m in (AssessmentAttempt, AttemptAnswer, AssignmentSubmission,
                                                   QuestionTaxonomy, TeacherActionStatus)]
    with pytest.raises(LMSValidationError):
        build_class_dataset(klass.id, OTHER_TEACHER)
    assert list_classes(OTHER_TEACHER) == []
    assert [c["class_name"] for c in list_classes(TEACHER)] == ["9 Blue"]


def test_action_status_upsert(s):
    from app.services.lms.exceptions import LMSValidationError
    from app.services.lms.teacher_insights_service import build_class_dataset, save_action_status

    klass, assignment, *_ = _seed(s)
    key = f"A{assignment.id}|reteach|Algebra|Pupil's \"tricky\" topic"
    save_action_status(klass.id, TEACHER, {"action_key": key, "status": "done", "done_at": "2026-12-02T10:00",
                                           "quiz_id": f"A{assignment.id}"})
    save_action_status(klass.id, TEACHER, {"action_key": key, "status": "done", "done_at": "2026-12-03"})
    rows = build_class_dataset(klass.id, TEACHER)["action_status"]
    assert rows == [{"class_id": str(klass.id), "quiz_id": None, "action_key": key, "status": "done",
                     "done_at": "2026-12-03"}]
    save_action_status(klass.id, TEACHER, {"action_key": key, "status": "todo", "done_at": "2026-12-04"})
    assert s.query(TeacherActionStatus).one().done_at is None
    with pytest.raises(ValueError):
        save_action_status(klass.id, TEACHER, {"action_key": key, "status": "maybe"})
    with pytest.raises(ValueError):
        save_action_status(klass.id, TEACHER, {"action_key": "", "status": "done"})
    with pytest.raises(LMSValidationError):
        save_action_status(klass.id, OTHER_TEACHER, {"action_key": key, "status": "done"})


def test_json_routes(s):
    from app.routes.teacher_insights_routes import bp

    klass, assignment, *_ = _seed(s)
    app = Flask(__name__)
    app.secret_key = "test"
    app.register_blueprint(bp)
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"], sess["role"] = TEACHER, "teacher"
    r = client.get("/api/teacher-insights/classes")
    assert r.status_code == 200 and r.get_json()[0]["class_id"] == str(klass.id)
    r = client.get(f"/api/teacher-insights/classes/{klass.id}/dataset")
    assert r.status_code == 200 and len(r.get_json()["quizzes"]) == 2
    r = client.put(f"/api/teacher-insights/classes/{klass.id}/action-status",
                   json={"action_key": "k", "status": "done", "done_at": "2026-12-02"})
    assert r.status_code == 200 and r.get_json()["status"] == "done"
    assert client.put(f"/api/teacher-insights/classes/{klass.id}/action-status", json={}).status_code == 400

    with client.session_transaction() as sess:
        sess["user_id"], sess["role"] = OTHER_TEACHER, "teacher"
    assert client.get(f"/api/teacher-insights/classes/{klass.id}/dataset").status_code == 403
    with client.session_transaction() as sess:
        sess["user_id"], sess["role"] = A, "student"
    assert client.get(f"/api/teacher-insights/classes/{klass.id}/dataset").status_code == 403


def test_ai_suggestions_uses_context_as_data(s, monkeypatch):
    import app.utils.groq_rate_limit as rl
    import app.utils.llm_factory as lf
    from app.services.lms.teacher_insights_service import ai_suggestions

    klass, *_ = _seed(s)
    seen = {}

    class FakeLLM:
        def invoke(self, messages):
            seen["messages"] = messages
            return type("R", (), {"content": 'Here you go: {"topics":[{"topic":"Linear Equations",'
                                             '"practice_questions":["$x+1=2$"]}],"general_tip":"Go slow."}'})()

    monkeypatch.setattr(lf, "get_chat_model", lambda **kw: FakeLLM())
    monkeypatch.setattr(rl, "invoke_with_groq_rate_limit", lambda fn, **kw: fn())
    out = ai_suggestions(klass.id, TEACHER, {"quiz": "Algebra quiz", "weak_topics": [{"topic": "Linear Equations"}]})
    assert out["topics"][0]["topic"] == "Linear Equations" and out["general_tip"] == "Go slow."
    assert '"weak_topics"' in seen["messages"][1][1] and "Reply in English" in seen["messages"][1][1]
    with pytest.raises(ValueError):
        ai_suggestions(klass.id, TEACHER, "not a dict")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_reference_engine_reads_the_dataset(s, tmp_path):
    from app.services.lms.teacher_insights_service import build_class_dataset

    klass, assignment, diag, *_ = _seed(s)
    data = tmp_path / "data.json"
    data.write_text(json.dumps(build_class_dataset(klass.id, TEACHER)), encoding="utf-8")
    script = tmp_path / "run.js"
    script.write_text(
        "const TA=require(process.argv[2]);const d=JSON.parse(require('fs').readFileSync(process.argv[3],'utf8'));"
        "const cid=d.classes[0].class_id;const out={home:TA.classHome(d,cid),trends:TA.classTrends(d,{classIds:[cid]}),"
        "quiz:d.quizzes.map(q=>TA.quizAnalytics(d,q.quiz_id,{classIds:[cid]})),"
        "students:d.students.map(x=>TA.studentReport(d,x.student_id))};"
        "out.quiz.forEach(A=>TA.aiSuggestionPrompt(A,{language:'en'}));console.log(JSON.stringify(out));",
        encoding="utf-8")
    run = subprocess.run(["node", str(script), ENGINE, str(data)], capture_output=True, text=True, encoding="utf-8", timeout=60)
    assert run.returncode == 0, run.stderr
    out = json.loads(run.stdout)
    quiz = next(x for x in out["quiz"] if x["meta"]["quiz_id"] == f"A{assignment.id}")
    o = quiz["overview"]
    assert (o["students_expected"], o["students_attempted"], o["average_score_pct"]) == (4, 3, 50.0)  # 100, 50, 0
    assert o["unanswered_responses"] == 2 and [f["student_name"] for f in o["fast_finishers"]] == ["Chand"]
    assert [x["student_name"] for x in quiz["not_attempted"]] == ["Dua"]
    assert {t["topic"] for t in quiz["subtopics"]} == {"Linear Equations", "(no topic recorded)"}
    trends = out["trends"]
    assert [t["average_score_pct"] for t in trends["timeline"]] == [25.0, 50.0]
    alia = next(x for x in out["students"] if x["student"]["student_name"] == "Alia")
    assert [q["score_pct"] for q in alia["quizzes"]] == [50.0, 100.0]
    assert alia["quizzes"][1]["learning_chat_min"] == 15.0
    assert out["home"]["quizzes"][0]["quiz_id"] == f"A{assignment.id}"  # latest first
