"""The JSON API, one module per feature area. Each module has a `routes` list filled by @get / @post
(see ledger/web/core.py). To add an area: write the module, then add it to MODULES below."""
from . import accounts, banking, books, entries, feeds, lists, recon, reports, rules, staff

MODULES = [books, accounts, entries, lists, reports, banking, feeds, recon, rules, staff]


def routes() -> list:
    return [r for m in MODULES for r in m.routes]
