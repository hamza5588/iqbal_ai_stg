"""Admin-only student performance report and Analytics APIs."""

import gzip

from flask import Blueprint, jsonify, request, send_file, session

from app.rbac.decorators import admin_section_required
from app.services.live_analytics_service import live_analytics
from app.services.student_reporting_service import (
    build_report,
    classify_assessment,
    export_report,
    reporting_options,
)
from app.utils.db import get_db


bp = Blueprint("student_reporting", __name__, url_prefix="/admin")


@bp.after_request
def private_report_response(response):
    response.headers["Cache-Control"] = "no-store"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _body():
    if not request.is_json:
        raise ValueError("JSON request required.")
    return request.get_json(silent=True) or {}


@bp.get("/student-reporting/options")
@admin_section_required("student-reports")
def report_options():
    try:
        return jsonify(success=True, **reporting_options(get_db(), request.args.get("cohort")))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@bp.put("/student-reporting/assessments/<int:assessment_id>/classification")
@admin_section_required("student-reports")
def report_classification(assessment_id):
    db = get_db()
    try:
        body = _body()
        result = classify_assessment(
            db, assessment_id, body.get("cohort"), body.get("test_type"),
            body.get("followup_order"), session["user_id"],
        )
        db.commit()
        return jsonify(success=True, classification=result)
    except ValueError as exc:
        db.rollback()
        return jsonify(error=str(exc)), 400
    except Exception:
        db.rollback()
        raise


@bp.post("/student-reporting/preview")
@admin_section_required("student-reports")
def report_preview():
    try:
        report = build_report(get_db(), _body())
        timing = report.get("time_tracking") or {}
        students_timing = timing.get("students") or []
        return jsonify(
            success=True,
            filters=report["filters"], matching_students=report["matching_students"],
            attempts=report["attempts"], average_score=report["average_score"],
            topic_rows=report["topic_rows"], warnings=report["warnings"],
            diagnostics=report["diagnostics"],
            attempt_rule=report["attempt_rule"], metric_rules=report["metric_rules"],
            files=[{"filename": item["filename"], "rows": len(item.get("results") or []),
                    "question_rows": len(item.get("rows") or []),
                    "test_type": item["test_type"],
                    "test_date": item["test_date"].isoformat(),
                    "assessment_ids": list(item.get("assessment_ids") or ([item["assessment_id"]] if item.get("assessment_id") else [])),
                    "title": item.get("title") or ""} for item in report["files"]],
            time_tracking={
                "sources": timing.get("sources") or {},
                "student_count": len(students_timing),
                "students": [
                    {
                        "student_id": s.get("student_id"),
                        "name": s.get("name"),
                        "email": s.get("email"),
                        "learning_chat_seconds": s.get("learning_chat_seconds"),
                        "learning_chat_hms": s.get("learning_chat_hms"),
                        "ai_guided_practice_seconds": s.get("ai_guided_practice_seconds"),
                        "ai_guided_practice_hms": s.get("ai_guided_practice_hms"),
                        "quiz_count": len(s.get("quizzes") or []),
                        "quizzes": [
                            {
                                "attempt_id": q.get("attempt_id"),
                                "test_type": q.get("test_type"),
                                "test_date": q.get("test_date"),
                                "wall_clock_seconds": q.get("wall_clock_seconds"),
                                "wall_clock_minutes": q.get("wall_clock_minutes"),
                                "question_dwell_total_seconds": q.get("question_dwell_total_seconds"),
                                "question_count": len(q.get("questions") or []),
                                "learning_chat_seconds": q.get("learning_chat_seconds"),
                                "ai_guided_practice_seconds": q.get("ai_guided_practice_seconds"),
                            }
                            for q in (s.get("quizzes") or [])
                        ],
                    }
                    for s in students_timing
                ],
            },
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@bp.post("/student-reporting/export")
@admin_section_required("student-reports")
def report_export():
    try:
        report = build_report(get_db(), _body())
        stream, filename, mimetype = export_report(report)
        return send_file(stream, as_attachment=True, download_name=filename, mimetype=mimetype, max_age=0)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400


@bp.get("/analytics/data")
@admin_section_required("analytics")
def analytics_data():
    """Everything the Analytics page shows, straight from the database (no file upload)."""
    try:
        payload = live_analytics(get_db(), request.args.get("start"), request.args.get("end"))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    response = jsonify(success=True, **payload)
    # A whole year of answers is several MB of text that shrinks about ten times.
    if "gzip" in request.headers.get("Accept-Encoding", "").lower() and len(response.get_data()) > 10_000:
        response.set_data(gzip.compress(response.get_data(), 5))
        response.headers["Content-Encoding"] = "gzip"
        response.headers["Vary"] = "Accept-Encoding"
    return response
