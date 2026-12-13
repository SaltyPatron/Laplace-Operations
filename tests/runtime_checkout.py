"""Exercise the selected checkout without inheriting a runner's installed machine file."""
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'installation'))
from runtime import runtime_file


def product_source(name):
    return runtime_file(name, os.environ)
