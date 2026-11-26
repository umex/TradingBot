import shrimpy
import plotly.graph_objects as go

public_key = 'YOUR_TESTNET_API_KEY'
secret_key = 'YOUR_TESTNET_API_SECRET'

client = shrimpy.ShrimpyApiClient(public_key, secret_key)

candles = client.get_candles(
    'kucoin',  # exchange
    'NEO',      # base_trading_symbol
    'USDT',      # quote_trading_symbol
    '15m'       # interval
)

print(candles)
#https://morioh.com/p/665bb1d42d40
