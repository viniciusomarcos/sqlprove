# sqlprove: escala do dataset 0,1, rodada de 2026-12-01

## Resultado

- Queries melhoradas: **37/59 (62,7%)**
- meta de 70%: não atingida

## Melhoradas por critério

- Por I/O (bytes estimados): 36/59 (61,0%)
- Por tempo: 29/59 (49,1%)
- Total sem a tabela compactada (recomendada ou não, alguma candidata que não lê a tabela compactada vence): 18/59 (30,5%)
- O critério de tempo oscila entre rodadas; a contagem por I/O é a parte estável. Uma query pode contar nos dois critérios.

## Sem melhoria

- Sem melhoria: 22 (select_star_02, select_star_03, select_star_05, function_on_partition_col_05, late_filter_04, late_filter_05, join_order_01, join_order_03, join_order_05, redundant_distinct_01, redundant_distinct_02, redundant_distinct_04, redundant_distinct_05, correlated_subquery_01, correlated_subquery_03, correlated_subquery_04, correlated_subquery_05, cast_in_predicate_03, cast_in_predicate_04, cast_in_predicate_05, count_distinct_heavy_03, count_distinct_heavy_05)
- Sem candidata válida: 9 (select_star_03, select_star_05, function_on_partition_col_05, late_filter_04, join_order_01, join_order_03, join_order_05, redundant_distinct_02, count_distinct_heavy_03)

## Economia

Economia em % sobre a original, truncada em 1 casa. Valor ausente conta 0. Na visão geral, queries sem melhoria contam 0.

### Sobre todas as queries

| Categoria | Queries | Bytes: mediana | Bytes: média | Tempo: mediana | Tempo: média |
|---|---:|---:|---:|---:|---:|
| Geral | 59 | 9,4% | 27,7% | 34,5% | 34,9% |
| cast_in_predicate | 7 | 9,4% | 30,3% | 22,4% | 29,5% |
| correlated_subquery | 5 | 0,0% | 1,9% | 0,0% | 10,6% |
| count_distinct_heavy | 5 | 0,0% | 3,7% | 22,6% | 33,6% |
| function_on_partition_col | 5 | 84,4% | 54,3% | 58,6% | 50,3% |
| join_order | 5 | 0,0% | 4,6% | 0,0% | 11,0% |
| late_filter | 7 | 9,3% | 32,3% | 48,7% | 39,3% |
| no_partition_filter | 5 | 96,4% | 94,9% | 34,5% | 49,6% |
| redundant_distinct | 5 | 0,0% | 1,8% | 0,0% | 10,9% |
| repeated_scan | 5 | 75,0% | 64,5% | 66,4% | 60,4% |
| select_star | 5 | 0,0% | 3,7% | 0,0% | 25,2% |
| small_files | 5 | 9,4% | 9,4% | 64,6% | 63,4% |

### Só sobre as melhoradas

| Categoria | Queries | Bytes: mediana | Bytes: média | Tempo: mediana | Tempo: média |
|---|---:|---:|---:|---:|---:|
| Geral | 37 | 9,5% | 44,2% | 57,4% | 55,6% |
| cast_in_predicate | 4 | 52,2% | 53,1% | 54,1% | 51,7% |
| correlated_subquery | 1 | 9,5% | 9,5% | 53,4% | 53,4% |
| count_distinct_heavy | 3 | 9,4% | 6,2% | 72,3% | 56,0% |
| function_on_partition_col | 4 | 84,9% | 67,9% | 70,0% | 62,8% |
| join_order | 2 | 11,6% | 11,6% | 27,6% | 27,6% |
| late_filter | 5 | 9,4% | 45,3% | 52,3% | 55,0% |
| no_partition_filter | 5 | 96,4% | 94,9% | 34,5% | 49,6% |
| redundant_distinct | 1 | 9,4% | 9,4% | 54,7% | 54,7% |
| repeated_scan | 5 | 75,0% | 64,5% | 66,4% | 60,4% |
| select_star | 2 | 9,4% | 9,4% | 63,2% | 63,2% |
| small_files | 5 | 9,4% | 9,4% | 64,6% | 63,4% |

## Por query

