import faulthandler
import json
import logging
import os
import pickle
import queue
import signal
import subprocess
import sys
import threading
from contextlib import contextmanager

from .engine import UNAVAILABLE, Engine
from .models import ModelUnavailable, trail
from .pictures import Frame, Picture, UnreadablePicture
from .thresholds import Thresholds

SECONDS = 40
MEMORY = 4 * 1024 ** 3
log = logging.getLogger("federal")


class ScanFailed(RuntimeError):
    pass


class ScanTimedOut(ScanFailed):
    pass


class WorkerGone(Exception):
    pass


def limit_memory(most):
    try:
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (most, resource.getrlimit(resource.RLIMIT_AS)[1]))
    except (ImportError, ValueError, OSError):
        pass


def main():
    signal.signal(signal.SIGINT, signal.SIG_IGN)
    asked, answers = sys.stdin.buffer, os.fdopen(os.dup(1), "wb")
    os.dup2(os.open(os.devnull, os.O_WRONLY), 1)
    make, seconds, memory = pickle.load(asked)  # noqa: S301
    limit_memory(memory)
    engine, picture = make(), None
    while True:
        try:
            task, value = pickle.load(asked)  # noqa: S301
        except EOFError:
            return
        if sys.stderr is not None:
            faulthandler.dump_traceback_later(seconds + 5, exit=True)
        try:
            if task == "read":
                picture = engine.read(value)
                answer = Picture([Frame(frame.index, None, frame.print, {}) for frame in picture.frames],
                                 picture.total, picture.complete)
            elif task == "judge":
                answer, picture = engine.judge(picture, value), None
            elif task == "status":
                answer = engine.status()
            else:
                answer = None
            reply = "done", answer, None
        except UnreadablePicture as problem:
            reply = "unreadable", str(problem), None
        except ModelUnavailable as problem:
            reply = "unavailable", str(problem), trail(problem)
        except Exception as problem:
            reply = "failed", None, trail(problem)
        faulthandler.cancel_dump_traceback_later()
        pickle.dump(reply, answers)
        answers.flush()


class Worker:
    START = "import importlib, json, sys; sys.path[:] = json.loads(sys.argv[1]); importlib.import_module(sys.argv[2]).main()"

    def __init__(self, *options):
        self.process = subprocess.Popen(  # noqa: S603
            [sys.executable, *["-B"] * sys.dont_write_bytecode, "-c", self.START, json.dumps(sys.path), __name__],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            self.send(options)
        except OSError:
            self.stop()
            raise

    def send(self, message):
        pickle.dump(message, self.process.stdin)
        self.process.stdin.flush()

    def ask(self, task, value=None):
        try:
            self.send((task, value))
            kind, answer, detail = pickle.load(self.process.stdout)  # noqa: S301
        except (EOFError, OSError, pickle.UnpicklingError):
            raise WorkerGone from None
        if kind == "done":
            return answer
        if kind == "unreadable":
            raise UnreadablePicture(answer)
        log.error("A check failed: %s", detail)
        if kind == "unavailable":
            raise ModelUnavailable(answer)
        self.stop()
        raise ScanFailed("Something went wrong while checking the picture.")

    def ready(self):
        try:
            return self.process.poll() is None and self.ask("ready") is None
        except WorkerGone:
            return False

    def kill(self):
        self.process.kill()

    def stop(self):
        self.kill()
        self.process.wait(5)
        for pipe in (self.process.stdin, self.process.stdout):
            try:
                pipe.close()
            except OSError:
                pass


class IsolatedEngine(Engine):
    def __init__(self, store=None, thresholds=None, *, make=Engine.installed, workers=2, seconds=SECONDS, memory=MEMORY):
        self.store, self.thresholds = store, thresholds or Thresholds()
        self.make, self.seconds, self.memory, self.known = make, seconds, memory, None
        self.idle = queue.LifoQueue()
        for _ in range(workers):
            self.idle.put(None)

    @classmethod
    def installed(cls, store=None, thresholds=None, **options):
        return cls(store, thresholds, **options)

    def available(self):
        return self.status()["state"] != UNAVAILABLE

    def status(self):
        with self.idle.mutex:
            waiting = any(self.idle.queue)
        if self.known is None or waiting:
            try:
                with self.worker() as worker:
                    self.known = worker.ask("status")
            except ScanFailed as problem:
                self.known = {"state": UNAVAILABLE, "second_models": 0, "problems": [str(problem)]}
        return self.known

    @contextmanager
    def opening(self, data):
        with self.worker() as worker:
            yield worker.ask("read", data), lambda limits: worker.ask("judge", limits)

    @contextmanager
    def worker(self):
        try:
            worker = self.idle.get(timeout=self.seconds)
        except queue.Empty:
            raise ScanTimedOut("Every worker is busy.") from None
        late, timer = threading.Event(), None
        try:
            if worker is None or not worker.ready():
                if worker is not None:
                    worker.stop()
                worker = None
                worker = Worker(self.make, self.seconds, self.memory)

            def give_up():
                late.set()
                worker.kill()

            timer = threading.Timer(self.seconds, give_up)
            timer.daemon = True
            timer.start()
            yield worker
        except WorkerGone:
            self.known = None
            worker.stop()
            log.error("A worker %s (exit code %s).", "was stopped for taking too long" if late.is_set() else "ended by itself",
                      worker.process.returncode)
            if late.is_set():
                raise ScanTimedOut("The picture took too long to check.") from None
            raise ScanFailed("The picture couldn't be checked.") from None
        except OSError as problem:
            if worker is not None:
                raise
            log.error("A worker couldn't be started: %s", trail(problem))
            raise ScanFailed("The picture couldn't be checked.") from None
        finally:
            if timer is not None:
                timer.cancel()
                timer.join()
                if late.is_set():
                    worker.process.wait(5)
            self.idle.put(worker)

    def close(self):
        while True:
            try:
                worker = self.idle.get_nowait()
            except queue.Empty:
                return
            if worker is not None:
                worker.stop()
