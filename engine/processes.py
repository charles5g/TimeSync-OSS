"""Terminate processes started by a dedicated TimeSync worker."""
import psutil


def kill_children(pid):
    try:
        children = psutil.Process(pid).children(recursive=True)
    except psutil.NoSuchProcess:
        return
    # Descendants must be stopped before their parents can exit and orphan them.
    for child in reversed(children):
        try:
            child.kill()
        except psutil.NoSuchProcess:
            pass
