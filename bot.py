import os
import sys
import time
import threading
import re
import requests
import base64
import json
import math
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from bs4 import BeautifulSoup

# ============================================================
# v.15.2 - TEST MODE + Автоскачивание базы с GitHub
# ============================================================

if sys.stdout.encoding != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

# --- НАСТРОЙКИ ---
WEBHOOK_BETS = os.environ.get('LOLKA_WEBHOOK_BETS', 'https://lolka.app/api/webhooks/959166700160000/OTU5MTY2NzAwMTYwMDAw.F9cmMMafG_5i_MU1xVPx6LcIjZDNUZK2VqS14vYvGw4')
GITHUB_TOKEN = os.environ.get('GITHUB_TOKEN')
GITHUB_REPO = os.environ.get('GITHUB_REPO', 'Beduin82/Lolka')
GITHUB_DATA_FILE = "data.csv"
GITHUB_STATS_FILE = "bot_stats.json"

TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN')
TELEGRAM_CHANNEL_ID = os.environ.get('TELEGRAM_CHANNEL_ID')

URL_LOTODATA = "https://lotodata.ru/duel/"
CSV_FILE = "data.csv"

last_processed_draw = None
START_BANK = 10000
BET_PERCENT = 0.01 
ANALYSIS_WINDOW_LONG = 300
ANALYSIS_WINDOW_SHORT = 20 

state = {
    "bank": START_BANK, "bank_spent": 0.0, "bank_won": 0.0,
    "success_predictions": 0, "fail_predictions": 0,
    "prev_bets": [], "market_memory": {}, "dogon_multipliers": {}
}

MARKETS = {
    "Ровно 2 четных числа": {"odds": 2.516, "check": lambda nums: sum(1 for n in nums if n % 2 == 0) == 2},
    "Разность б. и м. < 16.5": {"odds": 1.847, "check": lambda nums: (max(nums) - min(nums)) < 16},
    "Наименьшее число < 4.5": {"odds": 1.968, "check": lambda nums: min(nums) < 5},
    "Наибольшее число > 20.5": {"odds": 1.472, "check": lambda nums: max(nums) > 20},
    "Сумма четных чисел > 22.5": {"odds": 1.647, "check": lambda nums: sum(n for n in nums if n % 2 == 0) > 22},
    "Сумма нечетных чисел > 24.5": {"odds": 1.942, "check": lambda nums: sum(n for n in nums if n % 2 != 0) > 24},
    "Сумма всех чисел < 45.5": {"odds": 3.36, "check": lambda nums: sum(nums) < 46},
    "Сумма всех чисел > 61.5": {"odds": 3.115, "check": lambda nums: sum(nums) > 61}
}

def sync_csv_from_github():
    """Скачивает полную базу тиражей с GitHub при запуске"""
    if not GITHUB_TOKEN: return
    try:
        print("📥 Синхронизация базы данных с GitHub...", flush=True)
        r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_DATA_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, timeout=15)
        if r.status_code == 200:
            content = base64.b64decode(r.json()['content']).decode('utf-8')
            with open(CSV_FILE, 'w', encoding='utf-8') as f:
                f.write(content)
            print(f"✅ База обновлена. Загружено строк: {content.count(chr(10))}", flush=True)
    except Exception as e:
        print(f"⚠️ Ошибка синхронизации базы: {e}", flush=True)

def load_bot_stats():
    global state
    if not GITHUB_TOKEN: return
    try:
        r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_STATS_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, timeout=10)
        if r.status_code == 200:
            data = json.loads(base64.b64decode(r.json()['content']).decode('utf-8'))
            if isinstance(data, dict): 
                for k, v in data.items(): state[k] = v
    except Exception: pass

def save_bot_stats():
    if not GITHUB_TOKEN: return
    try:
        r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_STATS_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, timeout=10)
        sha = r.json().get('sha') if r.status_code == 200 else None
        payload = {"message": "stats", "content": base64.b64encode(json.dumps(state).encode()).decode()}
        if sha: payload["sha"] = sha
        requests.put(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_STATS_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, json=payload, timeout=10)
    except Exception: pass

