#!/usr/bin/env python3
"""Convert .mpr (MSC trace) files to interactive, self-contained HTML.

Usage:
    python3 traceviewer.py <file.mpr>    # one file
    python3 traceviewer.py <directory>   # all *.mpr below it (recursive)
    python3 traceviewer.py               # current directory
"""

import re
import sys
from dataclasses import dataclass
from html import escape
from pathlib import Path
from string import Template


# ── Data Model ───────────────────────────────────────────────────────────────


@dataclass
class Condition:
    name: str
    target: str
    vars: dict  # {"Gas": "== 1", "sp": ">= 0", …}
    preds: tuple = ()  # conjuncts spanning several variables (see `_parse_vars`)


@dataclass
class ProtocolStep:
    """Protocol-level step extracted from `condition BASIC_PROTOCOL` extension.
    Carries the executed action name + protocol number. NOT an MSC `action`."""

    name: str
    prot_no: int


@dataclass
class Action:
    """Standard ITU-T Z.120 MSC `action` event on an instance lifeline."""

    target: str  # instance reference, e.g. 'EVM#evm'
    text: str  # free-form action text from the .mpr file


@dataclass
class Text:
    text: str


# Variables that are EVM constants / indices — never carry useful diff info
_TRIVIAL = re.compile(
    r"^(?:[ad]\d+|pci_?\w*|sd_?m?\d+|sp_(?:min|max)"
    r"|G_\w+|Memory_Expansion_\w+|WordSize"
    r"|ZZZNONSENSE|MOD256|SIGN_LIMIT)$"
)


# ── Parser ───────────────────────────────────────────────────────────────────


def _split(text):
    """Split on ';' while protecting semicolons inside /*$ … $*/."""
    t = re.sub(
        r"/\*\$.*?\$\*/",
        lambda m: m.group().replace(";", "\x00"),
        text,
        flags=re.DOTALL,
    )
    return [p.replace("\x00", ";") for p in t.split(";")]


def _bool_atom(chunk):
    """A bare boolean atom → (var, truth), else None.

    'pc' → ('pc', True);  '!((pc))' → ('pc', False).  Detection is purely
    syntactic — a variable written without a comparison operator is boolean,
    while the ambiguous 'pc == 0/1' form is left to the numeric branch."""
    s, neg = chunk.strip(), False
    while True:
        if s.startswith("(") and s.endswith(")"):
            s = s[1:-1].strip()
        elif s.startswith("!"):
            neg, s = not neg, s[1:].strip()
        else:
            break
    # An identifier, not a bare literal: templates pad conjunctions with '1',
    # which must not surface as a variable named '1'.
    return (s, not neg) if re.fullmatch(r"[A-Za-z_][\w.]*", s) else None


_HEX_RE = re.compile(r"(?<![\w.])0[xX]([0-9A-Fa-f]+)\b")

# A variable reference: a bare name, or a call/index carrying one level of
# nesting — 's((1))', 'a(2, 2)'. The space after the comma is exactly why a
# plain \S+ never matched 'a(2, 2)' and silently dropped the constraint.
_LHS = r"[A-Za-z_][\w.]*(?:\((?:[^()]|\([^()]*\))*\))?"
# Parens around the name are skipped on both sides: conjuncts are often
# parenthesised one by one ('(x == 0) && (y == 1)') and whole names may be
# wrapped ('(evm.Gas) == 10'), while splitting on '&&' hands us the halves.
_CONSTR_RE = re.compile(rf"\s*\(*\s*({_LHS})\s*\)*\s*(==|>=|<=|>|<)\s*(.+?)\s*$")

# The evaluator emits lower bounds the other way round ('0 <= s((1))'), which
# would otherwise be dropped and lose the bound. Mirrored on read, so a range
# still collapses to '0 ≤ s(1) < 256'. Anchored end-to-end: only a bare
# 'literal op variable' qualifies, never a longer arithmetic conjunct.
_MIRROR = {"==": "==", "!=": "!=", "<": ">", "<=": ">=", ">": "<", ">=": "<="}
_REVERSED_RE = re.compile(rf"\s*\(*\s*(-?[\d.]+)\s*(==|>=|<=|>|<)\s*({_LHS})\s*\)*\s*$")

