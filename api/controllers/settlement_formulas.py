"""
Shadow settlement: the formula language, and working a month out from it.

    [CODE]   an ERCOT item. * stands for anything; every match is added up
    {Name}   the result of another formula
    + - * /  ( )  numbers  < <= > >= ==   MIN(a,b) MAX(a,b) ABS(a) IF(test, yes, no)
    {Supply LZ Houston}, {Supply HB Houston} ...   our deals from Hedging and DAM, in MWh
    OPT([CODE])   zero on days ERCOT did not send the item

Each day is worked out on its own, one value per 15 minutes, so clock-change days (92 or 100
intervals) and formulas that change during a month need nothing special.
"""
import ast
import math
import operator
import re
from datetime import date

BASE_SECONDS = 900
TOKEN = re.compile(r"\[([^\[\]{}]+)\]|\{([^\[\]{}]+)\}")
OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv}
TESTS = {ast.Lt: operator.lt, ast.LtE: operator.le, ast.Gt: operator.gt, ast.GtE: operator.ge, ast.Eq: operator.eq}
FUNCS = {"MIN": (2, min), "MAX": (2, max), "ABS": (1, abs), "IF": (3, lambda t, a, b: a if t else b)}


class FormulaError(ValueError):
    """The formula itself is wrong; the text is shown to the user."""


class MissingData(Exception):
    """An item the formula needs was not in that day's files."""


class Formula:
    def __init__(self, source: str):
        self.codes: list[str] = []
        self.names: list[str] = []
        self._refs: dict[str, tuple[str, str]] = {}

        def swap(m: re.Match) -> str:
            code, name = m[1], m[2]
            kind, value = ("code", code.strip().upper()) if code else ("name", name.strip())
            if kind == "code" and not re.fullmatch(r"[^*]*[^*\s]{2,}.*", value):
                raise FormulaError(f"[{value}] is too wide. Give at least two letters of the code.")
            (self.codes if kind == "code" else self.names).append(value)
            key = f"ref_{len(self._refs)}"
            self._refs[key] = (kind, value)
            return f" {key} "

        if len(source) > 4000:
            raise FormulaError("The formula is too long.")
        if re.search(r"\bref_\d", source):
            raise FormulaError("Put ERCOT codes in [ ] and formula names in { }.")
        try:
            self._tree = ast.parse(TOKEN.sub(swap, source).strip().replace("\n", " "), mode="eval").body
            self._check(self._tree)
        except (SyntaxError, RecursionError, MemoryError, ValueError) as e:
            if isinstance(e, FormulaError):
                raise
            raise FormulaError("The formula could not be read. Check the brackets and signs.") from None

    def _check(self, n: ast.AST) -> None:
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return
        if isinstance(n, ast.Name):
            if n.id not in self._refs:
                raise FormulaError(f"'{n.id}' is not known. Put ERCOT codes in [ ] and formula names in {{ }}.")
            return
        if isinstance(n, ast.BinOp) and type(n.op) in OPS:
            children = [n.left, n.right]
        elif isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            children = [n.operand]
        elif isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in TESTS:
            children = [n.left, n.comparators[0]]
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            if n.func.id == "OPT":
                if len(n.args) != 1 or not isinstance(n.args[0], ast.Name) or self._refs.get(n.args[0].id, ("",))[0] != "code":
                    raise FormulaError("OPT takes one ERCOT code, like OPT([CODE]).")
                return
            if n.func.id not in FUNCS or len(n.args) != FUNCS[n.func.id][0]:
                raise FormulaError(f"{n.func.id} is not a known function, or has the wrong number of parts.")
            children = n.args
        else:
            raise FormulaError("Only + - * / ( ), comparisons, MIN, MAX, ABS, IF and OPT can be used.")
        for c in children:
            self._check(c)

    def run(self, size: int, code_values, name_values) -> list[float]:
        """code_values(pattern) and name_values(name) give one value per interval of the day."""
        def go(n: ast.AST) -> list[float]:
            if isinstance(n, ast.Constant):
                return [float(n.value)] * size
            if isinstance(n, ast.Name):
                kind, value = self._refs[n.id]
                return code_values(value) if kind == "code" else name_values(value)
            if isinstance(n, ast.UnaryOp):
                v = go(n.operand)
                return [-x for x in v] if isinstance(n.op, ast.USub) else v
            if isinstance(n, ast.BinOp):
                f = OPS[type(n.op)]
                return [f(a, b) for a, b in zip(go(n.left), go(n.right))]
            if isinstance(n, ast.Compare):
                f = TESTS[type(n.ops[0])]
                return [float(f(a, b)) for a, b in zip(go(n.left), go(n.comparators[0]))]
            if n.func.id == "OPT":
                try:
                    return go(n.args[0])
                except MissingData:
                    return [0.0] * size
            f = FUNCS[n.func.id][1]
            return [f(*v) for v in zip(*(go(a) for a in n.args))]
        return go(self._tree)


