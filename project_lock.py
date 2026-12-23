"""Cross-process serialization for one owned project, independent of adapters."""
from contextlib import contextmanager
from functools import wraps
import os
import threading


_registry_guard = threading.Lock()
_locks = {}
_local = threading.local()


@contextmanager
def project_lock(directory):
    key = str(directory.resolve())
    with _registry_guard:
        thread_lock = _locks.setdefault(key, threading.RLock())
    if not thread_lock.acquire(blocking=False):
        raise ValueError("This project's edit/run operation is already in progress")
    active = getattr(_local, "active", None)
    if active is None:
        active = _local.active = set()
    if key in active:
        try:
            yield
        finally:
            thread_lock.release()
        return
    handle = None
    acquired = False
    try:
        handle = (directory / ".edit.lock").open("a+b")
        handle.seek(0, 2)
        if not handle.tell():
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as error:
            raise ValueError("This project's edit/run operation is already in progress") from error
        active.add(key)
        yield
    finally:
        try:
            if acquired:
                handle.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_UN)
        finally:
            if handle is not None:
                handle.close()
            active.discard(key)
            thread_lock.release()


def project_operation(method):
    """Hold ownership across model reads, compilation and nested staging."""
    @wraps(method)
    def wrapped(self, project_id, *args, **kwargs):
        directory = self.bridge.project_dir(project_id)
        with project_lock(directory):
            return method(self, project_id, *args, **kwargs)
    return wrapped
