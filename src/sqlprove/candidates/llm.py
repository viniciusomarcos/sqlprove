"""LLM candidate provider, optional and selected by environment variables.

WARNING: the original SQL and the table schema (names, columns, types, partitions) are sent
to the external API of the chosen provider (Anthropic, OpenAI or AWS Bedrock). Do not enable
it for queries or schemas that may not leave your environment. No data rows are sent.

Configuration (environment):

- ``SQLPROVE_LLM_PROVIDER``: ``none`` (or unset/empty: no LLM), ``anthropic``, ``openai`` or
  ``bedrock``. Any other value raises ValueError.
- ``SQLPROVE_LLM_MODEL``: optional. Overrides the default model of the chosen provider.
  Defaults: anthropic ``claude-sonnet-4-5``, openai ``gpt-4o``, bedrock
  ``anthropic.claude-3-5-sonnet-20241022-v2:0`` (use an inference profile id if your region
  requires one).
- Credentials follow each SDK's standard path: ``ANTHROPIC_API_KEY``; ``OPENAI_API_KEY`` and
  optional ``OPENAI_BASE_URL``; for Bedrock the default boto3 credential chain plus
  ``AWS_REGION`` or ``AWS_DEFAULT_REGION``.

SDKs are optional extras and are imported only on the first ``generate`` call:
``uv sync --extra anthropic`` (or ``pip install sqlprove[anthropic]``), likewise ``openai``
and ``bedrock``. Each call has a 60 s timeout and up to 2 attempts; any failure (missing SDK,
credentials, network, timeout, answer without valid JSON) raises CandidateProviderError.
"""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any

import sqlglot
from sqlglot import exp

from sqlprove.candidates.base import Candidate, CandidateProvider, CandidateProviderError
from sqlprove.datasets import TableSchema
from sqlprove.metrics import PlanStats

PROVIDERS: tuple[str, ...] = ("anthropic", "openai", "bedrock")
DEFAULT_MODELS: dict[str, str] = {
    "anthropic": "claude-sonnet-4-5",
    "openai": "gpt-4o",
    "bedrock": "anthropic.claude-3-5-sonnet-20241022-v2:0",
}
TIMEOUT_S = 60
ATTEMPTS = 2
TEMPERATURE = 0.2
MAX_TOKENS = 4096

SYSTEM_PROMPT = (
    "Voce e um especialista em otimizacao de SQL para data lakes em Parquet particionado "
    "(Athena/Trino, aqui executado em DuckDB). Responda somente com JSON."
)


def get_provider(name: str | None = None) -> CandidateProvider | None:
    """Return the provider for `name` (default: env SQLPROVE_LLM_PROVIDER); None for 'none'.

    Only validates the name: it does not import any SDK or read credentials.
    """
    if name is None:
        name = os.environ.get("SQLPROVE_LLM_PROVIDER", "")
    key = name.strip().lower()
    if key in ("", "none"):
        return None
    if key not in PROVIDERS:
        valid = ", ".join(("none", *PROVIDERS))
        raise ValueError(f"unknown LLM provider {name!r}; valid values: {valid}")
    return LLMProvider(key)


def _extra_hint(provider: str, pkg: str) -> str:
    return (
        f"SDK '{pkg}' is not installed for provider '{provider}'. "
        f"Run `uv sync --extra {provider}` or `pip install sqlprove[{provider}]`."
    )


