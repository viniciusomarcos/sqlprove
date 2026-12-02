"""Deterministic sqlglot rewrite rules.

Each rule is a pure function `rule(tree, schema) -> new tree | None`. It copies the tree, never
mutates its input and returns None when it does not apply. A rule must not change the result of
the query. The few assumptions that cannot be proven from the SQL are listed in the docstring of
the rule (for example 4-digit years in text comparisons of partition columns).
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import date, datetime, timedelta

import sqlglot
from sqlglot import exp

from sqlprove.candidates.base import STRATEGIES, Candidate
from sqlprove.datasets import TableSchema

Schema = dict[str, TableSchema]
DIALECT = "duckdb"
_INT_TYPES = {"TINYINT", "SMALLINT", "INTEGER", "BIGINT", "HUGEINT", "INT", "UBIGINT", "UINTEGER"}
_CMP = {
    exp.EQ: "=",
    exp.NEQ: "<>",
    exp.GT: ">",
    exp.GTE: ">=",
    exp.LT: "<",
    exp.LTE: "<=",
}
_FLIP = {"=": "=", "<>": "<>", ">": "<", ">=": "<=", "<": ">", "<=": ">="}
_OPCLS = {"=": exp.EQ, "<>": exp.NEQ, ">": exp.GT, ">=": exp.GTE, "<": exp.LT, "<=": exp.LTE}


# ----------------------------------------------------------------------------- helpers


def _norm_schema(schema: Schema | None) -> Schema:
    return {k.lower(): v for k, v in (schema or {}).items()}


def _from(sel: exp.Select) -> exp.From | None:
    return sel.args.get("from_") or sel.args.get("from")


def _sources(sel: exp.Select) -> list[exp.Expression]:
    out: list[exp.Expression] = []
    f = _from(sel)
    if f is not None:
        out.append(f.this)
    out += [j.this for j in sel.args.get("joins") or []]
    return out


def _src_alias(src: exp.Expression) -> str:
    return (src.alias_or_name or "").lower()


def _col_types(ts: TableSchema) -> dict[str, str]:
    return {c.name.lower(): c.type.upper() for c in ts.columns}


def _real_tables(sel: exp.Select, schema: Schema) -> dict[str, TableSchema]:
    """alias (lower) -> TableSchema for the plain tables in the FROM/JOINs of `sel`."""
    out = {}
    for s in _sources(sel):
        if isinstance(s, exp.Table) and not s.args.get("db") and s.name.lower() in schema:
            out[_src_alias(s)] = schema[s.name.lower()]
    return out


def _resolve(col: exp.Column, sel: exp.Select, schema: Schema):
    """(TableSchema, alias) of the table that owns `col` in `sel`, or None."""
    tabs = _real_tables(sel, schema)
    name = col.name.lower()
    if col.table:
        ts = tabs.get(col.table.lower())
        return (ts, col.table.lower()) if ts and name in _col_types(ts) else None
    # an unqualified column is only safe when every source is a known plain table
    if len(tabs) != len(_sources(sel)):
        return None
    hits = [(ts, a) for a, ts in tabs.items() if name in _col_types(ts)]
    return hits[0] if len(hits) == 1 else None


def _conjuncts(e: exp.Expression | None) -> list[exp.Expression]:
    if e is None:
        return []
    while isinstance(e, exp.Paren):
        e = e.this
    if isinstance(e, exp.And):
        return _conjuncts(e.left) + _conjuncts(e.right)
    return [e]


def _and(parts: list[exp.Expression]) -> exp.Expression | None:
    parts = [exp.Paren(this=p.copy()) if isinstance(p, exp.Or) else p.copy() for p in parts]
    if not parts:
        return None
    out = parts[0]
    for p in parts[1:]:
        out = exp.And(this=out, expression=p)
    return out


def _or(parts: list[exp.Expression]) -> exp.Expression:
    parts = [exp.Paren(this=p.copy()) for p in parts]
    out = parts[0]
    for p in parts[1:]:
        out = exp.Or(this=out, expression=p)
    return out


def _set_where(sel: exp.Select, parts: list[exp.Expression]) -> None:
    e = _and(parts)
    if e is None:
        sel.set("where", None)
    else:
        sel.set("where", exp.Where(this=e))


def _int(n: int) -> exp.Expression:
    return exp.Neg(this=exp.Literal.number(-n)) if n < 0 else exp.Literal.number(n)


def _date(d: date) -> exp.Expression:
    return exp.Cast(this=exp.Literal.string(d.isoformat()), to=exp.DataType.build("DATE"))


def _lit_int(n: exp.Expression) -> int | None:
    if isinstance(n, exp.Literal) and not n.is_string and re.fullmatch(r"\d+", n.name):
        return int(n.name)
    return None


def _lit_str(n: exp.Expression) -> str | None:
    return n.name if isinstance(n, exp.Literal) and n.is_string else None


def _lit_temporal(n: exp.Expression) -> tuple[datetime, bool] | None:
    """(value, is_date) for DATE 'x' / TIMESTAMP 'x' literals (naive only)."""
    if isinstance(n, exp.Cast) and isinstance(n.this, exp.Literal) and n.this.is_string:
        t = n.to.this
        try:
            if t == exp.DType.DATE:
                return datetime.combine(date.fromisoformat(n.this.name), datetime.min.time()), True
            if t in (exp.DType.TIMESTAMP, exp.DType.TIMESTAMPNTZ):
                v = datetime.fromisoformat(n.this.name)
                return (v, False) if v.tzinfo is None else None
        except ValueError:
            return None
    return None


def _lit_date(n: exp.Expression) -> date | None:
    r = _lit_temporal(n)
    return r[0].date() if r and r[1] else None


def _is_text_cast(n: exp.Expression) -> bool:
    return isinstance(n, exp.Cast) and n.to.this in (exp.DType.TEXT, exp.DType.VARCHAR)


def _canon_date(s: str) -> date | None:
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def _canon_int(s: str) -> int | None:
    return int(s) if re.fullmatch(r"(0|[1-9]\d{0,17})", s) else None


def _comparison(c: exp.Expression):
    """(op, lhs, rhs) with the literal on the right when only the left side is a literal."""
    op = _CMP.get(type(c))
    if op is None:
        return None
    lhs, rhs = c.this, c.expression
    if _is_const(lhs) and not _is_const(rhs):
        return _FLIP[op], rhs, lhs
    return op, lhs, rhs


def _is_const(n: exp.Expression) -> bool:
    return not any(True for _ in n.find_all(exp.Column))


def _expand_between(c: exp.Expression) -> list[exp.Expression]:
    if isinstance(c, exp.Between):
        return [
            exp.GTE(this=c.this.copy(), expression=c.args["low"].copy()),
            exp.LTE(this=c.this.copy(), expression=c.args["high"].copy()),
        ]
    return [c]


def _next_month(d: date) -> date:
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def _date_range(col: exp.Column, lo: date | None, hi_excl: date | None) -> list[exp.Expression]:
    out: list[exp.Expression] = []
    if lo is not None:
        out.append(exp.GTE(this=col.copy(), expression=_date(lo)))
    if hi_excl is not None:
        out.append(exp.LT(this=col.copy(), expression=_date(hi_excl)))
    return out


def _ym_cmp(y: exp.Column, m: exp.Column, op: str, v: int) -> list[exp.Expression]:
    """Predicates equivalent to `y*100 + m <op> v` for month values 0..99."""
    yv, mv = divmod(v, 100)
    cmp = lambda col, o, n: _OPCLS[o](this=col.copy(), expression=_int(n))  # noqa: E731
    if op == "=":
        return [cmp(y, "=", yv), cmp(m, "=", mv)]
    if op in (">=", ">"):
        extra = cmp(y, ">=", yv)
        main = exp.Paren(
            this=exp.Or(
                this=cmp(y, ">", yv),
                expression=exp.And(this=cmp(y, "=", yv), expression=cmp(m, op, mv)),
            )
        )
        return [extra, main]
    if op in ("<=", "<"):
        extra = cmp(y, "<=", yv)
        main = exp.Paren(
            this=exp.Or(
                this=cmp(y, "<", yv),
                expression=exp.And(this=cmp(y, "=", yv), expression=cmp(m, op, mv)),
            )
        )
        return [extra, main]
    return []


def _changed(old: exp.Expression, new: exp.Expression) -> bool:
    return old.sql(dialect=DIALECT) != new.sql(dialect=DIALECT)


# ----------------------------------------------------------------------------- partition_range


def _part_info(col: exp.Expression, sel: exp.Select, schema: Schema):
    """(name, type, TableSchema) when `col` is a partition column of a table in `sel`."""
    if not isinstance(col, exp.Column):
        return None
    r = _resolve(col, sel, schema)
    if r is None:
        return None
    ts, _ = r
    name = col.name.lower()
    if name not in {p.lower() for p in ts.partition_columns}:
        return None
    return name, _col_types(ts)[name], ts


def _year_month_pair(a: exp.Column, b: exp.Column, sel: exp.Select, schema: Schema) -> bool:
    ia, ib = _part_info(a, sel, schema), _part_info(b, sel, schema)
    if not ia or not ib or ia[2] is not ib[2]:
        return False
    da = {k.lower(): v for k, v in ia[2].partition_derivations.items()}.get(ia[0])
    db = {k.lower(): v for k, v in ib[2].partition_derivations.items()}.get(ib[0])
    return bool(
        da
        and db
        and da.transform == "year"
        and db.transform == "month"
        and da.source_column == db.source_column
        and (a.table or "") == (b.table or "")
    )


def _concat_parts(n: exp.Expression) -> list[exp.Expression] | None:
    if isinstance(n, exp.DPipe):
        left, right = _concat_parts(n.this), _concat_parts(n.expression)
        return (left or [n.this]) + (right or [n.expression])
    return None


def _ym_text(n: exp.Expression, sel, schema):
    """Match CAST(y AS VARCHAR) || [sep] || lpad(CAST(m AS VARCHAR), 2, '0') -> (y, m, sep)."""
    parts = _concat_parts(n)
    if not parts or len(parts) not in (2, 3):
        return None
    sep = ""
    if len(parts) == 3:
        s = _lit_str(parts[1])
        if s is None:
            return None
        sep = s
    y, lp = parts[0], parts[-1]
    if not (_is_text_cast(y) and isinstance(y.this, exp.Column)):
        return None
    if not (isinstance(lp, exp.Pad) and lp.args.get("is_left")):
        return None
    mc = lp.this
    if not (_is_text_cast(mc) and isinstance(mc.this, exp.Column)):
        return None
    if _lit_int(lp.args.get("expression")) != 2 or _lit_str(lp.args.get("fill_pattern")) != "0":
        return None
    if not _year_month_pair(y.this, mc.this, sel, schema):
        return None
    return y.this, mc.this, sep


def _ym_arith(n: exp.Expression, sel, schema):
    """Match y * 100 + m -> (y, m)."""
    if not isinstance(n, exp.Add):
        return None
    for a, b in ((n.this, n.expression), (n.expression, n.this)):
        if isinstance(a, exp.Mul) and isinstance(b, exp.Column):
            for yy, k in ((a.this, a.expression), (a.expression, a.this)):
                if isinstance(yy, exp.Column) and _lit_int(k) == 100:
                    if _year_month_pair(yy, b, sel, schema):
                        return yy, b
    return None


def _date_pred(c: exp.Expression, sel, schema) -> list[exp.Expression] | None:
    """Rewrite one conjunct that applies a function/cast to a DATE partition column."""
    cmp = _comparison(c)
    if cmp is not None:
        op, lhs, rhs = cmp
        if isinstance(lhs, exp.Year) and (p := _part_info(lhs.this, sel, schema)):
            n = _lit_int(rhs)
            if p[1] == "DATE" and n is not None and 1 <= n <= 9998:
                col = lhs.this
                a, b = date(n, 1, 1), date(n + 1, 1, 1)
                return {
                    "=": _date_range(col, a, b),
                    ">=": _date_range(col, a, None),
                    ">": _date_range(col, b, None),
                    "<": _date_range(col, None, a),
                    "<=": _date_range(col, None, b),
                }.get(op)
        p = _part_info(lhs.this, sel, schema) if hasattr(lhs, "this") else None
        if isinstance(lhs, exp.TimeToStr) and op == "=" and p:
            fmt, val = _lit_str(lhs.args.get("format")), _lit_str(rhs)
            if p[1] == "DATE" and fmt and val:
                col = lhs.this
                if fmt == "%Y-%m" and re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", val):
                    d = date.fromisoformat(val + "-01")
                    return _date_range(col, d, _next_month(d))
                if fmt == "%Y" and re.fullmatch(r"[1-9]\d{3}", val):
                    n = int(val)
                    return _date_range(col, date(n, 1, 1), date(n + 1, 1, 1)) if n < 9999 else None
                if fmt == "%Y-%m-%d" and (d := _canon_date(val)):
                    return [exp.EQ(this=col.copy(), expression=_date(d))]
        if isinstance(lhs, exp.TimestampTrunc) and (p := _part_info(lhs.this, sel, schema)):
            d = _lit_date(rhs)
            unit = (lhs.args.get("unit").name or "").lower() if lhs.args.get("unit") else ""
            if p[1] == "DATE" and d is not None:
                col = lhs.this
                if unit == "day" and op == "=":
                    return [exp.EQ(this=col.copy(), expression=_date(d))]
                end = {
                    "month": lambda x: _next_month(x) if x.day == 1 else None,
                    "year": lambda x: (
                        date(x.year + 1, 1, 1) if (x.month, x.day) == (1, 1) else None
                    ),
                    "quarter": lambda x: (
                        _add_months(x, 3) if x.day == 1 and x.month % 3 == 1 else None
                    ),
                }.get(unit)
                e = end(d) if end else None
                if e is not None and d.year < 9999:
                    return {
                        "=": _date_range(col, d, e),
                        ">=": _date_range(col, d, None),
                        "<": _date_range(col, None, d),
                    }.get(op)
        if _is_text_cast(lhs) and (p := _part_info(lhs.this, sel, schema)):
            s = _lit_str(rhs)
            if p[1] == "DATE" and s is not None and (d := _canon_date(s)):
                return [_OPCLS[op](this=lhs.this.copy(), expression=_date(d))]
        if _is_text_cast(lhs) and (p := _part_info(lhs.this, sel, schema)) and p[1] in _INT_TYPES:
            s = _lit_str(rhs)
            if s is not None and (n := _canon_int(s)) is not None and op in ("=", "<>"):
                return [_OPCLS[op](this=lhs.this.copy(), expression=_int(n))]
        # integer partition pairs: y*100+m and the text concatenation
        if (m := _ym_arith(lhs, sel, schema)) and (v := _lit_int(rhs)) is not None:
            return _ym_cmp(m[0], m[1], op, v) or None
        if (m := _ym_text(lhs, sel, schema)) and (s := _lit_str(rhs)) is not None:
            y, mo, sep = m
            rx = re.fullmatch(r"(\d{4})" + re.escape(sep) + r"(\d{2})", s)
            if rx:
                return _ym_cmp(y, mo, op, int(rx.group(1)) * 100 + int(rx.group(2))) or None
    if isinstance(c, exp.Like) and _is_text_cast(c.this):
        p = _part_info(c.this.this, sel, schema)
        pat = _lit_str(c.expression)
        if p and p[1] == "DATE" and pat:
            col = c.this.this
            if g := re.fullmatch(r"(\d{4})-(0[1-9]|1[0-2])%", pat):
                d = date(int(g.group(1)), int(g.group(2)), 1)
                return _date_range(col, d, _next_month(d)) if d.year < 9999 else None
            if (g := re.fullmatch(r"([1-9]\d{3})%", pat)) and int(g.group(1)) < 9999:
                n = int(g.group(1))
                return _date_range(col, date(n, 1, 1), date(n + 1, 1, 1))
    if isinstance(c, exp.In) and not c.args.get("query") and _is_text_cast(c.this):
        p = _part_info(c.this.this, sel, schema)
        vals = [_lit_str(v) for v in c.expressions]
        if p and p[1] in _INT_TYPES and vals and all(v is not None for v in vals):
            ints = [_canon_int(v) for v in vals]
            if all(i is not None for i in ints):
                return [exp.In(this=c.this.this.copy(), expressions=[_int(i) for i in ints])]
        if p and p[1] == "DATE" and vals and all(v is not None and _canon_date(v) for v in vals):
            return [
                exp.In(this=c.this.this.copy(), expressions=[_date(_canon_date(v)) for v in vals])
            ]
    return None


def _add_months(d: date, k: int) -> date:
    t = d.year * 12 + d.month - 1 + k
    return date(t // 12, t % 12 + 1, 1)


def partition_range(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Function or cast on a partition column becomes a range/equality on the column itself.

    Assumes years of 4 digits in text comparisons (year 1000..9999); DATE partitions only.
    """
    sc = _norm_schema(schema)
    if not sc:
        return None
    tree = tree.copy()
    done = False
    for sel in list(tree.find_all(exp.Select)):
        w = sel.args.get("where")
        if w is None:
            continue
        conj: list[exp.Expression] = []
        for c in _conjuncts(w.this):
            conj += _expand_between(c) if _between_ok(c, sel, sc) else [c]
        # year(dt) = Y AND month(dt) = M -> one month range
        merged = _merge_year_month(conj, sel, sc)
        pre = [x.sql() for x in merged] != [x.sql() for x in conj]
        conj = merged
        new: list[exp.Expression] = []
        hit = pre
        for c in conj:
            r = _date_pred(c, sel, sc)
            if r:
                new += r
                hit = True
            else:
                new.append(c)
        if hit:
            _set_where(sel, new)
            done = True
    return tree if done else None


