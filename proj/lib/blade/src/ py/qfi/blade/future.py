from datetime import date

from pydantic import BaseModel, Field, ConfigDict, field_validator
import pandas as pd

from qfi.tools.prettyprint import pretty_print

class Symbol(BaseModel):
    id: str
    id_type: str
    details: object = Field(default=None, repr=False)

    model_config = ConfigDict(frozen=True)

    def __str__(self):
        return pretty_print(self)
    
    __repr__ = __str__


class SecuritySymbol(Symbol):
    ticker: str
    exchange: str

    @field_validator("ticker")
    @classmethod
    def validate_ticker(cls, v):
        assert v.isupper(), "Ticker must be uppercase"
        return v
    

class Future(SecuritySymbol):
    contract_size: float = Field(..., gt=0)
    min_tick: float = Field(..., gt=0)
    tick_value: float = Field(..., gt=0)
    expiration_date: date
    notional_value: float | None = None

    def model_post_init(self, __context):
        object.__setattr__(self, "notional_value", self.contract_size * self.tick_value)


class ContinuousFuture(Future):
    expiration_date: None = None


from ib_async import IB, Future as IBFuture, ContFuture as IBContFuture
from datetime import datetime
from typing import Optional

class SecurityDB:
    def __init__(self, host: str = "127.0.0.1", port: int = 7496, client_id: None | int = None):
        self.host = host
        self.port = port
        self.client_id = client_id if client_id else id(self)
        self.ib = IB()

    async def __aenter__(self):
        await self.ib.connectAsync(host=self.host, port=self.port, clientId=self.client_id, timeout=30)
        return self

    async def __aexit__(self, exc_type, exc_val, exc_tb):
       self.ib.disconnect()

    async def fetch_symbol(self, **symbol_kwargs: dict) -> Symbol:
        raise NotImplementedError
    
    async def fetch_price_data(self, symbol: Symbol, **kwargs: dict) -> pd.DataFrame:
        raise NotImplementedError


class FuturesDB(SecurityDB):
    async def fetch_price_data(self, symbol: Symbol, **kwargs: dict) -> pd.DataFrame:
        if not isinstance(symbol, Future):
            raise ValueError("Symbol must be a Future")
        
        bars = await self.ib.reqHistoricalDataAsync(symbol.details.contract, timeout=None, **kwargs)
        return pd.DataFrame(
            [
                {
                    "date": bar.date,
                    "open": bar.open,
                    "high": bar.high,
                    "low": bar.low,
                    "close": bar.close,
                    "volume": bar.volume,
                    "average": bar.average,
                    "barCount": bar.barCount
                } for bar in bars
            ]
        ).set_index('date')

    async def fetch_symbol(self, symbol: str, expiry: Optional[str] = None, exchange: str = "GLOBEX", continuous: bool = False, **future_kwargs) -> Future:
        if continuous:
            contract = IBContFuture(
                symbol=symbol,
                exchange=exchange,
                **future_kwargs
            )
        else:
            contract = IBFuture(
                symbol=symbol,
                exchange=exchange,
                lastTradeDateOrContractMonth=expiry,
                includeExpired=True,
                **future_kwargs
            )

        details = await self.ib.reqContractDetailsAsync(contract)
        if not details:
            raise ValueError(f"No contract details found for {symbol}")

        details, con = details[0], details[0].contract
        tick_value = float(details.minTick) * float(con.multiplier)

        return (Future if not continuous else ContinuousFuture)(
            **{
                "id": str(con.conId),
                "id_type": "IBKR",
                "ticker": con.localSymbol,
                "exchange": con.exchange,
                "contract_size": float(con.multiplier),
                "min_tick": float(details.minTick),
                "tick_value": tick_value,
                "expiration_date": (datetime.strptime(con.lastTradeDateOrContractMonth, "%Y%m" if len(con.lastTradeDateOrContractMonth) == 6 else "%Y%m%d").date()) if not continuous else None,
                "details": details # {**{k: v for k, v in con.__dict__.items()}, **{k: v for k, v in details.__dict__.items() if k != "contract"}}
            }
        )

    
if __name__ == "__main__":
    import asyncio

    hostname = "192.168.4.48"
    port = 7496
    client_id = 2

    async def main():
        async with FuturesDB(host=hostname, port=port, client_id=client_id) as db:
            symbol = await db.fetch_symbol(symbol="NQ", expiry="202512", exchange="CME", continuous=True)
            print(symbol)
            data = await db.fetch_price_data(
                symbol,
                endDateTime="",
                durationStr="5 D",
                barSizeSetting="10 seconds",
                whatToShow="TRADES",
                useRTH=True,
                formatDate=1,
                keepUpToDate=False
            )
            print(data)

    asyncio.run(main())