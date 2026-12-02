# sqlprove

Otimizador de queries SQL com prova de ganho medida. O sqlprove lê um arquivo `.sql`, gera reescritas (regras determinísticas com sqlglot, e opcionalmente um LLM), executa a original e cada candidata num dataset local em Parquet particionado (DuckDB), confere que o resultado é equivalente e mostra quanto a melhor candidata reduz bytes lidos, linhas lidas e tempo. Também comenta o ganho num Pull Request (GitHub Action).

## Motivação

Uma sugestão de otimização que ninguém mediu é uma opinião. Reescritas que parecem melhores (tirar um `SELECT *`, trocar `year(dt) = 2024` por um intervalo) às vezes não mudam nada, e às vezes mudam o resultado. O sqlprove só recomenda uma candidata se ela:

1. devolver o mesmo resultado da original (comparação por hash das linhas, com tolerância para floats e para queries marcadas como aproximadas), e
2. reduzir os bytes estimados em pelo menos 5% sem ler mais arquivos, ou ficar com tempo mediano até 85% do original, com a original levando pelo menos 50 ms e as faixas de medição sem sobreposição.

Candidata com resultado diferente, erro ou timeout é descartada e listada com o motivo. Nunca aparece como recomendada.

## Instalação

Requisitos: [uv](https://docs.astral.sh/uv/) e Python 3.11 ou mais novo. O CI usa 3.11 (configurado em `.github/workflows/ci.yml`) e a rodada oficial local foi feita com 3.14.6. Não há credenciais nem serviços da AWS envolvidos.

Do zero, na raiz do repositório (PowerShell ou bash):

```
uv sync --extra dev
uv run sqlprove datagen --scale 0.01 --out data
uv run sqlprove bench --queries queries --data data --out saida --memory-limit 1GB --threads 2
uv run sqlprove analyze queries/no_partition_filter_02.sql --data data --memory-limit 1GB --threads 2
```

- `datagen` gera o dataset em `data/` (semente fixa `--seed 42`). Na primeira vez ele baixa a extensão `tpch` do DuckDB (`INSTALL tpch`), então precisa de internet nessa execução. Depois a extensão fica em cache.
- `bench` roda as 59 queries do catálogo em `queries/` e grava `results.json`, `report.md` e `savings.png` em `saida/`. Escolha uma pasta de saída própria; `reports/` guarda a rodada oficial deste repositório.
- `analyze` analisa um `.sql` e imprime o resultado (`--format json` para JSON).
- `pr-comment` imprime o corpo do comentário para os `.sql` alterados entre dois commits. Precisa rodar dentro de um repositório git com os dois commits:

```
uv run sqlprove pr-comment --base <sha-base> --head <sha-head> --data data --memory-limit 1GB --threads 2
```

Tempo e disco por escala, medidos neste repositório (DuckDB 2.0.1, `--memory-limit 1GB`, 2 threads, o `datagen` fixa esses limites):

| Escala | Tempo do datagen | Disco em `data/` | Fonte |
|---|---:|---:|---|
| 0,01 | cerca de 12 s | 6,2 MB | medido ao preparar este README |
| 0,1 | cerca de 9 s | 45,2 MB | tempo do relatório 04a; disco medido em `data/` (1.358 arquivos) |

Escala 1 não foi medida. O `bench` completo leva cerca de 82 s na escala 0,1 (relatório 04a) e cerca de 97 s na escala 0,01 (medido ao preparar este README, pasta temporária). Na escala 0,01 as queries são tão pequenas que o resultado de tempo é quase só ruído.

## Exemplo de saída

Trecho de `reports/report.md`, a rodada oficial na **escala 0,1** (`datagen --scale 0.1`, `bench --memory-limit 1GB --threads 2`, seed 42):

```
# sqlprove: escala do dataset 0,1, rodada de 2026-12-01

## Resultado

- Queries melhoradas: **37/59 (62,7%)**
- meta de 70%: não atingida

## Melhoradas por critério

- Por I/O (bytes estimados): 36/59 (61,0%)
- Por tempo: 29/59 (49,1%)
- Total sem a tabela compactada (recomendada ou não, alguma candidata que não lê a tabela compactada vence): 18/59 (30,5%)
- O critério de tempo oscila entre rodadas; a contagem por I/O é a parte estável. Uma query pode contar nos dois critérios.

### Sobre todas as queries

| Categoria | Queries | Bytes: mediana | Bytes: média | Tempo: mediana | Tempo: média |
|---|---:|---:|---:|---:|---:|
| Geral | 59 | 9,4% | 27,7% | 34,5% | 34,9% |
| no_partition_filter | 5 | 96,4% | 94,9% | 34,5% | 49,6% |
| repeated_scan | 5 | 75,0% | 64,5% | 66,4% | 60,4% |
```

Exemplo de `analyze` (`queries/no_partition_filter_02.sql` na escala 0,1):

````
### no_partition_filter_02

| Métrica | Original | Recomendada | Ganho |
|---|---:|---:|---:|
| bytes_estimated | 14.221.335 | 549.582 | 96,1% |
| linhas lidas depois do filtro empurrado (rows_scanned) | 23.086 | 23.086 | 0,0% |
| linhas do resultado | 3 | 3 | - |
| tempo | 0,048 s | 0,029 s | 39,8% |

Estratégia: `derive_partition_filter`

Justificativa: Filtro na coluna de origem ganhou o filtro equivalente na coluna de partição.

SQL sugerido:

```sql
SELECT
  l_returnflag,
  l_linestatus,
  SUM(l_quantity) AS qty,
  SUM(l_extendedprice) AS price,
  COUNT(*) AS n
FROM lineitem
WHERE
  l_shipdate >= CAST('1995-03-01' AS DATE)
  AND l_shipdate < CAST('1995-06-01' AS DATE)
  AND l_ship_year >= 1995
  AND l_ship_year <= 1995
  AND l_ship_month >= 3
  AND l_ship_month <= 5
GROUP BY
  l_returnflag,
  l_linestatus
ORDER BY
  l_returnflag,
  l_linestatus
```

**Nota:** a original levou menos de 50 ms; o ganho de tempo nesse caso é ruído. Use o ganho de bytes.
````

## Resultado e limitações

Resultado da rodada oficial (escala 0,1, `reports/`):

- **37 de 59 queries melhoradas (62,7%). A meta de 70% do SPEC não foi atingida.** Por I/O: 36/59 (61,0%). Por tempo: 29/59 (49,1%).
- **Sem a tabela compactada sobram 18/59 (30,5%).** Muitas recomendações trocam `events` (muitos arquivos pequenos) por `events_compact` (as mesmas linhas em poucos arquivos). Isso só ajuda se a tabela compactada existir no seu ambiente. Se não existir, o ganho real é o do número menor.
- 22 queries ficaram sem melhoria, 9 delas sem nenhuma candidata válida. Uma candidata foi descartada por resultado diferente (`approx_count_distinct` em `count_distinct_heavy_03`: 64438 contra 60040).
- Duas formas que as regras não cobrem: filtro sobre a coluna de partição com módulo (`o_order_year % 100 BETWEEN 94 AND 95`, `function_on_partition_col_05`) e `DISTINCT` sobre colunas que já incluem a chave primária (`redundant_distinct_02`). Ambas ficaram sem candidata válida.
- O critério de tempo oscila entre rodadas, porque as queries levam milissegundos. A contagem por I/O é a parte estável. Em uma rodada na escala 0,01 feita ao preparar este README saíram 38/59 (64,4%), com a contagem por I/O igual (36/59).

Limitações do método:

- **`bytes_estimated` é um proxy do "Data Scanned" do Athena, não o mesmo número.** É a soma do tamanho em disco dos arquivos Parquet que cada operador de scan leu. Uma tabela lida duas vezes conta duas vezes. O Athena cobra por bytes realmente lidos dos arquivos, com regras próprias, e o ganho percentual pode ser diferente.
- **Os dados são sintéticos** (TPC-H gerado pelo DuckDB e uma tabela `events` gerada com semente fixa), não os seus. Só existem as tabelas de `src/sqlprove/datasets.py`: `lineitem`, `orders`, `events`, `events_compact`, `customer`, `nation`, `region`, `part`, `partsupp`, `supplier`. Uma query que use outra tabela não é avaliada: o resultado é um aviso de que a original falhou e nenhuma candidata foi avaliada.
- As colunas de partição aqui têm tipo (INTEGER, DATE). No Athena a coluna de partição costuma ser string, e comparações com número ou data se comportam de outro jeito.
- As regras são sintáticas (sqlglot). A equivalência é checada só no dataset sintético; um resultado igual ali não prova equivalência em todos os dados.

## Relatório em HTML

`sqlprove bench` grava `report.html` junto de `report.md`. É um arquivo único, sem script nem recurso externo: abra com duplo clique no navegador, mesmo sem internet. Os números são os do `report.md`.

Para gerar de novo a partir de um `results.json` salvo, sem rodar nada:

```powershell
uv run sqlprove report --results reports/results.json --out reports
```

Isso grava só `report.html` na pasta. Para uma query, `sqlprove analyze consulta.sql --format html > consulta.html`.

## LLM opcional

Sem configuração, só as regras rodam. Para incluir candidatas de um LLM:

| Variável | Uso |
|---|---|
| `SQLPROVE_LLM_PROVIDER` | `none` (ou vazio), `anthropic`, `openai` ou `bedrock`. Outro valor é registrado como erro de provedor e a rodada segue só com regras. |
| `SQLPROVE_LLM_MODEL` | Opcional. Troca o modelo padrão do provedor. |
| `ANTHROPIC_API_KEY` | Provedor `anthropic`. |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` (opcional) | Provedor `openai`. |
| cadeia de credenciais padrão do boto3, `AWS_REGION` ou `AWS_DEFAULT_REGION` | Provedor `bedrock`. |

O SDK de cada provedor é um extra opcional: `uv sync --extra anthropic` (ou `openai`, `bedrock`).

Modelos padrão, em `src/sqlprove/candidates/llm.py`: `claude-sonnet-4-5` (anthropic), `gpt-4o` (openai) e `anthropic.claude-3-5-sonnet-20241022-v2:0` (bedrock; use um inference profile se a sua região exigir).

- **O SQL original e o schema (nomes de tabelas, colunas, tipos e partições) são enviados à API do provedor escolhido.** Nenhuma linha de dados é enviada. Não ligue o LLM para queries ou schemas que não podem sair do seu ambiente.
- **Os IDs de modelo padrão não foram testados contra as APIs reais.** Os testes usam um cliente falso, sem rede. Se um ID falhar, defina `SQLPROVE_LLM_MODEL`.
- Candidata do LLM passa pelo mesmo validador de equivalência que as das regras.
- A rodada oficial foi feita sem LLM.

## GitHub Action e CI

**A Action e o CI nunca rodaram no GitHub.** `action.yml` e `.github/workflows/ci.yml` só foram validados como YAML e por testes locais da lógica; o comportamento num runner real (versões de `setup-uv` e `github-script`, `github.action_path`, PR de fork) não foi verificado.

A Action analisa os `.sql` alterados no PR contra um dataset sintético gerado no runner e cria ou atualiza um único comentário (identificado por um marcador HTML). Exemplo de workflow:

```yaml
name: sqlprove
on:
  pull_request:
    paths: ["**/*.sql"]
permissions:
  contents: read
  pull-requests: write
jobs:
  sqlprove:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0   # histórico completo: a action faz git diff base...head
      - uses: viniciusomarcos/sqlprove@v0.1.1
        # opcionais: scale (0.01), memory-limit (1GB), threads (2), python-version (3.12)
```

- `pull-requests: write` é necessário para comentar. `fetch-depth: 0` é necessário porque a Action roda `git diff base...head`.
- Em PR de fork o token é somente leitura: o passo de publicar registra um aviso no log e o job não falha.
- A Action instala o sqlprove com `uv run --project <pasta da action>`, gera o dataset (`datagen --scale 0.01`) e roda `pr-comment` com os SHAs base e head do PR.
- O comentário tem limite de 65.536 caracteres; seções que não cabem saem, com um aviso.

O CI (`.github/workflows/ci.yml`, em `push` e `pull_request`) roda em `ubuntu-latest` com Python 3.11: `uv sync --extra dev`, `ruff check .`, `ruff format --check .`, `pytest -q`, `datagen --scale 0.01`, `bench` com `--memory-limit 1GB --threads 2 --out ci-reports` e a checagem de que `results.json`, `report.md` e `savings.png` existem em `ci-reports/`. A pasta `ci-reports/` está no `.gitignore`.

## Como adicionar um backend (Athena, Trino)

Só o DuckDB está implementado (`src/sqlprove/backends/duckdb_backend.py`). Athena e Trino ficaram fora do escopo; a interface está pronta. Um backend é qualquer objeto com os três métodos do `Protocol` em `src/sqlprove/backends/base.py`, sem registro:

```python
class Backend(Protocol):
    def run(self, sql: str, *, timeout_s: int) -> RunResult: ...
    def explain_analyze(self, sql: str) -> PlanStats: ...
    def schema(self) -> dict[str, TableSchema]: ...
```

- `run` executa `warmup` rodadas e `repeat` rodadas medidas (o timeout vale para cada execução) e devolve `RunResult` (`src/sqlprove/metrics.py`). O benchmark e o validador usam: `ok`, `error`, `timed_out`, `wall_times_s` e `wall_time_s` (mediana), `row_count`, `columns`, `result_hash` (sha256 das linhas em ordem canônica, floats com 10 dígitos significativos, sem os nomes das colunas), `table` (tabela Arrow, só quando `row_count <= 200000`) e `plan`.
- `explain_analyze` devolve `PlanStats`, executado separado das rodadas de tempo. Campos que o benchmark usa: `bytes_estimated` (no Athena, o `DataScannedInBytes` da query), `files_scanned` (no Athena, a contagem de `"$path"`), `files_total` e `rows_scanned`. `bytes_read` e `peak_memory_mb` são informativos. Campo `None` nunca conta como melhoria.
- `schema()` devolve as tabelas que o backend consegue consultar, com colunas, colunas de partição e tabela compactada, por exemplo lidas do Glue ou do `information_schema`. As regras e o prompt do LLM dependem disso.

Para usar, passe o backend aberto a `run_benchmark`:

```python
from pathlib import Path
from sqlprove.benchmark import run_benchmark

result = run_benchmark(Path("queries"), Path("data"), backend=meu_backend)
```

- Com `backend=`, o benchmark não o fecha, e `repeat`, `warmup`, `memory_limit` e `threads` passados a `run_benchmark` são ignorados (valem os do seu backend). Para o relatório, o benchmark lê `params()` e `version` do backend se existirem.
- O catálogo em `queries/` e `data/` continuam sendo lidos (o catálogo é obrigatório e a pasta de dados precisa existir), e o catálogo usa as tabelas de `datasets.py`. Num backend real, as queries precisam apontar para tabelas que existam nele.
- Nunca testado com um backend que não seja o DuckDB.
- A CLI (`sqlprove bench`) ainda não aceita escolher backend; use a API em Python e escreva os arquivos com `benchmark.write_results_json` e `report.write_reports`.

### Lendo o `results.json`

Cada item de `queries` tem `candidates` e `best_index`. **A candidata recomendada é `candidates[best_index]`.** As outras entradas de `candidates` podem ser inválidas (`valid: false`, com `equivalence_kind` e `equivalence_reason` dizendo o motivo) e não devem ser usadas. `best_index` é `null` quando nenhuma candidata é válida e melhora a original.

## Desenvolvimento

```
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```
