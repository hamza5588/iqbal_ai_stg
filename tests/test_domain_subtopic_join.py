"""Domain mastery cards and subtopic scores must join even when Domain ids drifted."""
from app.services.lms import learning_path_service as lps
from app.services.lms.topic_resolver import domain_match_key


def test_domain_match_key_strips_echoed_unit_suffix():
    assert domain_match_key("Classification of Real Numbers") == domain_match_key(
        "Classification of Real Numbers Numbers"
    )
    assert domain_match_key("Properties of Real Numbers") == "properties of real"


def test_weak_area_breakdown_joins_duplicate_domain_ids(monkeypatch):
    monkeypatch.setattr(
        "app.services.lms.performance_service.get_student_mastery",
        lambda sid: [
            {"topic_id": 119, "topic_name": "Classification of Real Numbers", "score_percent": 0},
            {"topic_id": 122, "topic_name": "Properties of Real Numbers", "score_percent": 0},
        ],
    )
    monkeypatch.setattr(
        "app.services.lms.performance_service.get_weak_topics_for_student",
        lambda sid: [
            {"topic_id": 119, "topic_name": "Classification of Real Numbers", "score_percent": 0},
            {"topic_id": 122, "topic_name": "Properties of Real Numbers", "score_percent": 0},
        ],
    )
    monkeypatch.setattr(
        "app.services.lms.subtopic_mastery_service.get_weak_subtopics",
        lambda sid: [
            {
                "subtopic_id": 47,
                "subtopic_name": "Classification of Real Numbers",
                "domain_topic_id": 76,
                "domain_name": "Classification of Real Numbers Numbers",
                "score_percent": 0,
                "mastery_status": "needs_practice",
                "baseline_percent": 0,
                "latest_assessment_percent": 0,
            },
            {
                "subtopic_id": 50,
                "subtopic_name": "Properties of Real Numbers",
                "domain_topic_id": 136,
                "domain_name": "Properties of Real Numbers",
                "score_percent": 0,
                "mastery_status": "needs_practice",
                "baseline_percent": 0,
                "latest_assessment_percent": 0,
            },
        ],
    )
    monkeypatch.setattr(
        "app.services.lms.guided_practice_service.approved_counts_for_subtopics",
        lambda ids: {i: 0 for i in ids},
    )
    monkeypatch.setattr(
        "app.services.lms.guided_practice_service.approved_counts_for_domains",
        lambda ids: {i: 0 for i in ids},
    )
    monkeypatch.setattr(
        "app.services.lms.guided_practice_service._practice_available_count",
        lambda a, b: 0,
    )

    areas = {a["domain_topic_id"]: a for a in lps.weak_area_breakdown(291)}
    assert areas[119]["scope_level"] == "subtopic"
    assert [s["subtopic_id"] for s in areas[119]["subtopics"]] == [47]
    assert areas[122]["scope_level"] == "subtopic"
    assert [s["subtopic_id"] for s in areas[122]["subtopics"]] == [50]
    assert 76 not in areas
    assert 136 not in areas


def test_diagnostic_domain_hints_keep_analysis_topic_id(monkeypatch):
    from app.services.lms import subtopic_mastery_service as sms

    monkeypatch.setattr(
        "app.services.lms.weakness_analyzer.analyze_diagnostic_attempt",
        lambda attempt_id: {
            "all_topics": [
                {
                    "topic_id": 119,
                    "topic_name": "Classification of Real Numbers",
                    "question_ids": [10, 11],
                }
            ]
        },
    )
    created = []

    def boom(name):
        created.append(name)
        raise AssertionError("must not re-resolve when topic_id is present")

    monkeypatch.setattr(
        "app.services.lms.topic_resolver.get_or_create_topic_from_pdf_label",
        boom,
    )
    hints = sms._diagnostic_domain_hints(1)
    assert hints == {10: 119, 11: 119}
    assert created == []
