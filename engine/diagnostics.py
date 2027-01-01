"""Write only structured exception metadata for jobs launched from the panel."""
import json
from pathlib import Path
import re
from traceback import walk_tb

_EXCEPTION = re.compile(r"[A-Za-z][A-Za-z0-9]{0,60}(?:Error|Exception|Interrupt|Exit)")
_MODULE = re.compile(r"[a-z][a-z0-9_]{0,63}")


def exception_fields(error):
    name = type(error).__name__
    result = {"exception": name if _EXCEPTION.fullmatch(name) else "Exception"}
    for frame, line in walk_tb(error.__traceback__):
        namespace = frame.f_globals.get("__name__", "")
        package, _, module = namespace.partition(".")
        if package in ("engine", "export") and _MODULE.fullmatch(module):
            result.update(module=module, line=line)
        elif namespace == "__main__" and Path(frame.f_code.co_filename).name == "timesync.py":
            result.update(module="timesync", line=line)
    return result


def write_exception(destination, error):
    try:
        with Path(destination).open("x", encoding="utf-8") as stream:
            json.dump(exception_fields(error), stream)
    except OSError:
        pass
