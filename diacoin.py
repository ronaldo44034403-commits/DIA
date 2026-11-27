#!/usr/bin/env python3
"""
Dia Coin (DIA) - своя криптовалюта на Python + Telegram-бот.
Зависимость: pip install ecdsa
Запуск бота:  BOT_TOKEN=123:ABC python novacoin.py bot
Локальный тест: python novacoin.py demo
"""
import hashlib, hmac, json, math, os, sys, time, threading, urllib.request, urllib.parse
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
TON_WALLET = os.environ.get("TON_WALLET", "")      # адрес TON-кошелька для приёма оплаты
TONC_KEY = os.environ.get("TONCENTER_KEY", "")     # необязательный ключ toncenter
MIN_BUY, MAX_BUY = 1, 100000
APP_URL = (os.environ.get("WEBAPP_URL") or os.environ.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
TOKEN = os.environ.get("BOT_TOKEN", "9100294369:AAEUDnQnxgG07OWuo7ite6D63KiR-VkHPgE")


def load_settings():
    d = {"rate_ton": RATE_TON, "rate_stars": RATE_STARS, "banned": [],
         "treasury": {"ton": 0.0, "stars": 0}, "orders": {}, "done_tx": []}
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
        "/buy СУММА - купить DIA за Stars\n"
        "/rate [кол-во] - курс в TON и Stars\n"
        "/chain - статус сети\n"
        "/app - открыть мини-приложение")


ADMIN_HELP = ("Админ-панель:\n"
              "/stats - статистика сети\n"
              "/users - список пользователей\n"
              "/setrate TON STARS - задать курс 1 DIA\n"
              "/give ID_или_АДРЕС СУММА - выдать монеты\n"
              "/ban ID, /unban ID - блокировка\n"
              "/broadcast ТЕКСТ - рассылка всем\n"
              "/treasury [ton|stars add|sub|set N] - казна бота")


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
    if cmd == "/treasury":
        if args:
            err = treasury_op(args[0], args[1], args[2])
            if err:
                return err
        t = SET["treasury"]
        return f"Казна (учёт): {t['ton']} TON, {t['stars']} Stars"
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


# ---------- ПОКУПКА DIA, КАЗНА ----------
def check_amt(v):
    dia = round(float(v), 4)
    if not MIN_BUY <= dia <= MAX_BUY:
        raise ValueError
    return dia


def stars_cost(dia):
    return max(1, math.ceil(round(dia * SET["rate_stars"], 6)))


def ton_cost(dia):
    return math.ceil(round(dia * SET["rate_ton"] * 10000, 6)) / 10000


def treasury_op(asset, op, v):
    asset = asset.lower()
    if asset not in ("ton", "stars") or op not in ("add", "sub", "set"):
        return "Формат: /treasury ton|stars add|sub|set N"
    try:
        v = float(v)
    except ValueError:
        return "Значение должно быть числом"
    cur = SET["treasury"][asset]
    new = v if op == "set" else cur + v if op == "add" else cur - v
    if new < 0:
        return "Баланс не может быть отрицательным"
    SET["treasury"][asset] = int(new) if asset == "stars" else round(new, 4)
    save_settings()
    return None


def credit(chain, wallets, uid, dia, asset, paid):
    w = wallets.get(uid)
    if not w:
        return False
    chain.mine(w["address"], reward=dia)
    SET["treasury"][asset] = round(SET["treasury"][asset] + paid, 4)
    save_settings()
    return True


def ext_balances():
    res = {"stars": None, "ton": None, "wallet": TON_WALLET}
    try:
        res["stars"] = api(TOKEN, "getMyStarBalance")["result"]["amount"]
    except Exception:
        pass
    if TON_WALLET:
        try:
            u = "https://toncenter.com/api/v2/getAddressBalance?address=" + TON_WALLET
            if TONC_KEY:
                u += "&api_key=" + TONC_KEY
            with urllib.request.urlopen(u, timeout=15) as r:
                res["ton"] = int(json.loads(r.read())["result"]) / 1e9
        except Exception:
            pass
    return res