_NEGATE = {"<": ">=", "<=": ">", ">": "<=", ">=": "<", "==": "!=", "!=": "=="}
_CMP_RE = re.compile(r"(.+?)\s*(==|!=|<=|>=|<|>)\s*(.+)")
_FLAG_RE = re.compile(rf"(.+?)\s*(==|!=)\s*({_LHS})")


def _peel(s):
    """Drop parens wrapping the whole expression: '((a + b))' → 'a + b'.
    A leading paren that closes early ('(a) + (b)') is left alone."""
    s = s.strip()
    while s.startswith("(") and s.endswith(")"):
        depth = i = 0
        for i, ch in enumerate(s):
            depth += (ch == "(") - (ch == ")")
            if depth == 0:
                break
        if i != len(s) - 1:  # the opening paren closed before the end
            break
        s = s[1:-1].strip()
    return s


def _flag_definition(chunk):
    """'(!((0 <= a - b == flag)))' → ('flag', '== a - b < 0'), else None.

    The evaluator states a boolean assignment as a *negated equality* between
    the defining comparison and the flag. Per the documented operator priority
    ('==' binds looser than '<='), the operands are the whole comparison and the
    flag, so '!(A == flag)' means 'flag = !A' — and negating the comparison
    recovers the model's own 'flag = a - b < 0'. Without this the conjunct owns
    no variable and the flag never appears in the state at all.

    Deliberately narrow: anything not exactly this shape returns None and is
    listed verbatim under `Predicates` instead."""
    s = _peel(chunk)
    if not s.startswith("!"):
        return None
    m = _FLAG_RE.fullmatch(_peel(s[1:]))
    if not m:
        return None
    cmp_ = _CMP_RE.fullmatch(m[1].strip())
    if not cmp_:
        return None
    lhs, op, rhs = cmp_[1].strip(), cmp_[2], cmp_[3].strip()
    if m[2] == "==":  # '!(A == flag)' → the flag holds the negation of A
        op = _NEGATE[op]
    if re.fullmatch(r"-?[\d.]+", lhs):  # '0 > x' reads better as 'x < 0'
        lhs, op, rhs = rhs, _MIRROR[op], lhs
    return m[3], f"== {lhs} {op} {rhs}"


def _close_parens(v):
    """Drop the ')' left dangling when a wrapped conjunct was split: '0)' → '0'.
    Parens that pair up inside the value ('(a + b) % 2') are kept."""
    while v.endswith(")") and v.count(")") > v.count("("):
        v = v[:-1].rstrip()
    return v


def _dehex(text):
    """Rewrite hex literals as decimal ('0xc8' → '200').

    Traces come in either notation. Normalising here, before anything is keyed
    or compared, keeps variable *names* canonical too ('s((0x1))' → 's((1))'),
    so the stack regex and the `sp` arithmetic work on either dialect."""
    return _HEX_RE.sub(lambda m: str(int(m[1], 16)), text)


def _parse_vars(body):
    """'x == 1 && y >= 2' → ({'x': '== 1', 'y': '>= 2'}, leftover_predicates).

    Repeated constraints on one variable are conjoined, not overwritten
    ('2 > pc > 0' keeps both 'pc < 2' and 'pc > 0'). A bare boolean atom
    becomes an equality to true/false ('pc' → '== true', '!(pc)' → '== false').

    A conjunct that constrains *several* variables at once — typically a negated
    relation like '!((0 <= a + b == c))' — has no single owning variable and so
    cannot enter the map. It is returned separately instead of being discarded,
    because dropping it silently hides a real part of the state. Bare numeric
    padding ('1 && 1', which templates emit) is the one thing thrown away."""
    out, preds = {}, []
    for chunk in _dehex(body).split("&&"):
        chunk = chunk.strip()
        if not chunk:
            continue
        m = _CONSTR_RE.match(chunk)
        r = None if m else _REVERSED_RE.match(chunk)
        flag = None if m or r else _flag_definition(chunk)
        if m:
            var, c = m[1], f"{m[2]} {_close_parens(m[3])}"
        elif r:
            var, c = r[3], f"{_MIRROR[r[2]]} {r[1]}"
        elif flag:
            var, c = flag
        else:
            atom = _bool_atom(chunk)
            if not atom:
                if not re.fullmatch(r"[\d.]+", chunk):
                    preds.append(chunk)
                continue
            var, c = atom[0], f"== {'true' if atom[1] else 'false'}"
        out[var] = f"{out[var]} && {c}" if var in out else c
    return out, preds