def load_draws(filename=CSV_FILE):
    draws = []
    try:
        with open(filename, 'r', encoding='utf-8-sig') as f:
            for line in f:
                match = re.search(r'\b(\d{5,6})\b[^\d]*\b([1-9]|1[0-9]|2[0-6])\b[^\d]*\b([1-9]|1[0-9]|2[0-6])\b[^\d]*\b([1-9]|1[0-9]|2[0-6])\b[^\d]*\b([1-9]|1[0-9]|2[0-6])\b', line)
                if match: draws.append((int(match.group(1)), [int(match.group(i)) for i in range(2, 6)]))
    except Exception: pass
    return sorted(draws, key=lambda d: d[0])

def update_github_csv(draw_num, numbers):
    new_line = f"{draw_num},{numbers[0]},{numbers[1]},{numbers[2]},{numbers[3]}"
    if not GITHUB_TOKEN:
        try:
            if os.path.exists(CSV_FILE):
                with open(CSV_FILE, 'r', encoding='utf-8-sig') as f:
                    if re.search(rf'^{draw_num},', f.read(), re.MULTILINE): return False 
            with open(CSV_FILE, 'a', encoding='utf-8') as f: f.write("\n" + new_line)
            return True
        except: return False
    try:
        r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_DATA_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, timeout=10)
        if r.status_code == 404: return False
        file_data = r.json()
        content = base64.b64decode(file_data['content']).decode('utf-8')
        if re.search(rf'^{draw_num},', content, re.MULTILINE): return False
        if content.endswith('\n'): content = content[:-1]
        enc = base64.b64encode((content + "\n" + new_line).encode('utf-8')).decode('utf-8')
        requests.put(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_DATA_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, json={"message": f"add {draw_num}", "content": enc, "sha": file_data['sha']}, timeout=10)
        with open(CSV_FILE, 'a', encoding='utf-8') as f: f.write("\n" + new_line)
        return True
    except Exception: return False

def analyze_markets(draws):
    if len(draws) < ANALYSIS_WINDOW_LONG: 
        return [] # ВОТ ЗДЕСЬ БОТ ВОЗВРАЩАЛ ПУСТОТУ

    analysis_results = []
    for market_name, market_data in MARKETS.items():
        long_draws = draws[-ANALYSIS_WINDOW_LONG:]
        long_hits = sum(1 for _, nums in long_draws if market_data["check"](nums))
        long_prob = long_hits / len(long_draws)
        if long_prob == 0: continue
        
        expected_cycle = 1 / long_prob
        current_streak = 0
        for _, nums in reversed(draws):
            if market_data["check"](nums): break
            current_streak += 1
            
        short_draws = draws[-ANALYSIS_WINDOW_SHORT:]
        short_hits = sum(1 for _, nums in short_draws if market_data["check"](nums))
        short_prob = short_hits / len(short_draws)
        correlation = (short_prob - long_prob) / long_prob if long_prob > 0 else 0
        ev = (long_prob * market_data["odds"]) - 1
        
        if market_name not in state["market_memory"]: state["market_memory"][market_name] = []
        memory = state["market_memory"][market_name]
        memory.append(round(short_prob, 3))
        if len(memory) > 20: memory.pop(0)
        avg_memory = sum(memory) / len(memory) if memory else short_prob

        is_target = False
        if 1 <= current_streak <= 2 and current_streak <= math.ceil(expected_cycle):
            is_target = True
            
        current_multiplier = state["dogon_multipliers"].get(market_name, 1.0)
        analysis_results.append({
            "name": market_name, "odds": market_data["odds"], "prob": long_prob,
            "ev": ev, "expected_cycle": expected_cycle, "current_streak": current_streak,
            "short_prob": short_prob, "correlation": correlation, "avg_memory": avg_memory,
            "is_target": is_target, "dogon_mult": current_multiplier
        })
    analysis_results.sort(key=lambda x: x["correlation"])
    return analysis_results[:4] 

