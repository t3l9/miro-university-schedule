"""Supported interpreter line; the reference patch is pinned in .python-version."""
import sys


def check_python():
    if sys.implementation.name!='cpython' or sys.version_info[:2]!=(3,14):
        raise SystemExit('Supported runtime: CPython 3.14 (reference: 3.14.6). Create a new virtual environment with that interpreter.')


if __name__=='__main__':
    check_python()
    print(sys.version)
