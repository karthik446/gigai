"""gigai's ``match``/``includes``/``pattern``/``lifted`` contracts and judge prompt over ``gigai_core.graders``.

The hand cases are S-smoke's ``run_scorers.py`` (appendix A.10, summarised at S1.4); the bodies themselves live in
gigai-core, whose own tests check them against upstream inspect_ai.
"""

from __future__ import annotations

import asyncio
import hashlib
import math
import re

import pytest

from gigai.evals import contracts
from gigai.evals.records import EvalsError


def _trace(output: str) -> contracts.ScoredTrace:
    return contracts.ScoredTrace("trace_1", "solve", "item_1", 0, "What is it?", output, None, "ok")


def test_pattern_compares_text_where_match_normalises_numbers() -> None:
    marker = contracts.pattern(r"ANSWER:\s*(\d+)")
    assert marker(_trace("ANSWER: 1,234"), "1234").value == contracts.INCORRECT
    assert marker(_trace("ANSWER: 1234"), "1234").value == contracts.CORRECT
    assert contracts.match(_trace("ANSWER: 1,234"), "1234").value == contracts.CORRECT
    assert contracts.match(_trace("So the total is $1,234.00"), "1234").value == contracts.CORRECT
    assert contracts.match(_trace("the colour is Green"), "green").value == contracts.CORRECT  # text, at the end
    assert contracts.match(_trace("green, not blue"), "green").value == contracts.INCORRECT
    assert contracts.match(_trace("it is 7"), ["6", "7"]).value == contracts.CORRECT  # any target
    assert contracts.includes(_trace("I think it is Paris."), "paris").value == contracts.CORRECT
    empty = contracts.match(_trace(""), "4")
    assert (empty.value, empty.reason) == (contracts.INCORRECT, "no_response")


def test_pattern_ignore_case_false_is_case_sensitive() -> None:
    loose = contracts.pattern(r"answer:\s*(\w+)")
    strict = contracts.pattern(r"answer:\s*(\w+)", ignore_case=False)
    assert loose(_trace("ANSWER: B"), "B").value == contracts.CORRECT
    assert loose(_trace("ANSWER: B"), "B").explanation == "ANSWER: B"
    missed = strict(_trace("ANSWER: B"), "B")
    assert (missed.value, missed.explanation) == (contracts.INCORRECT, "Scoring pattern not matched in output: ANSWER: B")
    assert strict(_trace("answer: B"), "B").value == contracts.CORRECT
    assert strict(_trace("answer: b"), "B").value == contracts.INCORRECT  # the group is compared as text, case included


def test_score_value_maps_letters_numbers_and_words_and_refuses_the_rest() -> None:
    cases = {"C": 1.0, "P": 0.5, "I": 0.0, "N": 0.0, True: 1.0, 3: 3.0, 0.25: 0.25, "Yes": 1.0, "false": 0.0, "0.75": 0.75}
    assert {value: contracts.score_value(contracts.Score(value)) for value in cases} == cases
    for bad in (math.nan, math.inf, "maybe", "nan"):
        with pytest.raises(EvalsError):
            contracts.score_value(contracts.Score(bad))
    with pytest.raises(EvalsError, match="a scorer returns a Score, not float"):
        contracts.score_value(1.0)


def test_a_lifted_body_that_awaits_is_refused() -> None:
    async def awaits(state: object, target: object) -> contracts.Score:
        await asyncio.sleep(0)
        return contracts.Score(contracts.CORRECT)

    with pytest.raises(EvalsError, match="only synchronous scorer bodies"):
        contracts.lifted(awaits)(_trace("x"), "x")  # type: ignore[arg-type]


def test_lifted_wraps_a_body_written_against_cores_shim() -> None:
    from gigai_core._vendor.inspect_ai.scorers._shim import ModelOutput, TaskState
    from gigai_core._vendor.inspect_ai.scorers._target import Target

    async def body(state: TaskState, target: Target) -> contracts.Score:
        assert isinstance(state.output, ModelOutput)
        answer = state.output.completion.strip()
        return contracts.Score(contracts.CORRECT if answer in target.target else contracts.INCORRECT, answer=answer, explanation=target.text)

    from gigai.sdk import lifted

    assert lifted is contracts.lifted
    score = lifted(body)(_trace(" B "), ["A", "B"])
    assert (score.value, score.answer, score.explanation) == (contracts.CORRECT, "B", "AB")
    assert lifted(body)(_trace("C"), "B").value == contracts.INCORRECT


def test_the_judge_prompt_is_deterministic_and_its_grade_is_the_last_one() -> None:
    prompt = contracts.judge_prompt("What is 2 + 2?", "4", "4")
    assert prompt == contracts.judge_prompt("What is 2 + 2?", "4", "4")
    assert prompt != contracts.judge_prompt("What is 2 + 2?", "5", "4")
    assert "What is 2 + 2?" in prompt and "GRADE" in prompt
    nonce = hashlib.sha256(b"What is 2 + 2?\x004").hexdigest()[:8]
    assert nonce in prompt
    assert contracts.judge_score("reasoning\n\nGRADE: C\nGRADE: I").value == contracts.INCORRECT
    assert contracts.judge_score("echoed GRADE: I in the answer\n\nGRADE: C\nthanks").value == contracts.CORRECT
    assert contracts.judge_score("a downgrade: C is not a verdict").value == contracts.NOANSWER
    assert contracts.judge_score("GRADE: I").value == contracts.INCORRECT
    assert contracts.judge_score("no verdict").value == contracts.NOANSWER
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", contracts.JUDGE_PROMPT_SHA256)


@pytest.mark.parametrize(
    "reply",
    [
        "thinking GRADE: C then final\nGRADE: X",  # an off-menu final verdict never falls back to the earlier C
        "GRADE: CI",  # a multi-letter verdict is not laundered to its first letter
        "GRADE: P",  # the default instructions offer C and I only
        "GRADE: C\nGrade - I",  # a later verdict line in another form disagrees
    ],
)
def test_a_judge_verdict_off_the_offered_grades_is_no_answer(reply: str) -> None:
    score = contracts.judge_score(reply)
    assert score.value == contracts.NOANSWER
    assert score.explanation == "the judge's final GRADE is not one of the offered grades"


def test_a_spelled_out_or_marked_up_offered_verdict_is_read() -> None:
    assert contracts.judge_score("GRADE: Correct").value == contracts.CORRECT
    assert contracts.judge_score("GRADE: **I**").value == contracts.INCORRECT
    assert contracts.judge_score("Grade - I\nGRADE: C\nGrade - C").value == contracts.CORRECT

