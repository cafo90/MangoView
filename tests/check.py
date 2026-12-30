# -*- coding: utf-8 -*-
"""돌려 보지 않고 찾는 검사: check.py [소스폴더]
1) 모든 함수의 전역 이름과 모듈.속성이 풀리는지 (드문 경로의 NameError)
2) 실행 중에 다시 대입되는 이름을 from으로 가져오지 않았는지 (옛 값에 머문다)
3) 안 쓰는 mango import"""
import ast
import builtins
import dis
import glob
import importlib
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
D = os.path.abspath(sys.argv[1] if len(sys.argv) > 1 else ROOT)
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp()
sys.dont_write_bytecode = True
sys.path[:0] = [D, os.path.join(ROOT, "_libs")]
bad = 0


def say(*a):
    global bad
    bad += 1
    print("문제:", *a)


def codes(c):
    yield c
    for k in c.co_consts:
        if isinstance(k, types.CodeType):
            yield from codes(k)


mods = []
for f in [D + "/mangoview.py"] + sorted(glob.glob(D + "/mango/*.py")):
    b = os.path.basename(f)[:-3]
    n = b if b == "mangoview" else "mango" if b == "__init__" else "mango." + b
    try:
        mods.append((importlib.import_module(n), open(f, encoding="utf-8").read()))
    except Exception as e:
        say("import", n, repr(e))

again, count = set(), 0
for m, src in mods:
    for x in ast.walk(ast.parse(src)):
        if isinstance(x, ast.Global):
            again |= set(x.names)
    top = compile(src, m.__file__, "exec", dont_inherit=True)
    for c in codes(top):
        ins = list(dis.get_instructions(c))
        local = {i.argval for i in ins if i.opname == "STORE_NAME"} | {"__name__"}
        for i, nxt in zip(ins, ins[1:] + ins[-1:]):
            if i.opname not in ("LOAD_GLOBAL", "STORE_GLOBAL", "LOAD_NAME"):
                continue
            count += 1
            if i.opname == "LOAD_NAME" and c is not top and i.argval in local:
                continue
            if not hasattr(m, i.argval) and not hasattr(builtins, i.argval):
                say("없는 이름", m.__name__, c.co_name, i.argval)
            v = getattr(m, i.argval, None)
            if isinstance(v, types.ModuleType) and v.__name__.startswith("mango.") \
                    and nxt.opname == "LOAD_ATTR" and not hasattr(v, nxt.argval):
                say("없는 속성", m.__name__, "%s.%s" % (i.argval, nxt.argval))
for m, src in mods:
    t = ast.parse(src)
    used = {x.id for x in ast.walk(t) if isinstance(x, ast.Name)}
    for x in t.body:
        if isinstance(x, ast.ImportFrom) and (x.level or (x.module or "").startswith("mango")):
            for a in x.names:
                if a.name in again:
                    say("바뀌는 이름을 from으로 가져옴", m.__name__, a.name)
                if (a.asname or a.name) not in used:
                    say("안 쓰는 import", m.__name__, a.name)
print("모듈 %d개, 전역 이름 %d곳, 문제 %d개" % (len(mods), count, bad))
sys.exit(bad > 0)
