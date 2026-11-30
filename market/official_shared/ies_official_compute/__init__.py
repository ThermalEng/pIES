"""Single-source pure computation library shared by official pIES stage plugins.

Maintained once inside ``market/official_shared/ies_official_compute/`` with zero
``iesplan``/DB/FastAPI/Redis dependencies. Injected deterministically into official
plugins (``ies.generator.highs_milp``, ``ies.evaluator.finance``) as ``_ies_shared``
during package assembly, market indexing, and one-way ``pIES-Market`` export.
Third-party plugins never depend on this package and ``pies-sdk`` remains clean.
"""

from __future__ import annotations

__all__: list[str] = []