class LLMProvider:
    """Candidate provider backed by an LLM API.

    `client` is an optional SDK-shaped client (anthropic.Anthropic, openai.OpenAI or a boto3
    bedrock-runtime client); when given, no SDK is imported. Meant for tests.
    """

    def __init__(
        self,
        provider: str = "anthropic",
        model: str | None = None,
        client: Any = None,
        retry_delay_s: float = 1.0,
    ) -> None:
        if provider not in PROVIDERS:
            raise ValueError(f"unknown LLM provider {provider!r}; valid: {', '.join(PROVIDERS)}")
        self.provider = provider
        self.model = model or os.environ.get("SQLPROVE_LLM_MODEL") or DEFAULT_MODELS[provider]
        self._client = client
        self._retry_delay_s = retry_delay_s

    # ---- public API -------------------------------------------------------------------

    def generate(
        self,
        sql: str,
        schema: dict[str, TableSchema],
        plan_stats: PlanStats | None,
        n: int,
    ) -> list[Candidate]:
        prompt = build_prompt(sql, schema, plan_stats, n)
        text = self._complete(prompt)
        return parse_candidates(text, n)

    # ---- transport --------------------------------------------------------------------

    def _make_client(self) -> Any:
        try:
            if self.provider == "anthropic":
                import anthropic

                return anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=0)
            if self.provider == "openai":
                import openai

                return openai.OpenAI(timeout=TIMEOUT_S, max_retries=0)
            import boto3
            from botocore.config import Config

            region = os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION")
            cfg = Config(read_timeout=TIMEOUT_S, connect_timeout=10, retries={"max_attempts": 0})
            return boto3.client("bedrock-runtime", region_name=region, config=cfg)
        except ImportError as e:
            pkg = {"anthropic": "anthropic", "openai": "openai", "bedrock": "boto3"}[self.provider]
            raise CandidateProviderError(_extra_hint(self.provider, pkg)) from e
        except Exception as e:  # missing credentials/region, bad config
            raise CandidateProviderError(
                f"could not create the {self.provider} client: {type(e).__name__}: {e}"
            ) from e

    def _call(self, client: Any, prompt: str) -> str:
        if self.provider == "anthropic":
            r = client.messages.create(
                model=self.model,
                max_tokens=MAX_TOKENS,
                temperature=TEMPERATURE,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
                timeout=TIMEOUT_S,
            )
            return "".join(b.text for b in r.content if getattr(b, "type", "text") == "text")
        if self.provider == "openai":
            r = client.chat.completions.create(
                model=self.model,
                temperature=TEMPERATURE,
                max_tokens=MAX_TOKENS,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                timeout=TIMEOUT_S,
            )
            return r.choices[0].message.content or ""
        r = client.converse(
            modelId=self.model,
            system=[{"text": SYSTEM_PROMPT}],
            messages=[{"role": "user", "content": [{"text": prompt}]}],
            inferenceConfig={"temperature": TEMPERATURE, "maxTokens": MAX_TOKENS},
        )
        return "".join(p.get("text", "") for p in r["output"]["message"]["content"])

    def _complete(self, prompt: str) -> str:
        if self._client is None:
            self._client = self._make_client()
        last: Exception | None = None
        for attempt in range(ATTEMPTS):
            try:
                return self._call(self._client, prompt)
            except Exception as e:
                last = e
                if attempt + 1 < ATTEMPTS:
                    time.sleep(self._retry_delay_s)
        raise CandidateProviderError(
            f"{self.provider} call failed after {ATTEMPTS} attempts: {type(last).__name__}: {last}"
        ) from last


# ---- prompt ---------------------------------------------------------------------------


def _used_tables(sql: str, schema: dict[str, TableSchema]) -> list[str]:
    """Tables of `schema` referenced by `sql` (plus compacted variants); all if unknown."""
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
        found = {t.name.lower() for t in tree.find_all(exp.Table)}
    except Exception:
        return list(schema)
    names = [k for k in schema if k.lower() in found]
    if not names:
        return list(schema)
    for k in list(names):
        cv = schema[k].compacted_variant
        if cv and cv in schema and cv not in names:
            names.append(cv)
    return names


