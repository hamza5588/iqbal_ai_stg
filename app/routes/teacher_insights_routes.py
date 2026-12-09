"""Teacher "Full Analysis" page and its API (one class of the signed-in teacher at a time).

Page:  GET /teacher/insights[?class_id=..&embed=1]   (also shown inside Class Analytics)
API:   GET  /api/teacher-insights/classes
       GET  /api/teacher-insights/classes/<id>/dataset
       PUT  /api/teacher-insights/classes/<id>/action-status
       POST /api/teacher-insights/classes/<id>/quizzes/<quiz_id>/ai-suggestions
Responses are plain JSON (the page's engine reads the dataset as-is).
"""
import logging

from flask import Blueprint, jsonify, render_template, request, session

from app.rbac.permissions import Permissions, has_permission
from app.services.lms import teacher_insights_service as svc
from app.services.lms.exceptions import LMSValidationError
from app.utils.auth import login_required
from app.utils.decorators import teacher_required

logger = logging.getLogger(__name__)
bp = Blueprint("teacher_insights", __name__)
API = "/api/teacher-insights"


def _uid() -> int:
    return int(session["user_id"])


def _denied():
    if not has_permission(session.get("role", "student"), Permissions.VIEW_CLASS_PERFORMANCE):
        return jsonify({"error": "Forbidden"}), 403
    return None


@bp.route("/teacher/insights")
@login_required
@teacher_required
def page():
    return render_template("teacher/insights.html", embed=request.args.get("embed") == "1",
                           class_id=request.args.get("class_id", ""))


@bp.route(f"{API}/classes", methods=["GET"])
@login_required
def classes():
    denied = _denied()
    if denied:
        return denied
    return jsonify(svc.list_classes(_uid()))


@bp.route(f"{API}/classes/<int:class_id>/dataset", methods=["GET"])
@login_required
def dataset(class_id: int):
    denied = _denied()
    if denied:
        return denied
    try:
        return jsonify(svc.build_class_dataset(class_id, _uid()))
    except LMSValidationError:
        return jsonify({"error": "Not authorized"}), 403
    except Exception:
        logger.exception("teacher insights dataset failed (class %s)", class_id)
        return jsonify({"error": "Could not load the analysis"}), 500


@bp.route(f"{API}/classes/<int:class_id>/action-status", methods=["PUT"])
@login_required
def action_status(class_id: int):
    denied = _denied()
    if denied:
        return denied
    try:
        return jsonify(svc.save_action_status(class_id, _uid(), request.get_json(silent=True) or {}))
    except LMSValidationError:
        return jsonify({"error": "Not authorized"}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 400


@bp.route(f"{API}/classes/<int:class_id>/quizzes/<quiz_id>/ai-suggestions", methods=["POST"])
@login_required
def ai_suggestions(class_id: int, quiz_id: str):
    denied = _denied()
    if denied:
        return denied
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(svc.ai_suggestions(class_id, _uid(), body.get("context"), body.get("language", "en")))
    except LMSValidationError:
        return jsonify({"error": "Not authorized"}), 403
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception:
        logger.exception("teacher insights AI suggestions failed (class %s, quiz %s)", class_id, quiz_id)
        return jsonify({"error": "The AI is busy right now. Please try again in a minute."}), 503
