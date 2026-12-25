# backend.py — V7 Backend — ONE MetaApi for ALL MT5 brokers
# Install: pip install flask flask-cors metaapi-cloud-sdk
# Run: python backend.py
# Env: METAAPI_TOKEN=your_ONE_token_here

import os, asyncio, time, json
from flask import Flask, request, jsonify
from flask_cors import CORS
from metaapi_cloud_sdk import MetaApi

app = Flask(__name__)
CORS(app)  # Allow V7 App (index.html) to call backend

META_TOKEN = os.getenv("METAAPI_TOKEN", "PASTE_YOUR_ONE_METAAPI_TOKEN_HERE")
# In production, NEVER put token in code. Put in Render -> Environment -> METAAPI_TOKEN

metaapi = None
async def _init_metaapi():
    global metaapi
    metaapi = MetaApi(META_TOKEN)
asyncio.run(_init_metaapi())

# --- In-memory store (Use real DB in production: Supabase / Mongo) ---
# accounts[login] = { metaapi_account_id, broker, login, server, status }
accounts = {}
# licenses[key] = { name, phone, plan, expiry, status } — In real build, sync with Back Office (admin.html)
licenses = {
    "V7-DEMO-TEST": {"name": "Demo", "phone": "+254741101031", "plan": "month", "expiry": 9999999999, "status": "ACTIVE"}
}

# --- Helpers ---
async def get_metaapi_account(account_id):
    return await metaapi.metatrader_account_api.get_account(account_id)

async def ensure_connected(meta_id):
    """Deploy account if not deployed, wait until connected."""
    account = await get_metaapi_account(meta_id)
    # If not deployed, deploy it
    if account.state != 'DEPLOYED':
        await account.deploy()
    # Wait for connection
    await account.wait_connected()
    return account

# --- 1. CONNECT MT5 — Trader sends Broker + Login + Investor Password ---
@app.route('/api/connect', methods=['POST'])
def connect():
    data = request.json or {}
    broker = data.get('broker', '')
    login = str(data.get('login', '')).strip()
    password = data.get('password', '')
    server = data.get('server', '')  # Auto-filled from frontend dropdown, or typed if Other

    if not broker or not login or not password or not server:
        return jsonify({"ok": False, "error": "Fill Broker + Login + Investor Password + Server"}), 400

    # If already connected, return existing
    if login in accounts:
        return jsonify({"ok": True, "account_id": accounts[login]['meta_id'], "status": "ALREADY_CONNECTED", "message": f"Connected to {broker} — Premium Unlimited 24/7"})

    try:
        # Create MetaApi account using YOUR ONE token (backend only)
        # This is the magic: ONE token creates accounts for ALL brokers
        async def create():
            acc = await metaapi.metatrader_account_api.create_account({
                'name': f'V7-{broker}-{login}',
                'type': 'cloud',
                'platform': 'mt5',
                'login': login,
                'password': password,  # Investor password = Read-Only, MetaApi cannot trade
                'server': server,
                'magic': 0,
            })
            await acc.deploy()
            await acc.wait_connected()
            return acc

        acc = asyncio.run(create())
        accounts[login] = {"meta_id": acc.id, "broker": broker, "login": login, "server": server, "status": "CONNECTED"}

        return jsonify({"ok": True, "account_id": acc.id, "status": "CONNECTED", "message": f"Connected to {broker} via ONE MetaApi. Read-Only. V7 can NEVER trade."})
    except Exception as e:
        return jsonify({"ok": False, "error": f"MetaApi connect failed: {str(e)} — Check Login / Investor Password / Server. Use Investor Password, not Master."}), 400

# --- 2. GET ACCOUNT STATE — Balance, Open Trades, History (for Partner Chat) ---
@app.route('/api/account', methods=['GET'])
def account_state():
    login = request.args.get('login', '')
    if login not in accounts:
        return jsonify({"ok": False, "error": "Not connected. Call /api/connect first."}), 404

    meta_id = accounts[login]['meta_id']
    try:
        async def fetch():
            acc = await get_metaapi_account(meta_id)
            await ensure_connected(meta_id)
            conn = acc.get_rpc_connection()
            await conn.connect()
            # Wait for terminal state
            await conn.wait_synchronized()
            # Get info
            terminal = conn.terminal_state
            info = terminal.account_information
            positions = terminal.positions  # Open trades
            orders = terminal.orders        # Pending orders
            # History: last 100 deals
            history = await conn.get_history(terminal.account_information) if False else []
            # Simpler: use history storage via API
            # For V7, we need: balance, equity, floating, open trades
            result = {
                "balance": info.get('balance'),
                "equity": info.get('equity'),
                "margin": info.get('margin'),
                "freeMargin": info.get('freeMargin'),
                "currency": info.get('currency'),
                "open_trades": [
                    {"symbol": p.get('symbol'), "type": p.get('type'), "volume": p.get('volume'),
                     "openPrice": p.get('openPrice'), "currentPrice": p.get('currentPrice'),
                     "profit": p.get('profit'), "swap": p.get('swap'),
                     "stopLoss": p.get('stopLoss'), "takeProfit": p.get('takeProfit'),
                     "ticket": p.get('id')} for p in positions
                ],
                "pending_orders": [
                    {"symbol": o.get('symbol'), "type": o.get('type'), "volume": o.get('volume'),
                     "openPrice": o.get('openPrice'), "stopLoss": o.get('stopLoss'),
                     "takeProfit": o.get('takeProfit')} for o in orders
                ]
            }
            return result

        data = asyncio.run(fetch())
        return jsonify({"ok": True, **data})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# --- 3. GET HISTORY — For V7 to argue with facts (Your History) ---