def parse(text):
    """Parse .mpr text → list[Condition | ProtocolStep | Action | Text]."""
    events = []
    for s in _split(text):
        s = s.strip()
        if not s:
            continue
        # BASIC_PROTOCOL → protocol step (IMS-specific extension of MSC condition)
        m = re.search(
            r"condition\s+BASIC_PROTOCOL\s*/\*\$\s*(\w+)\s*\([^)]*\)"
            r"\s*prot_no\s*=\s*(\d+)",
            s,
            re.DOTALL,
        )
        if m:
            events.append(ProtocolStep(m[1], int(m[2])))
            continue
        # Generic MSC condition with variable block
        m = re.search(
            r"(?:(\w+)\s*:\s*)?condition\s+(\w+)\s*/\*\$(.*?)\$\*/", s, re.DOTALL
        )
        if m:
            v, preds = _parse_vars(m[3])
            events.append(Condition(m[2], m[1] or "all", v, tuple(preds)))
            continue
        # MSC action event: <inst>:action 'text'
        m = re.search(r"(\S+?)\s*:\s*action\s+'(.*?)'", s, re.DOTALL)
        if m:
            events.append(Action(m[1].strip(), m[2].strip()))
            continue
        # Text / verdict
        m = re.search(r"text\s+'(.*?)'", s, re.DOTALL)
        if m:
            events.append(Text(m[1].strip()))
    return events


# ── Constraints ──────────────────────────────────────────────────────────────

_REL_RE = re.compile(r"\s*(==|>=|<=|>|<)\s*(.+?)\s*$")
_FLIP = {">": "<", ">=": "<="}  # x > L  ≡  L < x


def _pretty(s):
    """Final display pass over an already-rendered expression:

        's((2))'      → 's(2)'      (the doubled index parens are noise)
        '>=' / '<='   → '≥' / '≤'   (ISO 80000-2)

    Numbers are passed through exactly as the trace emits them — a 77-digit
    word bound is left in full rather than folded into a '2^256' shorthand,
    so what is shown is always the value the solver actually produced.

    The evaluator normalises subtraction into a negative coefficient, so
    'a + (-1) * b' is folded back to 'a - b'. Only an explicitly signed literal
    is folded — the sign is stated in the trace, nothing is inferred.

    Text-level and last, so the comparison operators stay ASCII for every
    parsing and collapsing step above."""
    s = re.sub(r"(?<=\w)\(\(([^()]*)\)\)", r"(\1)", s)
    s = re.sub(r"\+\s*\(-1\)\s*\*\s*", "- ", s)  # a + (-1) * b → a - b
    s = re.sub(r"\+\s*\(-([\d.]+)\)\s*\*", r"- \1 *", s)  # a + (-3) * b → a - 3 * b
    s = re.sub(r"\+\s*\(-([\d.]+)\)", r"- \1", s)  # a + (-3)     → a - 3
    return s.replace(">=", "≥").replace("<=", "≤")


def _relations(val):
    """'< 2 && > 0' → [('<', '2'), ('>', '0')], stripping one layer of parens."""
    out = []
    for part in val.split("&&"):
        m = _REL_RE.match(part.strip())
        if m:
            v = m[2].strip()
            if v.startswith("(") and v.endswith(")"):
                v = v[1:-1].strip()
            out.append((m[1], v))
    return out


def _bounds(rels):
    """Exactly one lower and one upper bound → ((lo_op, lo), (hi_op, hi)), else
    None. Both the chained inequality and the interval form need this split."""
    lo = [r for r in rels if r[0] in (">", ">=")]
    hi = [r for r in rels if r[0] in ("<", "<=")]
    return (lo[0], hi[0]) if len(rels) == 2 and len(lo) == len(hi) == 1 else None


def _display_val(v):
    """Stack-cell text: '== 1' → '1'; a two-sided bound collapses to interval
    notation ('>= 0 && < 256' → '[0, 256)'); anything else is left as written.

    The slot index already labels the cell, so spelling the variable out the way
    `_expr` does would only cost width in a 168px column."""
    if v.startswith("== "):
        return _pretty(v[3:])
    b = _bounds(list(dict.fromkeys(_relations(v))))
    if not b:
        return _pretty(v)
    (lo_op, lo_v), (hi_op, hi_v) = b
    return _pretty(
        f"{'[' if lo_op == '>=' else '('}{lo_v}, {hi_v}{']' if hi_op == '<=' else ')'}"
    )


