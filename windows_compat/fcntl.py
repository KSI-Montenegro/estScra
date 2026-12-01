"""Minimal Windows stand-in for the POSIX ``fcntl`` module.

The pipeline only uses ``fcntl.flock(file, LOCK_EX | LOCK_NB)`` as a
single-writer lock. This maps it onto ``msvcrt.locking`` so the scripts run on
native Windows. It is only put on PYTHONPATH by run_daily.ps1 (never on Linux).
"""
import msvcrt
import os

LOCK_SH = 1
LOCK_EX = 2
LOCK_NB = 4
LOCK_UN = 8


def flock(file, operation):
    fd = file.fileno() if hasattr(file, 'fileno') else int(file)
    os.lseek(fd, 0, os.SEEK_SET)
    if operation & LOCK_UN:
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    mode = msvcrt.LK_NBLCK if operation & LOCK_NB else msvcrt.LK_LOCK
    try:
        msvcrt.locking(fd, mode, 1)
    except OSError as exc:
        raise BlockingIOError(*exc.args) from exc
