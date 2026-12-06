import os
import sys
import time
import threading
import re
import requests
import base64
import json
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from bs4 import BeautifulSoup

# ============================================================
# v.16.0 - Стратегия «Холодные числа» (Окно 21)
# ============================================================

if sys.stdout.encoding != 'utf-8':
    sys.stdout.reconfigure(encoding='utf-8')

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
TARGET_GAP = 21        # Ждем 21 тираж
ODDS = 6.49            # Кэф на выпадение числа
BET_PERCENT = 0.01     # 1% от банка на каждую ставку (или можно фикс 100 руб)

state = {
    "bank": START_BANK,
    "bank_spent": 0.0, 
    "bank_won": 0.0,
    "success_predictions": 0, 
    "fail_predictions": 0,
    "active_bets": [] # Список чисел, на которые мы поставили в прошлом тираже
}

# --- GITHUB ---
def load_bot_stats():
    global state
    if not GITHUB_TOKEN: return
    try:
        r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_STATS_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, timeout=10)
        if r.status_code == 200:
            data = json.loads(base64.b64decode(r.json()['content']).decode('utf-8'))
            if isinstance(data, dict): state.update(data)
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

# --- CSV ---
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

# ============================================================
# АНАЛИЗ ХОЛОДНЫХ ЧИСЕЛ
# ============================================================
def get_cold_numbers(draws):
    """Возвращает список чисел, которые не выпадали ровно TARGET_GAP тиражей"""
    gaps = {num: 0 for num in range(1, 27)}
    
    # Считаем текущую засуху для каждого числа
    for _, nums in reversed(draws):
        for num in range(1, 27):
            if num in nums:
                continue # Если выпало, засуха для этого числа прерывается
            gaps[num] += 1
            
    # Находим те, что достигли окна 21
    cold_numbers = [num for num, gap in gaps.items() if gap == TARGET_GAP]
    return cold_numbers, gaps

# --- ОТПРАВКА ---
def send_to_lolka(text):
    if not WEBHOOK_BETS: return
    for i in range(0, len(text), 1800):
        try: requests.post(WEBHOOK_BETS, json={"content": text[i:i + 1800], "username": "Cold Numbers AI"}, timeout=10)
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

# --- ПАРСИНГ ---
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

def sync_csv_from_github():
    if not GITHUB_TOKEN: return
    try:
        print("📥 Синхронизация базы данных...", flush=True)
        r = requests.get(f"https://api.github.com/repos/{GITHUB_REPO}/contents/{GITHUB_DATA_FILE}", headers={"Authorization": f"token {GITHUB_TOKEN}"}, timeout=15)
        if r.status_code == 200:
            content = base64.b64decode(r.json()['content']).decode('utf-8')
            with open(CSV_FILE, 'w', encoding='utf-8') as f: f.write(content)
            print(f"✅ База обновлена.", flush=True)
    except Exception as e: print(f"⚠️ Ошибка синхронизации: {e}", flush=True)

# --- ОСНОВНОЙ ЦИКЛ ---
def main_loop():
    global last_processed_draw
    sync_csv_from_github()
    load_bot_stats()
    
    draws = load_draws()
    if draws:
        last_processed_draw = max(d[0] for d in draws)
        # При старте проверяем, есть ли уже числа с окном 21
        initial_cold, _ = get_cold_numbers(draws)
        state["active_bets"] = initial_cold
        save_bot_stats()
        print(f"📌 Старт. Последний тираж: {last_processed_draw}. Активные ставки: {initial_cold}", flush=True)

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

                        # 1. ОБРАБОТКА СТАВОК
                        total_bet, total_payout = 0.0, 0.0
                        results_lines = []
                        win_count, lose_count = 0, 0
                        active_bets = state.get("active_bets", [])
                        current_bank_val = state.get("bank", START_BANK)

                        if active_bets:
                            for num in active_bets:
                                bet_amount = 100.0 # Ставим фиксированные 100 руб (или current_bank_val * BET_PERCENT)
                                total_bet += bet_amount
                                
                                if num in nums:
                                    # ПОБЕДА (число выпало)
                                    payout = bet_amount * ODDS
                                    total_payout += payout
                                    win_count += 1
                                    results_lines.append(f"💵 Число {num}: ✅ ВЫПАЛО (+{payout - bet_amount:.2f} ₽)")
                                else:
                                    # ПРОИГРЫШ (число не выпало)
                                    lose_count += 1
                                    results_lines.append(f"💵 Число {num}: ❌ НЕ ВЫПАЛО (-{bet_amount:.2f} ₽)")

                            state["bank"] = current_bank_val - total_bet + total_payout
                            state["bank_spent"] += total_bet
                            state["bank_won"] += total_payout
                            state["success_predictions"] += win_count
                            state["fail_predictions"] += lose_count
                        else:
                            results_lines.append("-# В прошлом тираже холодных чисел (21) не было.")

                        # 2. АНАЛИЗ НА СЛЕДУЮЩИЙ ТИРАЖ
                        current_history = load_draws()
                        new_cold_numbers, all_gaps = get_cold_numbers(current_history)
                        state["active_bets"] = new_cold_numbers
                        save_bot_stats()

                        # 3. ФОРМИРОВАНИЕ СООБЩЕНИЯ
                        profit_total = state["bank"] - START_BANK
                        margin = (profit_total / state.get("bank_spent", 1) * 100) if state.get("bank_spent", 0) > 0 else 0
                        short_dt_str = re.sub(r'\.20(\d{2})', r'.\1', dt_str)

                        msg = f"🧊 **Cold Numbers (Окно 21) | #{draw_num}** | 📅 {short_dt_str}\n"
                        msg += f"⚔️ Выпали: **{', '.join(map(str, nums))}**\n\n"
                        
                        msg += f"📋 **РЕЗУЛЬТАТ ПРОШЛЫХ СТАВОК**\n"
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

                        msg += f"🎯 **Холодные числа на след. тираж (Окно 21):**\n"
                        if new_cold_numbers:
                            for num in new_cold_numbers:
                                msg += f"-# ⚠️ Ставим на число **{num}** (кэф: 6.49)\n"
                        else:
                            msg += "-# Нет чисел, достигших окна 21. Ждем.\n"
                        
                        msg += "\n🔴━━━━━━━━━━🔴"

                        send_to_lolka(msg)
                        send_to_telegram(msg)
                        
                        print(f"✅ Тираж №{draw_num} обработан. Банк: {state['bank']:.2f}")
                        last_processed_draw = draw_num
                        time.sleep(2)
        except Exception as e:
            print(f"❌ Ошибка: {e}", flush=True)
        time.sleep(300)

if __name__ == '__main__':
    threading.Thread(target=ThreadingHTTPServer(('0.0.0.0', int(os.environ.get("PORT", 10000))), DummyHandler).serve_forever, daemon=True).start()
    main_loop()