def _expr(var, val, bools=()):
    """Render 'variable + constraint' as readable text:

        'ms == 0 && ms == 0'     → 'ms = 0'      (duplicates dropped)
        'Gas >= 0 && Gas == 200' → 'Gas = 200'   (concrete value wins)
        'pc < 2 && pc > 0'       → '0 < pc < 2'  (ISO 80000-2 chained range)
        'pc > 0'                 → 'pc > 0'       ('=' only for concrete values)
        's((1)) >= 0'            → 's(1) ≥ 0'    (see `_pretty`)

    Variables in `bools` (seen as a boolean somewhere in the trace) read their
    concrete 0/1 as false/true, so an ambiguous initial 'pc == 0' renders as
    'pc = false', consistently with the rest of the timeline.
    """
    return _pretty(_expr_raw(var, val, bools))


def _expr_raw(var, val, bools):
    """`_expr` without the display pass — collapsing only, ASCII operators."""
    rels = list(dict.fromkeys(_relations(val)))  # parse, drop duplicate conjuncts
    if not rels:
        return val  # sentinel ('—') or unparseable
    eqs = [v for op, v in rels if op == "=="]
    if eqs:
        v = eqs[0]
        if var in bools:
            v = {"0": "false", "1": "true"}.get(v, v)
        return f"{var} = {v}"
    b = _bounds(rels)
    if b:
        (lo_op, lo_v), (hi_op, hi_v) = b
        return f"{lo_v} {_FLIP[lo_op]} {var} {hi_op} {hi_v}"
    return " && ".join(f"{var} {op} {v}" for op, v in rels)


# ── State analysis ───────────────────────────────────────────────────────────


def _diff(prev, curr, bools=()):
    """{var: (old, new)} for non-trivial vars whose *rendered* constraint changed
    (bounds collapsed by _expr never produce phantom rows)."""
    out = {}
    for k in sorted(set(prev) | set(curr)):
        if _TRIVIAL.match(k):
            continue
        o, n = prev.get(k, "—"), curr.get(k, "—")
        if _expr(k, o, bools) != _expr(k, n, bools):
            out[k] = (o, n)
    return out


def _meaningful(v):
    """Variables worth showing (EVM constants/indices dropped), sorted by name."""
    return {k: val for k, val in sorted(v.items()) if not _TRIVIAL.match(k)}


def _volatile(events, bools=()):
    """Variables whose *rendered* value changes at least once anywhere in the
    trace — the union of every consecutive `_diff`.

    These are the 'dynamic' variables. They are shown on every state card so a
    value that moved early stays visible at later steps (where it didn't change),
    instead of being buried in the collapsed constants block. Everything else is
    constant for the whole path and lives behind the `Constants` details."""
    conds = [e.vars for e in events if isinstance(e, Condition)]
    vol = set()
    for prev, curr in zip(conds, conds[1:]):
        vol |= set(_diff(prev, curr, bools))
    return vol


def _bool_vars(events):
    """Variables seen in boolean form (true/false) anywhere in the trace.

    A single look-ahead pass: once a variable is known boolean, its ambiguous
    '== 0/1' is rendered as false/true everywhere (including the initial state).
    Variables only ever written as '== 0/1' stay numeric — type is unknowable."""
    out = set()
    for ev in events:
        if isinstance(ev, Condition):
            for k, val in ev.vars.items():
                if any(v in ("true", "false") for _, v in _relations(val)):
                    out.add(k)
    return out


# ── Stack panel ──────────────────────────────────────────────────────────────

# Stack slots: `s((N))` (current, 1-based) or `stack((N))` (legacy, 0-based).
# `AtCode((N))` (bytecode) and scalars like `sp` are intentionally excluded.
_STACK_RE = re.compile(r"^s(?:tack)?\(\((\d+)\)\)$")


def _stack(v):
    """Extract EVM stack slots → [(index, display_value)] sorted bottom→top."""
    out = []
    for k, val in v.items():
        m = _STACK_RE.match(k)
        if m:
            out.append((int(m[1]), _display_val(val)))
    out.sort(key=lambda t: t[0])
    return out