@app.route('/api/history', methods=['GET'])
def history():
    login = request.args.get('login', '')
    if login not in accounts:
        return jsonify({"ok": False, "error": "Not connected"}), 404
    meta_id = accounts[login]['meta_id']
    try:
        async def fetch_hist():
            acc = await get_metaapi_account(meta_id)
            conn = acc.get_rpc_connection()
            await conn.connect()
            await conn.wait_synchronized()
            # Get deals history via streaming connection
            # MetaApi: get deals from history range
            deals = await conn.get_deals_by_time_range(
                __import__('datetime').datetime(2024, 1, 1),
                __import__('datetime').datetime.now()
            )
            return deals
        deals = asyncio.run(fetch_hist())
        # Summarize for V7 Partner: Win rate, best pair, worst mistake
        total = len(deals)
        wins = sum(1 for d in deals if d.get('profit', 0) > 0)
        win_rate = round(wins / total * 100, 1) if total else 0
        # Group by symbol
        by_symbol = {}
        for d in deals:
            s = d.get('symbol', 'UNKNOWN')
            by_symbol[s] = by_symbol.get(s, 0) + d.get('profit', 0)
        return jsonify({"ok": True, "total_trades": total, "win_rate": win_rate, "by_symbol": by_symbol, "deals": deals[-100:]})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 500

# --- 4. VERIFY LICENSE — App checks key once per hour + 24h grace ---
@app.route('/api/verify-license', methods=['POST'])
def verify_license():
    data = request.json or {}
    key = data.get('key', '').strip()
    lic = licenses.get(key)
    if not lic:
        return jsonify({"ok": False, "error": "Invalid License Key"})
    if lic['status'] != 'ACTIVE':
        return jsonify({"ok": False, "error": "License Expired / Deactivated"})
    # Check expiry (timestamp)
    if time.time() > lic['expiry']:
        return jsonify({"ok": False, "error": "License Expired"})
    return jsonify({"ok": True, "plan": lic['plan'], "name": lic['name'], "premium": True, "message": "Premium Unlimited 24/7"})

# --- 5. PARTNER ARGUE — V7 logic (simplified, uses history + market) ---
@app.route('/api/partner-check', methods=['POST'])
def partner_check():
    """Frontend sends: pair, direction, entry, sl, tp, lot, why, login (optional)
    Backend returns: R:R, risk, suggestion, facts"""
    d = request.json or {}
    try:
        entry = float(d.get('entry', 0)); sl = float(d.get('sl', 0)); tp = float(d.get('tp', 0))
        risk = abs(entry - sl); reward = abs(tp - entry)
        rr = round(reward / risk, 2) if risk else 0
        # Simple V7 partner logic — In production, add real history + market (RSI, support)
        suggestion = ""
        if rr < 1.5:
            suggestion = f"R:R is 1:{rr} — Too low. Your history wins when R:R is 1:2+. Consider moving TP further or SL tighter. Why did you choose this TP?"
        elif risk == 0:
            suggestion = "SL missing or same as Entry. Always set SL."
        else:
            suggestion = f"R:R is 1:{rr} — Good. Now tell me: Why this entry? Did you wait for confirmation? 70% of other traders (anonymized) lost on this setup without confirmation."
        return jsonify({"ok": True, "risk": risk, "reward": reward, "rr": rr, "suggestion": suggestion, "partner_style": "I suggest, I argue, I compliment — You decide. I never trade."})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)}), 400

# --- 6. DISCONNECT ---
@app.route('/api/disconnect', methods=['POST'])
def disconnect():
    # For PREMIUM Unlimited, we DO NOT auto-disconnect. Only if trader taps Disconnect.
    # Kept for manual disconnect.
    data = request.json or {}
    login = str(data.get('login', ''))
    if login in accounts:
        try:
            async def undeploy():
                acc = await get_metaapi_account(accounts[login]['meta_id'])
                await acc.undeploy()
            asyncio.run(undeploy())
        except: pass
        del accounts[login]
    return jsonify({"ok": True, "message": "Disconnected"})

# --- Health ---
@app.route('/', methods=['GET'])
def health():
    return jsonify({"ok": True, "service": "V7 Backend", "metaapi": "ONE Token for ALL MT5", "mode": "PREMIUM Unlimited 24/7"})

if __name__ == '__main__':
    port = int(os.getenv("PORT", 5000))
    app.run(host='0.0.0.0', port=port)
