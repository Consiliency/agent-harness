"""Runner-copied pytest plugin. Deliberately imports only the standard library.

Failures collecting evidence must never change pytest's verdict. The parent
requires a complete stream, so a failed write cannot silently grant proof.
"""
import hashlib
import inspect
import json
import os
from pathlib import Path

_seq = 0
_items = {}
_registered = set()
_reports = 0
_deselected = 0
_disabled = False
_distributed = False
_error = False
_error_type = "collector_write_error"
_pending = {}
_xfail = {}


def _write(kind, **fields):
    global _seq, _error, _error_type
    if _disabled:
        return
    try:
        record = {"type": kind, "seq": _seq, "token": os.environ["PHASE_TEST_TOKEN"], **fields}
        line = json.dumps(record, ensure_ascii=False, allow_nan=False) + "\n"
        with open(os.environ["PHASE_TEST_STREAM"], "a", encoding="utf-8") as stream:
            stream.write(line)
        _seq += 1
    except Exception as exc:
        _error = True
        _error_type = type(exc).__name__


def _definition(obj):
    try:
        obj = inspect.unwrap(obj)
        file = inspect.getsourcefile(obj)
        return {"file": str(Path(file).resolve()) if file else None,
                "qualname": getattr(obj, "__qualname__", None)}
    except Exception:
        return {"file": None, "qualname": None}


def _class_definition(cls):
    return {**_definition(cls), "mro": [
        {**_definition(base), "bindings": sorted(vars(base))}
        for base in getattr(cls, "__mro__", ())
    ]}


def _register(item):
    if item.nodeid in _registered:
        return
    try:
        info = getattr(item, "_fixtureinfo", None)
        resolved = getattr(getattr(item, "_request", None), "_fixture_defs", {})
        fixtures = []
        for name in sorted(set(getattr(item, "fixturenames", ())) | set(resolved)):
            definition = resolved.get(name)
            if definition is None:
                choices = getattr(info, "name2fixturedefs", {}).get(name, ())
                definition = choices[-1] if choices else None
            if definition is not None:
                fixtures.append({"name": name, **_definition(definition.func)})
        _write("item", nodeid=item.nodeid, path=str(Path(item.path).resolve()),
               definition=_definition(getattr(item, "obj", None)), fixtures=fixtures,
               cls=_class_definition(getattr(item, "cls", None)),
               xfail=_xfail.get(item.nodeid, False) or any(True for _ in item.iter_markers("xfail")))
        _registered.add(item.nodeid)
        for report in _pending.pop(item.nodeid, []):
            _write("report", **report)
    except Exception as exc:
        _write("error", reason=type(exc).__name__)


def pytest_configure(config):
    global _disabled, _distributed
    try:
        _disabled = hasattr(config, "workerinput")
        workers = getattr(config.option, "numprocesses", None)
        dist = getattr(config.option, "dist", "no")
        _distributed = _disabled or workers not in (None, 0, "0") or dist not in (None, "no")
    except Exception as exc:
        _write("error", reason=type(exc).__name__)


def pytest_sessionstart(session):
    try:
        _write("session_start", schema="phase_test_stream.v1", pid=os.getpid(),
               rootdir=str(Path(session.config.rootpath).resolve()), cwd=str(Path.cwd().resolve()),
               collector_sha256=hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
        if _distributed:
            _write("unobserved", reason="distributed")
    except Exception as exc:
        _write("error", reason=type(exc).__name__)


def pytest_collection_finish(session):
    try:
        if not _distributed:
            for item in session.items:
                _items[item.nodeid] = item
                _xfail[item.nodeid] = any(True for _ in item.iter_markers("xfail"))
    except Exception as exc:
        _write("error", reason=type(exc).__name__)


def pytest_deselected(items):
    global _deselected
    if not _distributed:
        _deselected += len(items)
        _write("deselected", nodeids=[item.nodeid for item in items])


def pytest_runtest_logreport(report):
    global _reports
    if _distributed:
        return
    try:
        item = _items.get(report.nodeid)
        is_subtest = getattr(report, "context", None) is not None
        fields = dict(nodeid=report.nodeid, when=report.when, outcome=report.outcome,
                      wasxfail=bool(getattr(report, "wasxfail", False)), duration=report.duration,
                      subtest=is_subtest)
        _reports += 1
        # Pytest keeps the resolved request until after the teardown report.
        # Delay item registration so dynamically requested call-phase fixtures
        # are included, while keeping item-before-report ordering in the stream.
        if item is not None and item.nodeid not in _registered and report.when != "teardown":
            _pending.setdefault(report.nodeid, []).append(fields)
        else:
            if item is not None:
                _register(item)
            _write("report", **fields)
    except Exception as exc:
        _write("error", reason=type(exc).__name__)


def pytest_collectreport(report):
    if report.failed:
        _write("error", reason="collection_error")


def pytest_internalerror(excrepr, excinfo):
    _write("error", reason="internal_error")


def pytest_keyboard_interrupt(excinfo):
    _write("error", reason="interrupted")


def pytest_sessionfinish(session, exitstatus):
    try:
        if not _distributed:
            for item in _items.values():
                _register(item)
        if _error:
            _write("error", reason=_error_type)
        _write("session_finish", exitstatus=int(exitstatus), selected=len(_items),
               deselected=_deselected, items=len(_registered), reports=_reports)
    except Exception as exc:
        _write("error", reason=type(exc).__name__)