def _sp_count(v):
    """Concrete `sp` (the live element count) as int, else None.

    `sp` is the number of live slots in both the 1-based `s((N))` and the
    legacy 0-based `stack((N))` notations, so trimming by count stays
    notation-agnostic."""
    for op, val in _relations(v.get("sp", "")):
        if op == "==":
            try:
                return int(val)
            except ValueError:
                return None
    return None


def _stack_panel(curr, prev):
    """Render an evm.codes-style stack column (top slot first), showing only the
    live slots up to `sp`. Cells left above `sp` are stale (the EVM moves `sp`
    instead of clearing them) and are hidden.

    Slots absent from the previous *live* stack are flagged green ('pushed') — so
    a stale cell overwritten as the stack regrows reads as a push, not a change;
    slots whose value changed in place are flagged amber ('changed')."""
    cur = _stack(curr)
    sp_n = _sp_count(curr)
    if sp_n is not None:
        cur = cur[:sp_n]  # hide stale cells above sp
    sp = _expr("sp", curr["sp"]) if "sp" in curr else f"sp = {len(cur)}"
    head = (
        '<div class="stack-head"><span class="stack-title">STACK</span>'
        f'<span class="stack-sp">{escape(sp)}</span></div>'
    )
    if not cur:
        return (
            '<div class="stack-panel">'
            + head
            + '<div class="stack-empty">∅ empty</div></div>'
        )
    base = None
    if prev:
        prev_live = _stack(prev)
        p = _sp_count(prev)
        if p is not None:
            prev_live = prev_live[:p]
        base = {i: val for i, val in prev_live}
    slots = []
    for n, (idx, val) in enumerate(reversed(cur)):  # top (highest index) first
        cls = " top" if n == 0 else ""
        if base is not None:
            if idx not in base:
                cls += " pushed"
            elif base[idx] != val:
                cls += " changed"
        slots.append(
            f'<div class="stack-slot{cls}">'
            f'<span class="stack-idx">{idx}</span>'
            f'<span class="stack-val">{escape(val)}</span></div>'
        )
    return '<div class="stack-panel">' + head + "".join(slots) + "</div>"


# ── Card renderers ───────────────────────────────────────────────────────────


def _event(kind, inner):
    """Timeline scaffold shared by every card: coloured marker + card box."""
    return (
        f'<div class="event {kind}"><div class="marker {kind}-marker"></div>'
        f'<div class="card">{inner}</div></div>'
    )


def _head(badge, label, extra=""):
    """Card header: a coloured badge plus optional trailing markup."""
    return (
        f'<div class="card-head"><span class="badge {badge}">{label}</span>'
        f"{extra}</div>"
    )


def _condition_card(ev, prev, bools, vol):
    mv = _meaningful(ev.vars)
    d = _diff(prev, ev.vars, bools) if prev else {}
    # Dynamic scalars (changed somewhere in the trace) stay visible on every card;
    # stack slots live in the STACK panel, the rest are constants (details below).
    dyn = {k: v for k, v in mv.items() if k in vol and not _STACK_RE.match(k)}
    const = {k: v for k, v in mv.items() if k not in vol and not _STACK_RE.match(k)}

    rows = []
    for k, v in dyn.items():
        if k in d:  # moved this step → before/after
            o, n = d[k]
            rows.append(
                f'<tr><td class="old">{escape(_expr(k, o, bools))}</td>'
                f'<td class="new">{escape(_expr(k, n, bools))}</td></tr>'
            )
        else:  # carried over → muted current value
            rows.append(
                f'<tr><td class="cur" colspan="2">'
                f"{escape(_expr(k, v, bools))}</td></tr>"
            )
    caption = "Initial state" if not prev else "Tracked state"
    body = (
        f'<div class="diff"><h4>{caption}</h4><table>{"".join(rows)}</table></div>'
        if rows
        else ""
    )

    # Conjuncts with no owning variable: shown verbatim rather than dropped.
    prows = "".join(
        f'<tr><td class="cur">{escape(_pretty(p))}</td></tr>' for p in ev.preds
    )
    body += (
        f'<div class="diff"><h4>Predicates</h4><table>{prows}</table></div>'
        if prows
        else ""
    )

    crows = "".join(
        f"<tr><td>{escape(_expr(k, v, bools))}</td></tr>" for k, v in const.items()
    )
    full = (
        f"<details><summary>Constants ({len(const)})</summary>"
        f'<table class="state-table"><tr><th>State</th></tr>{crows}</table></details>'
        if const
        else ""
    )
    main = (
        f'<div class="card-cols"><div class="card-main">{body}{full}</div>'
        f"{_stack_panel(ev.vars, prev)}</div>"
    )
    return _event(
        "cond",
        _head(
            "cond-badge",
            escape(ev.name),
            f'<span class="target">{escape(ev.target)}</span>',
        )
        + main,
    )


