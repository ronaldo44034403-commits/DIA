#!/usr/bin/env python3
"""
Dia Coin (DIA) - своя криптовалюта на Python + Telegram-бот.
Зависимость: pip install ecdsa
Запуск бота:  BOT_TOKEN=123:ABC python novacoin.py bot
Локальный тест: python novacoin.py demo
"""
import hashlib, hmac, json, os, sys, time, threading, urllib.request, urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ecdsa import SigningKey, VerifyingKey, SECP256k1, BadSignatureError

# ---------- НАСТРОЙКИ ----------
NAME, TICKER = "Dia Coin", "DIA"
RATE_TON = 0.05      # 1 DIA = 0.05 TON   (меняйте вручную)
RATE_STARS = 25      # 1 DIA = 25 Stars   (меняйте вручную)
DIFFICULTY = 4       # число нулей в начале хэша блока
REWARD = 50          # награда майнеру за блок
FAUCET_COOLDOWN = 24 * 3600
CHAIN_FILE, WALLETS_FILE = "chain.json", "wallets.json"
SETTINGS_FILE = "settings.json"
ADMIN_IDS = {x for x in os.environ.get("ADMIN_ID", "8869664157").split(",") if x}  # ваш Telegram ID
LOCK = threading.Lock()
APP_URL = (os.environ.get("WEBAPP_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
TOKEN = os.environ.get("BOT_TOKEN", "9100294369:AAEUDnQnxgG07OWuo7ite6D63KiR-VkHPgE")


def load_settings():
    d = {"rate_ton": RATE_TON, "rate_stars": RATE_STARS, "banned": []}
    if os.path.exists(SETTINGS_FILE):
        d.update(json.load(open(SETTINGS_FILE)))
    return d


SET = load_settings()


def save_settings():
    json.dump(SET, open(SETTINGS_FILE, "w"), indent=1)


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


# ---------- КОШЕЛЬКИ ----------
def new_wallet():
    sk = SigningKey.generate(curve=SECP256k1)
    pub = sk.get_verifying_key().to_string().hex()
    return {"private": sk.to_string().hex(), "public": pub, "address": address(pub)}


def address(pub_hex: str) -> str:
    return TICKER + sha(pub_hex)[:32]


def sign_tx(wallet, to, amount):
    tx = {"from": wallet["public"], "to": to, "amount": round(float(amount), 4),
          "nonce": time.time_ns()}
    sk = SigningKey.from_string(bytes.fromhex(wallet["private"]), curve=SECP256k1)
    tx["sig"] = sk.sign(payload(tx).encode()).hex()
    return tx


def payload(tx):
    return json.dumps({k: tx[k] for k in ("from", "to", "amount", "nonce")}, sort_keys=True)


def verify_tx(tx):
    if tx["from"] == "COINBASE":
        return True
    try:
        vk = VerifyingKey.from_string(bytes.fromhex(tx["from"]), curve=SECP256k1)
        return vk.verify(bytes.fromhex(tx["sig"]), payload(tx).encode())
    except (BadSignatureError, ValueError, KeyError):
        return False


def sender_addr(tx):
    return "COINBASE" if tx["from"] == "COINBASE" else address(tx["from"])


# ---------- БЛОКЧЕЙН ----------
class Chain:
    def __init__(self):
        self.pending = []
        if os.path.exists(CHAIN_FILE):
            self.blocks = json.load(open(CHAIN_FILE))
        else:
            g = {"index": 0, "time": 0, "txs": [], "prev": "0" * 64, "nonce": 0}
            g["hash"] = self.hash_block(g)
            self.blocks = [g]
            self.save()

    @staticmethod
    def hash_block(b):
        return sha(json.dumps({k: b[k] for k in ("index", "time", "txs", "prev", "nonce")},
                              sort_keys=True))

    def save(self):
        json.dump(self.blocks, open(CHAIN_FILE, "w"))

    def balance(self, addr, include_pending=False):
        bal = 0.0
        txs = [t for b in self.blocks for t in b["txs"]]
        if include_pending:
            txs += self.pending
        for t in txs:
            if t["to"] == addr:
                bal += t["amount"]
            if sender_addr(t) == addr:
                bal -= t["amount"]
        return round(bal, 4)

    def add_tx(self, tx):
        if tx["amount"] <= 0 or not verify_tx(tx) or tx["from"] == "COINBASE":
            return False, "Неверная транзакция или подпись"
        if self.balance(sender_addr(tx), include_pending=True) < tx["amount"]:
            return False, "Недостаточно средств"
        seen = {t["nonce"] for b in self.blocks for t in b["txs"]} | {t["nonce"] for t in self.pending}
        if tx["nonce"] in seen:
            return False, "Дубликат"
        self.pending.append(tx)
        return True, "ok"

    def mine(self, miner_addr, reward=REWARD):
        coinbase = {"from": "COINBASE", "to": miner_addr, "amount": reward,
                    "nonce": time.time_ns(), "sig": ""}
        prev = self.blocks[-1]
        b = {"index": prev["index"] + 1, "time": int(time.time()),
             "txs": [coinbase] + self.pending, "prev": prev["hash"], "nonce": 0}
        while True:
            h = self.hash_block(b)
            if h.startswith("0" * DIFFICULTY):
                break
            b["nonce"] += 1
        b["hash"] = h
        self.blocks.append(b)
        self.pending = []
        self.save()
        return b

    def is_valid(self):
        for i in range(1, len(self.blocks)):
            b, p = self.blocks[i], self.blocks[i - 1]
            if b["prev"] != p["hash"] or b["hash"] != self.hash_block(b):
                return False
            if not b["hash"].startswith("0" * DIFFICULTY):
                return False
            if not all(verify_tx(t) for t in b["txs"]):
                return False
        return True


# ---------- ХРАНИЛИЩЕ КОШЕЛЬКОВ БОТА ----------
def load_wallets():
    return json.load(open(WALLETS_FILE)) if os.path.exists(WALLETS_FILE) else {}


def save_wallets(w):
    json.dump(w, open(WALLETS_FILE, "w"), indent=1)


# ---------- TELEGRAM-БОТ ----------
HELP = (f"{NAME} ({TICKER})\n\n"
        "/wallet - создать кошелёк / показать адрес\n"
        "/balance - баланс\n"
        "/send АДРЕС СУММА - перевод\n"
        "/faucet - бесплатные монеты (раз в сутки)\n"
        "/rate [кол-во] - курс в TON и Stars\n"
        "/chain - статус сети\n"
        "/app - открыть мини-приложение")


ADMIN_HELP = ("Админ-панель:\n"
              "/stats - статистика сети\n"
              "/users - список пользователей\n"
              "/setrate TON STARS - задать курс 1 DIA\n"
              "/give ID_или_АДРЕС СУММА - выдать монеты\n"
              "/ban ID, /unban ID - блокировка\n"
              "/broadcast ТЕКСТ - рассылка всем")


def find_addr(wallets, key):
    if key in wallets and key != "miner":
        return wallets[key]["address"]
    return key if key.startswith(TICKER) else None


def admin(chain, wallets, cmd, args, text):
    users = {k: v for k, v in wallets.items() if k != "miner"}
    if cmd == "/admin":
        return ADMIN_HELP
    if cmd == "/stats":
        supply = sum(t["amount"] for b in chain.blocks for t in b["txs"] if t["from"] == "COINBASE")
        txs = sum(len(b["txs"]) for b in chain.blocks)
        return (f"Пользователей: {len(users)}\nЗабанено: {len(SET['banned'])}\n"
                f"Блоков: {len(chain.blocks)}\nТранзакций: {txs}\n"
                f"Выпущено {TICKER}: {supply}\nВалидна: {chain.is_valid()}\n"
                f"Курс: 1 {TICKER} = {SET['rate_ton']} TON = {SET['rate_stars']} Stars")
    if cmd == "/users":
        rows = [f"{k}: {v['address'][:12]}... {chain.balance(v['address'])}" for k, v in list(users.items())[:30]]
        return "\n".join(rows) or "Пока никого"
    if cmd == "/setrate":
        SET["rate_ton"], SET["rate_stars"] = float(args[0]), float(args[1])
        save_settings()
        return f"Курс обновлён: 1 {TICKER} = {args[0]} TON = {args[1]} Stars"
    if cmd == "/give":
        addr = find_addr(wallets, args[0])
        if not addr:
            return "Пользователь или адрес не найден"
        chain.mine(addr, reward=float(args[1]))
        return f"Выдано {args[1]} {TICKER}"
    if cmd in ("/ban", "/unban"):
        uid = args[0]
        if cmd == "/ban" and uid not in SET["banned"]:
            SET["banned"].append(uid)
        if cmd == "/unban" and uid in SET["banned"]:
            SET["banned"].remove(uid)
        save_settings()
        return "Готово"
    if cmd == "/broadcast":
        msg = text.split(maxsplit=1)[1]
        for k in users:
            try:
                api(TOKEN, "sendMessage", chat_id=k, text=msg)
            except Exception:
                pass
        return f"Отправлено: {len(users)}"
    return None


def api(token, method, **params):
    data = urllib.parse.urlencode(params).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/{method}", data, timeout=60) as r:
        return json.loads(r.read())


def handle(chain, wallets, uid, text):
    cmd, *args = text.strip().split()
    cmd = cmd.split("@")[0].lower()
    w = wallets.get(uid)
    if uid in SET["banned"]:
        return "Доступ заблокирован."
    if uid in ADMIN_IDS:
        try:
            r = admin(chain, wallets, cmd, args, text)
        except (IndexError, ValueError):
            return "Неверные параметры. См. /admin"
        if r is not None:
            return r
    if cmd in ("/start", "/help"):
        return HELP
    if cmd == "/wallet":
        if not w:
            w = wallets[uid] = new_wallet()
            w["last_faucet"] = 0
            save_wallets(wallets)
        return f"Ваш адрес:\n{w['address']}"
    if cmd == "/rate":
        n = float(args[0]) if args else 1.0
        return (f"{n} {TICKER} = {n * SET['rate_ton']:.4f} TON = {n * SET['rate_stars']:.2f} Stars\n"
                f"1 TON = {1 / SET['rate_ton']:.2f} {TICKER}\n1 Star = {1 / SET['rate_stars']:.4f} {TICKER}")
    if cmd == "/chain":
        return f"Блоков: {len(chain.blocks)}\nЦепочка валидна: {chain.is_valid()}"
    if not w:
        return "Сначала создайте кошелёк: /wallet"
    if cmd == "/balance":
        return f"Баланс: {chain.balance(w['address'])} {TICKER}"
    if cmd == "/faucet":
        if time.time() - w.get("last_faucet", 0) < FAUCET_COOLDOWN:
            return "Faucet доступен раз в сутки."
        w["last_faucet"] = time.time()
        save_wallets(wallets)
        chain.mine(w["address"])
        return f"Вы получили {REWARD} {TICKER}!"
    if cmd == "/send":
        if len(args) != 2:
            return "Формат: /send АДРЕС СУММА"
        try:
            tx = sign_tx(w, args[0], float(args[1]))
        except ValueError:
            return "Сумма должна быть числом"
        ok, msg = chain.add_tx(tx)
        if not ok:
            return msg
        miner = wallets.get("miner") or wallets.setdefault("miner", new_wallet())
        save_wallets(wallets)
        chain.mine(miner["address"])
        return f"Отправлено {args[1]} {TICKER}"
    return HELP


# ---------- ВЕБАПП ----------
APP_HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Dia Coin</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:var(--tg-theme-bg-color,#0b1230);--tx:var(--tg-theme-text-color,#fff);--hint:var(--tg-theme-hint-color,#8a94b8);--card:var(--tg-theme-secondary-bg-color,#141d45);--btn:var(--tg-theme-button-color,#2f9bff);--btx:var(--tg-theme-button-text-color,#fff)}
*{box-sizing:border-box}
body{margin:0;padding:16px 16px calc(16px + env(safe-area-inset-bottom,0px));background:var(--bg);color:var(--tx);font:16px/1.4 -apple-system,system-ui,sans-serif}
.card{background:var(--card);border-radius:16px;padding:16px;margin-bottom:12px}
h1{font-size:20px;margin:0 0 14px;display:flex;align-items:center;gap:8px}
h2{font-size:14px;margin:0 0 10px;color:var(--hint);font-weight:600}
.bal{font-size:34px;font-weight:700}
.hint{color:var(--hint);font-size:14px}
.addr{word-break:break-all;font-size:13px;color:var(--hint);margin:8px 0 12px}
input{width:100%;padding:12px;border-radius:10px;border:1px solid rgba(128,128,128,.3);background:var(--bg);color:var(--tx);font-size:16px;margin-bottom:8px}
button{width:100%;padding:13px;border:0;border-radius:10px;background:var(--btn);color:var(--btx);font-size:16px;font-weight:600}
button.sec{background:transparent;color:var(--btn);border:1px solid var(--btn)}
.row{display:flex;justify-content:space-between;gap:8px;padding:8px 0;border-bottom:1px solid rgba(128,128,128,.15)}
.row:last-child{border:0}
.in{color:#3ecf6e}.out{color:#ff6b6b}
</style></head><body>
<h1><svg width="28" height="28" viewBox="0 0 28 28"><polygon points="3,10 8,4 20,4 25,10 14,25" fill="#4fc4ff"/><polygon points="3,10 25,10 14,25" fill="#2f7bff"/></svg>Dia Coin</h1>
<div id="err" class="card" hidden>Откройте приложение через бота в Telegram.</div>
<div id="main" hidden>
<div class="card"><h2>Баланс</h2><div class="bal" id="bal">0</div><div class="hint" id="worth"></div>
<div class="addr" id="addr"></div><button class="sec" id="copy">Скопировать адрес</button></div>
<div class="card"><h2>Бесплатные монеты</h2><button id="faucet">Получить (раз в сутки)</button></div>
<div class="card"><h2>Курс и конвертер</h2><div class="hint" id="rate"></div>
<input id="cv" type="number" inputmode="decimal" placeholder="Сколько DIA?"><div id="cvout" class="hint"></div></div>
<div class="card"><h2>Перевод</h2><input id="to" placeholder="Адрес получателя"><input id="amt" type="number" inputmode="decimal" placeholder="Сумма"><button id="send">Отправить</button></div>
<div class="card"><h2>История</h2><div id="hist"></div></div>
<div class="card" id="adm" hidden><h2>Админ</h2><div id="st" class="hint"></div><br>
<input id="rt" type="number" step="any" placeholder="Курс: TON за 1 DIA"><input id="rs" type="number" step="any" placeholder="Курс: Stars за 1 DIA"><button id="setr">Сохранить курс</button></div>
</div>
<script>
const tg=window.Telegram.WebApp;tg.ready();tg.expand();
const $=id=>document.getElementById(id);
const fmt=n=>(+n).toLocaleString('ru',{maximumFractionDigits:4});
let me;
async function call(path,body){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Init-Data':tg.initData},body:JSON.stringify(body||{})});
  const j=await r.json();
  if(!r.ok)throw new Error(j.error||'Ошибка');
  return j;
}
function say(t){tg.showAlert?tg.showAlert(t):alert(t)}
function conv(){
  const n=+$('cv').value||0;
  $('cvout').textContent=n?fmt(n*me.rate_ton)+' TON  /  '+fmt(n*me.rate_stars)+' Stars':'';
}
async function load(){
  try{me=await call('/api/me')}catch(e){$('err').hidden=false;return}
  $('main').hidden=false;
  $('bal').textContent=fmt(me.balance)+' DIA';
  $('worth').textContent='≈ '+fmt(me.balance*me.rate_ton)+' TON  /  '+fmt(me.balance*me.rate_stars)+' Stars';
  $('addr').textContent=me.address;
  $('rate').textContent='1 DIA = '+fmt(me.rate_ton)+' TON = '+fmt(me.rate_stars)+' Stars';
  conv();
  const h=$('hist');h.textContent='';
  if(!me.history.length)h.textContent='Пока пусто';
  me.history.forEach(t=>{
    const r=document.createElement('div');r.className='row';
    const a=document.createElement('span');a.className='hint';
    a.textContent=(t.peer==='COINBASE'?'награда':t.peer.slice(0,10)+'…');
    const b=document.createElement('b');b.className=t.in?'in':'out';
    b.textContent=(t.in?'+':'−')+fmt(t.amount);
    r.append(a,b);h.append(r);
  });
  if(me.admin){
    $('adm').hidden=false;
    const s=await call('/api/stats');
    $('st').textContent='Пользователей: '+s.users+', блоков: '+s.blocks+', выпущено: '+fmt(s.supply)+' DIA';
  }
}
$('copy').onclick=()=>{navigator.clipboard.writeText(me.address);say('Адрес скопирован')};
$('cv').oninput=conv;
$('faucet').onclick=async()=>{try{await call('/api/faucet');say('Монеты получены');load()}catch(e){say(e.message)}};
$('send').onclick=async()=>{
  try{await call('/api/send',{to:$('to').value.trim(),amount:$('amt').value});$('amt').value='';say('Отправлено');load()}
  catch(e){say(e.message)}
};
$('setr').onclick=async()=>{
  try{await call('/api/setrate',{ton:$('rt').value,stars:$('rs').value});say('Курс обновлён');load()}
  catch(e){say(e.message)}
};
load();
</script></body></html>"""


def check_init(init):
    # проверка подписи Telegram, возвращает id пользователя или None
    try:
        d = dict(urllib.parse.parse_qsl(init, keep_blank_values=True))
        h = d.pop("hash")
        data = "\n".join(f"{k}={d[k]}" for k in sorted(d))
        key = hmac.new(b"WebAppData", TOKEN.encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(hmac.new(key, data.encode(), hashlib.sha256).hexdigest(), h):
            return None
        if time.time() - int(d["auth_date"]) > 86400:
            return None
        return str(json.loads(d["user"])["id"])
    except Exception:
        return None


def web_api(chain, wallets, path, uid, body):
    if uid in SET["banned"]:
        return 403, {"error": "Доступ заблокирован"}
    w = wallets.get(uid)
    if not w:
        w = wallets[uid] = new_wallet()
        w["last_faucet"] = 0
        save_wallets(wallets)
    a = w["address"]
    is_admin = uid in ADMIN_IDS
    try:
        if path == "/api/me":
            hist = []
            for b in reversed(chain.blocks):
                for t in reversed(b["txs"]):
                    inc, out = t["to"] == a, sender_addr(t) == a
                    if inc or out:
                        hist.append({"in": inc and not out, "amount": t["amount"],
                                     "peer": sender_addr(t) if inc else t["to"]})
                if len(hist) >= 15:
                    break
            return 200, {"address": a, "balance": chain.balance(a), "admin": is_admin,
                         "rate_ton": SET["rate_ton"], "rate_stars": SET["rate_stars"], "history": hist[:15]}
        if path == "/api/faucet":
            if time.time() - w.get("last_faucet", 0) < FAUCET_COOLDOWN:
                return 400, {"error": "Faucet доступен раз в сутки"}
            w["last_faucet"] = time.time()
            save_wallets(wallets)
            chain.mine(a)
            return 200, {"ok": True}
        if path == "/api/send":
            to = str(body.get("to", ""))
            ok_addr = len(to) == len(TICKER) + 32 and to.startswith(TICKER) and all(c in "0123456789abcdef" for c in to[len(TICKER):])
            if not ok_addr:
                return 400, {"error": "Неверный адрес"}
            ok, msg = chain.add_tx(sign_tx(w, to, float(body.get("amount", 0))))
            if not ok:
                return 400, {"error": msg}
            miner = wallets.get("miner") or wallets.setdefault("miner", new_wallet())
            save_wallets(wallets)
            chain.mine(miner["address"])
            return 200, {"ok": True}
        if path in ("/api/stats", "/api/setrate") and not is_admin:
            return 403, {"error": "Нет доступа"}
        if path == "/api/stats":
            supply = sum(t["amount"] for b in chain.blocks for t in b["txs"] if t["from"] == "COINBASE")
            return 200, {"users": len([k for k in wallets if k != "miner"]), "blocks": len(chain.blocks), "supply": supply}
        if path == "/api/setrate":
            ton, stars = float(body["ton"]), float(body["stars"])
            if ton <= 0 or stars <= 0:
                return 400, {"error": "Курс должен быть больше нуля"}
            SET["rate_ton"], SET["rate_stars"] = ton, stars
            save_settings()
            return 200, {"ok": True}
    except (ValueError, KeyError):
        return 400, {"error": "Неверные данные"}
    return 404, {"error": "Не найдено"}


# ---------- МИНИ-СЕРВЕР (для Render и проверки работоспособности) ----------
def start_server(chain, wallets):
    class H(BaseHTTPRequestHandler):
        def _send(self, code, body, ctype):
            data = body.encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path == "/health":
                return self._send(200, "ok", "text/plain")
            if self.path.split("?")[0] == "/app":
                return self._send(200, APP_HTML, "text/html")
            if self.path == "/api/chain":
                return self._send(200, json.dumps({"name": NAME, "ticker": TICKER,
                                                   "blocks": len(chain.blocks),
                                                   "last": chain.blocks[-20:]}), "application/json")
            html = (f"<h1>{NAME} ({TICKER})</h1><p>Блоков: {len(chain.blocks)}</p>"
                    f"<p>1 {TICKER} = {SET['rate_ton']} TON = {SET['rate_stars']} Stars</p>"
                    f"<p>Цепочка валидна: {chain.is_valid()}</p>")
            self._send(200, html, "text/html")

        def do_POST(self):
            uid = check_init(self.headers.get("X-Init-Data", ""))
            if not uid:
                return self._send(401, json.dumps({"error": "Нет авторизации"}), "application/json")
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
            except ValueError:
                body = {}
            with LOCK:
                code, res = web_api(chain, wallets, self.path, uid, body)
            self._send(code, json.dumps(res), "application/json")

        def log_message(self, *a):
            pass

    port = int(os.environ.get("PORT", "8000"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    print(f"Мини-сервер на порту {port}")


def run_bot():
    token = TOKEN
    chain, wallets, offset = Chain(), load_wallets(), 0
    start_server(chain, wallets)
    if APP_URL:
        try:
            api(token, "setChatMenuButton", menu_button=json.dumps(
                {"type": "web_app", "text": "Кошелёк", "web_app": {"url": APP_URL + "/app"}}))
        except Exception as e:
            print("menu:", e)
    print("Бот запущен")
    while True:
        try:
            res = api(token, "getUpdates", offset=offset, timeout=30)
            for u in res.get("result", []):
                offset = u["update_id"] + 1
                m = u.get("message") or {}
                if m.get("text", "").startswith("/"):
                    if m["text"].startswith("/app") and APP_URL:
                        kb = json.dumps({"inline_keyboard": [[{"text": "Открыть кошелёк", "web_app": {"url": APP_URL + "/app"}}]]})
                        api(token, "sendMessage", chat_id=m["chat"]["id"], text=NAME, reply_markup=kb)
                        continue
                    with LOCK:
                        reply = handle(chain, wallets, str(m["from"]["id"]), m["text"])
                    api(token, "sendMessage", chat_id=m["chat"]["id"], text=reply)
        except Exception as e:
            print("Ошибка:", e)
            time.sleep(3)


def demo():
    chain = Chain()
    a, b = new_wallet(), new_wallet()
    chain.mine(a["address"])
    print("A после майнинга:", chain.balance(a["address"]))
    print(chain.add_tx(sign_tx(a, b["address"], 12.5)))
    chain.mine(a["address"])
    print("A:", chain.balance(a["address"]), "B:", chain.balance(b["address"]))
    print("Цепочка валидна:", chain.is_valid())


if __name__ == "__main__":
    {"bot": run_bot, "demo": demo}.get(sys.argv[1] if len(sys.argv) > 1 else "", lambda: print(__doc__))()
