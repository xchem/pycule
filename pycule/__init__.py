"""Pycule initialization."""
from importlib.metadata import PackageNotFoundError, version

__name__ = "Pycule"
try:
    __version__ = version("PyCule")
except PackageNotFoundError:
    # Package isn't installed (e.g. running from a source checkout without
    # `pip install`); version is derived from git tags via setuptools_scm.
    __version__ = "unknown"

from .core import EnamineWrapper, MCuleWrapper, UltimateMCuleWrapper
from .supplier_search import search_dataframe, search_file
