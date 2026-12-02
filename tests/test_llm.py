"""LLM provider tests: no network, no SDK. SDK clients are replaced by fakes."""

from __future__ import annotations

import json
import subprocess
import sys
from types import SimpleNamespace

import pytest

from sqlprove.candidates.base import CandidateProviderError
from sqlprove.candidates.llm import LLMProvider, build_prompt, get_provider
from sqlprove.datasets import ColumnInfo, PartitionDerivation, TableSchema
from sqlprove.metrics import PlanStats

SQL = "SELECT dt, count(*) AS n FROM events WHERE year(dt) = 2024 GROUP BY dt"
GOOD = "SELECT dt, count(*) AS n FROM events WHERE dt >= DATE '2024-01-01' GROUP BY dt"
GOOD2 = "SELECT dt, count(*) FROM events_compact WHERE dt >= DATE '2024-01-01' GROUP BY dt"


def _schema() -> dict[str, TableSchema]:
    der = {"dt": PartitionDerivation(source_column="event_ts", transform="date")}
    cols = [ColumnInfo(name="event_id", type="BIGINT"), ColumnInfo(name="dt", type="DATE")]
    return {
        "events": TableSchema(
            name="events",
            columns=cols,
            partition_columns=["dt"],
            partition_derivations=der,
            compacted_variant="events_compact",
        ),
        "events_compact": TableSchema(
            name="events_compact", columns=cols, partition_columns=["dt"], partition_derivations=der
        ),
        "nation": TableSchema(name="nation", columns=[ColumnInfo(name="n_name", type="VARCHAR")]),
    }


STATS = PlanStats(files_scanned=7, files_total=900, bytes_estimated=123456, rows_scanned=999)


class FakeAnthropic:
    def __init__(self, text: str | Exception):
        self.calls: list[dict] = []
        self.messages = SimpleNamespace(create=self._create)
        self._text = text

    def _create(self, **kw):
        self.calls.append(kw)
        if isinstance(self._text, Exception):
            raise self._text
        return SimpleNamespace(content=[SimpleNamespace(type="text", text=self._text)])


def _provider(text: str | Exception) -> tuple[LLMProvider, FakeAnthropic]:
    c = FakeAnthropic(text)
    return LLMProvider("anthropic", client=c, retry_delay_s=0), c


def _answer(*items: dict) -> str:
    return json.dumps({"candidates": list(items)})


# ---- get_provider ----------------------------------------------------------------------


def test_get_provider_none_and_empty(monkeypatch):
    monkeypatch.delenv("SQLPROVE_LLM_PROVIDER", raising=False)
    assert get_provider() is None
    assert get_provider("none") is None
    assert get_provider("") is None
    monkeypatch.setenv("SQLPROVE_LLM_PROVIDER", "none")
    assert get_provider() is None
    monkeypatch.setenv("SQLPROVE_LLM_PROVIDER", "")
    assert get_provider() is None


@pytest.mark.parametrize("name", ["anthropic", "openai", "bedrock"])
def test_get_provider_valid(name, monkeypatch):
    monkeypatch.delenv("SQLPROVE_LLM_MODEL", raising=False)
    p = get_provider(name)
    assert isinstance(p, LLMProvider) and p.provider == name
    monkeypatch.setenv("SQLPROVE_LLM_PROVIDER", name)
    assert get_provider().provider == name


def test_get_provider_invalid_lists_valid():
    with pytest.raises(ValueError) as e:
        get_provider("gemini")
    for v in ("none", "anthropic", "openai", "bedrock"):
        assert v in str(e.value)


def test_model_env_overrides_default(monkeypatch):
    monkeypatch.setenv("SQLPROVE_LLM_MODEL", "my-model")
    assert get_provider("openai").model == "my-model"
    monkeypatch.delenv("SQLPROVE_LLM_MODEL")
    assert get_provider("openai").model == "gpt-4o"


def test_import_does_not_load_sdks():
    code = (
        "import sys, sqlprove.candidates.llm;"
        "bad=[m for m in ('anthropic','openai','boto3') if m in sys.modules];"
        "sys.exit(1 if bad else 0)"
    )
    assert subprocess.run([sys.executable, "-c", code]).returncode == 0


# ---- SDK / transport errors --------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "pkg"), [("anthropic", "anthropic"), ("openai", "openai"), ("bedrock", "boto3")]
)
def test_missing_sdk_is_provider_error(name, pkg, monkeypatch):
    monkeypatch.setitem(sys.modules, pkg, None)  # makes `import pkg` raise ImportError
    with pytest.raises(CandidateProviderError) as e:
        LLMProvider(name).generate(SQL, _schema(), None, 2)
    assert f"uv sync --extra {name}" in str(e.value)
    assert f"sqlprove[{name}]" in str(e.value)


