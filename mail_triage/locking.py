"""Cross-process Mail serialization; OS releases the lock after a crash."""
import fcntl
import os
from contextlib import contextmanager
from .common import TriageError


@contextmanager
def mail_lock(db_path):
    path = db_path.with_suffix('.mail.lock')
    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise TriageError('MAIL_BUSY', 'Another worker is reading Mail. Keep your lease alive and retry shortly.')
        yield
    finally:
        os.close(fd)