def ton_scan(chain, wallets, txs):
    done = []
    for t in txs:
        m = t.get("in_msg") or {}
        text = (m.get("message") or "").strip()
        h = t["transaction_id"]["hash"]
        if not text.startswith("dia-") or h in SET["done_tx"]:
            continue
        o = SET["orders"].get(text[4:])
        if not o or o["done"] or time.time() - o["ts"] > 86400:
            continue
        val = int(m.get("value") or 0)
        if val < int(o["ton"] * 1e9):
            continue
        with LOCK:
            if o["done"]:
                continue
            o["done"] = True
            SET["done_tx"] = (SET["done_tx"] + [h])[-500:]
            credit(chain, wallets, o["uid"], o["dia"], "ton", val / 1e9)
        done.append((o["uid"], o["dia"]))
    return done


def ton_watch(chain, wallets):
    while True:
        time.sleep(20)
        try:
            u = f"https://toncenter.com/api/v2/getTransactions?address={TON_WALLET}&limit=40"
            if TONC_KEY:
                u += "&api_key=" + TONC_KEY
            with urllib.request.urlopen(u, timeout=20) as r:
                txs = json.loads(r.read())["result"]
            for uid, dia in ton_scan(chain, wallets, txs):
                api(TOKEN, "sendMessage", chat_id=uid, text=f"Оплата TON получена, зачислено {dia} {TICKER}")
        except Exception as e:
            print("ton:", e)


def on_payment(token, chain, wallets, u):
    q = u.get("pre_checkout_query")
    if q:
        ok = False
        try:
            _, uid, dia, stars = q["invoice_payload"].split(":")
            ok = (q["currency"] == "XTR" and uid == str(q["from"]["id"]) and int(stars) == q["total_amount"]
                  and uid in wallets and uid not in SET["banned"])
        except ValueError:
            pass
        p = {"pre_checkout_query_id": q["id"], "ok": str(ok).lower()}
        if not ok:
            p["error_message"] = "Не удалось провести платёж"
        api(token, "answerPreCheckoutQuery", **p)
        return True
    sp = (u.get("message") or {}).get("successful_payment")
    if sp:
        _, uid, dia, stars = sp["invoice_payload"].split(":")
        cid = sp["telegram_payment_charge_id"]
        with LOCK:
            if cid in SET["done_tx"]:
                return True
            SET["done_tx"] = (SET["done_tx"] + [cid])[-500:]
            credit(chain, wallets, uid, float(dia), "stars", int(stars))
        api(token, "sendMessage", chat_id=uid, text=f"Оплата получена, зачислено {dia} {TICKER}")
        return True
    return False


def buy_cmd(token, m, wallets):
    uid = str(m["from"]["id"])
    if uid in SET["banned"]:
        return "Доступ заблокирован."
    if uid not in wallets:
        return "Сначала создайте кошелёк: /wallet"
    try:
        dia = check_amt(m["text"].split()[1])
    except (IndexError, ValueError):
        return f"Формат: /buy СУММА (от {MIN_BUY} до {MAX_BUY} {TICKER})"
    stars = stars_cost(dia)
    api(token, "sendInvoice", chat_id=m["chat"]["id"], title=f"{dia} {TICKER}", description=f"Покупка {NAME}",
        payload=f"buy:{uid}:{dia}:{stars}", currency="XTR", prices=json.dumps([{"label": TICKER, "amount": stars}]))
    return None