def _describe_table(t: TableSchema) -> str:
    lines = [f"- {t.name}"]
    lines.append("  colunas: " + ", ".join(f"{c.name} {c.type}" for c in t.columns))
    if t.partition_columns:
        lines.append("  colunas de particao: " + ", ".join(t.partition_columns))
    for col, d in t.partition_derivations.items():
        lines.append(f"  derivacao: {col} = {d.transform}({d.source_column})")
    if t.compacted_variant:
        lines.append(f"  compacted_variant: {t.compacted_variant} (mesmas linhas, poucos arquivos)")
    return "\n".join(lines)


def _describe_stats(s: PlanStats) -> str | None:
    parts = []
    if s.files_scanned is not None or s.files_total is not None:
        parts.append(f"files_scanned/files_total: {s.files_scanned}/{s.files_total}")
    if s.bytes_estimated is not None:
        parts.append(f"bytes_estimated: {s.bytes_estimated}")
    if s.rows_scanned is not None:
        parts.append(f"rows_scanned: {s.rows_scanned}")
    return "\n".join(f"- {p}" for p in parts) or None


def build_prompt(
    sql: str, schema: dict[str, TableSchema], plan_stats: PlanStats | None, n: int
) -> str:
    tables = "\n".join(_describe_table(schema[k]) for k in _used_tables(sql, schema))
    out = [
        "Reescreva a consulta abaixo para ler menos dados, mantendo o mesmo resultado.",
        "",
        "Dialeto: DuckDB",
        "",
        "SQL original:",
        "```sql",
        sql.strip(),
        "```",
        "",
        "Tabelas:",
        tables,
    ]
    stats = _describe_stats(plan_stats) if plan_stats else None
    if stats:
        out += ["", "Estatisticas do plano da consulta original:", stats]
    out += [
        "",
        "Regras:",
        "- Gere somente consultas SELECT.",
        "- Cada candidata deve devolver exatamente o mesmo resultado da original.",
        "- Nao invente tabelas nem colunas: use apenas as listadas acima.",
        "- Prefira podar particoes e ler menos arquivos (filtros diretamente nas colunas de "
        "particao, sem funcao ou cast sobre elas).",
        f"- Gere no maximo {n} candidatas distintas.",
        "",
        "Responda somente com JSON, sem texto fora dele, no formato:",
        '{"candidates": [{"sql": "...", "rationale": "..."}]}',
        "A rationale deve ser curta e em portugues.",
    ]
    return "\n".join(out)


# ---- answer parsing -------------------------------------------------------------------

_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)


def _load_json(text: str) -> Any:
    s = text.strip()
    try:
        return json.loads(s)
    except json.JSONDecodeError:
        pass
    m = _FENCE.search(s)
    if m:
        try:
            return json.loads(m.group(1).strip())
        except json.JSONDecodeError:
            pass
    raise CandidateProviderError(f"LLM answer is not valid JSON: {s[:200]!r}")


def _is_select(sql: str) -> bool:
    try:
        tree = sqlglot.parse_one(sql, read="duckdb")
    except Exception:
        return False
    return isinstance(tree, (exp.Select, exp.SetOperation))


def parse_candidates(text: str, n: int) -> list[Candidate]:
    data = _load_json(text)
    if not isinstance(data, dict) or not isinstance(data.get("candidates"), list):
        raise CandidateProviderError("LLM answer has no 'candidates' list")
    out: list[Candidate] = []
    seen: set[str] = set()
    for item in data["candidates"]:
        if len(out) >= n:
            break
        if not isinstance(item, dict):
            continue
        sql = item.get("sql")
        if not isinstance(sql, str) or not sql.strip():
            continue
        sql = sql.strip().rstrip(";").strip()
        if not _is_select(sql):
            continue
        key = " ".join(sql.split()).lower()
        if key in seen:
            continue
        seen.add(key)
        rationale = item.get("rationale")
        out.append(
            Candidate(
                sql=sql,
                strategy="llm",
                rationale=rationale.strip() if isinstance(rationale, str) else "",
                source="llm",
            )
        )
    return out