# An operand list encoded in the action name, terminated by a trailing '_':
# 'PUSH32_max_' → PUSH32(max). Anchored on that terminator, so names that merely
# contain underscores ('ADD_01', 'FINALIZE_TRANSACTION', 'PUSH1_dec') are intact.
_STEP_ARGS_RE = re.compile(r"^(\w+?)_(.+)_$")


def _step_name(name):
    """'PUSH32_max_' → 'PUSH32(max)'; 'mov_0_rax_rbx_' → 'mov(0, rax, rbx)'.

    The underscore is the separator throughout — the same one that splits the
    opcode from its first operand also splits the operands from each other."""
    m = _STEP_ARGS_RE.match(name)
    return f"{m[1]}({', '.join(m[2].split('_'))})" if m else name


def _step_card(ev):
    return _event(
        "step",
        _head(
            "step-badge",
            f"Step #{ev.prot_no}",
            f'<span class="step-name">{escape(_step_name(ev.name))}</span>',
        ),
    )


def _action_card(ev):
    return _event(
        "act",
        _head(
            "act-badge",
            "Action",
            f'<span class="act-target">{escape(ev.target)}</span>',
        )
        + f'<p class="act-text">{escape(ev.text)}</p>',
    )


def _text_card(ev):
    return _event(
        "txt",
        _head("txt-badge", "Verdict") + f'<p class="verdict">{escape(ev.text)}</p>',
    )


# ── HTML Assembly ────────────────────────────────────────────────────────────


def render(events, filename):
    bools = _bool_vars(events)
    vol = _volatile(events, bools)
    prev, cards = {}, []
    for ev in events:
        if isinstance(ev, Condition):
            cards.append(_condition_card(ev, prev, bools, vol))
            prev = ev.vars
        elif isinstance(ev, ProtocolStep):
            cards.append(_step_card(ev))
        elif isinstance(ev, Action):
            cards.append(_action_card(ev))
        elif isinstance(ev, Text):
            cards.append(_text_card(ev))

    return _TMPL.substitute(
        filename=escape(filename),
        timeline="\n".join(cards),
        nc=sum(isinstance(e, Condition) for e in events),
        ns=sum(isinstance(e, ProtocolStep) for e in events),
        na=sum(isinstance(e, Action) for e in events),
        nt=sum(isinstance(e, Text) for e in events),
    )


# ── HTML Template ────────────────────────────────────────────────────────────

