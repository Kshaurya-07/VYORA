"""Tests for the quiz generator's pure helpers.

Covers question-count clamping, lenient validation of model output
(drop malformed questions instead of failing the whole quiz),
timestamp clamping to the recording duration, and context building.
No network or Gemini calls are made here.
"""

from app.services.quiz_service import (
    _build_quiz_context,
    _clamp_num_questions,
    _normalize_questions,
)


def test_clamp_num_questions_default_range():
    assert _clamp_num_questions(8) == 8
    assert _clamp_num_questions(5) == 5


def test_clamp_num_questions_clamps_to_bounds():
    assert _clamp_num_questions(1) == 3
    assert _clamp_num_questions(100) == 15


def test_clamp_num_questions_invalid_input():
    assert _clamp_num_questions(None) == 8
    assert _clamp_num_questions("ten") == 8


def test_normalize_questions_keeps_valid():
    raw = [
        {
            "question": "What is X?",
            "options": ["A", "B", "C", "D"],
            "correct_answer_index": 1,
            "explanation": "Because B.",
            "timestamp": {"seconds": 90.0, "formatted": "01:30", "context": "Intro"},
        }
    ]
    out = _normalize_questions(raw, 600.0)
    assert len(out) == 1
    assert out[0].question == "What is X?"
    assert out[0].correct_answer_index == 1
    assert out[0].timestamp.seconds == 90.0
    assert out[0].timestamp.formatted == "01:30"


def test_normalize_questions_drops_bad_options_and_index():
    raw = [
        # Only 2 options: dropped.
        {"question": "Q1", "options": ["A", "B"], "correct_answer_index": 0,
         "explanation": "", "timestamp": {"seconds": 10.0, "formatted": "00:10", "context": "x"}},
        # Correct index out of range: dropped.
        {"question": "Q2", "options": ["A", "B", "C", "D"], "correct_answer_index": 7,
         "explanation": "", "timestamp": {"seconds": 10.0, "formatted": "00:10", "context": "x"}},
        # Valid: kept.
        {"question": "Q3", "options": ["A", "B", "C", "D"], "correct_answer_index": 2,
         "explanation": "", "timestamp": {"seconds": 10.0, "formatted": "00:10", "context": "x"}},
    ]
    out = _normalize_questions(raw, 600.0)
    assert [q.question for q in out] == ["Q3"]


def test_normalize_questions_clamps_timestamp_to_duration():
    raw = [
        {
            "question": "Q",
            "options": ["A", "B", "C", "D"],
            "correct_answer_index": 0,
            "explanation": "",
            "timestamp": {"seconds": 9999.0, "formatted": "99:99", "context": "x"},
        }
    ]
    out = _normalize_questions(raw, 120.0)
    assert out[0].timestamp.seconds == 120.0
    assert out[0].timestamp.formatted == "02:00"


def test_normalize_questions_rejects_non_list():
    assert _normalize_questions(None, 600.0) == []
    assert _normalize_questions({"question": "x"}, 600.0) == []


def test_build_quiz_context_includes_chapters_and_transcript():
    ctx = _build_quiz_context(
        title="Demo",
        duration_formatted="10:00",
        chapters=[
            {"start_time_formatted": "00:00", "end_time_formatted": "05:00",
             "title": "Intro", "summary": "Basics"}
        ],
        transcript=[
            {"start_time_formatted": "00:10", "speaker": "Prof", "text": "Hello world"}
        ],
    )
    assert "Demo" in ctx
    assert "Intro" in ctx
    assert "Hello world" in ctx
