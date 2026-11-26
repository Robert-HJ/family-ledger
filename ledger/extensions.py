"""Register household features before the web client is mounted."""
from ledger import assets, exchange, planning

routers = (assets.router, exchange.router, planning.router)


def initialize(db):
    assets.initialize(db)
    exchange.initialize(db)
    planning.initialize(db)