def code_regex(pattern: str) -> re.Pattern:
    return re.compile(".*".join(re.escape(p) for p in pattern.split("*")), re.IGNORECASE)


def spread(values: list[float], seconds: int | None, size: int) -> list[float]:
    """One value per 15 minutes: hourly values repeat, a single value covers the whole day."""
    if seconds is None:
        return values * size
    if seconds < BASE_SECONDS or seconds % BASE_SECONDS or len(values) * (seconds // BASE_SECONDS) != size:
        raise FormulaError(f"This item comes every {seconds} seconds, which formulas cannot use yet.")
    return [v for v in values for _ in range(seconds // BASE_SECONDS)]


def in_effect(rows: list[dict], day: date) -> dict[str, dict]:
    return {r["name"]: r for r in rows
            if r["effective_from"] <= day and (r["effective_to"] is None or day <= r["effective_to"])}


def calculate_day(day: date, formulas: dict[str, tuple[dict, Formula]],
                  items: dict[str, tuple[int | None, list[float]]],
                  given: dict[str, list[float] | Exception] | None = None) -> dict[str, list[float] | Exception]:
    """Every formula of one day. A formula that cannot be worked out returns the reason.

    given: names that are not formulas, with one value per 15 minutes, or the reason there is none.
    """
    size = max((len(v) * s // BASE_SECONDS for s, v in items.values() if s), default=0)
    done: dict[str, list[float] | Exception] = {
        n: v if isinstance(v, Exception) or len(v) == size else FormulaError(f"{n} has {len(v)} intervals, the day has {size}")
        for n, v in (given or {}).items()}
    busy: list[str] = []
    cache: dict[str, list[float]] = {}

    def code_values(pattern: str) -> list[float]:
        if pattern not in cache:
            rx = code_regex(pattern)
            found = [spread(v, s, size) for c, (s, v) in items.items() if rx.fullmatch(c)]
            if not found:
                raise MissingData(f"[{pattern}] is not in the files loaded for this day")
            cache[pattern] = [math.fsum(x) for x in zip(*found)]
        return cache[pattern]

    def name_values(name: str) -> list[float]:
        if name not in done:
            if name not in formulas:
                done[name] = FormulaError(f"There is no formula called {name} on this day")
            elif name in busy:
                raise FormulaError(f"{name} uses itself")
            else:
                busy.append(name)
                try:
                    done[name] = formulas[name][1].run(size, code_values, name_values)
                except ZeroDivisionError:
                    done[name] = FormulaError("It divides by zero")
                except (FormulaError, MissingData) as e:
                    done[name] = e
                busy.pop()
        if isinstance(done[name], Exception):
            raise done[name]
        return done[name]

    for name in formulas:
        try:
            name_values(name)
        except (FormulaError, MissingData):
            pass
    return done