def send_to_lolka(text):
    if not WEBHOOK_BETS: return
    for i in range(0, len(text), 1800):
        try: requests.post(WEBHOOK_BETS, json={"content": text[i:i + 1800], "username": "Lotto AI (Test)"}, timeout=10)
        except: pass

def send_to_telegram(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHANNEL_ID: return
    def _to_html(chunk):
        esc = chunk.replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
        esc = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', esc, flags=re.DOTALL)
        return esc
    for i in range(0, len(text), 4000):
        try:
            requests.post(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage", json={"chat_id": TELEGRAM_CHANNEL_ID, "text": _to_html(text[i:i+4000]), "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=15)
        except: pass

class DummyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.end_headers(); self.wfile.write(b"Bot is running")
    def do_HEAD(self):
        self.send_response(200); self.end_headers()

def get_recent_draws():
    try:
        res = requests.get(URL_LOTODATA, headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        soup = BeautifulSoup(res.text, 'html.parser')
        parsed = []
        for row in soup.find_all('tr'):
            text = row.get_text(separator=' ', strip=True)
            draw_match = re.search(r'\b(\d{5,6})\b', text)
            if not draw_match: continue
            draw_num = int(draw_match.group(1))
            nums = [int(n) for n in re.findall(r'\b([1-9]|1[0-9]|2[0-6])\b', text[draw_match.end():])][:4]
            if len(nums) == 4:
                date_match = re.search(r'(\d{2}\.\d{2}\.\d{2,4})\s*(\d{2}:\d{2})?', text)
                dt_str = date_match.group(0) if date_match else (datetime.now(timezone.utc) + timedelta(hours=3)).strftime("%d.%m.%Y %H:%M")
                parsed.append({"draw": draw_num, "numbers": nums, "datetime": dt_str})
        return sorted({p['draw']: p for p in parsed}.values(), key=lambda x: x["draw"])
    except Exception: return []

def main_loop():
    global last_processed_draw
    # 1. СКАЧИВАЕМ БАЗУ И СТЕЙТ ПРИ СТАРТЕ
    sync_csv_from_github()
    load_bot_stats()
    
    draws = load_draws()
    if draws:
        last_processed_draw = max(d[0] for d in draws)
        initial_analysis = analyze_markets(draws)
        state["prev_bets"] = [b for b in initial_analysis if b["is_target"]]
        save_bot_stats()
        print(f"📌 Старт. Последний тираж: {last_processed_draw}. База: {len(draws)} тиражей.", flush=True)

    while True:
        try:
            recent_draws = get_recent_draws()
            if recent_draws:
                missing = [d for d in recent_draws if d["draw"] > (last_processed_draw or 0)]
                if len(missing) > 20: missing = missing[-20:]

                if missing:
                    for d in missing:
                        draw_num, nums, dt_str = d["draw"], d["numbers"], d["datetime"]
                        
                        if not update_github_csv(draw_num, nums):
                            last_processed_draw = max(last_processed_draw or 0, draw_num); continue

                        total_bet, total_payout = 0.0, 0.0
                        results_lines = []
                        win_count, lose_count = 0, 0
                        active_bets = state.get("prev_bets", [])
                        current_bank_val = state.get("bank", START_BANK)

                        if active_bets:
                            for bet in active_bets:
                                market_info = MARKETS.get(bet["name"])
                                if not market_info: continue 
                                
                                multiplier = bet.get("dogon_mult", 1.0)
                                bet_amount = current_bank_val * BET_PERCENT * multiplier
                                total_bet += bet_amount
                                
                                if market_info["check"](nums):
                                    payout = bet_amount * bet["odds"]
                                    total_payout += payout
                                    win_count += 1
                                    state["dogon_multipliers"][bet["name"]] = 1.0
                                    results_lines.append(f"💵 {bet['name']} (x{multiplier}): ✅ +{payout - bet_amount:.2f} ₽")
                                else:
                                    lose_count += 1
                                    new_mult = min(multiplier * 2.0, 8.0)
                                    state["dogon_multipliers"][bet["name"]] = new_mult
                                    results_lines.append(f"💵 {bet['name']} (x{multiplier}): ❌ -{bet_amount:.2f} ₽ (след. x{new_mult})")

                            state["bank"] = current_bank_val - total_bet + total_payout
                            state["bank_spent"] += total_bet
                            state["bank_won"] += total_payout
                            state["success_predictions"] += win_count
                            state["fail_predictions"] += lose_count
                        else:
                            results_lines.append("-# В прошлом тираже целей не было (ждем).")

                        current_history = load_draws()
                        full_analysis = analyze_markets(current_history)
                        
                        # ТЕСТОВЫЙ РЕЖИМ: Берем ВСЕ цели, игнорируем EV!
                        new_bets = [b for b in full_analysis if b["is_target"]]
                        
                        state["prev_bets"] = new_bets
                        save_bot_stats()

                        profit_total = state["bank"] - START_BANK
                        margin = (profit_total / state.get("bank_spent", 1) * 100) if state.get("bank_spent", 0) > 0 else 0
                        short_dt_str = re.sub(r'\.20(\d{2})', r'.\1', dt_str)

                        msg = f"🎲 **TEST MODE (Эмуляция Догона) | #{draw_num}** | 📅 {short_dt_str}\n"
                        msg += f"⚔️ Выпали: **{', '.join(map(str, nums))}** | Σ = **{sum(nums)}**\n\n"
                        
                        msg += f"📋 **РЕЗУЛЬТАТ СТАВОК**\n"
                        if active_bets:
                            msg += "\n".join(results_lines) + "\n"
                            round_profit = total_payout - total_bet
                            icon = "🏆" if round_profit >= 0 else "💥"
                            msg += f"\n{icon} **Итог тиража:** {round_profit:+.2f} ₽\n"
                        else: 
                            msg += "\n".join(results_lines) + "\n"

                        msg += "\n───────────────\n"
                        msg += f"📊 Всего: ✅ {state.get('success_predictions', 0)} | ❌ {state.get('fail_predictions', 0)} | ROI {margin:+.1f}%\n"
                        msg += f"🏦 **Текущий банк:** {state['bank']:.2f} ₽\n\n"

                        msg += f"🧠 **Анализ и следующие цели:**\n"
                        
                        # ЗАЩИТА: Если данных мало, выводим предупреждение
                        if not full_analysis:
                            msg += "-# ⚠️ Недостаточно данных (нужно 300 тиражей). Ждем наполнения базы.\n"
                        else:
                            for b in full_analysis:
                                if b["is_target"]:
                                    target_mark = "🎯 **ЦЕЛЬ (СТАВИМ)**"
                                    mult = state["dogon_multipliers"].get(b["name"], 1.0)
                                    bet_amt = state["bank"] * BET_PERCENT * mult
                                    msg += f"-# {target_mark} **{b['name']}**\n"
                                    msg += f"-#   └ Ждем: {b['current_streak']} тир. (Норма: {b['expected_cycle']:.1f}) | Догон: x{mult}\n"
                                    msg += f"-#   └ 💰 Ставка: {bet_amt:.2f} ₽ | Корр: {b['correlation']:+.2f}\n"
                                else:
                                    msg += f"-# 📉 **{b['name']}**\n"
                                    msg += f"-#   └ Ждем: {b['current_streak']} тир. (Не цель) | Корр: {b['correlation']:+.2f}\n"
                        
                        msg += "\n🔴━━━━━━━━━━🔴"

                        send_to_lolka(msg)
                        send_to_telegram(msg)
                        
                        print(f"✅ Тираж №{draw_num} обработан. Банк: {state['bank']:.2f}")
                        last_processed_draw = draw_num
                        time.sleep(2)
        except Exception as e:
            print(f"❌ Ошибка в цикле: {e}", flush=True)
        time.sleep(300)

if __name__ == '__main__':
    threading.Thread(target=ThreadingHTTPServer(('0.0.0.0', int(os.environ.get("PORT", 10000))), DummyHandler).serve_forever, daemon=True).start()
    main_loop()