"""Source-tree import shim for ``python -m roadmap_delivery.cli``.

The installable package is defined under ``src/roadmap_delivery``. This small
shim lets repository-local verification run the module form before the package
has been installed.
"""

from __future__ import annotations

from pathlib import Path
from runpy import run_path


_SRC_PACKAGE = Path(__file__).resolve().parents[1] / "src" / "roadmap_delivery"
__path__.append(str(_SRC_PACKAGE))  # type: ignore[name-defined]
# Use the exact sibling source package, even when a distribution with the
# same name is installed or this checkout is inside another project.
__version__ = run_path(str(_SRC_PACKAGE / "__init__.py"))["__version__"]
