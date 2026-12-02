# SPEC: sqlprove — otimizador de queries com prova de ganho

## Objetivo
Ferramenta de CLI + GitHub Action que analisa arquivos `.sql` de um Pull Request, gera reescritas otimizadas, executa original e candidatas contra um dataset de teste local, valida que o resultado é equivalente e comenta no PR o ganho medido (arquivos/bytes lidos, linhas escaneadas, tempo).

Núcleo roda 100% local, sem AWS: DuckDB sobre Parquet particionado (estilo Hive). Dados públicos ou sintéticos apenas. Nenhum dado ou query de empregador no repositório.

## Escopo do MVP
1. Gerar dataset sintético particionado (TPC-H via extensão `tpch` do DuckDB + tabela de eventos particionada por data).
2. Catálogo de 50+ queries problemáticas, cada uma com categoria, descrição do problema e resultado esperado.
3. Engine de execução e medição (interface `Backend`; implementação `DuckDBBackend`).
4. Gerador de candidatas: regras determinísticas (sqlglot) + provider LLM opcional (plugável por variável de ambiente; sem LLM o sistema continua funcional).
5. Validador de equivalência de resultado.
6. Benchmark: roda todas as queries, escolhe a melhor candidata válida e gera relatório.
7. CLI e GitHub Action que comenta no PR.

## Fora de escopo
- Plugin Athena/Trino (só deixar a interface `Backend` pronta e documentada).
- Interface web.
- Otimização de PySpark (apenas SQL no MVP).

## Stack
- Python 3.11+, gerenciador `uv` ou `pip` com `pyproject.toml`
- `duckdb`, `sqlglot`, `pyarrow`, `typer`, `pydantic`, `rich`, `pytest`
- Relatórios em Markdown e JSON; gráfico com `matplotlib`
- GitHub Actions para CI e para o comentário no PR

## Restrições de recursos
- Dataset padrão pequeno (scale factor TPC-H 0.1; até ~1 GB em disco). Parâmetro `--scale` para aumentar.
- Cada execução de query com timeout (padrão 60 s) e limite de memória do DuckDB (`memory_limit`, padrão 2GB).
- Testes rápidos usam dataset mínimo (scale 0.01).

## Estrutura de pastas
```
sqlprove/
  pyproject.toml
  README.md
  SPEC.md
  src/sqlprove/
    cli.py
    datagen/        # geração de dados e particionamento
    backends/       # base.py (Backend ABC), duckdb_backend.py
    metrics.py      # modelo de métricas
    candidates/     # rules.py (sqlglot), llm.py (provider plugável), base.py
    equivalence.py  # validação de resultado
    benchmark.py    # orquestra execução e escolha da melhor candidata
    report.py       # Markdown/JSON/gráficos
    github/         # formatação do comentário de PR
  queries/          # catálogo de queries ruins (um .sql por query + manifest.yaml)
  tests/
  action.yml        # GitHub Action
  .github/workflows/ci.yml
```

## Requisitos funcionais

### F1. Dados
- Comando `sqlprove datagen --scale 0.1 --out data/`.
- Gera Parquet particionado: `lineitem` por `l_shipdate` (ano/mês), `orders` por ano, e uma tabela `events` (sintética, ~10M linhas em scale 1) particionada por `dt` com muitos arquivos pequenos propositalmente.
- Também gera uma variante "compactada" de `events` (poucos arquivos grandes) para mostrar o efeito de compactação.

### F2. Catálogo de queries problemáticas (mínimo 50)
Cada query em `queries/<id>.sql` e entrada em `queries/manifest.yaml` com: `id`, `category`, `problem`, `tables`. Categorias mínimas, com ao menos 3 queries cada:
- `select_star`: `SELECT *` quando poucas colunas são usadas
- `no_partition_filter`: sem filtro na coluna de partição
- `function_on_partition_col`: função aplicada à coluna de partição (ex.: `year(dt) = 2024`)
- `late_filter`: filtro aplicado depois de join ou subquery grande
- `join_order`: tabela grande à esquerda quando a pequena deveria ser a build side
- `redundant_distinct`: `DISTINCT`/`ORDER BY` desnecessários
- `correlated_subquery`: subquery correlacionada reescrevível como join
- `repeated_scan`: mesma tabela escaneada várias vezes (candidata a CTE ou window)
- `small_files`: tabela com muitos arquivos pequenos
- `cast_in_predicate`: cast que impede pruning/pushdown
- `count_distinct_heavy`: `COUNT(DISTINCT)` onde aproximação ou pré-agregação é aceitável (marcar `approximate: true` no manifest, com tolerância)