_TMPL = Template("""\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Trace · $filename</title>
<style>
  *, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }
  :root { --mono: 'SF Mono', 'Fira Code', 'Cascadia Code', monospace; }

  body {
    font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
    background: linear-gradient(145deg, #0c0c1d 0%, #1a1a3e 100%);
    color: #e2e8f0; min-height: 100vh; line-height: 1.6;
  }

  /* ── Header ── */
  .header {
    position: sticky; top: 0; z-index: 100;
    background: rgba(12, 12, 29, 0.88);
    backdrop-filter: blur(14px); -webkit-backdrop-filter: blur(14px);
    border-bottom: 1px solid rgba(255,255,255,0.07);
    padding: 14px 28px;
    display: flex; align-items: center; gap: 16px; flex-wrap: wrap;
  }
  .header h1 {
    font-size: 17px; font-weight: 600; color: #f1f5f9;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }
  .stats { display: flex; gap: 10px; font-size: 12px; }
  .stat {
    padding: 4px 10px; border-radius: 20px;
    background: rgba(255,255,255,0.06);
    border: 1px solid rgba(255,255,255,0.08);
  }
  .controls { margin-left: auto; display: flex; gap: 6px; }
  .btn {
    padding: 5px 12px; border-radius: 6px;
    border: 1px solid rgba(255,255,255,0.12);
    background: rgba(255,255,255,0.04); color: #94a3b8;
    font-size: 12px; cursor: pointer; transition: all 0.2s;
  }
  .btn:hover { background: rgba(255,255,255,0.10); color: #f1f5f9; }
  .btn.active { background: rgba(255,255,255,0.12); color: #fff; border-color: rgba(255,255,255,0.25); }

  /* ── Timeline ── */
  .timeline {
    max-width: 920px; margin: 28px auto; padding: 0 28px 60px;
    position: relative;
  }
  .timeline::before {
    content: ''; position: absolute; left: 46px; top: 0; bottom: 0;
    width: 2px; background: linear-gradient(180deg, rgba(78,205,196,0.35), rgba(78,205,196,0.05));
  }

  /* ── Events ── */
  .event {
    display: flex; gap: 18px; margin-bottom: 18px; position: relative;
    animation: fadeIn 0.4s ease-out both;
  }
  @keyframes fadeIn {
    from { opacity: 0; transform: translateY(8px); }
    to   { opacity: 1; transform: translateY(0); }
  }
  .event.hidden { display: none; }

  .marker {
    width: 14px; height: 14px; border-radius: 50%; flex-shrink: 0;
    margin-top: 17px; margin-left: 39px; position: relative; z-index: 1;
    transition: transform 0.2s, box-shadow 0.2s;
  }
  .event:hover .marker { transform: scale(1.4); }
  .cond-marker { background: #4ecdc4; box-shadow: 0 0 10px rgba(78,205,196,0.5); }
  .step-marker { background: #a78bfa; box-shadow: 0 0 10px rgba(167,139,250,0.5); }
  .act-marker  { background: #f472b6; box-shadow: 0 0 10px rgba(244,114,182,0.5); }
  .txt-marker  { background: #fbbf24; box-shadow: 0 0 10px rgba(251,191,36,0.5); }

  .card {
    flex: 1;
    background: rgba(255,255,255,0.035);
    border: 1px solid rgba(255,255,255,0.07);
    border-radius: 10px; padding: 14px 18px;
    backdrop-filter: blur(6px); -webkit-backdrop-filter: blur(6px);
    transition: transform 0.2s, box-shadow 0.2s, border-color 0.2s;
  }
  .card:hover {
    transform: translateY(-2px);
    box-shadow: 0 8px 28px rgba(0,0,0,0.35);
    border-color: rgba(255,255,255,0.12);
  }

  .card-head { display: flex; align-items: center; gap: 10px; margin-bottom: 6px; }
  .badge {
    padding: 2px 9px; border-radius: 4px; font-size: 11px;
    font-weight: 600; text-transform: uppercase; letter-spacing: 0.5px;
  }
  .cond-badge { background: rgba(78,205,196,0.14); color: #4ecdc4; }
  .step-badge { background: rgba(167,139,250,0.14); color: #a78bfa; }
  .act-badge  { background: rgba(244,114,182,0.14); color: #f472b6; }
  .txt-badge  { background: rgba(251,191,36,0.14); color: #fbbf24; }
  .target { font-size: 11px; color: #475569; }
  .step-name {
    font-size: 15px; font-weight: 600;
    font-family: var(--mono);
    color: #c4b5fd;
  }
  .act-target {
    font-size: 12px; color: #94a3b8;
    font-family: var(--mono);
  }
  .act-text {
    margin-top: 4px;
    font-size: 13px;
    font-family: var(--mono);
    color: #f9a8d4;
  }

  /* ── Diff table ── */
  .diff h4 { font-size: 12px; color: #94a3b8; margin-bottom: 6px; font-weight: 500; }
  .diff table {
    width: 100%; border-collapse: collapse; font-size: 12px;
    font-family: var(--mono);
  }
  .diff td { padding: 4px 10px; }
  .diff .old { color: #f87171; background: rgba(239,68,68,0.07); border-radius: 3px; }
  .diff .new { color: #4ade80; background: rgba(34,197,94,0.07); border-radius: 3px; }
  .diff .cur { color: #64748b; }   /* dynamic var, carried over unchanged */

  /* ── Constants (collapsible) ── */
  details { margin-top: 10px; }
  summary {
    cursor: pointer; font-size: 11px; color: #475569;
    padding: 4px 0; user-select: none; transition: color 0.15s;
  }
  summary:hover { color: #94a3b8; }
  .state-table {
    width: 100%; border-collapse: collapse; font-size: 11px;
    font-family: var(--mono); margin-top: 6px;
  }
  .state-table td, .state-table th {
    padding: 2px 8px; text-align: left;
    border-bottom: 1px solid rgba(255,255,255,0.025);
  }
  .state-table th { color: #475569; font-weight: 500; }

  /* ── Stack panel (evm.codes-style) ── */
  .card-cols { display: flex; gap: 16px; align-items: flex-start; }
  .card-main { flex: 1; min-width: 0; }
  .stack-panel {
    width: 168px; flex-shrink: 0;
    font-family: var(--mono);
  }
  .stack-head {
    display: flex; justify-content: space-between; align-items: baseline;
    margin-bottom: 6px;
  }
  .stack-title {
    font-size: 10px; letter-spacing: 0.8px; color: #64748b; text-transform: uppercase;
  }
  .stack-sp { font-size: 10px; color: #4ecdc4; }
  .stack-empty {
    font-size: 12px; color: #334155; font-style: italic; text-align: center;
    padding: 10px; border: 1px dashed rgba(255,255,255,0.08); border-radius: 6px;
  }
  .stack-slot {
    display: flex; align-items: center; gap: 8px;
    padding: 5px 9px; margin-bottom: 4px;
    background: rgba(255,255,255,0.04);
    border: 1px solid rgba(255,255,255,0.08);
    border-radius: 6px; font-size: 12px; transition: all 0.2s;
  }
  .stack-slot.top {
    border-color: rgba(78,205,196,0.35);
    box-shadow: 0 0 0 1px rgba(78,205,196,0.10);
  }
  .stack-idx { color: #475569; font-size: 10px; min-width: 18px; text-align: right; }
  .stack-val { color: #e2e8f0; flex: 1; word-break: break-all; }
  .stack-slot.pushed { background: rgba(34,197,94,0.10); border-color: rgba(34,197,94,0.32); }
  .stack-slot.pushed .stack-val { color: #4ade80; }
  .stack-slot.changed { background: rgba(251,191,36,0.10); border-color: rgba(251,191,36,0.32); }
  .stack-slot.changed .stack-val { color: #fbbf24; }

  /* ── Verdict ── */
  .verdict {
    font-size: 15px; font-weight: 600; color: #fbbf24;
    padding: 6px 0; text-shadow: 0 0 20px rgba(251,191,36,0.25);
  }

  @media (max-width: 640px) {
    .header { padding: 10px 14px; }
    .timeline { padding: 0 14px 40px; }
    .marker { margin-left: 19px; }
    .timeline::before { left: 26px; }
    .card-cols { flex-direction: column; }
    .stack-panel { width: 100%; }
  }
</style>
</head>
<body>
  <div class="header">
    <h1>📋 $filename</h1>
    <div class="stats">
      <span class="stat">🔹 $nc conditions</span>
      <span class="stat">▶ $ns steps</span>
      <span class="stat">⚡ $na actions</span>
      <span class="stat">💬 $nt messages</span>
    </div>
    <div class="controls">
      <button class="btn active" onclick="toggle('cond',this)">Conditions</button>
      <button class="btn active" onclick="toggle('step',this)">Steps</button>
      <button class="btn active" onclick="toggle('act',this)">Actions</button>
      <button class="btn active" onclick="toggle('txt',this)">Messages</button>
      <button class="btn" onclick="xAll(true)">Expand All</button>
      <button class="btn" onclick="xAll(false)">Collapse All</button>
    </div>
  </div>
  <div class="timeline">
$timeline
  </div>
  <script>
    function toggle(cls, btn) {
      btn.classList.toggle('active');
      document.querySelectorAll('.event.' + cls).forEach(e => e.classList.toggle('hidden'));
    }
    function xAll(open) {
      document.querySelectorAll('details').forEach(d => d.open = open);
    }
  </script>
</body>
</html>
""")


# ── CLI ──────────────────────────────────────────────────────────────────────


def main():
    target = sys.argv[1] if len(sys.argv) > 1 else "."
    p = Path(target)
    files = [p] if p.is_file() else sorted(p.rglob("*.mpr"))
    if not files:
        print(f"No .mpr files in '{target}'")
        return
    print(f"Converting {len(files)} file(s)...")
    for f in files:
        try:
            html = render(parse(f.read_text("utf-8")), f.name)
            out = f.parent / (f.name + ".html")
            out.write_text(html, "utf-8")
            print(f"  ✓ {out}")
        except Exception as e:
            print(f"  ✗ {f}: {e}")
    print("Done.")


if __name__ == "__main__":
    main()