def test_network_error_is_provider_error():
    p, c = _provider(ConnectionError("boom"))
    with pytest.raises(CandidateProviderError, match="boom"):
        p.generate(SQL, _schema(), None, 2)
    assert len(c.calls) == 2  # retried once


def test_retry_recovers():
    p, c = _provider(_answer({"sql": GOOD, "rationale": "ok"}))
    real = c._create
    state = {"n": 0}

    def flaky(**kw):
        state["n"] += 1
        if state["n"] == 1:
            raise TimeoutError("slow")
        return real(**kw)

    c.messages = SimpleNamespace(create=flaky)
    assert len(p.generate(SQL, _schema(), None, 2)) == 1


def test_openai_and_bedrock_shapes():
    msg = SimpleNamespace(content=_answer({"sql": GOOD, "rationale": "r"}))
    resp = SimpleNamespace(choices=[SimpleNamespace(message=msg)])
    comp = SimpleNamespace(create=lambda **kw: resp)
    oc = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    assert len(LLMProvider("openai", client=oc).generate(SQL, _schema(), None, 1)) == 1
    bc = SimpleNamespace(
        converse=lambda **kw: {"output": {"message": {"content": [{"text": msg.content}]}}}
    )
    assert len(LLMProvider("bedrock", client=bc).generate(SQL, _schema(), None, 1)) == 1


# ---- prompt --------------------------------------------------------------------------------


def test_prompt_content():
    prompt = build_prompt(SQL, _schema(), STATS, 3)
    for needle in (
        SQL,
        "DuckDB",
        "event_id BIGINT",
        "colunas de particao: dt",
        "dt = date(event_ts)",
        "compacted_variant: events_compact",
        "files_scanned/files_total: 7/900",
        "bytes_estimated: 123456",
        "rows_scanned: 999",
        '{"candidates": [{"sql": "...", "rationale": "..."}]}',
        "SELECT",
    ):
        assert needle in prompt
    assert "nation" not in prompt  # table not used by the SQL
    assert "n_name" not in prompt


def test_prompt_all_tables_when_undetermined_and_no_stats():
    prompt = build_prompt("not sql at all (", _schema(), None, 2)
    assert "nation" in prompt and "events" in prompt
    assert "Estatisticas" not in prompt


def test_prompt_sent_to_client_with_low_temperature():
    p, c = _provider(_answer({"sql": GOOD, "rationale": "r"}))
    p.generate(SQL, _schema(), STATS, 2)
    assert SQL in c.calls[0]["messages"][0]["content"]
    assert c.calls[0]["temperature"] <= 0.3


# ---- answer parsing ------------------------------------------------------------------------


def test_valid_answer():
    p, _ = _provider(_answer({"sql": GOOD, "rationale": "poda particao"}))
    [c] = p.generate(SQL, _schema(), None, 3)
    assert (c.sql, c.strategy, c.source, c.rationale) == (GOOD, "llm", "llm", "poda particao")


def test_answer_in_code_block():
    p, _ = _provider("Segue:\n```json\n" + _answer({"sql": GOOD, "rationale": "r"}) + "\n```")
    assert len(p.generate(SQL, _schema(), None, 3)) == 1


@pytest.mark.parametrize("text", ["not json", '{"other": []}', '{"candidates": "x"}', "[1]"])
def test_invalid_answers_raise(text):
    p, _ = _provider(text)
    with pytest.raises(CandidateProviderError):
        p.generate(SQL, _schema(), None, 3)


def test_more_than_n_is_truncated():
    items = [{"sql": f"SELECT {i} FROM events", "rationale": "r"} for i in range(5)]
    p, _ = _provider(_answer(*items))
    assert len(p.generate(SQL, _schema(), None, 2)) == 2


def test_filters_bad_items_and_duplicates():
    p, _ = _provider(
        _answer(
            {"rationale": "sem sql"},
            {"sql": "DROP TABLE events", "rationale": "x"},
            {"sql": "DELETE FROM events", "rationale": "x"},
            {"sql": "SELECT FROM WHERE (", "rationale": "x"},
            {"sql": GOOD, "rationale": "a"},
            {"sql": GOOD.lower() + ";", "rationale": "dup"},
            {"sql": GOOD2, "rationale": "b"},
        )
    )
    out = p.generate(SQL, _schema(), None, 10)
    assert [c.sql for c in out] == [GOOD, GOOD2]
