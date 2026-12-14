"""Запускает Compose только с именами проектов этой версии"""
import os
import sys
from client import command
from provenance import revision

if __name__ == "__main__":
    os.environ.setdefault("EXPERIMENT_REVISION", revision())
    command(*sys.argv[1:])