# ---------- ВЕБАПП ----------
APP_HTML = r"""<!doctype html><html lang="ru"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<title>Dia Coin</title>
<script src="https://telegram.org/js/telegram-web-app.js"></script>
<style>
:root{--bg:#070d24;--card:#101a3d;--line:rgba(255,255,255,.08);--tx:#fff;--hint:#8e9ac4;--acc:#35b6ff;--gold:#f0c565;--g:#3ecf8e;--r:#ff6b7a}
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
body{margin:0;background:radial-gradient(120% 60% at 50% -10%,#16275c 0,var(--bg) 60%) no-repeat,var(--bg);color:var(--tx);font:16px/1.4 -apple-system,system-ui,sans-serif;min-height:100vh;padding:calc(14px + env(safe-area-inset-top,0px)) 16px calc(96px + env(safe-area-inset-bottom,0px))}
.view{animation:in .25s ease}
@keyframes in{from{opacity:0;transform:translateY(8px)}to{opacity:1;transform:none}}
h2{font-size:13px;letter-spacing:.06em;text-transform:uppercase;color:var(--hint);margin:22px 4px 10px;font-weight:600}
.vcard{position:relative;overflow:hidden;border-radius:22px;padding:20px;height:210px;display:flex;flex-direction:column;justify-content:space-between;background:linear-gradient(135deg,#1d4fd8 0,#2a8cff 38%,#5b3df5 100%);box-shadow:0 18px 40px rgba(40,110,255,.35),inset 0 0 0 1px rgba(255,255,255,.18)}
.vcard:before{content:"";position:absolute;right:-60px;top:-60px;width:220px;height:220px;border-radius:50%;background:radial-gradient(circle,rgba(255,255,255,.28),transparent 65%)}
.vcard:after{content:"";position:absolute;left:-40%;top:0;width:40%;height:100%;background:linear-gradient(100deg,transparent,rgba(255,255,255,.18),transparent);transform:skewX(-20deg);animation:sh 5s infinite}
@keyframes sh{0%,60%{left:-50%}100%{left:130%}}
.row2{display:flex;justify-content:space-between;align-items:center;position:relative;z-index:1}
.brand{display:flex;align-items:center;gap:8px;font-weight:700;font-size:17px}
.chip{width:38px;height:28px;border-radius:6px;background:linear-gradient(135deg,#f7dc8a,#c99a35);position:relative;z-index:1}
.num{font:600 19px/1 ui-monospace,Menlo,monospace;letter-spacing:.12em;position:relative;z-index:1}
small{display:block;font-size:10px;letter-spacing:.08em;text-transform:uppercase;opacity:.7;margin-bottom:2px}
.cb{font-size:20px;font-weight:700}
.acts{display:grid;grid-template-columns:repeat(3,1fr);gap:10px;margin:16px 0 0}
.act{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px 6px;color:var(--tx);font-size:13px;display:flex;flex-direction:column;align-items:center;gap:6px}
.act:active,.btn:active{transform:scale(.97)}
.act svg{width:22px;height:22px;stroke:var(--acc);fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
.box{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:14px}
.hint{color:var(--hint);font-size:14px}
input,select{width:100%;padding:14px;border-radius:12px;border:1px solid var(--line);background:#0b1330;color:var(--tx);font-size:16px;margin-bottom:10px;outline:0}
input:focus,select:focus{border-color:var(--acc)}
.btn{width:100%;padding:15px;border:0;border-radius:14px;background:linear-gradient(135deg,#2a8cff,#5b3df5);color:#fff;font-size:16px;font-weight:600}
.btn:disabled{opacity:.5}
.btn.sec{background:transparent;border:1px solid var(--line);color:var(--acc)}
.line{display:flex;gap:8px}.line>*{flex:1}.line .btn{flex:0 0 auto;width:auto;padding:0 16px;margin-bottom:10px}
.tx{display:flex;align-items:center;gap:12px;padding:12px 2px;border-bottom:1px solid var(--line)}
.tx:last-child{border:0}
.ic{width:38px;height:38px;border-radius:50%;display:grid;place-items:center;font-weight:700;flex:none}
.in .ic{background:rgba(62,207,142,.15);color:var(--g)}.out .ic{background:rgba(255,107,122,.15);color:var(--r)}
.tx .m{flex:1;min-width:0}.tx .m b{display:block;font-weight:600;font-size:15px}
.tx .a{font-weight:700}.in .a{color:var(--g)}.out .a{color:var(--r)}
.grid{display:grid;grid-template-columns:1fr 1fr;gap:10px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:14px}.stat b{font-size:22px;display:block}
.big{font-size:30px;font-weight:700}
nav{position:fixed;left:12px;right:12px;bottom:calc(10px + env(safe-area-inset-bottom,0px));display:flex;background:rgba(16,26,61,.92);backdrop-filter:blur(14px);border:1px solid var(--line);border-radius:20px;padding:6px}
nav button{flex:1;background:none;border:0;color:var(--hint);font-size:11px;padding:8px 0;border-radius:14px;display:flex;flex-direction:column;align-items:center;gap:3px}
nav button.on{color:#fff;background:rgba(53,182,255,.15)}
nav svg{width:22px;height:22px;stroke:currentColor;fill:none;stroke-width:2;stroke-linecap:round;stroke-linejoin:round}
#toast{position:fixed;left:50%;top:calc(16px + env(safe-area-inset-top,0px));transform:translate(-50%,-80px);background:#1b2a5c;border:1px solid var(--line);padding:10px 18px;border-radius:30px;font-size:14px;transition:.3s;z-index:9}
#toast.on{transform:translate(-50%,0)}
.addr{word-break:break-all;font-size:13px;color:var(--hint);margin:2px 0 10px}
.skel{opacity:.5}
</style></head><body>
<div id="toast"></div>
<div id="err" hidden style="text-align:center;margin-top:30vh"><h2 style="font-size:18px;text-transform:none;color:#fff">Откройте через Telegram</h2><div class="hint">Это приложение работает внутри бота.</div></div>

<div id="app" hidden>
<div class="view" id="v-home">
  <div class="vcard skel" id="vcard">
    <div class="row2"><div class="brand"><svg width="26" height="26" viewBox="0 0 28 28"><polygon points="3,10 8,4 20,4 25,10 14,25" fill="#bfeaff"/><polygon points="3,10 25,10 14,25" fill="#fff" fill-opacity=".75"/></svg>Dia Coin</div><div class="chip"></div></div>
    <div class="num" id="num">•••• •••• •••• ••••</div>
    <div class="row2"><div><small>Баланс</small><div class="cb" id="cbal">0 DIA</div></div><div style="text-align:right"><small>Владелец</small><div id="holder" style="font-weight:600;font-size:14px"></div></div></div>
  </div>
  <div class="acts">
    <button class="act" data-go="send"><svg viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></svg>Отправить</button>
    <button class="act" id="copy"><svg viewBox="0 0 24 24"><rect x="9" y="9" width="11" height="11" rx="2"/><path d="M5 15V5a2 2 0 012-2h8"/></svg>Адрес</button>
    <button class="act" data-go="buy"><svg viewBox="0 0 24 24"><circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2 3h3l2.5 12h11L21 7H6"/></svg>Купить</button>
  </div>
  <h2>Последние операции</h2><div class="box" id="recent"></div>
</div>

<div class="view" id="v-send" hidden>
  <h2>Перевод DIA</h2>
  <div class="box">
    <div class="line"><input id="to" placeholder="Адрес получателя" autocomplete="off"><button class="btn sec" id="paste">Вставить</button></div>
    <div class="line"><input id="amt" type="number" inputmode="decimal" placeholder="Сумма"><button class="btn sec" id="max">Макс</button></div>
    <div class="hint" id="avail" style="margin:0 2px 14px"></div>
    <button class="btn" id="send">Отправить</button>
  </div>
</div>

<div class="view" id="v-buy" hidden>
  <h2>Курс</h2>
  <div class="box"><div class="big">1 DIA</div><div class="hint" id="rate" style="margin-top:4px"></div></div>
  <h2>Купить DIA</h2>
  <div class="box">
    <input id="bn" type="number" inputmode="decimal" placeholder="Сколько DIA купить">
    <div class="hint" id="bcost" style="margin:0 2px 14px">Введите количество</div>
    <button class="btn" id="bstars">Оплатить Stars</button>
    <div style="height:10px"></div>
    <button class="btn sec" id="bton">Оплатить TON</button>
  </div>
  <div class="box" id="ord" hidden style="margin-top:12px">
    <div class="hint">Отправьте ровно</div><div class="big" id="oamt"></div>
    <div class="hint" style="margin-top:10px">Адрес</div><div class="addr" id="oaddr"></div>
    <div class="hint">Комментарий (обязательно)</div><div class="big" id="omemo" style="font-size:22px"></div>
    <button class="btn" id="oopen" style="margin-top:12px">Открыть кошелёк</button>
    <div class="line" style="margin-top:8px"><button class="btn sec" id="oca" style="flex:1;margin:0;padding:12px 6px">Копировать адрес</button><button class="btn sec" id="ocm" style="flex:1;margin:0;padding:12px 6px">Копировать комментарий</button></div>
    <div class="hint" style="margin-top:10px">Ожидаем оплату. Монеты придут автоматически.</div>
  </div>
  <h2>Конвертер</h2>
  <div class="box">
    <div class="line"><input id="cv" type="number" inputmode="decimal" placeholder="Сумма"><select id="cu"><option>DIA</option><option>TON</option><option>Stars</option></select></div>
    <div id="cvout"></div>
  </div>
</div>

<div class="view" id="v-hist" hidden><h2>История</h2><div class="box" id="hist"></div></div>

<div class="view" id="v-adm" hidden>
  <h2>Статистика сети</h2>
  <div class="grid"><div class="stat"><small>Пользователи</small><b id="s1">0</b></div><div class="stat"><small>Блоки</small><b id="s2">0</b></div><div class="stat" style="grid-column:span 2"><small>Выпущено DIA</small><b id="s3">0</b></div></div>
  <h2>Курс DIA</h2>
  <div class="box"><input id="rt" type="number" step="any" inputmode="decimal" placeholder="TON за 1 DIA"><input id="rs" type="number" step="any" inputmode="decimal" placeholder="Stars за 1 DIA"><button class="btn" id="setr">Сохранить</button></div>
  <h2>Казна бота</h2>
  <div class="grid">
    <div class="stat"><small>Stars (учёт)</small><b id="t1">0</b></div>
    <div class="stat"><small>Stars (Telegram)</small><b id="t2">—</b></div>
    <div class="stat"><small>TON (учёт)</small><b id="t3">0</b></div>
    <div class="stat"><small>TON (кошелёк)</small><b id="t4">—</b></div>
  </div>
  <div class="box" style="margin-top:10px">
    <div class="line"><select id="ta"><option value="stars">Stars</option><option value="ton">TON</option></select><select id="to2"><option value="add">Добавить</option><option value="sub">Списать</option><option value="set">Установить</option></select></div>
    <input id="tv" type="number" step="any" inputmode="decimal" placeholder="Значение">
    <button class="btn" id="tset">Применить</button>
    <div class="hint" style="margin-top:10px">Учёт растёт сам при каждой покупке. Здесь его можно поправить вручную, например после вывода средств.</div>
  </div>
</div>

<nav>
  <button data-v="home" class="on"><svg viewBox="0 0 24 24"><rect x="2" y="5" width="20" height="14" rx="3"/><path d="M2 10h20"/></svg>Карта</button>
  <button data-v="send"><svg viewBox="0 0 24 24"><path d="M5 12h14M13 6l6 6-6 6"/></svg>Перевод</button>
  <button data-v="buy"><svg viewBox="0 0 24 24"><circle cx="9" cy="20" r="1.5"/><circle cx="18" cy="20" r="1.5"/><path d="M2 3h3l2.5 12h11L21 7H6"/></svg>Купить</button>
  <button data-v="hist"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>История</button>
  <button data-v="adm" id="nadm" hidden><svg viewBox="0 0 24 24"><path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z"/></svg>Админ</button>
</nav>
</div>

<script>
const tg=window.Telegram.WebApp;tg.ready();tg.expand();
try{tg.setHeaderColor('#070d24');tg.setBackgroundColor('#070d24')}catch(e){}
const $=id=>document.getElementById(id);
const hap=()=>{try{tg.HapticFeedback.impactOccurred('light')}catch(e){}};
const fmt=n=>(+n).toLocaleString('ru',{maximumFractionDigits:4});
let me;
async function call(path,body){
  const r=await fetch(path,{method:'POST',headers:{'Content-Type':'application/json','X-Init-Data':tg.initData},body:JSON.stringify(body||{})});
  const j=await r.json();
  if(!r.ok)throw new Error(j.error||'Ошибка');
  return j;
}
function toast(t){const e=$('toast');e.textContent=t;e.classList.add('on');setTimeout(()=>e.classList.remove('on'),2200)}
function ask(t,cb){tg.showConfirm?tg.showConfirm(t,cb):cb(confirm(t))}
function go(v){
  hap();
  document.querySelectorAll('.view').forEach(x=>x.hidden=x.id!=='v-'+v);
  document.querySelectorAll('nav button').forEach(b=>b.classList.toggle('on',b.dataset.v===v));
  scrollTo(0,0);
}
function count(el,to){
  const t0=performance.now(),d=700;
  (function f(t){const k=Math.min(1,(t-t0)/d);el.textContent=fmt(to*(1-Math.pow(1-k,3)))+' DIA';if(k<1)requestAnimationFrame(f)})(t0);
}
function txRow(t){
  const r=document.createElement('div');r.className='tx '+(t.in?'in':'out');
  const ic=document.createElement('div');ic.className='ic';ic.textContent=t.in?'↓':'↑';
  const m=document.createElement('div');m.className='m';
  const b=document.createElement('b');
  b.textContent=t.peer==='COINBASE'?'Награда':t.in?'Получено':'Отправлено';
  const s=document.createElement('span');s.className='hint';
  s.textContent=(t.peer==='COINBASE'?'Сеть Dia':t.peer.slice(0,12)+'…')+' · '+new Date(t.time*1000).toLocaleDateString('ru',{day:'numeric',month:'short'});
  m.append(b,s);
  const a=document.createElement('div');a.className='a';a.textContent=(t.in?'+':'−')+fmt(t.amount);
  r.append(ic,m,a);return r;
}
function fill(box,list){
  box.textContent='';
  if(!list.length){box.innerHTML='<div class="hint" style="padding:8px 2px">Пока пусто</div>';return}
  list.forEach(t=>box.append(txRow(t)));
}
function conv(){
  const n=+$('cv').value||0,u=$('cu').value;
  const dia=u==='DIA'?n:u==='TON'?n/me.rate_ton:n/me.rate_stars;
  const out=$('cvout');out.textContent='';
  [['DIA',dia],['TON',dia*me.rate_ton],['Stars',dia*me.rate_stars]].forEach(([k,v])=>{
    const r=document.createElement('div');r.className='tx';r.style.justifyContent='space-between';
    const a=document.createElement('span');a.className='hint';a.textContent=k;
    const b=document.createElement('b');b.textContent=fmt(v);
    r.append(a,b);out.append(r);
  });
}
async function load(first){
  try{me=await call('/api/me')}catch(e){if(first){$('err').hidden=false}else toast(e.message);return}
  $('app').hidden=false;
  const u=(tg.initDataUnsafe&&tg.initDataUnsafe.user)||{};
  $('holder').textContent=(u.first_name||'DIA').toUpperCase().slice(0,16);
  $('num').textContent=me.address.slice(3).toUpperCase().match(/.{4}/g).slice(0,4).join(' ');
  $('vcard').classList.remove('skel');
  count($('cbal'),me.balance);
  $('avail').textContent='Доступно: '+fmt(me.balance)+' DIA';
  $('rate').textContent='= '+fmt(me.rate_ton)+' TON = '+fmt(me.rate_stars)+' Stars';
  fill($('recent'),me.history.slice(0,4));fill($('hist'),me.history);
  conv();cost();
  if(me.admin){
    $('nadm').hidden=false;
    try{const s=await call('/api/stats');$('s1').textContent=s.users;$('s2').textContent=s.blocks;$('s3').textContent=fmt(s.supply)}catch(e){}
    treas();
  }
}
document.querySelectorAll('nav button').forEach(b=>b.onclick=()=>go(b.dataset.v));
document.querySelectorAll('[data-go]').forEach(b=>b.onclick=()=>go(b.dataset.go));
$('vcard').onclick=$('copy').onclick=()=>{navigator.clipboard.writeText(me.address).then(()=>toast('Адрес скопирован'),()=>toast(me.address));hap()};
$('cv').oninput=conv;$('cu').onchange=conv;
$('max').onclick=()=>{$('amt').value=me.balance};
$('paste').onclick=()=>{
  const set=t=>{if(t)$('to').value=t.trim()};
  if(tg.readTextFromClipboard)tg.readTextFromClipboard(set);
  else navigator.clipboard.readText().then(set,()=>toast('Вставьте вручную'));
};
const copy=t=>navigator.clipboard.writeText(t).then(()=>toast('Скопировано'),()=>toast(t));
function cost(){
  const n=+$('bn').value||0;
  $('bcost').textContent=n?'Цена: '+fmt(Math.max(1,Math.ceil(+(n*me.rate_stars).toFixed(6))))+' Stars  /  '+fmt(Math.ceil(+(n*me.rate_ton*1e4).toFixed(6))/1e4)+' TON':'Введите количество';
}
$('bn').oninput=cost;
$('bstars').onclick=async()=>{
  try{
    const r=await call('/api/buy_stars',{dia:$('bn').value});
    tg.openInvoice(r.link,st=>{if(st==='paid'){toast('Оплачено, зачисляем монеты');setTimeout(load,2500);setTimeout(load,7000)}});
  }catch(e){toast(e.message)}
};
let ord,pt;
$('bton').onclick=async()=>{
  try{
    ord=await call('/api/buy_ton',{dia:$('bn').value});
    $('ord').hidden=false;
    $('oamt').textContent=fmt(ord.ton)+' TON';$('oaddr').textContent=ord.address;$('omemo').textContent=ord.memo;
    const b0=me.balance;let n=0;clearInterval(pt);
    pt=setInterval(async()=>{
      await load();n++;
      if(me.balance>b0){clearInterval(pt);$('ord').hidden=true;toast('Монеты зачислены')}
      else if(n>360)clearInterval(pt);
    },10000);
  }catch(e){toast(e.message)}
};
$('oopen').onclick=()=>tg.openLink(ord.link);
$('oca').onclick=()=>copy(ord.address);
$('ocm').onclick=()=>copy(ord.memo);
async function treas(){
  try{const t=await call('/api/treasury');$('t1').textContent=fmt(t.stars);$('t3').textContent=fmt(t.ton)}catch(e){}
  try{const x=await call('/api/ext');$('t2').textContent=x.stars==null?'—':fmt(x.stars);$('t4').textContent=x.ton==null?'—':fmt(x.ton)}catch(e){}
}
$('tset').onclick=async()=>{
  try{await call('/api/treasury_set',{asset:$('ta').value,op:$('to2').value,value:$('tv').value});$('tv').value='';toast('Готово');treas()}
  catch(e){toast(e.message)}
};
$('send').onclick=()=>{
  const to=$('to').value.trim(),amt=$('amt').value;
  if(!to||!(+amt>0))return toast('Укажите адрес и сумму');
  ask('Отправить '+fmt(amt)+' DIA на '+to.slice(0,12)+'…?',async ok=>{
    if(!ok)return;
    $('send').disabled=true;
    try{await call('/api/send',{to,amount:amt});$('amt').value='';$('to').value='';toast('Отправлено');await load();go('home')}
    catch(e){toast(e.message)}
    $('send').disabled=false;
  });
};
$('setr').onclick=async()=>{
  try{await call('/api/setrate',{ton:$('rt').value,stars:$('rs').value});toast('Курс обновлён');load()}
  catch(e){toast(e.message)}
};
load(true);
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
                        hist.append({"in": inc and not out, "amount": t["amount"], "time": b["time"],
                                     "peer": sender_addr(t) if inc else t["to"]})
                if len(hist) >= 30:
                    break
            return 200, {"address": a, "balance": chain.balance(a), "admin": is_admin,
                         "ton_enabled": bool(TON_WALLET), "rate_ton": SET["rate_ton"], "rate_stars": SET["rate_stars"], "history": hist[:30]}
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
        if path in ("/api/buy_stars", "/api/buy_ton"):
            try:
                dia = check_amt(body.get("dia"))
            except (ValueError, TypeError):
                return 400, {"error": f"Сумма от {MIN_BUY} до {MAX_BUY} {TICKER}"}
            if path == "/api/buy_stars":
                stars = stars_cost(dia)
                try:
                    link = api(TOKEN, "createInvoiceLink", title=f"{dia} {TICKER}", description=f"Покупка {NAME}",
                               payload=f"buy:{uid}:{dia}:{stars}", currency="XTR",
                               prices=json.dumps([{"label": TICKER, "amount": stars}]))["result"]
                except Exception:
                    return 502, {"error": "Telegram недоступен, попробуйте позже"}
                return 200, {"link": link}
            if not TON_WALLET:
                return 400, {"error": "Оплата TON пока не настроена"}
            ton = ton_cost(dia)
            code = os.urandom(3).hex()
            SET["orders"] = {k: v for k, v in SET["orders"].items() if time.time() - v["ts"] < 172800}
            SET["orders"][code] = {"uid": uid, "dia": dia, "ton": ton, "ts": time.time(), "done": False}
            save_settings()
            memo = "dia-" + code
            return 200, {"address": TON_WALLET, "ton": ton, "memo": memo,
                         "link": f"https://app.tonkeeper.com/transfer/{TON_WALLET}?amount={int(ton * 1e9)}&text={memo}"}
        if path in ("/api/stats", "/api/setrate", "/api/treasury", "/api/treasury_set") and not is_admin:
            return 403, {"error": "Нет доступа"}
        if path == "/api/treasury":
            return 200, SET["treasury"]
        if path == "/api/treasury_set":
            err = treasury_op(str(body.get("asset", "")), str(body.get("op", "")), body.get("value"))
            return (400, {"error": err}) if err else (200, SET["treasury"])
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
            if self.path == "/api/ext":
                if uid not in ADMIN_IDS:
                    return self._send(403, json.dumps({"error": "Нет доступа"}), "application/json")
                return self._send(200, json.dumps(ext_balances()), "application/json")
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
    if TON_WALLET:
        threading.Thread(target=ton_watch, args=(chain, wallets), daemon=True).start()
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
                if on_payment(token, chain, wallets, u):
                    continue
                m = u.get("message") or {}
                if m.get("text", "").startswith("/"):
                    if m["text"].startswith("/buy"):
                        r = buy_cmd(token, m, wallets)
                        if r:
                            api(token, "sendMessage", chat_id=m["chat"]["id"], text=r)
                        continue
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
