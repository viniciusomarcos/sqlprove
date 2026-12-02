"""pr-comment: git diff of .sql files, comment body, action.yml and ci.yml."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from sqlprove.cli import app
from sqlprove.datasets import TABLES
from sqlprove.github import MARKER, MAX_COMMENT_CHARS, PrCommentError, pr_comment
from sqlprove.github.comment import changed_sql_files

ROOT = Path(__file__).resolve().parent.parent
SEL1 = "SELECT o_orderkey, o_totalprice FROM orders WHERE o_order_year = 1995\n"
SEL2 = "SELECT l_orderkey FROM lineitem WHERE l_ship_year = 1995 AND l_ship_month = 3\n"
SEL3 = "SELECT DISTINCT n_name FROM nation\n"
ACCENT = "relatório final.sql"


def git(repo: Path, *args: str) -> str:
    cmd = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    cmd += ["-c", "commit.gpgsign=false", *args]
    p = subprocess.run(cmd, cwd=repo, capture_output=True, text=True, encoding="utf-8")
    assert p.returncode == 0, p.stderr
    return p.stdout.strip()


def commit(repo: Path, msg: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture(scope="module")
def repo_shas(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, str, str, str]:
    repo = tmp_path_factory.mktemp("repo")
    git(repo, "init", "-q")
    (repo / "q1.sql").write_text(SEL1, encoding="utf-8")
    (repo / "q2.sql").write_text(SEL2, encoding="utf-8")
    (repo / "gone.sql").write_text(SEL3, encoding="utf-8")
    (repo / "old_name.sql").write_text("SELECT r_name FROM region\n", encoding="utf-8")
    (repo / "README.md").write_text("x\n", encoding="utf-8")
    base = commit(repo, "base")

    (repo / "q1.sql").write_text(SEL1 + "-- changed\n", encoding="utf-8")  # modified
    (repo / "sub").mkdir()
    (repo / "sub" / "q1.sql").write_text(SEL3, encoding="utf-8")  # same file name, other folder
    (repo / "gone.sql").unlink()  # deleted
    git(repo, "mv", "old_name.sql", "new_name.sql")  # renamed
    (repo / "migration.sql").write_text("CREATE TABLE t (a INT);\n", encoding="utf-8")  # DDL
    (repo / ACCENT).write_text(SEL3, encoding="utf-8")
    head = commit(repo, "head")

    (repo / "README.md").write_text("y\n", encoding="utf-8")
    readme_only = commit(repo, "readme")
    # the file on disk differs from the head commit: the comment must follow the commit
    (repo / "q1.sql").write_text("DROP TABLE orders;\n", encoding="utf-8")
    return repo, base, head, readme_only


@pytest.fixture(scope="module")
def body(repo_shas, mini_data) -> str:
    repo, base, head, _ = repo_shas
    return pr_comment(base, head, mini_data, repo=repo, memory_limit="512MB", threads=2)


def headings(text: str) -> list[str]:
    return [ln[4:] for ln in text.splitlines() if ln.startswith("### ")]


def test_marker_on_first_line_and_note_at_the_end(body):
    assert body.splitlines()[0] == MARKER
    assert MARKER not in body.split("\n", 1)[1]
    tail = body.rstrip().splitlines()[-1]
    assert "dataset sintetico local" in tail
    assert all(t in tail for t in TABLES)


def test_lists_only_added_modified_and_renamed(repo_shas):
    repo, base, head, _ = repo_shas
    assert changed_sql_files(base, head, repo) == sorted(
        ["q1.sql", "sub/q1.sql", "new_name.sql", "migration.sql", ACCENT]
    )


def test_sections_by_path_and_deleted_absent(body):
    h = headings(body)
    assert "q1.sql" in h and "sub/q1.sql" in h  # same name, no collision
    assert "new_name.sql" in h and ACCENT in h
    assert "gone.sql" not in body and "q2.sql" not in body and "old_name.sql" not in body


def test_reads_head_commit_not_disk(body):
    # q1.sql on disk is DROP TABLE, but the head commit has the SELECT on orders
    section = body.split("### q1.sql", 1)[1].split("### ", 1)[0]
    assert "Pulado" not in section


def test_ddl_is_one_short_line(body):
    section = body.split("### migration.sql", 1)[1].split("### ", 1)[0].strip()
    assert section.startswith("Pulado: rejeitado:")
    assert len(section.splitlines()) == 1


def test_no_changed_sql(repo_shas, mini_data):
    repo, _, head, readme_only = repo_shas
    out = pr_comment(head, readme_only, mini_data, repo=repo)
    assert out.splitlines()[0] == MARKER
    assert "Nenhum arquivo `.sql`" in out
    assert len(out) < 1000


def test_truncated_by_size(repo_shas, mini_data, body):
    repo, base, head, _ = repo_shas
    limit = int(len(body) * 0.6)
    out = pr_comment(
        base, head, mini_data, repo=repo, memory_limit="512MB", threads=2, max_chars=limit
    )
    assert len(out) <= limit
    assert out.splitlines()[0] == MARKER
    assert "ficaram de fora" in out
    assert out.rstrip().splitlines()[-1].startswith("_A medicao")
    assert len(headings(out)) < len(headings(body))
    assert MAX_COMMENT_CHARS == 65_536


def test_bad_inputs(repo_shas, mini_data, tmp_path):
    repo, base, head, _ = repo_shas
    with pytest.raises(PrCommentError, match="--base"):
        pr_comment("nao-existe", head, mini_data, repo=repo)
    with pytest.raises(PrCommentError, match="--head"):
        pr_comment(base, "--evil", mini_data, repo=repo)
    with pytest.raises(PrCommentError, match="pasta de dados"):
        pr_comment(base, head, tmp_path / "nada", repo=repo)
    with pytest.raises(PrCommentError):
        pr_comment(base, head, mini_data, repo=tmp_path)  # not a repository


def test_cli_errors_without_traceback(repo_shas, mini_data, tmp_path, monkeypatch):
    repo, base, head, _ = repo_shas
    monkeypatch.chdir(repo)
    run = CliRunner().invoke
    r = run(app, ["pr-comment", "--base", base, "--head", head, "--data", str(tmp_path / "x")])
    assert r.exit_code != 0 and "pasta de dados nao encontrada" in r.output
    assert "Traceback" not in r.output
    r = run(app, ["pr-comment", "--base", "zzz", "--head", head, "--data", str(mini_data)])
    assert r.exit_code != 0 and "--base" in r.output and "Traceback" not in r.output


def test_cli_ok(repo_shas, mini_data, monkeypatch):
    repo, base, head, _ = repo_shas
    monkeypatch.chdir(repo)
    args = ["pr-comment", "--base", base, "--head", head, "--data", str(mini_data)]
    args += ["--memory-limit", "512MB", "--threads", "2"]
    r = CliRunner().invoke(app, args)
    assert r.exit_code == 0, r.output
    assert r.output.splitlines()[0] == MARKER


def _load(rel: str) -> dict:
    return yaml.safe_load((ROOT / rel).read_text(encoding="utf-8"))


def test_action_yml():
    action = _load("action.yml")
    assert action["runs"]["using"] == "composite"
    steps = action["runs"]["steps"]
    text = "\n".join(str(s) for s in steps)
    assert "datagen" in text and "0.01" in str(action["inputs"]["scale"]["default"])
    assert "pr-comment" in text and "setup-uv" in text
    publish = next(s for s in steps if "github-script" in s.get("uses", ""))
    assert publish["env"]["MARKER"] == MARKER  # same marker the body starts with
    assert "updateComment" in publish["with"]["script"]
    assert "createComment" in publish["with"]["script"]
    assert "core.warning" in publish["with"]["script"]
    desc = action["description"]
    assert "fetch-depth 0" in desc and "pull-requests write" in desc


def test_ci_yml():
    ci = _load(".github/workflows/ci.yml")
    triggers = ci.get("on", ci.get(True))  # PyYAML reads a bare `on` key as True
    assert "push" in triggers and "pull_request" in triggers
    runs = [s["run"] for job in ci["jobs"].values() for s in job["steps"] if "run" in s]
    joined = "\n".join(runs)
    for needle in (
        "uv sync --extra dev",
        "ruff check",
        "ruff format --check",
        "pytest -q",
        "datagen --scale 0.01",
        "sqlprove bench",
        "--memory-limit 1GB --threads 2",
    ):
        assert needle in " ".join(joined.split()), needle
    assert "--out reports" not in joined and "--out ci-reports" in " ".join(joined.split())
    for f in ("results.json", "report.md", "savings.png"):
        assert f in joined