| Query | Categoria | Estratégia | Bytes original | Bytes recomendada | % bytes | Tempo original | Tempo recomendada | % tempo | Compactada |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| select_star_01 | select_star | explicit_projection | 13.352.050 | 12.095.396 | 9,4% | 0,264 s | 0,072 s | 72,5% | sim |
| select_star_02 | select_star | nenhuma | 14.221.335 | - | - | 0,041 s | - | - | |
| select_star_03 | select_star | nenhuma | 4.434.174 | - | - | 0,018 s | - | - | |
| select_star_04 | select_star | explicit_projection | 74.214 | 67.104 | 9,5% | 0,091 s | 0,042 s | 53,8% | sim |
| select_star_05 | select_star | nenhuma | 14.651.515 | - | - | 0,058 s | - | - | |
| no_partition_filter_01 | no_partition_filter | derive_partition_filter | 13.352.050 | 469.748 | 96,4% | 0,258 s | 0,051 s | 80,3% | sim |
| no_partition_filter_02 | no_partition_filter | derive_partition_filter | 14.221.335 | 549.582 | 96,1% | 0,039 s | 0,027 s | 30,5% |  |
| no_partition_filter_03 | no_partition_filter | derive_partition_filter | 3.612.041 | 547.639 | 84,8% | 0,007 s | 0,006 s | 19,2% |  |
| no_partition_filter_04 | no_partition_filter | derive_partition_filter | 14.221.335 | 177.562 | 98,7% | 0,037 s | 0,024 s | 34,5% |  |
| no_partition_filter_05 | no_partition_filter | derive_partition_filter | 13.352.050 | 202.020 | 98,4% | 0,274 s | 0,045 s | 83,6% | sim |
| function_on_partition_col_01 | function_on_partition_col | partition_range | 13.352.050 | 2.081.933 | 84,4% | 0,270 s | 0,049 s | 81,8% | sim |
| function_on_partition_col_02 | function_on_partition_col | partition_range | 13.352.050 | 1.947.755 | 85,4% | 0,269 s | 0,050 s | 81,4% | sim |
| function_on_partition_col_03 | function_on_partition_col | partition_range | 2.224.862 | 2.015.651 | 9,4% | 0,129 s | 0,053 s | 58,6% | sim |
| function_on_partition_col_04 | function_on_partition_col | partition_range | 14.221.335 | 1.080.759 | 92,4% | 0,044 s | 0,031 s | 29,6% |  |
| function_on_partition_col_05 | function_on_partition_col | nenhuma | 3.612.041 | - | - | 0,009 s | - | - | |
| late_filter_01 | late_filter | use_compacted_table | 519.243 | 470.655 | 9,3% | 0,100 s | 0,045 s | 55,2% | sim |
| late_filter_02 | late_filter | filter_pushdown | 74.188 | 67.370 | 9,1% | 0,093 s | 0,047 s | 48,7% | sim |
| late_filter_03 | late_filter | filter_pushdown | 74.097 | 67.105 | 9,4% | 0,091 s | 0,043 s | 52,3% | sim |
| late_filter_04 | late_filter | nenhuma | 14.772.085 | - | - | 0,061 s | - | - | |
| late_filter_05 | late_filter | nenhuma | 14.221.335 | - | - | 0,050 s | - | - | |
| join_order_01 | join_order | nenhuma | 18.655.509 | - | - | 0,096 s | - | - | |
| join_order_02 | join_order | use_compacted_table | 3.121.079 | 2.904.066 | 6,9% | 0,133 s | 0,056 s | 57,4% | sim |
| join_order_03 | join_order | nenhuma | 14.708.580 | - | - | 0,056 s | - | - | |
| join_order_04 | join_order | derive_partition_filter | 18.655.509 | 15.594.218 | 16,4% | 0,057 s | 0,058 s | -2,2% |  |
| join_order_05 | join_order | nenhuma | 17.503.305 | - | - | 0,095 s | - | - | |
| redundant_distinct_01 | redundant_distinct | nenhuma | 3.612.041 | - | - | 0,008 s | - | - | |
| redundant_distinct_02 | redundant_distinct | nenhuma | 547.639 | - | - | 0,007 s | - | - | |
| redundant_distinct_03 | redundant_distinct | remove_redundant_order_by | 74.097 | 67.105 | 9,4% | 0,094 s | 0,042 s | 54,7% | sim |
| redundant_distinct_04 | redundant_distinct | nenhuma | 14.221.335 | - | - | 0,039 s | - | - | |
| redundant_distinct_05 | redundant_distinct | nenhuma | 430.180 | - | - | 0,005 s | - | - | |
| correlated_subquery_01 | correlated_subquery | nenhuma | 4.159.680 | - | - | 0,019 s | - | - | |
| correlated_subquery_02 | correlated_subquery | decorrelate_subquery | 148.428 | 134.208 | 9,5% | 0,179 s | 0,083 s | 53,4% | sim |
| correlated_subquery_03 | correlated_subquery | nenhuma | 4.434.174 | - | - | 0,012 s | - | - | |
| correlated_subquery_04 | correlated_subquery | nenhuma | 28.872.850 | - | - | 0,102 s | - | - | |
| correlated_subquery_05 | correlated_subquery | nenhuma | 4.434.174 | - | - | 0,013 s | - | - | |
| repeated_scan_01 | repeated_scan | consolidate_scans | 9.195.784 | 2.081.933 | 77,3% | 0,494 s | 0,054 s | 89,1% | sim |
| repeated_scan_02 | repeated_scan | consolidate_scans | 42.664.005 | 14.221.335 | 66,6% | 0,134 s | 0,062 s | 53,8% |  |
| repeated_scan_03 | repeated_scan | consolidate_scans | 14.448.164 | 3.612.041 | 75,0% | 0,020 s | 0,007 s | 66,4% |  |
| repeated_scan_04 | repeated_scan | derive_partition_filter | 42.664.005 | 2.402.907 | 94,3% | 0,113 s | 0,089 s | 21,2% |  |
| repeated_scan_05 | repeated_scan | use_compacted_table | 26.704.100 | 24.190.792 | 9,4% | 0,475 s | 0,135 s | 71,6% | sim |
| small_files_01 | small_files | use_compacted_table | 13.352.050 | 12.095.396 | 9,4% | 0,272 s | 0,082 s | 69,9% | sim |
| small_files_02 | small_files | use_compacted_table | 13.352.050 | 12.095.396 | 9,4% | 0,239 s | 0,069 s | 71,2% | sim |
| small_files_03 | small_files | use_compacted_table | 6.600.857 | 5.979.229 | 9,4% | 0,189 s | 0,067 s | 64,6% | sim |
| small_files_04 | small_files | use_compacted_table | 2.151.337 | 1.947.755 | 9,4% | 0,125 s | 0,052 s | 58,6% | sim |
| small_files_05 | small_files | use_compacted_table | 74.107 | 67.021 | 9,5% | 0,090 s | 0,042 s | 52,6% | sim |
| cast_in_predicate_01 | cast_in_predicate | partition_range | 2.298.946 | 2.081.933 | 9,4% | 0,126 s | 0,049 s | 61,5% | sim |
| cast_in_predicate_02 | cast_in_predicate | remove_cast_in_predicate | 13.352.050 | 12.095.396 | 9,4% | 0,286 s | 0,068 s | 76,3% | sim |
| cast_in_predicate_03 | cast_in_predicate | nenhuma | 4.312.659 | - | - | 0,029 s | - | - | |
| cast_in_predicate_04 | cast_in_predicate | nenhuma | 14.221.335 | - | - | 0,041 s | - | - | |
| cast_in_predicate_05 | cast_in_predicate | nenhuma | 550.750 | - | - | 0,006 s | - | - | |
| count_distinct_heavy_01 | count_distinct_heavy | use_compacted_table | 13.352.050 | 12.095.396 | 9,4% | 0,279 s | 0,077 s | 72,3% | sim |
| count_distinct_heavy_02 | count_distinct_heavy | use_compacted_table | 13.352.050 | 12.095.396 | 9,4% | 0,318 s | 0,085 s | 73,2% | sim |
| count_distinct_heavy_03 | count_distinct_heavy | nenhuma | 14.221.335 | - | - | 0,065 s | - | - | |
| count_distinct_heavy_04 | count_distinct_heavy | approx_count_distinct | 14.221.335 | 14.221.335 | 0,0% | 0,057 s | 0,044 s | 22,6% |  |
| count_distinct_heavy_05 | count_distinct_heavy | nenhuma | 3.612.041 | - | - | 0,011 s | - | - | |
| late_filter_06 | late_filter | filter_pushdown | 13.352.050 | 67.105 | 99,4% | 0,267 s | 0,046 s | 82,7% | sim |
| late_filter_07 | late_filter | filter_pushdown | 13.352.050 | 123.544 | 99,0% | 0,275 s | 0,176 s | 36,0% |  |
| cast_in_predicate_06 | cast_in_predicate | partition_range | 14.221.335 | 182.669 | 98,7% | 0,045 s | 0,024 s | 46,8% |  |
| cast_in_predicate_07 | cast_in_predicate | partition_range | 14.221.335 | 716.385 | 94,9% | 0,039 s | 0,031 s | 22,4% |  |

## Candidatas descartadas

| Query | Candidata | Tipo | Motivo |
|---|---|---|---|
| count_distinct_heavy_03 | approx_count_distinct (#0, rule) | different_result | linha 1, coluna 'orders': 64438 x 60040 |

## Ambiente e parâmetros

- DuckDB: 2.0.1
- sqlprove: 0.1.0
- Python: 3.14.6
- Parâmetros do backend: {'memory_limit': '1GB', 'threads': 2, 'repeat': 3, 'warmup': 1, 'timeout': 60}
- threads: 2
- repeat: 3, warmup: 1
- seed: 42
- provider: nenhum (só regras)
