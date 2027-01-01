"""Structured, rate-based progress for CEP folder jobs."""
import json
import os
from contextlib import contextmanager
import shutil
import tempfile
import threading
import time
from pathlib import Path

from engine.processes import kill_children


class JobCancelled(BaseException):
    """Cancellation must leave analysis loops that catch ordinary failures."""


class Progress:
    def __init__(self, path, cancel, *, temporary=None):
        self.start = self.stage_start = time.monotonic()
        self.state = ("prepare", 1, 1, 0, 1, "")
        self.prior = None      # seconds this stage is expected to take, before any measurement
        self.later = 0.        # seconds expected for the stages after this one
        self.last = 0
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.file = Path(path).open("x", encoding="utf-8")
        self.cancel = Path(cancel) if cancel else None
        self.cancelled = threading.Event()
        self.temporary = Path(temporary).resolve() if temporary is not None else None
        self.prior_temporary = tempfile.tempdir
        self.prior_environment = {}
        if self.temporary is not None:
            tempfile.tempdir = str(self.temporary)
            for key in ("TMPDIR", "TMP", "TEMP"):
                self.prior_environment[key] = os.environ.get(key)
                os.environ[key] = str(self.temporary)
        os.environ["TIMESYNC_LIVE"] = str(path) + ".live"     # see engine/live.py
        self.thread = threading.Thread(target=self.pulse, daemon=True)
        self.thread.start()

    def update(self, stage, index, count, done, total, current="", prior=None, later=0.):
        """prior/later: expected seconds of this stage / of the stages still to come.

        With them the first event already carries an estimate; as work is
        measured the estimate shifts from the prior to the observed rate.
        """
        self.stop_if_cancelled()
        with self.lock:
            old = self.state
            if old[0] != stage:
                self.stage_start = time.monotonic()
            self.prior, self.later = prior, later
            self.state = stage, index, count, done, total, current
            if old[0] != stage or done == total or time.monotonic()-self.last >= .35:
                self.emit(False)

    def emit(self, heartbeat):
        stage, index, count, done, total, current = self.state
        now = time.monotonic()
        stage_elapsed = now - self.stage_start
        elapsed=now-self.start
        remaining = (total - done) * stage_elapsed / done if done else None
        if self.prior is not None and total:
            expected = self.prior * (total - done) / total
            # Trust the prior at the start and the measured rate once a third is done.
            weight = min(1., 3 * done / total) if done else 0.
            remaining = expected if remaining is None else weight * remaining + (1 - weight) * expected
        job_remaining=remaining if count==1 or stage in ("layout","xml") else None
        if self.prior is not None and remaining is not None:
            job_remaining = remaining + self.later
        if stage=="audio" and done:
            # The observed layout/write tail was about 5% of audio analysis.
            # Estimate it from the current rate rather than advancing a timer.
            job_remaining=remaining+.055*stage_elapsed*total/done
        row = dict(stage=stage, stage_index=index, stage_count=count, done=done,
                   total=total, current=current, elapsed=round(elapsed, 3),
                   job_remaining_seconds=round(job_remaining,3) if job_remaining is not None else None,
                   remaining_seconds=round(remaining, 3) if remaining is not None else None,
                   heartbeat=heartbeat)
        self.file.write(json.dumps(row, ensure_ascii=False)+"\n")
        self.file.flush()
        self.last = now

    def stop_if_cancelled(self):
        if self.cancelled.is_set() or (self.cancel is not None and self.cancel.is_file()):
            raise JobCancelled

    @contextmanager
    def publish(self):
        with self.lock:
            self.stop_if_cancelled()
            # Once publication starts, a late flag must not interrupt the receipt.
            self.stop.set()
            yield

    def pulse(self):
        while not self.stop.wait(.05):
            with self.lock:
                if self.stop.is_set():
                    return
                if self.cancel is not None and self.cancel.is_file():
                    self.cancelled.set()
                    break
                if time.monotonic()-self.last >= .65:
                    self.emit(True)
        else:
            return

        deadline = time.monotonic() + 1.2
        while True:
            kill_children(os.getpid())
            if self.stop.wait(.05):
                return
            if time.monotonic() >= deadline:
                break
        try:
            if self.temporary is not None:
                shutil.rmtree(self.temporary, ignore_errors=True)
        finally:
            try:
                self.finish()
            finally:
                os._exit(1)

    def finish(self):
        # The panel's proof that report and output are complete. Premiere's own
        # "is it running" answer can stay stuck on yes after a job has ended.
        self.state = ("end", 1, 1, 1, 1, "")
        self.prior = None
        self.emit(False)
        self.file.close()
        os.environ.pop("TIMESYNC_LIVE", None)
        for key, value in self.prior_environment.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        tempfile.tempdir = self.prior_temporary

    def close(self):
        self.stop.set()
        self.thread.join()
        self.finish()
