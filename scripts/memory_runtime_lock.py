"""Repository-owned file locking for standalone runtimes."""
try:
    from fcntl import LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN, flock
except ImportError:
    import errno
    import msvcrt
    import os
    import time

    LOCK_EX, LOCK_NB, LOCK_SH, LOCK_UN = 1, 2, 4, 8

    def flock(handle, operation):
        fd = handle if isinstance(handle, int) else handle.fileno()
        position = os.lseek(fd, 0, os.SEEK_CUR)
        if operation == LOCK_UN:
            mode = msvcrt.LK_UNLCK
        else:
            mode = msvcrt.LK_NBRLCK if operation & LOCK_SH else msvcrt.LK_NBLCK
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            while True:
                try:
                    msvcrt.locking(fd, mode, 1)
                    return
                except OSError as error:
                    if operation == LOCK_UN or error.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                        raise
                    if operation & LOCK_NB:
                        raise BlockingIOError(errno.EAGAIN, "file is locked") from error
                    time.sleep(0.05)
        finally:
            os.lseek(fd, position, os.SEEK_SET)
