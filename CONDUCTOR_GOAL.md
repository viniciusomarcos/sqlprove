Implemente o projeto descrito em `SPEC.md` (pasta `sql-optimizer`) até todos os critérios de aceite passarem.

Ordem e dependências:
1. Fase 1 (sequencial, um worker): esqueleto do pacote (`pyproject.toml`, estrutura de pastas, interfaces `Backend`, `Candidate`, `RunResult` em `metrics.py`). Todos os outros workers dependem disso.
2. Fase 2 (paralelo, workers com arquivos próprios):
   - W-data: `datagen/` e catálogo de 50+ queries em `queries/` com `manifest.yaml`.
   - W-backend: `backends/duckdb_backend.py` e `metrics.py`, com testes de medição.
   - W-rules: `candidates/rules.py` e `candidates/base.py`, com testes por regra.
   - W-llm: `candidates/llm.py` (providers `none`, `anthropic`, `openai`, `bedrock`; testes com provider falso, sem chamar rede).
   - W-equiv: `equivalence.py` com testes (ordem, floats, queries aproximadas).
3. Fase 3 (sequencial, depende da fase 2): `benchmark.py`, `report.py`, `cli.py`.
4. Fase 4 (paralelo): `github/` + `action.yml` + workflow de CI; `README.md`.
5. Fase 5: worker revisor independente, que não participou da implementação. Ele roda a suíte completa, executa o benchmark reduzido, confere cada critério de aceite e revisa o código.

Regras:
- Cada worker só edita os arquivos que lhe pertencem. Mudança em interface compartilhada volta ao conductor.
- O host tem pouca memória (~3 GB livres): no máximo 2 workers em paralelo executando testes ou benchmark, DuckDB com `memory_limit` baixo, e testes com `--scale 0.01`.
- Não use credenciais nem serviços AWS. Nenhum dado de empregador no repositório.
- Cada worker roda os testes do seu módulo antes de declarar concluído.
- Não declare sucesso se algum critério de aceite falhar. Reporte o número real de queries com ganho, a economia mediana e o que ficou pendente.

Pronto quando: `pytest -q` passa, `sqlprove datagen --scale 0.01` e `sqlprove bench` rodam do zero, `reports/report.md` existe com os números reais, e o revisor confirma os critérios do `SPEC.md`.