def _between_ok(c, sel, sc) -> bool:
    return isinstance(c, exp.Between) and not isinstance(c.this, exp.Column)


def _merge_year_month(conj, sel, sc):
    years, months = {}, {}
    for i, c in enumerate(conj):
        cmp = _comparison(c)
        if not cmp or cmp[0] != "=":
            continue
        _, lhs, rhs = cmp
        n = _lit_int(rhs)
        if n is None:
            continue
        if isinstance(lhs, exp.Year) and (p := _part_info(lhs.this, sel, sc)) and p[1] == "DATE":
            years[lhs.this.sql()] = (i, n, lhs.this)
        if isinstance(lhs, exp.Month) and (p := _part_info(lhs.this, sel, sc)) and p[1] == "DATE":
            months[lhs.this.sql()] = (i, n, lhs.this)
    drop: set[int] = set()
    repl: dict[int, list[exp.Expression]] = {}
    for k, (iy, y, col) in years.items():
        if k in months and 1 <= y <= 9998 and 1 <= months[k][1] <= 12:
            d = date(y, months[k][1], 1)
            repl[iy] = _date_range(col, d, _next_month(d))
            drop.add(months[k][0])
    out: list[exp.Expression] = []
    for i, c in enumerate(conj):
        if i in drop:
            continue
        out += repl.get(i, [c])
    return out


