"""Register household features before the web client is mounted."""
from ledger import assets, contributions, exchange, planning, statements

routers = (assets.router, contributions.router, exchange.router, planning.router, statements.router)
report_category_paths = planning.report_category_paths


def initialize(db):
    assets.initialize(db)
    contributions.initialize(db)
    exchange.initialize(db)
    planning.initialize(db)
    statements.initialize(db)
