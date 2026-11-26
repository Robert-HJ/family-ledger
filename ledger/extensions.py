"""Register household features before the web client is mounted."""
from ledger import exchange, planning

routers = (exchange.router, planning.router)


def initialize(db):
    exchange.initialize(db)
    planning.initialize(db)
