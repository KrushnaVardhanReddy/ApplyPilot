from __future__ import annotations

from applypilot.scoring.validator import validate_reactive_resume


def test_validate_reactive_resume_valid():
    valid_data = {
        "basics": {
            "name": "Jane Doe",
            "headline": "Senior Software Engineer",
            "email": "jane@example.com",
            "phone": "+1-555-0100",
            "location": "Remote",
        },
        "summary": {"content": "Experienced backend engineer."},
        "sections": {
            "skills": {
                "items": [
                    {"name": "Languages", "keywords": ["Python", "Go"]},
                ]
            }
        },
    }
    is_valid, errors, model = validate_reactive_resume(valid_data)
    assert is_valid is True
    assert errors == []
    assert model is not None
    assert model.basics.name == "Jane Doe"


def test_validate_reactive_resume_invalid():
    invalid_data = {
        "basics": "not-a-dict",
        "summary": {"content": 12345},
    }
    is_valid, errors, model = validate_reactive_resume(invalid_data)
    assert is_valid is False
    assert len(errors) > 0
    assert model is None
