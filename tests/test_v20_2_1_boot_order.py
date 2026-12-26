"""v20.2.1: حلقات الخلفية يجب ألا تبدأ قبل is_running=True.

v19.9.0 أضاف await بعد تشغيلها داخل initialize، فخرجت كلها فوراً على الإنتاج:
التقاط وتحليل بلا معالجة ولا تنبيهات. الاختبار يمنع أي await جديد في هذه النافذة.
"""
import ast
import asyncio
import re
from pathlib import Path

SRC = (Path(__file__).resolve().parent.parent / "main.py").read_text(encoding="utf-8")


def _methods():
    for cls in ast.walk(ast.parse(SRC)):
        if isinstance(cls, ast.ClassDef):
            names = {f.name: f for f in cls.body if isinstance(f, ast.AsyncFunctionDef)}
            if "initialize" in names and "_consumer_loop" in names:
                return names
    raise AssertionError("bot class not found")


def _own_awaits(node):
    """await في جسم الدالة نفسها، لا داخل الدوال المتداخلة."""
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(child, (ast.Await, ast.AsyncFor, ast.AsyncWith)):
            yield child.lineno
        yield from _own_awaits(child)


def test_no_await_between_background_loops_and_end_of_initialize():
    init = _methods()["initialize"]
    start = next(n.lineno for n in ast.walk(init)
                 if isinstance(n, ast.Attribute) and n.attr == "_consumer_loop")
    late = [ln for ln in _own_awaits(init) if ln > start]
    assert not late, f"await بعد تشغيل الحلقات في main.py: {late}"


def test_run_sets_is_running_before_any_await():
    run = _methods()["run"]
    flag = next(n.lineno for n in ast.walk(run) if isinstance(n, ast.Assign)
                and getattr(n.targets[0], "attr", "") == "is_running")
    assert all(ln > flag for ln in _own_awaits(run))


def test_initialize_result_is_followed_by_run_without_yield():
    """المستدعي لا يسلّم الحلقة بين initialize وrun."""
    m = re.search(r"await bot\.initialize\(\)(.*?)await bot\.run\(\)", SRC, re.S)
    assert m and "await" not in re.sub(r"#.*", "", m.group(1))


def test_consumer_started_too_early_dies():
    """إثبات الآلية: حلقة تبدأ وis_running=False تنتهي ولا تعود."""
    async def scenario(yield_before_flag):
        class B:
            is_running = False
            seen = 0

        async def loop():
            while B.is_running:
                B.seen += 1
                await asyncio.sleep(0)
        t = asyncio.ensure_future(loop())
        if yield_before_flag:
            await asyncio.sleep(0)
        B.is_running = True
        await asyncio.sleep(0.01)
        B.is_running = False
        await t
        return B.seen
    assert asyncio.run(scenario(True)) == 0
    assert asyncio.run(scenario(False)) > 0