### F3. Backend e métricas
Interface `Backend`:
```python
class Backend(Protocol):
    def run(self, sql: str, *, timeout_s: int) -> RunResult: ...
    def explain_analyze(self, sql: str) -> PlanStats: ...
```
`RunResult` e métricas por execução:
- `wall_time_s` (mediana de N=3 execuções após 1 warm-up)
- `rows_scanned` (soma das linhas lidas pelos operadores de scan, via `EXPLAIN ANALYZE`/profiling JSON)
- `files_scanned` e `files_total` (arquivos não podados por filtros de partição/estatística)
- `bytes_estimated` = soma dos tamanhos em disco dos arquivos Parquet efetivamente lidos
- `peak_memory_mb` se disponível
- `result_hash` e `row_count`
Documentar claramente no README que `bytes_estimated` é um proxy do "Data Scanned" do Athena, não o mesmo número.

### F4. Geração de candidatas
- `rules.py`: transformações com sqlglot, cada uma uma função pura com testes: projeção explícita no lugar de `*` (quando as colunas usadas são determináveis), reescrita de função sobre coluna de partição para intervalo, push de filtro para dentro de CTE/subquery, subquery correlacionada para join, remoção de `DISTINCT`/`ORDER BY` redundantes, consolidação de scans repetidos em CTE.
- `llm.py`: interface `CandidateProvider.generate(sql, schema, plan_stats, n) -> list[Candidate]`. Provider selecionado por `SQLPROVE_LLM_PROVIDER` (valores: `none`, `anthropic`, `openai`, `bedrock`). Sem provider, só regras rodam. O prompt inclui schema, partições e estatísticas, e exige saída em JSON com `sql` e `rationale`.
- Cada candidata carrega `strategy` e `rationale`.
- Geração paralela com limite de concorrência configurável (`--jobs`, padrão 2 por causa de memória).

### F5. Equivalência
- Para queries exatas: mesmas linhas independentemente da ordem (hash de linhas ordenadas), a menos que a query tenha `ORDER BY` determinístico, caso em que a ordem também é comparada.
- Floats comparados com tolerância relativa (padrão 1e-9).
- Para queries `approximate: true`: tolerância definida no manifest.
- Candidata inválida é descartada e registrada com o motivo (resultado diferente, erro de execução, timeout).

### F6. Benchmark
- `sqlprove bench --queries queries/ --data data/ --out reports/`.
- Para cada query: executa original, executa candidatas válidas, escolhe a melhor por `bytes_estimated` com desempate por tempo.
- Saídas: `reports/results.json`, `reports/report.md`, `reports/savings.png`.
- Relatório inclui: economia mediana e média de `bytes_estimated` e tempo, por categoria e geral; contagem de queries sem melhoria; lista de candidatas descartadas e motivos; versão do DuckDB e parâmetros usados.
- Resultados devem ser reproduzíveis: semente fixa no datagen.

### F7. CLI e GitHub Action
- `sqlprove analyze path/to/file.sql --data data/ --format markdown` analisa um arquivo e imprime o resultado.
- `sqlprove pr-comment --base <sha> --head <sha>` detecta `.sql` alterados no diff, analisa e gera o corpo do comentário.
- Comentário do PR: tabela por query (original vs. melhor candidata: bytes, linhas, tempo, % de ganho), SQL sugerido em bloco, justificativa, e aviso se nenhuma candidata foi válida.
- `action.yml` publica o fluxo; atualiza um comentário existente em vez de criar novos a cada push.

## Critérios de aceite
- `pytest -q` passa (testes unitários das regras, equivalência e métricas com dataset mínimo).
- `sqlprove datagen --scale 0.01` e `sqlprove bench` rodam do zero em uma máquina limpa seguindo o README, sem credenciais.
- Catálogo com 50+ queries em pelo menos 10 categorias.
- Ao menos 70% das queries do catálogo têm uma candidata válida com redução de `bytes_estimated` ou de tempo; relatório mostra o número real, sem arredondar para cima.
- Nenhuma candidata com resultado diferente aparece como recomendada.
- Workflow de CI roda lint, testes e um benchmark reduzido.
- README tem: motivação, instalação, exemplo de saída, limitações (proxy de bytes, dados sintéticos) e como adicionar um backend (Athena/Trino).
