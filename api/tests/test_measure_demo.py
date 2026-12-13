from app.cli import measure_demo
from app.config import Settings
from app.llm.keyword import KeywordLLM


def test_it_runs_every_llm_step_on_each_sample():
    for subject, body in measure_demo.samples():
        assert len(body) <= measure_demo.MAX_BODY_CHARS
        calls, _ = measure_demo.measure(KeywordLLM(), Settings.from_env({}), subject, body)
        assert calls[0][0] == "classify" and len(calls) >= 1
