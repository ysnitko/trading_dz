import flask
import json
import sys
import os

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

from core.state import positions
from core.market_context import get_market_context
from core.exchange import get_futures_balance

app = flask.Flask(__name__)

@app.route('/')
def index():
    return flask.render_template('dashboard.html')

@app.route('/api/positions')
def get_positions():
    positions_data = []
    for symbol, pos in positions.items():
        context = get_market_context(symbol, use_cache=True)
        if context:
            current_price = context["5m"]["close"]
        else:
            current_price = pos["entry"]
        
        pnl_pct = (current_price - pos["entry"]) / pos["entry"] * 100
        
        positions_data.append({
            'symbol': symbol,
            'entry': round(pos["entry"], 4),
            'current': round(current_price, 4),
            'pnl': round(pnl_pct, 2),
            'sl': round(pos.get("sl", 0), 4),
            'opened_at': pos["opened_at"]
        })
    return flask.jsonify(positions_data)

@app.route('/api/candles/<symbol>')
def get_candles(symbol):
    try:
        context = get_market_context(f"{symbol}/USDT", use_cache=True)
        if context and "candles_5m" in context:
            candles = context["candles_5m"][-100:]
            result = []
            for c in candles:
                
                
                result.append({
                    'timestamp': c['timestamp'],
                    'close': c['close'],
                    'high': c['high'],
                    'low': c['low'],
                    'open': c['open']
                })
            return flask.jsonify(result)
        return flask.jsonify([])
    except Exception as e:
        print(f"Error getting candles: {e}")
        return flask.jsonify([])

@app.route('/api/balance')
def get_balance():
    balances = get_futures_balance()
    return flask.jsonify({'usdt': balances.get('USDT', 0)})

if __name__ == '__main__':
    print("🚀 Dashboard starting at http://localhost:5001")
    app.run(host='0.0.0.0', port=5001, debug=True)