# --------------------------------------------------------------------- derive_partition_filter


def derive_partition_filter(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Filter on the source column of a partition column also filters the partition column.

    The original filter stays. Uses the partition_derivations declared in the schema.
    """
    sc = _norm_schema(schema)
    if not sc:
        return None
    tree = tree.copy()
    done = False
    for sel in list(tree.find_all(exp.Select)):
        w = sel.args.get("where")
        if w is None:
            continue
        conj: list[exp.Expression] = []
        for c in _conjuncts(w.this):
            conj += _expand_between(c) if isinstance(c, exp.Between) else [c]
        used = {x.name.lower() for x in w.find_all(exp.Column)}
        tabs = _real_tables(sel, sc)
        bounds: dict[tuple[str, str], list] = {}  # (alias, source col) -> [lo, hi, colnode]
        for c in conj:
            cmp = _comparison(c)
            if not cmp or cmp[0] == "<>" or not isinstance(cmp[1], exp.Column):
                continue
            op, col, rhs = cmp
            t = _lit_temporal(rhs)
            r = _resolve(col, sel, sc)
            if not t or not r:
                continue
            ts, alias = r
            ctype = _col_types(ts)[col.name.lower()]
            if ctype not in ("DATE", "TIMESTAMP") and not ctype.startswith("TIMESTAMP"):
                continue
            v, is_date = t
            d = v.date()
            midnight = v.time() == datetime.min.time()
            lo = hi = None
            if op in ("=", ">=", ">"):
                lo = d + timedelta(days=1) if (op == ">" and ctype == "DATE") else d
            if op in ("=", "<=", "<"):
                hi = d - timedelta(days=1) if (op == "<" and (midnight or ctype == "DATE")) else d
            b = bounds.setdefault((alias, col.name.lower()), [None, None, col])
            if lo is not None:
                b[0] = lo if b[0] is None else max(b[0], lo)
            if hi is not None:
                b[1] = hi if b[1] is None else min(b[1], hi)
        add: list[exp.Expression] = []
        for (alias, src), (lo, hi, col) in bounds.items():
            ts = tabs[alias]
            ders = {
                p.lower(): d
                for p, d in ts.partition_derivations.items()
                if d.source_column.lower() == src
            }
            if not ders or any(p in used for p in ders):
                continue

            def pc(n: str, q: str = col.table) -> exp.Column:
                return exp.column(n, table=q or None)

            yname = next((p for p, d in ders.items() if d.transform == "year"), None)
            mname = next((p for p, d in ders.items() if d.transform == "month"), None)
            dname = next((p for p, d in ders.items() if d.transform == "date"), None)
            if dname:
                if lo is not None and lo == hi:
                    add.append(exp.EQ(this=pc(dname), expression=_date(lo)))
                else:
                    if lo is not None:
                        add.append(exp.GTE(this=pc(dname), expression=_date(lo)))
                    if hi is not None:
                        add.append(exp.LTE(this=pc(dname), expression=_date(hi)))
            if yname and mname:
                if lo is not None:
                    add += _ym_cmp(pc(yname), pc(mname), ">=", lo.year * 100 + lo.month)
                if hi is not None:
                    add += _ym_cmp(pc(yname), pc(mname), "<=", hi.year * 100 + hi.month)
                if lo is not None and hi is not None and lo.year == hi.year:
                    add = [a for a in add if not isinstance(a, exp.Paren)]
                    add += [
                        exp.GTE(this=pc(mname), expression=_int(lo.month)),
                        exp.LTE(this=pc(mname), expression=_int(hi.month)),
                    ]
            elif yname:
                if lo is not None and lo.year == (hi.year if hi else None):
                    add.append(exp.EQ(this=pc(yname), expression=_int(lo.year)))
                else:
                    if lo is not None:
                        add.append(exp.GTE(this=pc(yname), expression=_int(lo.year)))
                    if hi is not None:
                        add.append(exp.LTE(this=pc(yname), expression=_int(hi.year)))
        if add:
            _set_where(sel, conj_orig(w) + add)
            done = True
    return tree if done else None


def conj_orig(w: exp.Where) -> list[exp.Expression]:
    return _conjuncts(w.this)


# ----------------------------------------------------------------------------- explicit_projection


def _inside(node: exp.Expression, target: exp.Expression) -> bool:
    p = node.parent
    while p is not None:
        if p is target:
            return True
        p = p.parent
    return False


def _star_only(sel: exp.Expression) -> exp.Table | None:
    if not isinstance(sel, exp.Select) or len(sel.expressions) != 1:
        return None
    if not isinstance(sel.expressions[0], exp.Star) or sel.args.get("distinct"):
        return None
    if sel.args.get("joins") or sel.args.get("group") or sel.args.get("having"):
        return None
    f = _from(sel)
    if f is None or not isinstance(f.this, exp.Table) or f.this.args.get("db"):
        return None
    return f.this


def _used_columns(ref: exp.Select, target: exp.Expression, alias: str, cols: set[str]):
    """Columns of `alias` used in `ref` (outside `target`); None when a star hides the usage."""
    used: set[str] = set()
    for st in ref.find_all(exp.Star):
        if _inside(st, target):
            continue
        if isinstance(st.parent, exp.Count):
            continue
        # a star on the select list of `ref` itself exposes every column
        return None
    for c in ref.find_all(exp.Column):
        if _inside(c, target):
            continue
        n = c.name.lower()
        if isinstance(c.this, exp.Star):
            return None
        if c.table:
            if c.table.lower() == alias:
                used.add(n)
        elif n in cols:
            used.add(n)
    return used


def explicit_projection(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """`SELECT *` inside a CTE or subquery becomes the columns the outer query uses."""
    sc = _norm_schema(schema)
    if not sc:
        return None
    tree = tree.copy()
    done = False
    targets: list[tuple[exp.Select, exp.Expression, list[tuple[exp.Select, str]], str]] = []
    for sub in tree.find_all(exp.Subquery):
        inner = sub.this
        tbl = _star_only(inner)
        if tbl is None or tbl.name.lower() not in sc or not sub.alias:
            continue
        ref = sub.find_ancestor(exp.Select)
        if ref is None or ref is inner or sub.parent is None:
            continue
        if not isinstance(sub.parent, (exp.From, exp.Join)):
            continue
        targets.append((inner, sub, [(ref, sub.alias.lower())], tbl.name.lower()))
    for cte in tree.find_all(exp.CTE):
        inner = cte.this
        tbl = _star_only(inner)
        if tbl is None or tbl.name.lower() not in sc or tbl.name.lower() == cte.alias.lower():
            continue
        refs = []
        for t in tree.find_all(exp.Table):
            if t.name.lower() == cte.alias.lower() and not t.args.get("db") and not _inside(t, cte):
                r = t.find_ancestor(exp.Select)
                if r is None:
                    refs = []
                    break
                refs.append((r, (t.alias or t.name).lower()))
        if refs:
            targets.append((inner, cte, refs, tbl.name.lower()))
    for inner, target, refs, tname in targets:
        ts = sc[tname]
        cols = [c.name for c in ts.columns]
        colset = {c.lower() for c in cols}
        used: set[str] = set()
        ok = True
        for ref, alias in refs:
            u = _used_columns(ref, target, alias, colset)
            if u is None:
                ok = False
                break
            used |= u
        if not ok:
            continue
        keep = [c for c in cols if c.lower() in used] or cols[:1]
        if len(keep) == len(cols):
            continue
        inner.set("expressions", [exp.column(c) for c in keep])
        done = True
    return tree if done else None


# ----------------------------------------------------------------------------- filter_pushdown


def _null_rejecting(c: exp.Expression) -> bool:
    if isinstance(c, tuple(_CMP)) and not isinstance(c, exp.NEQ):
        return True
    if isinstance(c, (exp.Between, exp.Like)):
        return True
    return isinstance(c, exp.In) and not c.args.get("query")


def _group_keys(g: exp.Group) -> tuple[set[str], bool]:
    keys: set[str] = set()
    multi = False
    for e in g.expressions:
        if isinstance(e, (exp.Rollup, exp.Cube, exp.GroupingSets)):
            multi = True
            for x in e.find_all(exp.Column):
                keys.add(x.name.lower())
        elif isinstance(e, exp.Column):
            keys.add(e.name.lower())
    if g.args.get("rollup") or g.args.get("cube") or g.args.get("grouping_sets"):
        multi = True
        for x in g.find_all(exp.Column):
            keys.add(x.name.lower())
    return keys, multi


def _pushable_outputs(inner: exp.Expression) -> tuple[dict[str, exp.Column], bool] | None:
    """Output name -> underlying bare column that a filter may move below `inner`."""
    if not isinstance(inner, exp.Select) or inner.args.get("limit") or inner.args.get("offset"):
        return None
    if inner.args.get("distinct") or inner.args.get("qualify") or inner.args.get("with_"):
        return None
    if inner.args.get("with"):
        return None
    group = inner.args.get("group")
    windows = [w for e in inner.expressions for w in e.find_all(exp.Window)]
    has_agg = any(
        True for e in inner.expressions for _ in e.find_all(exp.AggFunc) if not _in_window(_)
    )
    safe: set[str] | None = None
    multi = False
    if group is not None:
        safe, multi = _group_keys(group)
    elif has_agg:
        return None
    for w in windows:
        part = {
            p.name.lower() for p in w.args.get("partition_by") or [] if isinstance(p, exp.Column)
        }
        safe = part if safe is None else safe & part
    out: dict[str, exp.Column] = {}
    for e in inner.expressions:
        base = e.this if isinstance(e, exp.Alias) else e
        if not isinstance(base, exp.Column) or isinstance(base.this, exp.Star):
            continue
        if safe is not None and base.name.lower() not in safe:
            continue
        out[e.alias_or_name.lower()] = base
    return out, multi


def _in_window(n: exp.Expression) -> bool:
    return n.find_ancestor(exp.Window) is not None


def _single_source_ref(sel: exp.Select, sc_ctes: dict[str, exp.CTE], refcount: dict[str, int]):
    """(inner select, alias) when `sel` reads from exactly one subquery or single-use CTE."""
    if sel.args.get("joins"):
        return None
    f = _from(sel)
    if f is None:
        return None
    src = f.this
    if isinstance(src, exp.Subquery) and isinstance(src.this, exp.Select):
        return src.this, (src.alias or "").lower()
    if isinstance(src, exp.Table) and not src.args.get("db"):
        n = src.name.lower()
        if n in sc_ctes and refcount.get(n, 0) == 1 and isinstance(sc_ctes[n].this, exp.Select):
            return sc_ctes[n].this, (src.alias or src.name).lower()
    return None


def _ctes_and_refs(tree: exp.Expression):
    ctes = {c.alias.lower(): c for c in tree.find_all(exp.CTE)}
    refs: dict[str, int] = {}
    for t in tree.find_all(exp.Table):
        if not t.args.get("db") and t.name.lower() in ctes:
            refs[t.name.lower()] = refs.get(t.name.lower(), 0) + 1
    return ctes, refs


def filter_pushdown(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Move a filter from outside a GROUP BY / ROLLUP / window (or shared CTE) to its source.

    Only for filters on group keys (every window PARTITION BY for windows) and, for ROLLUP,
    CUBE and GROUPING SETS, only null-rejecting filters (subtotal rows have NULL keys).
    """
    tree = tree.copy()
    done = False
    ctes, refs = _ctes_and_refs(tree)
    for sel in list(tree.find_all(exp.Select)):
        w = sel.args.get("where")
        if w is None:
            continue
        src = _single_source_ref(sel, ctes, refs)
        if src is None:
            continue
        inner, alias = src
        po = _pushable_outputs(inner)
        if po is None:
            continue
        outs, multi = po
        keep: list[exp.Expression] = []
        pushed: list[exp.Expression] = []
        for c in _conjuncts(w.this):
            cols = list(c.find_all(exp.Column))
            ok = (
                bool(cols)
                and not list(c.find_all(exp.Subquery))
                and all(
                    (not x.table or x.table.lower() == alias) and x.name.lower() in outs
                    for x in cols
                )
            )
            if ok and multi and not _null_rejecting(c):
                ok = False
            if not ok:
                keep.append(c)
                continue
            if multi:
                # the grand-total row is computed from the filtered rows and has NULL keys, so
                # the outer filter must stay to drop it
                keep.append(c)
            n = c.copy()
            for x in list(n.find_all(exp.Column)):
                x.replace(outs[x.name.lower()].copy())
            pushed.append(n)
        if not pushed:
            continue
        iw = inner.args.get("where")
        _set_where(inner, (_conjuncts(iw.this) if iw else []) + pushed)
        _set_where(sel, keep)
        done = True
    if _pushdown_shared_cte(tree):
        done = True
    return tree if done else None


def _offset_expr(n: exp.Expression):
    """Column [+/- int] -> (Column, offset)."""
    if isinstance(n, exp.Column):
        return n, 0
    if isinstance(n, (exp.Add, exp.Sub)) and isinstance(n.this, exp.Column):
        k = _lit_int(n.expression)
        if k is not None:
            return n.this, k if isinstance(n, exp.Add) else -k
    return None


def _shift(lit: exp.Expression, k: int) -> exp.Expression | None:
    d = _lit_date(lit)
    if d is not None:
        return _date(d + timedelta(days=k))
    n = _lit_int(lit)
    return _int(n + k) if n is not None else None


def _pushdown_shared_cte(tree: exp.Expression) -> bool:
    """CTE read twice and joined on a key offset: filter both reads, inlining the CTE."""
    ctes, refs = _ctes_and_refs(tree)
    done = False
    for sel in list(tree.find_all(exp.Select)):
        w = sel.args.get("where")
        if w is None:
            continue
        by_name: dict[str, list[exp.Table]] = {}
        for s in _sources(sel):
            if isinstance(s, exp.Table) and not s.args.get("db") and s.name.lower() in ctes:
                by_name.setdefault(s.name.lower(), []).append(s)
        for name, ts in by_name.items():
            aliases = [(t.alias or t.name).lower() for t in ts]
            if len(ts) < 2 or len(ts) != refs[name] or len(set(aliases)) != len(aliases):
                continue
            cte = ctes[name]
            po = _pushable_outputs(cte.this)
            if po is None or po[1]:
                continue
            outs = po[0]
            on = [c for j in sel.args.get("joins") or [] for c in _conjuncts(j.args.get("on"))]
            eqs = [e for e in on + _conjuncts(w.this) if isinstance(e, exp.EQ)]
            extra: dict[str, list[exp.Expression]] = {a: [] for a in aliases}
            for c in _conjuncts(w.this):
                cmp = _comparison(c)
                if not cmp or cmp[0] == "<>" or not isinstance(cmp[1], exp.Column):
                    continue
                op, col, lit = cmp
                a = col.table.lower()
                if a not in extra or col.name.lower() not in outs or not _is_const(lit):
                    continue
                extra[a].append(
                    _OPCLS[op](this=outs[col.name.lower()].copy(), expression=lit.copy())
                )
                for e in eqs:
                    left, right = _offset_expr(e.this), _offset_expr(e.expression)
                    if not left or not right:
                        continue
                    for (x, ox), (y, oy) in ((left, right), (right, left)):
                        ya = y.table.lower()
                        if (
                            x.table.lower() == a
                            and x.name.lower() == col.name.lower()
                            and ya in extra
                            and ya != a
                            and y.name.lower() in outs
                        ):
                            sh = _shift(lit, ox - oy)
                            if sh is not None:
                                extra[ya].append(
                                    _OPCLS[op](this=outs[y.name.lower()].copy(), expression=sh)
                                )
            if not any(extra.values()):
                continue
            for t in ts:
                a = (t.alias or t.name).lower()
                body = cte.this.copy()
                iw = body.args.get("where")
                _set_where(body, (_conjuncts(iw.this) if iw else []) + extra[a])
                t.replace(
                    exp.Subquery(
                        this=body, alias=exp.TableAlias(this=exp.to_identifier(t.alias or t.name))
                    )
                )
            cte.pop()
            for wn in list(tree.find_all(exp.With)):
                if not wn.expressions:
                    wn.pop()
            done = True
    return done


# ----------------------------------------------------------------------------- decorrelate_subquery


_AGG_OK = (exp.Avg, exp.Sum, exp.Min, exp.Max)


def _agg_shape(e: exp.Expression):
    """'count', 'agg' or None for a projection that holds exactly one aggregate."""
    aggs = list(e.find_all(exp.AggFunc))
    if len(aggs) != 1 or e.find(exp.Window) or e.find(exp.Subquery):
        return None
    if isinstance(e, exp.Count):
        return "count" if not e.this or isinstance(e.this, (exp.Star, exp.Column)) else None
    a = aggs[0]
    if not isinstance(a, _AGG_OK) or getattr(a, "this", None) is None:
        return None
    ok = (exp.Add, exp.Sub, exp.Mul, exp.Div, exp.Paren)
    n = e
    while n is not a:
        if not isinstance(n, ok):
            return None
        kids = [k for k in (n.this, getattr(n, "expression", None)) if k is not None]
        nxt = [k for k in kids if k is a or list(k.find_all(exp.AggFunc))]
        others = [k for k in kids if k not in nxt]
        if len(nxt) != 1 or any(not isinstance(k, exp.Literal) for k in others):
            return None
        n = nxt[0]
    return "agg"


def _classify(sel_inner: exp.Select, outer: exp.Select, schema: Schema):
    ia = {_src_alias(s) for s in _sources(sel_inner)}
    oa = {_src_alias(s) for s in _sources(outer)}
    inner_tab = _from(sel_inner).this
    ts = schema.get(inner_tab.name.lower()) if isinstance(inner_tab, exp.Table) else None
    icols = set(_col_types(ts)) if ts else set()
    otabs = _real_tables(outer, schema)

    def cls(c: exp.Column):
        if c.table:
            t = c.table.lower()
            if t in ia and t in oa:
                return None
            return "inner" if t in ia else "outer" if t in oa else None
        n = c.name.lower()
        if ts is None:
            return None
        if n in icols:
            return "inner"
        if len(otabs) == len(oa) and any(n in _col_types(o) for o in otabs.values()):
            return "outer"
        return None

    return cls


def _corr_parts(inner: exp.Select, outer: exp.Select, schema: Schema):
    """Split the WHERE of a correlated subquery: (inner-key cols, outer cols, rest)."""
    f = _from(inner)
    if f is None or not isinstance(f.this, exp.Table) or f.this.args.get("db"):
        return None
    if any(
        inner.args.get(k)
        for k in (
            "joins",
            "group",
            "having",
            "limit",
            "order",
            "offset",
            "distinct",
            "with_",
            "with",
            "qualify",
        )
    ):
        return None
    cls = _classify(inner, outer, schema)
    ikeys: list[exp.Column] = []
    okeys: list[exp.Column] = []
    rest: list[exp.Expression] = []
    w = inner.args.get("where")
    for c in _conjuncts(w.this if w else None):
        cols = list(c.find_all(exp.Column))
        kinds = {cls(x) for x in cols}
        if None in kinds:
            return None
        if "outer" in kinds:
            if (
                not isinstance(c, exp.EQ)
                or not isinstance(c.this, exp.Column)
                or not isinstance(c.expression, exp.Column)
            ):
                return None
            a, b = c.this, c.expression
            if cls(a) == "inner" and cls(b) == "outer":
                ikeys.append(a), okeys.append(b)
            elif cls(b) == "inner" and cls(a) == "outer":
                ikeys.append(b), okeys.append(a)
            else:
                return None
        else:
            rest.append(c)
    # a correlated reference outside the WHERE (projection) is not supported
    for e in inner.expressions:
        if any(cls(x) != "inner" for x in e.find_all(exp.Column)):
            return None
    return (ikeys, okeys, rest) if ikeys else None


def _scalar_ctx(sub: exp.Subquery) -> bool:
    return not isinstance(sub.parent, (exp.From, exp.Join, exp.In, exp.Exists, exp.CTE, exp.Table))


def decorrelate_subquery(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Correlated scalar aggregate -> pre-aggregated LEFT JOIN; correlated EXISTS -> IN.

    Scalar: one aggregate (avg/sum/min/max, or a bare count) and equality correlations only.
    The LEFT JOIN returns NULL (COALESCE 0 for count) where the group is missing, as the
    subquery did. EXISTS becomes `key IN (...)` only as a positive top-level WHERE conjunct.
    """
    sc = _norm_schema(schema)
    if not sc:
        return None
    tree = tree.copy()
    done = False
    n_sq = 0
    for sel in list(tree.find_all(exp.Select)):
        # EXISTS as a top-level conjunct of WHERE
        w = sel.args.get("where")
        if w is not None:
            new, hit = [], False
            for c in _conjuncts(w.this):
                if isinstance(c, exp.Exists):
                    q = c.this.this if isinstance(c.this, exp.Subquery) else c.this
                    parts = _corr_parts(q, sel, sc) if isinstance(q, exp.Select) else None
                    if parts and len(parts[0]) == 1:
                        ik, ok_, rest = parts
                        s = exp.select(ik[0].copy()).from_(_from(q).this.copy())
                        if rest:
                            _set_where(s, rest)
                        new.append(exp.In(this=ok_[0].copy(), query=exp.Subquery(this=s)))
                        hit = True
                        continue
                new.append(c)
            if hit:
                _set_where(sel, new)
                done = True
        for sub in list(sel.find_all(exp.Subquery)):
            if sub.find_ancestor(exp.Select) is not sel or not _scalar_ctx(sub):
                continue
            inner = sub.this
            if not isinstance(inner, exp.Select) or len(inner.expressions) != 1:
                continue
            parts = _corr_parts(inner, sel, sc)
            shape = _agg_shape(
                inner.expressions[0].this
                if isinstance(inner.expressions[0], exp.Alias)
                else inner.expressions[0]
            )
            if not parts or not shape:
                continue
            ik, ok_, rest = parts
            n_sq += 1
            qa = f"_sq{n_sq}"
            val = inner.expressions[0]
            val = (val.this if isinstance(val, exp.Alias) else val).copy()
            proj = [exp.alias_(k.copy(), f"_k{i}") for i, k in enumerate(ik)]
            proj.append(exp.alias_(val, "_v"))
            body = exp.select(*proj).from_(_from(inner).this.copy())
            if rest:
                _set_where(body, rest)
            body.set("group", exp.Group(expressions=[k.copy() for k in ik]))
            cond = _and(
                [
                    exp.EQ(this=exp.column(f"_k{i}", table=qa), expression=o.copy())
                    for i, o in enumerate(ok_)
                ]
            )
            join = exp.Join(
                this=exp.Subquery(this=body, alias=exp.TableAlias(this=exp.to_identifier(qa))),
                side="LEFT",
                on=cond,
            )
            sel.set("joins", (sel.args.get("joins") or []) + [join])
            ref = exp.column("_v", table=qa)
            if shape == "count":
                ref = exp.Coalesce(this=ref, expressions=[exp.Literal.number(0)])
            if isinstance(sub.parent, exp.Paren):
                sub.parent.replace(ref)
            else:
                sub.replace(ref)
            done = True
    return tree if done else None


# ----------------------------------------------------------------------------- distinct / order by


def _projected_names(sel: exp.Select) -> list[str]:
    return [e.alias_or_name.lower() for e in sel.expressions]


def _rows_unique(sel: exp.Select) -> bool:
    """True when the select list of `sel` is unique per output row without DISTINCT."""
    if sel.args.get("distinct"):
        return not isinstance(sel.args["distinct"].args.get("on"), exp.Expression)
    g = sel.args.get("group")
    if g is not None:
        keys = g.expressions
        if not keys or any(isinstance(k, (exp.Rollup, exp.Cube, exp.GroupingSets)) for k in keys):
            return False
        if g.args.get("rollup") or g.args.get("cube") or g.args.get("grouping_sets"):
            return False
        have = {
            (e.this if isinstance(e, exp.Alias) else e).sql(dialect=DIALECT)
            for e in sel.expressions
        }
        return all(k.sql(dialect=DIALECT) in have for k in keys)
    return False


def remove_redundant_distinct(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Drop DISTINCT when rows are already unique.

    Cases: grouped select whose list holds every GROUP BY key; DISTINCT over an inner DISTINCT
    that projects the same columns; DISTINCT inside IN/EXISTS subqueries.
    """
    tree = tree.copy()
    done = False
    for sel in list(tree.find_all(exp.Select)):
        d = sel.args.get("distinct")
        if d is None or d.args.get("on"):
            continue
        drop = False
        g = sel.args.get("group")
        if g is not None and _rows_unique(_without_distinct(sel)):
            drop = True
        if not drop and not sel.args.get("joins") and not sel.args.get("group"):
            f = _from(sel)
            if (
                f is not None
                and isinstance(f.this, exp.Subquery)
                and isinstance(f.this.this, exp.Select)
                and _rows_unique(f.this.this)
            ):
                inner_names = set(_projected_names(f.this.this))
                outs = [e for e in sel.expressions if isinstance(e, exp.Column)]
                if (
                    len(outs) == len(sel.expressions)
                    and inner_names <= {c.name.lower() for c in outs}
                    and not any(isinstance(e, exp.Star) for e in sel.expressions)
                ):
                    drop = True
        par = sel.parent.parent if isinstance(sel.parent, exp.Subquery) else sel.parent
        if not drop and not sel.args.get("limit") and isinstance(par, (exp.In, exp.Exists)):
            drop = True
        if drop:
            sel.set("distinct", None)
            done = True
    return tree if done else None


def _without_distinct(sel: exp.Select) -> exp.Select:
    c = sel.copy()
    c.set("distinct", None)
    return c


def remove_redundant_order_by(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Drop ORDER BY (without LIMIT/OFFSET) in subqueries and CTEs: it has no effect there."""
    tree = tree.copy()
    done = False
    for sel in list(tree.find_all(exp.Select)):
        if sel.args.get("order") is None or sel.args.get("limit") or sel.args.get("offset"):
            continue
        d = sel.args.get("distinct")
        if d is not None and d.args.get("on"):
            continue
        p = sel.parent
        if isinstance(p, (exp.Subquery, exp.CTE)) and not isinstance(p.parent, exp.Union):
            sel.set("order", None)
            done = True
    return tree if done else None


# ----------------------------------------------------------------------------- consolidate_scans


def _arm(sel: exp.Expression):
    """(table, alias, conjuncts, projections) of a single-table global-aggregate select."""
    if not isinstance(sel, exp.Select):
        return None
    if any(
        sel.args.get(k)
        for k in (
            "joins",
            "group",
            "having",
            "order",
            "limit",
            "offset",
            "distinct",
            "with_",
            "with",
            "qualify",
        )
    ):
        return None
    f = _from(sel)
    if f is None or not isinstance(f.this, exp.Table) or f.this.args.get("db"):
        return None
    t = f.this
    w = sel.args.get("where")
    conj = _conjuncts(w.this if w else None)
    if any(c.find(exp.Subquery) for c in conj):
        return None
    for e in sel.expressions:
        b = e.this if isinstance(e, exp.Alias) else e
        cols = list(b.find_all(exp.Column))
        aggs = list(b.find_all(exp.AggFunc))
        if b.find(exp.Window) or b.find(exp.Subquery) or b.find(exp.Filter):
            return None
        if aggs:
            if any(not _in_agg(c) for c in cols):
                return None
        elif cols or not isinstance(b, exp.Literal):
            return None
    return t, (t.alias or ""), conj, sel.expressions


def _in_agg(c: exp.Expression) -> bool:
    return c.find_ancestor(exp.AggFunc) is not None


def _filtered(e: exp.Expression, rem: list[exp.Expression]) -> exp.Expression:
    e = (e.this if isinstance(e, exp.Alias) else e).copy()
    if not rem:
        return e
    cond = _and(rem)
    if isinstance(e, exp.AggFunc):
        return exp.Filter(this=e, expression=exp.Where(this=cond))
    for a in list(e.find_all(exp.AggFunc)):
        a.replace(exp.Filter(this=a.copy(), expression=exp.Where(this=cond.copy())))
    return e


def _build_agg_select(arms):
    """One scan computing every arm. Returns (select, names[arm][proj])."""
    t, alias = arms[0][0], arms[0][1]
    sets = [{c.sql(dialect=DIALECT) for c in a[2]} for a in arms]
    common = [c for c in arms[0][2] if all(c.sql(dialect=DIALECT) in s for s in sets)]
    cs = {c.sql(dialect=DIALECT) for c in common}
    rems = [[c for c in a[2] if c.sql(dialect=DIALECT) not in cs] for a in arms]
    proj: list[exp.Expression] = []
    names: list[list[str | None]] = []
    for i, a in enumerate(arms):
        row: list[str | None] = []
        for j, e in enumerate(a[3]):
            b = e.this if isinstance(e, exp.Alias) else e
            if list(b.find_all(exp.AggFunc)):
                nm = f"_a{i}_{j}"
                proj.append(exp.alias_(_filtered(e, rems[i]), nm))
                row.append(nm)
            else:
                row.append(None)
        names.append(row)
    sel = exp.select(*proj).from_(t.copy())
    wh = list(common)
    if all(rems):
        wh.append(_or([_and(r) for r in rems]))
    if wh:
        _set_where(sel, wh)
    return sel, names, alias


def consolidate_scans(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Repeated scans of one table become one scan with FILTER aggregates.

    Covers a SELECT of scalar aggregate subqueries and a UNION ALL of single-table aggregate
    selects (the arms come back through a LATERAL VALUES so empty groups still yield a row).
    """
    tree = tree.copy()
    for sel in list(tree.find_all(exp.Select)):
        if _from(sel) is not None or sel.args.get("where") or len(sel.expressions) < 2:
            continue
        subs = []
        for e in sel.expressions:
            b = e.this if isinstance(e, exp.Alias) else e
            if (
                not isinstance(b, exp.Subquery)
                or not isinstance(b.this, exp.Select)
                or len(b.this.expressions) != 1
            ):
                subs = []
                break
            subs.append((e, b))
        arms = [_arm(b.this) for _, b in subs]
        if not subs or any(a is None for a in arms):
            continue
        if len({(a[0].name.lower(), a[1].lower()) for a in arms}) != 1:
            continue
        if any(not list(a[3][0].find_all(exp.AggFunc)) for a in arms):
            continue
        agg_sel, _, _ = _build_agg_select(arms)
        proj = [
            exp.alias_(x.this.copy(), e.alias_or_name) if e.alias_or_name else x.this.copy()
            for x, (e, _) in zip(agg_sel.expressions, subs, strict=True)
        ]
        new = exp.select(*proj).from_(_from(agg_sel).this.copy())
        if agg_sel.args.get("where"):
            new.set("where", agg_sel.args["where"].copy())
        return new if sel is tree else (sel.replace(new) and tree)
    for un in list(tree.find_all(exp.Union)):
        if un.args.get("distinct") or isinstance(un.parent, exp.Union):
            continue
        flat = _flatten_union(un)
        if flat is None or un.args.get("order") or un.args.get("limit"):
            continue
        arms = [_arm(s) for s in flat]
        if any(a is None for a in arms):
            continue
        if len({(a[0].name.lower(), a[1].lower()) for a in arms}) != 1:
            continue
        if len({len(a[3]) for a in arms}) != 1:
            continue
        agg_sel, names, _ = _build_agg_select(arms)
        if not agg_sel.expressions:
            continue
        cols = [arms[0][3][j].alias_or_name or f"_c{j}" for j in range(len(arms[0][3]))]
        rows = []
        for i, a in enumerate(arms):
            vals = []
            for j, e in enumerate(a[3]):
                b = e.this if isinstance(e, exp.Alias) else e
                vals.append(exp.column(names[i][j], table="_agg") if names[i][j] else b.copy())
            rows.append("(" + ", ".join(v.sql(dialect=DIALECT) for v in vals) + ")")
        colsql = ", ".join(exp.to_identifier(c).sql(dialect=DIALECT) for c in cols)
        text = (
            f"SELECT _u.* FROM ({_sql(agg_sel)}) AS _agg CROSS JOIN LATERAL "
            f"(VALUES {', '.join(rows)}) AS _u({colsql})"
        )
        new = sqlglot.parse_one(text, read=DIALECT)
        return new if un is tree else (un.replace(new) and tree)
    return None


def _flatten_union(u: exp.Expression):
    if isinstance(u, exp.Union):
        if u.args.get("distinct"):
            return None
        a, b = _flatten_union(u.this), _flatten_union(u.expression)
        return None if a is None or b is None else a + b
    if isinstance(u, exp.Subquery):
        return None
    return [u]


# ----------------------------------------------------------------------------- compacted / casts


def use_compacted_table(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """Read the compacted variant of a table (same rows, fewer files) when the schema has one."""
    sc = _norm_schema(schema)
    tree = tree.copy()
    ctes = {c.alias.lower() for c in tree.find_all(exp.CTE)}
    done = False
    for t in list(tree.find_all(exp.Table)):
        if t.args.get("db") or t.name.lower() in ctes:
            continue
        ts = sc.get(t.name.lower())
        if ts is None or not ts.compacted_variant:
            continue
        old = t.name
        t.set("this", exp.to_identifier(ts.compacted_variant))
        if not t.alias:
            t.set("alias", exp.TableAlias(this=exp.to_identifier(old)))
        done = True
    return tree if done else None


def remove_cast_in_predicate(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """CAST(col AS VARCHAR) <op> 'literal' on a data column becomes a typed comparison.

    DATE columns with ISO literals (=, <>, ordering, IN) and integer columns with canonical
    integer literals (=, <>, IN). Also drops a cast to the column's own type. Partition columns
    are handled by partition_range. Assumes 4-digit years for DATE columns.
    """
    sc = _norm_schema(schema)
    if not sc:
        return None
    tree = tree.copy()
    done = False
    for sel in list(tree.find_all(exp.Select)):
        w = sel.args.get("where")
        if w is None:
            continue
        conj: list[exp.Expression] = []
        for c in _conjuncts(w.this):
            conj += (
                _expand_between(c) if isinstance(c, exp.Between) and _is_text_cast(c.this) else [c]
            )
        new, hit = [], False
        for c in conj:
            r = _uncast(c, sel, sc)
            new.append(r if r is not None else c)
            hit |= r is not None
        if hit:
            _set_where(sel, new)
            done = True
    return tree if done else None


def _data_col(n: exp.Expression, sel, sc):
    if not isinstance(n, exp.Column):
        return None
    r = _resolve(n, sel, sc)
    if r is None or n.name.lower() in {p.lower() for p in r[0].partition_columns}:
        return None
    return _col_types(r[0])[n.name.lower()]


def _uncast(c: exp.Expression, sel, sc):
    cmp = _comparison(c)
    if cmp is not None:
        op, lhs, rhs = cmp
        if _is_text_cast(lhs):
            t = _data_col(lhs.this, sel, sc)
            s = _lit_str(rhs)
            if t == "DATE" and s is not None and (d := _canon_date(s)):
                return _OPCLS[op](this=lhs.this.copy(), expression=_date(d))
            if (
                t in _INT_TYPES
                and s is not None
                and op in ("=", "<>")
                and (n := _canon_int(s)) is not None
            ):
                return _OPCLS[op](this=lhs.this.copy(), expression=_int(n))
        if (
            isinstance(lhs, exp.Cast)
            and isinstance(lhs.this, exp.Column)
            and _data_col(lhs.this, sel, sc) == lhs.to.sql(dialect=DIALECT).upper()
        ):
            return _OPCLS[op](this=lhs.this.copy(), expression=rhs.copy())
    if isinstance(c, exp.In) and not c.args.get("query") and _is_text_cast(c.this):
        t = _data_col(c.this.this, sel, sc)
        vals = [_lit_str(v) for v in c.expressions]
        if t == "DATE" and vals and all(v and _canon_date(v) for v in vals):
            return exp.In(
                this=c.this.this.copy(), expressions=[_date(_canon_date(v)) for v in vals]
            )
        if (
            t in _INT_TYPES
            and vals
            and all(v is not None and _canon_int(v) is not None for v in vals)
        ):
            return exp.In(this=c.this.this.copy(), expressions=[_int(_canon_int(v)) for v in vals])
    return None


def approx_count_distinct(tree: exp.Expression, schema: Schema | None) -> exp.Expression | None:
    """COUNT(DISTINCT x) -> approx_count_distinct(x). Changes the result: needs opt-in."""
    tree = tree.copy()
    done = False
    for c in list(tree.find_all(exp.Count)):
        d = c.this
        if (
            isinstance(d, exp.Distinct)
            and len(d.expressions) == 1
            and not isinstance(d.expressions[0], exp.Star)
        ):
            c.replace(exp.ApproxDistinct(this=d.expressions[0].copy()))
            done = True
    return tree if done else None


# ----------------------------------------------------------------------------- driver


Rule = Callable[[exp.Expression, "Schema | None"], "exp.Expression | None"]

# (strategy, function, rationale) in the order used to chain them
RULES: list[tuple[str, Rule, str]] = [
    (
        "decorrelate_subquery",
        decorrelate_subquery,
        "Subquery correlacionada trocada por agregação prévia com JOIN (ou EXISTS por IN).",
    ),
    (
        "remove_redundant_distinct",
        remove_redundant_distinct,
        "DISTINCT removido: as linhas já são únicas.",
    ),
    (
        "remove_redundant_order_by",
        remove_redundant_order_by,
        "ORDER BY removido de subquery/CTE sem LIMIT, onde não tem efeito.",
    ),
    (
        "consolidate_scans",
        consolidate_scans,
        "Varreduras repetidas da mesma tabela unidas em uma só, com agregações FILTER.",
    ),
    (
        "filter_pushdown",
        filter_pushdown,
        "Filtro descido para a fonte, antes do GROUP BY/janela/CTE repetida.",
    ),
    (
        "partition_range",
        partition_range,
        "Função ou cast sobre coluna de partição trocado por intervalo/igualdade na coluna.",
    ),
    (
        "remove_cast_in_predicate",
        remove_cast_in_predicate,
        "CAST na coluna do predicado trocado por comparação com literal do tipo da coluna.",
    ),
    (
        "derive_partition_filter",
        derive_partition_filter,
        "Filtro na coluna de origem ganhou o filtro equivalente na coluna de partição.",
    ),
    (
        "explicit_projection",
        explicit_projection,
        "SELECT * de CTE/subquery trocado pelas colunas usadas pela consulta externa.",
    ),
    (
        "use_compacted_table",
        use_compacted_table,
        "Tabela trocada pela variante compactada (mesmas linhas, menos arquivos).",
    ),
    (
        "approx_count_distinct",
        approx_count_distinct,
        "COUNT(DISTINCT x) trocado por approx_count_distinct(x); resultado aproximado.",
    ),
]
assert {s for s, _, _ in RULES} <= set(STRATEGIES)


def _sql(tree: exp.Expression) -> str:
    return tree.sql(dialect=DIALECT)


def generate_candidates(
    sql: str, schema: Schema | None = None, *, allow_approximate: bool = False
) -> list[Candidate]:
    """Apply every rule to `sql` and return the distinct candidates produced.

    One candidate per applicable rule, plus one chaining all applicable rules when there is
    more than one. approx_count_distinct only runs with allow_approximate=True.
    """
    try:
        tree = sqlglot.parse_one(sql, read=DIALECT)
    except sqlglot.errors.SqlglotError:
        return []
    if not isinstance(tree, (exp.Select, exp.Union, exp.Subquery)):
        return []
    base = _sql(tree)
    out: list[Candidate] = []
    seen = {base}
    applied: list[tuple[str, str]] = []
    for strategy, fn, why in RULES:
        if strategy == "approx_count_distinct" and not allow_approximate:
            continue
        try:
            new = fn(tree, schema)
            text = _sql(new) if new is not None else None
        except Exception:  # a rule bug must not break the others
            continue
        if text is None or text == base:
            continue
        applied.append((strategy, why))
        if text not in seen:
            seen.add(text)
            out.append(Candidate(sql=text, strategy=strategy, rationale=why, source="rule"))
    if len(applied) > 1:
        cur = tree
        used: list[tuple[str, str]] = []
        for strategy, fn, why in RULES:
            if strategy not in {a for a, _ in applied}:
                continue
            try:
                new = fn(cur, schema)
            except Exception:
                continue
            if new is not None and _sql(new) != _sql(cur):
                cur = new
                used.append((strategy, why))
        text = _sql(cur)
        if len(used) > 1 and text not in seen:
            names = ", ".join(s for s, _ in used)
            out.append(
                Candidate(
                    sql=text,
                    strategy=used[0][0],
                    source="rule",
                    rationale=f"Regras encadeadas ({names}). " + " ".join(w for _, w in used),
                )
            )
    return out
