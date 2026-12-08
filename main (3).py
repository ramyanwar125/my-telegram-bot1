# ========== حل مشكلة DNS في Bot-Hosting.net ==========
import os
import sys
import subprocess
import socket
import struct

# إصلاح DNS بدون صلاحيات Root — عبر monkey-patch على socket.getaddrinfo
_DNS_SERVERS = ['8.8.8.8', '1.1.1.1', '9.9.9.9']
_original_getaddrinfo = socket.getaddrinfo


def _query_dns_udp(hostname: str, dns_server: str, timeout: float = 3.0):
    """إرسال استعلام DNS مباشر عبر UDP للحصول على IP."""
    try:
        # بناء حزمة DNS Query بسيطة (A record)
        import random
        query_id = random.randint(1, 0xFFFF)
        header = struct.pack('!HHHHHH', query_id, 0x0100, 1, 0, 0, 0)
        qname = b''
        for label in hostname.encode().split(b'.'):
            qname += bytes([len(label)]) + label
        qname += b'\x00'
        question = qname + struct.pack('!HH', 1, 1)  # Type A, Class IN
        packet = header + question

        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.settimeout(timeout)
            sock.sendto(packet, (dns_server, 53))
            data, _ = sock.recvfrom(512)
        finally:
            sock.close()
        if len(data) < 12 or struct.unpack('!H', data[0:2])[0] != query_id:
            return None

        # تحليل الرد: تخطي Header (12) + السؤال
        offset = 12 + len(qname) + 4
        ancount = struct.unpack('!H', data[6:8])[0]
        for _ in range(ancount):
            # تخطي اسم الـ record (pointer أو label)
            if offset >= len(data):
                break
            if data[offset] & 0xC0 == 0xC0:
                offset += 2
            else:
                while offset < len(data) and data[offset] != 0:
                    offset += data[offset] + 1
                offset += 1
            if offset + 10 > len(data):
                break
            rtype, _, _, rdlen = struct.unpack('!HHIH', data[offset:offset + 10])
            offset += 10
            if rtype == 1 and rdlen == 4:  # A record
                ip = '.'.join(str(b) for b in data[offset:offset + 4])
                return ip
            offset += rdlen
    except Exception:
        pass
    return None


def _patched_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    """محاولة الـ DNS الأصلي أولاً، ثم الرجوع لـ Google/Cloudflare DNS."""
    try:
        return _original_getaddrinfo(host, port, family, type, proto, flags)
    except socket.gaierror:
        if isinstance(host, str):
            for dns_srv in _DNS_SERVERS:
                ip = _query_dns_udp(host, dns_srv)
                if ip:
                    try:
                        return _original_getaddrinfo(ip, port, family, type, proto, flags)
                    except Exception:
                        continue
        raise


socket.getaddrinfo = _patched_getaddrinfo
socket.setdefaulttimeout(60)  # backstop: no socket may block forever
print("✅ تم تفعيل إصلاح DNS (Python socket patch — بدون صلاحيات Root)")

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

session = requests.Session()
session.trust_env = False
retry = Retry(
    total=4,
    connect=4,
    read=0,
    backoff_factor=0.5,
    status_forcelist=[500, 502, 503, 504],
    allowed_methods=None,
    raise_on_status=False,
)
adapter = HTTPAdapter(max_retries=retry, pool_connections=32, pool_maxsize=32)
session.mount('https://', adapter)
session.mount('http://', adapter)

_orig_session_request = session.request
def _request_with_timeout(method, url, **kw):
    # long-poll needs up to ~65s; anything without a timeout gets one
    if kw.get('timeout') is None:
        kw['timeout'] = (15, 70)
    return _orig_session_request(method, url, **kw)
session.request = _request_with_timeout

import telebot
from telebot import apihelper
apihelper.session = session
apihelper.CONNECT_TIMEOUT = 15
apihelper.READ_TIMEOUT = 40

# --- Polling watchdog: record every successful getUpdates ---
import time as _wtime
_last_poll_ok = [_wtime.time()]
_orig_get_updates = apihelper.get_updates
def _tracked_get_updates(*a, **kw):
    r = _orig_get_updates(*a, **kw)
    _last_poll_ok[0] = _wtime.time()
    return r
apihelper.get_updates = _tracked_get_updates

# ========== باقي الـ imports الأصلية ==========
import zipfile
import tempfile
import shutil
from telebot import types
import time
from datetime import datetime, timedelta
import psutil
import ast
import importlib.util
import sqlite3
import json
import logging
import signal
import threading
import re
import atexit
from collections import deque
import hashlib

# Flask Keep Alive
from flask import Flask
from threading import Thread

# ========== ثم باقي كود البوت الأصلي بعد هذا ==========

app = Flask('')

@app.route('/')
def home():
    return "I'am HOSTING BOT"

def run_flask():
    port = int(os.environ.get("PORT", 8080))
    app.run(host='0.0.0.0', port=port)

def keep_alive():
    t = Thread(target=run_flask)
    t.daemon = True
    t.start()
    print("Flask Keep-Alive server started.")
# --- End Flask Keep Alive ---

# --- Configuration ---
TOKEN = '8502437852:AAEkVkXwR59kgD4y9cDHYbXQLo-SeWm_o4U'
OWNER_ID = 7349033289
ADMIN_ID = 7349033289
YOUR_USERNAME = 'TOP_1UP'
UPDATE_CHANNEL = 'https://t.me/Rammadan_cards'

# Folder setup - using absolute paths
BASE_DIR = os.path.abspath(os.path.dirname(__file__))
UPLOAD_BOTS_DIR = os.path.join(BASE_DIR, 'upload_bots')
IROTECH_DIR = os.path.join(BASE_DIR, 'inf')
DATABASE_PATH = os.path.join(IROTECH_DIR, 'bot_data.db')

# File upload limits
FREE_USER_LIMIT = 3
SUBSCRIBED_USER_LIMIT = 15
ADMIN_LIMIT = 999
OWNER_LIMIT = float('inf')

# Create necessary directories
os.makedirs(UPLOAD_BOTS_DIR, exist_ok=True)
os.makedirs(IROTECH_DIR, exist_ok=True)

# Initialize bot
bot = telebot.TeleBot(TOKEN, threaded=True, num_threads=32)

# --- Data structures ---
bot_scripts = {}
user_subscriptions = {}
user_files = {}
custom_file_limits = {}   # user_id -> int (>=0) أو -1 = غير محدود (يتجاوز الحد الافتراضي)
active_users = set()
admin_ids = {OWNER_ID}
blacklisted_users = set()
bot_locked = False

# --- Markdown escape helper ---
def escape_md(text):
    """Escape Telegram Markdown V1 special characters to avoid parse errors."""
    if text is None:
        return ''
    text = str(text)
    for char in ['_', '*', '`', '[']:
        text = text.replace(char, f'\\{char}')
    return text

# --- Callback registry (solves BUTTON_DATA_INVALID for long filenames) ---
# Telegram limits callback_data to 64 bytes.
# We map short integer keys -> (user_id, file_name) so data stays tiny.
_cb_registry: dict = {}
_cb_counter: int = 0
_cb_lock_reg = threading.Lock()

def _get_cb_key(user_id: int, file_name: str) -> int:
    """Return existing or new registry key for (user_id, file_name)."""
    global _cb_counter
    with _cb_lock_reg:
        for k, v in _cb_registry.items():
            if v == (user_id, file_name):
                return k
        _cb_counter += 1
        _cb_registry[_cb_counter] = (user_id, file_name)
        return _cb_counter

def _resolve_cb_key(key_str: str):
    """Return (user_id, file_name) for the given key string, or None."""
    try:
        return _cb_registry.get(int(key_str))
    except (ValueError, TypeError):
        return None

# =====================================================
# === 🛡️ نظام الحماية الشامل (Security System) ===
# =====================================================

# --- 1. Anti-Spam Rate Limiter ---
RATE_LIMIT_MAX = 5        # أقصى عدد رسائل مسموح
RATE_LIMIT_WINDOW = 10    # خلال X ثانية
RATE_WARN_MAX = 3         # عدد تحذيرات قبل الحظر التلقائي
_rate_data: dict = {}     # user_id -> deque of timestamps
_rate_violations: dict = {}  # user_id -> count of violations
_rate_violation_time: dict = {}  # user_id -> time of last violation
RATE_VIOLATION_DECAY = 600  # ثواني: بعدها يُصفَّر عدد المخالفات
_rate_lock_sec = threading.Lock()

def check_rate_limit(user_id: int) -> bool:
    """True = مسموح، False = تم تجاوز الحد."""
    if user_id in admin_ids or user_id == OWNER_ID:
        return True
    now = time.time()
    with _rate_lock_sec:
        if user_id not in _rate_data:
            _rate_data[user_id] = deque()
        q = _rate_data[user_id]
        while q and now - q[0] > RATE_LIMIT_WINDOW:
            q.popleft()
        if len(q) >= RATE_LIMIT_MAX:
            if now - _rate_violation_time.get(user_id, 0) > RATE_VIOLATION_DECAY:
                _rate_violations[user_id] = 0
            _rate_violations[user_id] = _rate_violations.get(user_id, 0) + 1
            _rate_violation_time[user_id] = now
            return False
        q.append(now)
        return True

def get_rate_violations(user_id: int) -> int:
    return _rate_violations.get(user_id, 0)

def reset_rate_violations(user_id: int):
    _rate_violations.pop(user_id, None)
    _rate_violation_time.pop(user_id, None)
    _rate_data.pop(user_id, None)

# --- 2. Blacklist System ---
def blacklist_user_db(user_id: int, reason: str, banned_by: int):
    blacklisted_users.add(user_id)
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        try:
            conn.execute(
                'INSERT OR REPLACE INTO blacklisted_users (user_id, reason, banned_by, banned_at) VALUES (?,?,?,?)',
                (user_id, reason, banned_by, datetime.now().isoformat())
            )
            conn.commit()
            logger.warning(f"User {user_id} blacklisted by {banned_by}: {reason}")
        except Exception as e:
            logger.error(f"❌ Error blacklisting {user_id}: {e}")
        finally:
            conn.close()

def unblacklist_user_db(user_id: int):
    blacklisted_users.discard(user_id)
    reset_rate_violations(user_id)
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        try:
            conn.execute('DELETE FROM blacklisted_users WHERE user_id = ?', (user_id,))
            conn.commit()
            logger.info(f"User {user_id} removed from blacklist.")
        except Exception as e:
            logger.error(f"❌ Error unblacklisting {user_id}: {e}")
        finally:
            conn.close()

# --- 3. Security Gate (يُستدعى في كل handler) ---
def security_gate(message_or_call) -> bool:
    """
    يتحقق من الحظر والـ rate limit.
    يعيد True إذا كان المستخدم مسموحاً له، False لرفضه.
    """
    is_call = isinstance(message_or_call, telebot.types.CallbackQuery)
    user = message_or_call.from_user
    user_id = user.id
    chat_id = message_or_call.message.chat.id if is_call else message_or_call.chat.id

    # فحص الحظر
    if user_id in blacklisted_users and user_id not in admin_ids and user_id != OWNER_ID:
        if is_call:
            try:
                bot.answer_callback_query(message_or_call.id, "🚫 أنت محظور من استخدام هذا البوت.", show_alert=True)
            except Exception:
                pass
        else:
            try:
                bot.send_message(chat_id, "🚫 أنت محظور من استخدام هذا البوت.")
            except Exception:
                pass
        logger.warning(f"Blocked blacklisted user {user_id}")
        return False

    # فحص الـ Rate Limit
    if not check_rate_limit(user_id):
        violations = get_rate_violations(user_id)
        if violations >= RATE_WARN_MAX:
            # حظر تلقائي بعد تجاوز التحذيرات
            blacklist_user_db(user_id, "Auto-banned: spam rate exceeded", OWNER_ID)
            try:
                bot.send_message(chat_id, "🚫 تم حظرك تلقائياً بسبب الإرسال المتكرر.")
                bot.send_message(OWNER_ID,
                    f"⚠️ تم حظر المستخدم `{user_id}` تلقائياً بسبب السبام.",
                    parse_mode='Markdown')
            except Exception:
                pass
            logger.warning(f"Auto-banned spammer {user_id} after {violations} violations.")
            return False
        else:
            warn_remaining = RATE_WARN_MAX - violations
            try:
                if is_call:
                    bot.answer_callback_query(
                        message_or_call.id,
                        f"⚠️ أنت ترسل بسرعة كبيرة. تحذير {violations}/{RATE_WARN_MAX}.",
                        show_alert=True
                    )
                else:
                    bot.send_message(chat_id,
                        f"⚠️ أنت ترسل بسرعة كبيرة!\n"
                        f"تحذير {violations}/{RATE_WARN_MAX}. "
                        f"{'سيتم حظرك في الرسالة القادمة!' if warn_remaining <= 1 else f'متبقي {warn_remaining} تحذيرات.'}"
                    )
            except Exception:
                pass
            return False

    return True

# --- 4. Dangerous File Scanner ---
DANGEROUS_PYTHON_PATTERNS = [
    (r':()\{.*?:\|:.*?\}.*?;.*?:', 'fork bomb detected'),
    (r'os\s*\.\s*system\s*\(\s*["\'].*?(?:rm\s+-rf|format\s+[cC]:|\bdd\b|mkfs)', 'dangerous os.system command'),
    (r'shutil\s*\.\s*rmtree\s*\(\s*["\']/', 'deleting root directory'),
    (r'subprocess.*?(?:rm\s+-rf\s+/|format\s+[cC]:)', 'dangerous subprocess command'),
    (r'open\s*\(\s*["\'](?:/etc/passwd|/etc/shadow|/proc/)', 'accessing sensitive system files'),
    (r'(?:xmrig|stratum\+tcp|cryptonight|monero)', 'crypto miner detected'),
    (r'exec\s*\(\s*(?:compile|base64|__import__)', 'obfuscated code execution'),
    (r'eval\s*\(\s*(?:base64|__import__|compile)', 'obfuscated eval detected'),
    (r'__import__\s*\(\s*["\']os["\']\s*\)\s*\.\s*system', 'obfuscated os.system'),
    (r'while\s+True\s*:\s*.{0,200}?fork', 'potential fork bomb loop'),
]

DANGEROUS_JS_PATTERNS = [
    (r'require\s*\(\s*["\']child_process["\']\s*\).*?(?:exec|spawn|execSync).*?(?:rm\s+-rf|format\s+[cC]:)', 'dangerous child_process command'),
    (r'fs\s*\.\s*rm(?:Sync|dir)?\s*\(\s*["\']/', 'deleting root directory'),
    (r'(?:xmrig|stratum\+tcp|cryptonight|monero)', 'crypto miner detected'),
    (r'eval\s*\(\s*(?:Buffer|atob|btoa)', 'obfuscated eval detected'),
    (r'process\s*\.\s*exit\s*\(\s*\)', 'forced process exit'),
    (r'while\s*\(\s*true\s*\)\s*\{[^}]*fork', 'potential fork bomb'),
]

SAFE_EXTENSIONS_WHITELIST = {'.py', '.js', '.txt', '.json', '.yaml', '.yml', '.env', '.cfg', '.ini', '.md', '.log'}

def scan_file_for_threats(file_path: str, file_type: str) -> tuple:
    """
    يفحص الملف بحثاً عن أنماط خطرة.
    يعيد (is_safe: bool, threat_description: str)
    """
    try:
        with open(file_path, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()

        patterns = DANGEROUS_PYTHON_PATTERNS if file_type == 'py' else DANGEROUS_JS_PATTERNS
        for pattern, description in patterns:
            if re.search(pattern, content, re.IGNORECASE | re.MULTILINE):
                logger.warning(f"⚠️ Threat detected in '{file_path}': {description}")
                return False, description

        # فحص إضافي: حجم غير طبيعي لسكريبت (أكثر من 500 سطر قد يكون مشبوهاً)
        lines = content.count('\n')
        if lines > 2000:
            logger.warning(f"⚠️ Suspiciously large script '{file_path}': {lines} lines")
            return False, f"script too large ({lines} lines, max 2000)"

        return True, ""
    except Exception as e:
        logger.error(f"Error scanning file {file_path}: {e}", exc_info=True)
        return True, ""  # في حالة الخطأ نسمح بالملف

# =====================================================
# === نهاية نظام الحماية ===
# =====================================================

# --- Logging Setup ---
logging.basicConfig(level=logging.INFO,
                    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# --- Command Button Layouts (ReplyKeyboardMarkup) ---
COMMAND_BUTTONS_LAYOUT_USER_SPEC = [
    ["📢 Updates Channel"],
    ["📤 Upload File", "📂 Check Files"],
    ["⚡ Bot Speed", "📊 Statistics"],
    ["📞 Contact Owner"]
]
ADMIN_COMMAND_BUTTONS_LAYOUT_USER_SPEC = [
    ["📢 Updates Channel"],
    ["📤 Upload File", "📂 Check Files"],
    ["⚡ Bot Speed", "📊 Statistics"],
    ["💳 Subscriptions", "📢 Broadcast"],
    ["🔒 Lock Bot"],  # تم إزالة Running All Code
    ["👑 Admin Panel", "📞 Contact Owner"]
]

# --- Database Setup ---
def init_db():
    """Initialize the database with required tables"""
    logger.info(f"Initializing database at: {DATABASE_PATH}")
    try:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        c.execute('''CREATE TABLE IF NOT EXISTS subscriptions
                     (user_id INTEGER PRIMARY KEY, expiry TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS user_files
                     (user_id INTEGER, file_name TEXT, file_type TEXT,
                      PRIMARY KEY (user_id, file_name))''')
        c.execute('''CREATE TABLE IF NOT EXISTS user_limits
                     (user_id INTEGER PRIMARY KEY, file_limit INTEGER)''')
        c.execute('''CREATE TABLE IF NOT EXISTS active_users
                     (user_id INTEGER PRIMARY KEY)''')
        c.execute('''CREATE TABLE IF NOT EXISTS admins
                     (user_id INTEGER PRIMARY KEY)''')
        c.execute('''CREATE TABLE IF NOT EXISTS autostart_scripts
                     (user_id INTEGER, file_name TEXT,
                      PRIMARY KEY (user_id, file_name))''')
        c.execute('''CREATE TABLE IF NOT EXISTS blacklisted_users
                     (user_id INTEGER PRIMARY KEY, reason TEXT, banned_by INTEGER, banned_at TEXT)''')
        c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (OWNER_ID,))
        if ADMIN_ID != OWNER_ID:
            c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (ADMIN_ID,))
        conn.commit()
        conn.close()
        logger.info("Database initialized successfully.")
    except Exception as e:
        logger.error(f"❌ Database initialization error: {e}", exc_info=True)

def load_data():
    """Load data from database into memory"""
    logger.info("Loading data from database...")
    try:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()

        c.execute('SELECT user_id, expiry FROM subscriptions')
        for user_id, expiry in c.fetchall():
            try:
                user_subscriptions[user_id] = {'expiry': datetime.fromisoformat(expiry)}
            except ValueError:
                logger.warning(f"⚠️ Invalid expiry date format for user {user_id}: {expiry}. Skipping.")

        c.execute('SELECT user_id, file_name, file_type FROM user_files')
        for user_id, file_name, file_type in c.fetchall():
            if user_id not in user_files:
                user_files[user_id] = []
            user_files[user_id].append((file_name, file_type))

        c.execute('SELECT user_id, file_limit FROM user_limits')
        for user_id, fl in c.fetchall():
            custom_file_limits[user_id] = fl

        c.execute('SELECT user_id FROM active_users')
        active_users.update(user_id for (user_id,) in c.fetchall())

        c.execute('SELECT user_id FROM admins')
        admin_ids.update(user_id for (user_id,) in c.fetchall())

        c.execute('SELECT user_id FROM blacklisted_users')
        blacklisted_users.update(user_id for (user_id,) in c.fetchall())

        conn.close()
        logger.info(f"Data loaded: {len(active_users)} users, {len(user_subscriptions)} subscriptions, {len(admin_ids)} admins, {len(blacklisted_users)} blacklisted.")
    except Exception as e:
        logger.error(f"❌ Error loading data: {e}", exc_info=True)

# Initialize DB and Load Data at startup
init_db()
load_data()
# --- End Database Setup ---

# --- Helper Functions ---
def get_user_folder(user_id):
    """Get or create user's folder for storing files"""
    user_folder = os.path.join(UPLOAD_BOTS_DIR, str(user_id))
    os.makedirs(user_folder, exist_ok=True)
    return user_folder

def get_user_file_limit(user_id):
    """Get the file upload limit for a user"""
    if user_id == OWNER_ID: return OWNER_LIMIT
    if user_id in custom_file_limits:
        v = custom_file_limits[user_id]
        return float('inf') if v < 0 else v
    if user_id in admin_ids: return ADMIN_LIMIT
    if user_id in user_subscriptions and user_subscriptions[user_id]['expiry'] > datetime.now():
        return SUBSCRIBED_USER_LIMIT
    return FREE_USER_LIMIT

def get_user_file_count(user_id):
    """Get the number of files uploaded by a user"""
    return len(user_files.get(user_id, []))

# --- Crash reports & log rotation ---
def _rotate_log(log_path):
    """Keep the previous run's log as <name>.prev.log instead of overwriting it."""
    try:
        if os.path.exists(log_path) and os.path.getsize(log_path) > 0:
            os.replace(log_path, os.path.splitext(log_path)[0] + '.prev.log')
    except OSError as e:
        logger.warning(f"Could not rotate log {log_path}: {e}")

def _save_crash_report(script_key, script_info):
    """When a hosted script dies on its own: save exit code, uptime and last log lines to <name>.crash.log."""
    try:
        if script_info.get('manual_stop'):
            return
        proc = script_info.get('process')
        code = proc.poll() if proc else None
        log_f = script_info.get('log_file')
        log_path = getattr(log_f, 'name', None)
        if not log_path:
            return
        tail = ''
        if os.path.exists(log_path):
            size = os.path.getsize(log_path)
            with open(log_path, 'rb') as f:
                f.seek(max(0, size - 3000))
                tail = f.read().decode('utf-8', errors='ignore')
        start = script_info.get('start_time')
        uptime = str(datetime.now() - start).split('.')[0] if start else 'N/A'
        entry = f"===== {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} | exit code: {code} | uptime: {uptime} =====\n{tail}\n\n"
        crash_path = os.path.splitext(log_path)[0] + '.crash.log'
        old = ''
        if os.path.exists(crash_path):
            with open(crash_path, 'r', encoding='utf-8', errors='ignore') as f:
                old = f.read()
        with open(crash_path, 'w', encoding='utf-8') as f:
            f.write((old + entry)[-20000:])
        logger.warning(f"Crash report saved for {script_key} (exit code {code}, uptime {uptime}) -> {crash_path}")
    except Exception as e:
        logger.error(f"Failed to save crash report for {script_key}: {e}")

def is_bot_running(script_owner_id, file_name):
    """Check if a bot script is currently running for a specific user"""
    script_key = f"{script_owner_id}_{file_name}"
    script_info = bot_scripts.get(script_key)
    if script_info and script_info.get('process'):
        try:
            proc = psutil.Process(script_info['process'].pid)
            is_running = proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
            if not is_running:
                logger.warning(f"Process {script_info['process'].pid} for {script_key} found in memory but not running/zombie. Cleaning up.")
                _save_crash_report(script_key, script_info)
                if 'log_file' in script_info and hasattr(script_info['log_file'], 'close') and not script_info['log_file'].closed:
                    try:
                        script_info['log_file'].close()
                    except Exception as log_e:
                        logger.error(f"Error closing log file during zombie cleanup {script_key}: {log_e}")
                if script_key in bot_scripts:
                    del bot_scripts[script_key]
            return is_running
        except psutil.NoSuchProcess:
            logger.warning(f"Process for {script_key} not found (NoSuchProcess). Cleaning up.")
            _save_crash_report(script_key, script_info)
            if 'log_file' in script_info and hasattr(script_info['log_file'], 'close') and not script_info['log_file'].closed:
                try:
                    script_info['log_file'].close()
                except Exception as log_e:
                    logger.error(f"Error closing log file during cleanup of non-existent process {script_key}: {log_e}")
            if script_key in bot_scripts:
                del bot_scripts[script_key]
            return False
        except Exception as e:
            logger.error(f"Error checking process status for {script_key}: {e}", exc_info=True)
            return False
    return False


def kill_process_tree(process_info):
    """Kill a process and all its children, ensuring log file is closed."""
    pid = None
    log_file_closed = False
    script_key = process_info.get('script_key', 'N/A')
    process_info['manual_stop'] = True

    try:
        if 'log_file' in process_info and hasattr(process_info['log_file'], 'close') and not process_info['log_file'].closed:
            try:
                process_info['log_file'].close()
                log_file_closed = True
                logger.info(f"Closed log file for {script_key} (PID: {getattr(process_info.get('process'), 'pid', 'N/A')})")
            except Exception as log_e:
                logger.error(f"Error closing log file during kill for {script_key}: {log_e}")

        process = process_info.get('process')
        if process and hasattr(process, 'pid'):
            pid = process.pid
            if pid:
                try:
                    parent = psutil.Process(pid)
                    children = parent.children(recursive=True)
                    logger.info(f"Attempting to kill process tree for {script_key} (PID: {pid}, Children: {[c.pid for c in children]})")

                    for child in children:
                        try:
                            child.terminate()
                            logger.info(f"Terminated child process {child.pid} for {script_key}")
                        except psutil.NoSuchProcess:
                            logger.warning(f"Child process {child.pid} for {script_key} already gone.")
                        except Exception as e:
                            logger.error(f"Error terminating child {child.pid} for {script_key}: {e}. Trying kill...")
                            try:
                                child.kill()
                                logger.info(f"Killed child process {child.pid} for {script_key}")
                            except Exception as e2:
                                logger.error(f"Failed to kill child {child.pid} for {script_key}: {e2}")

                    gone, alive = psutil.wait_procs(children, timeout=1)
                    for p in alive:
                        logger.warning(f"Child process {p.pid} for {script_key} still alive. Killing.")
                        try:
                            p.kill()
                        except Exception as e:
                            logger.error(f"Failed to kill child {p.pid} for {script_key} after wait: {e}")

                    try:
                        parent.terminate()
                        logger.info(f"Terminated parent process {pid} for {script_key}")
                        try:
                            parent.wait(timeout=1)
                        except psutil.TimeoutExpired:
                            logger.warning(f"Parent process {pid} for {script_key} did not terminate. Killing.")
                            parent.kill()
                            logger.info(f"Killed parent process {pid} for {script_key}")
                    except psutil.NoSuchProcess:
                        logger.warning(f"Parent process {pid} for {script_key} already gone.")
                    except Exception as e:
                        logger.error(f"Error terminating parent {pid} for {script_key}: {e}. Trying kill...")
                        try:
                            parent.kill()
                            logger.info(f"Killed parent process {pid} for {script_key}")
                        except Exception as e2:
                            logger.error(f"Failed to kill parent {pid} for {script_key}: {e2}")

                except psutil.NoSuchProcess:
                    logger.warning(f"Process {pid or 'N/A'} for {script_key} not found during kill. Already terminated?")
            else:
                logger.error(f"Process PID is None for {script_key}.")
        elif log_file_closed:
            logger.warning(f"Process object missing for {script_key}, but log file closed.")
        else:
            logger.error(f"Process object missing for {script_key}, and no log file. Cannot kill.")
    except Exception as e:
        logger.error(f"❌ Unexpected error killing process tree for PID {pid or 'N/A'} ({script_key}): {e}", exc_info=True)

# --- Automatic Package Installation & Script Running ---

TELEGRAM_MODULES = {
    'telebot': 'pyTelegramBotAPI',
    'telegram': 'python-telegram-bot',
    'python_telegram_bot': 'python-telegram-bot',
    'aiogram': 'aiogram',
    'pyrogram': 'pyrogram',
    'telethon': 'telethon',
    'telethon.sync': 'telethon',
    'from telethon.sync import telegramclient': 'telethon',
    'telepot': 'telepot',
    'pytg': 'pytg',
    'tgcrypto': 'tgcrypto',
    'telegram_upload': 'telegram-upload',
    'telegram_send': 'telegram-send',
    'telegram_text': 'telegram-text',
    'mtproto': 'telegram-mtproto',
    'tl': 'telethon',
    'telegram_utils': 'telegram-utils',
    'telegram_logger': 'telegram-logger',
    'telegram_handlers': 'python-telegram-handlers',
    'telegram_redis': 'telegram-redis',
    'telegram_sqlalchemy': 'telegram-sqlalchemy',
    'telegram_payment': 'telegram-payment',
    'telegram_shop': 'telegram-shop-sdk',
    'pytest_telegram': 'pytest-telegram',
    'telegram_debug': 'telegram-debug',
    'telegram_scraper': 'telegram-scraper',
    'telegram_analytics': 'telegram-analytics',
    'telegram_nlp': 'telegram-nlp-toogit',
    'telegram_ai': 'telegram-ai',
    'telegram_api': 'telegram-api-client',
    'telegram_web': 'telegram-web-integration',
    'telegram_games': 'telegram-games',
    'telegram_quiz': 'telegram-quiz-bot',
    'telegram_ffmpeg': 'telegram-ffmpeg',
    'telegram_media': 'telegram-media-utils',
    'telegram_2fa': 'telegram-twofa',
    'telegram_crypto': 'telegram-crypto-bot',
    'telegram_i18n': 'telegram-i18n',
    'telegram_translate': 'telegram-translate',
    'bs4': 'beautifulsoup4',
    'requests': 'requests',
    'pillow': 'Pillow',
    'cv2': 'opencv-python',
    'yaml': 'PyYAML',
    'dotenv': 'python-dotenv',
    'dateutil': 'python-dateutil',
    'pandas': 'pandas',
    'numpy': 'numpy',
    'flask': 'Flask',
    'django': 'Django',
    'sqlalchemy': 'SQLAlchemy',
    'asyncio': None,
    'json': None,
    'datetime': None,
    'os': None,
    'sys': None,
    're': None,
    'time': None,
    'math': None,
    'random': None,
    'logging': None,
    'threading': None,
    'subprocess': None,
    'zipfile': None,
    'tempfile': None,
    'shutil': None,
    'sqlite3': None,
    'psutil': 'psutil',
    'atexit': None
}

def attempt_install_pip(module_name, message):
    package_name = TELEGRAM_MODULES.get(module_name.lower(), module_name)
    if package_name is None:
        logger.info(f"Module '{module_name}' is core. Skipping pip install.")
        return False
    try:
        bot.reply_to(message, f"🐍 Module `{module_name}` not found. Installing `{package_name}`...", parse_mode='Markdown')
        command = [sys.executable, '-m', 'pip', 'install', package_name]
        logger.info(f"Running install: {' '.join(command)}")
        result = subprocess.run(command, capture_output=True, text=True, check=False, encoding='utf-8', errors='ignore')
        if result.returncode == 0:
            logger.info(f"Installed {package_name}. Output:\n{result.stdout}")
            bot.reply_to(message, f"✅ Package `{package_name}` (for `{module_name}`) installed.", parse_mode='Markdown')
            return True
        else:
            error_msg = f"❌ Failed to install `{package_name}` for `{module_name}`.\nLog:\n```\n{result.stderr or result.stdout}\n```"
            logger.error(error_msg)
            if len(error_msg) > 4000:
                error_msg = error_msg[:4000] + "\n... (Log truncated)"
            bot.reply_to(message, error_msg, parse_mode='Markdown')
            return False
    except Exception as e:
        error_msg = f"❌ Error installing `{package_name}`: {str(e)}"
        logger.error(error_msg, exc_info=True)
        bot.reply_to(message, error_msg)
        return False

# --- Static dependency check (no script execution) ---
_PIP_NAME_OVERRIDES = {
    'pil': 'Pillow',
    'qrcode': 'qrcode[pil]',
    'apscheduler': 'APScheduler',
    'cv2': 'opencv-python-headless',
    'yaml': 'PyYAML',
    'bs4': 'beautifulsoup4',
    'dotenv': 'python-dotenv',
    'dateutil': 'python-dateutil',
    'sklearn': 'scikit-learn',
    'crypto': 'pycryptodome',
    'jwt': 'PyJWT',
    'serial': 'pyserial',
    'telebot': 'pyTelegramBotAPI',
    'telegram': 'python-telegram-bot',
    'flask_cors': 'Flask-Cors',
    'psycopg2': 'psycopg2-binary',
    'docx': 'python-docx',
    'magic': 'python-magic',
    'socks': 'PySocks',
    'mysql': 'mysql-connector-python',
    'dns': 'dnspython',
    'openssl': 'pyOpenSSL',
    'attr': 'attrs',
    'usb': 'pyusb',
    'pkg_resources': 'setuptools',
    'win32api': 'pywin32',
}

# مجلد مكتبات معزول: لا نثبّت أي شيء داخل بيئة بايثون الخاصة بالمضيف نفسه
PYLIBS_DIR = os.path.join(IROTECH_DIR, 'pylibs')
os.makedirs(PYLIBS_DIR, exist_ok=True)

_PYLIBS_STATE = os.path.join(IROTECH_DIR, 'pylibs_state.json')

def _load_pylibs_state():
    try:
        with open(_PYLIBS_STATE, 'r', encoding='utf-8') as f:
            return set(json.load(f))
    except Exception:
        return set()

def _save_pylibs_state(names):
    try:
        with open(_PYLIBS_STATE, 'w', encoding='utf-8') as f:
            json.dump(sorted(names), f)
    except Exception as e:
        logger.warning(f"Could not save pylibs state: {e}")

# موديولات ثُبّتت حزمها لكن لم تُستورد بعد التثبيت (اسم مختلف) — لا نعيد تثبيتها في كل تشغيل
_UNRESOLVED_MODS = _load_pylibs_state()

def _module_importable(mod):
    try:
        if importlib.util.find_spec(mod) is not None:
            return True
        import importlib.machinery as _im
        return _im.PathFinder.find_spec(mod, [PYLIBS_DIR]) is not None
    except Exception:
        return True  # cannot decide -> do not try to install
_PIP_LOCK = threading.Lock()  # تثبيت واحد في كل مرة لتجنب ضغط الذاكرة/الشبكة

def _child_env():
    """بيئة السكربتات المستضافة: تضيف مجلد المكتبات المعزول في آخر PYTHONPATH."""
    env = os.environ.copy()
    old = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = (old + os.pathsep + PYLIBS_DIR) if old else PYLIBS_DIR
    env['PYTHONUNBUFFERED'] = '1'
    return env

def _local_module_names(user_folder):
    """Names of modules/packages that sit next to the script (should not be pip-installed)."""
    names = set()
    try:
        for entry in os.listdir(user_folder):
            full = os.path.join(user_folder, entry)
            if os.path.isdir(full):
                names.add(entry)
            elif entry.endswith('.py'):
                names.add(entry[:-3])
    except OSError:
        pass
    return names

def find_missing_python_modules(script_path, user_folder):
    """Parse the script (without running it) and return top-level modules that are not importable."""
    with open(script_path, 'r', encoding='utf-8', errors='ignore') as f:
        tree = ast.parse(f.read(), filename=script_path)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name.split('.')[0])
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                found.add(node.module.split('.')[0])
    stdlib = getattr(sys, 'stdlib_module_names', set())
    local = _local_module_names(user_folder)
    missing = []
    for mod in sorted(found):
        if mod == '__future__' or mod in stdlib or mod in local:
            continue
        if mod.lower() in _UNRESOLVED_MODS or _module_importable(mod):
            continue
        missing.append(mod)
    return missing

def ensure_python_deps(script_path, user_folder, message):
    """Install only the packages that are really missing. Returns list of packages that failed."""
    try:
        missing = find_missing_python_modules(script_path, user_folder)
    except Exception as e:
        logger.warning(f"Dependency scan failed for {script_path}: {e}")
        return []
    if not missing:
        return []

    packages = {}  # pip package -> [module names]
    for mod in missing:
        pkg = _PIP_NAME_OVERRIDES.get(mod.lower(), TELEGRAM_MODULES.get(mod.lower(), mod))
        if pkg:
            packages.setdefault(pkg, []).append(mod)
    if not packages:
        return []

    logger.info(f"Missing modules for {script_path}: {missing} -> {list(packages)}")
    try:
        bot.reply_to(message, "🐍 Installing missing packages: " + ", ".join(packages) + " ...")
    except Exception:
        pass

    failed = []
    with _PIP_LOCK:
        for pkg, mods in packages.items():
            try:
                result = subprocess.run(
                    [sys.executable, '-m', 'pip', 'install', '--disable-pip-version-check', '-q',
                     '--no-cache-dir', '--no-input', '--prefer-binary',
                     '--timeout', '30', '--retries', '2',
                     '--target', PYLIBS_DIR, pkg],
                    capture_output=True, text=True, check=False, encoding='utf-8', errors='ignore',
                    timeout=300, stdin=subprocess.DEVNULL)
                if result.returncode != 0:
                    logger.error(f"Failed to install {pkg}: {(result.stderr or result.stdout)[-500:]}")
                    failed.append(pkg)
                    continue
                logger.info(f"Installed {pkg}")
                importlib.invalidate_caches()  # وإلا لا يرى Python الملفات الجديدة مباشرة
                for mod in mods:
                    if not _module_importable(mod):
                        _UNRESOLVED_MODS.add(mod.lower())
                        logger.warning(f"'{pkg}' installed but module '{mod}' is still not importable. "
                                       f"Add a mapping in _PIP_NAME_OVERRIDES.")
                _save_pylibs_state(_UNRESOLVED_MODS)
            except subprocess.TimeoutExpired:
                logger.error(f"Timeout (300s) installing {pkg}")
                failed.append(pkg)
            except Exception as e:
                logger.error(f"Error installing {pkg}: {e}")
                failed.append(pkg)

    try:
        ok = [p for p in packages if p not in failed]
        if ok:
            bot.reply_to(message, "✅ Installed: " + ", ".join(ok))
    except Exception:
        pass
    return failed

def attempt_install_npm(module_name, user_folder, message):
    try:
        bot.reply_to(message, f"🟠 Node package `{module_name}` not found. Installing locally...", parse_mode='Markdown')
        command = ['npm', 'install', module_name]
        logger.info(f"Running npm install: {' '.join(command)} in {user_folder}")
        result = subprocess.run(command, capture_output=True, text=True, check=False, cwd=user_folder, encoding='utf-8', errors='ignore')
        if result.returncode == 0:
            logger.info(f"Installed {module_name}. Output:\n{result.stdout}")
            bot.reply_to(message, f"✅ Node package `{module_name}` installed locally.", parse_mode='Markdown')
            return True
        else:
            error_msg = f"❌ Failed to install Node package `{module_name}`.\nLog:\n```\n{result.stderr or result.stdout}\n```"
            logger.error(error_msg)
            if len(error_msg) > 4000:
                error_msg = error_msg[:4000] + "\n... (Log truncated)"
            bot.reply_to(message, error_msg, parse_mode='Markdown')
            return False
    except FileNotFoundError:
        error_msg = "❌ Error: 'npm' not found. Ensure Node.js/npm are installed and in PATH."
        logger.error(error_msg)
        bot.reply_to(message, error_msg)
        return False
    except Exception as e:
        error_msg = f"❌ Error installing Node package `{module_name}`: {str(e)}"
        logger.error(error_msg, exc_info=True)
        bot.reply_to(message, error_msg)
        return False

def run_script(script_path, script_owner_id, user_folder, file_name, message_obj_for_reply, attempt=1):
    """Run Python script. script_owner_id is used for the script_key. message_obj_for_reply is for sending feedback."""
    max_attempts = 2
    if attempt > max_attempts:
        bot.reply_to(message_obj_for_reply, f"❌ Failed to run '{file_name}' after {max_attempts} attempts. Check logs.")
        return

    script_key = f"{script_owner_id}_{file_name}"
    logger.info(f"Attempt {attempt} to run Python script: {script_path} (Key: {script_key}) for user {script_owner_id}")

    try:
        if not os.path.exists(script_path):
            bot.reply_to(message_obj_for_reply, f"❌ Error: Script '{file_name}' not found at '{script_path}'!")
            logger.error(f"Script not found: {script_path} for user {script_owner_id}")
            if script_owner_id in user_files:
                user_files[script_owner_id] = [f for f in user_files.get(script_owner_id, []) if f[0] != file_name]
            remove_user_file_db(script_owner_id, file_name)
            return

        if attempt == 1:
            # فحص ثابت بدون تشغيل السكربت: الصياغة ثم تثبيت كل المكتبات الناقصة دفعة واحدة
            try:
                with open(script_path, 'r', encoding='utf-8', errors='ignore') as _src:
                    ast.parse(_src.read(), filename=file_name)
            except SyntaxError as se:
                bot.reply_to(message_obj_for_reply, f"❌ Syntax error in '{file_name}' (line {se.lineno}): {se.msg}\nFix the script.")
                return
            except Exception as e:
                logger.warning(f"Syntax pre-check skipped for {script_key}: {e}")
            failed_pkgs = ensure_python_deps(script_path, user_folder, message_obj_for_reply)
            if failed_pkgs:
                bot.reply_to(message_obj_for_reply, f"❌ Install failed for: {', '.join(failed_pkgs)}. Cannot run '{file_name}'.")
                return

        logger.info(f"Starting long-running Python process for {script_key}")
        log_file_path = os.path.join(user_folder, f"{os.path.splitext(file_name)[0]}.log")
        log_file = None
        process = None
        try:
            _rotate_log(log_file_path)
            log_file = open(log_file_path, 'w', encoding='utf-8', errors='ignore')
        except Exception as e:
            logger.error(f"Failed to open log file '{log_file_path}' for {script_key}: {e}", exc_info=True)
            bot.reply_to(message_obj_for_reply, f"❌ Failed to open log file '{log_file_path}': {e}")
            return
        try:
            startupinfo = None
            creationflags = 0
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
            process = subprocess.Popen(
                [sys.executable, script_path], cwd=user_folder, stdout=log_file, stderr=log_file,
                stdin=subprocess.PIPE, startupinfo=startupinfo, creationflags=creationflags,
                encoding='utf-8', errors='ignore', env=_child_env()
            )
            logger.info(f"Started Python process {process.pid} for {script_key}")
            bot_scripts[script_key] = {
                'process': process, 'log_file': log_file, 'file_name': file_name,
                'chat_id': message_obj_for_reply.chat.id,
                'script_owner_id': script_owner_id,
                'start_time': datetime.now(), 'user_folder': user_folder, 'type': 'py', 'script_key': script_key
            }
            _autostart_add(script_owner_id, file_name)
            bot.reply_to(message_obj_for_reply, f"✅ Python script '{file_name}' started! (PID: {process.pid}) (For User: {script_owner_id})")
        except FileNotFoundError:
            logger.error(f"Python interpreter {sys.executable} not found for long run {script_key}")
            bot.reply_to(message_obj_for_reply, f"❌ Error: Python interpreter '{sys.executable}' not found.")
            if log_file and not log_file.closed:
                log_file.close()
            if script_key in bot_scripts:
                del bot_scripts[script_key]
        except Exception as e:
            if log_file and not log_file.closed:
                log_file.close()
            error_msg = f"❌ Error starting Python script '{file_name}': {str(e)}"
            logger.error(error_msg, exc_info=True)
            bot.reply_to(message_obj_for_reply, error_msg)
            if process and process.poll() is None:
                logger.warning(f"Killing potentially started Python process {process.pid} for {script_key}")
                kill_process_tree({'process': process, 'log_file': log_file, 'script_key': script_key})
            if script_key in bot_scripts:
                del bot_scripts[script_key]
    except Exception as e:
        error_msg = f"❌ Unexpected error running Python script '{file_name}': {str(e)}"
        logger.error(error_msg, exc_info=True)
        bot.reply_to(message_obj_for_reply, error_msg)
        if script_key in bot_scripts:
            logger.warning(f"Cleaning up {script_key} due to error in run_script.")
            kill_process_tree(bot_scripts[script_key])
            del bot_scripts[script_key]

def run_js_script(script_path, script_owner_id, user_folder, file_name, message_obj_for_reply, attempt=1):
    """Run JS script. script_owner_id is used for the script_key. message_obj_for_reply is for sending feedback."""
    max_attempts = 2
    if attempt > max_attempts:
        bot.reply_to(message_obj_for_reply, f"❌ Failed to run '{file_name}' after {max_attempts} attempts. Check logs.")
        return

    script_key = f"{script_owner_id}_{file_name}"
    logger.info(f"Attempt {attempt} to run JS script: {script_path} (Key: {script_key}) for user {script_owner_id}")

    try:
        if not os.path.exists(script_path):
            bot.reply_to(message_obj_for_reply, f"❌ Error: Script '{file_name}' not found at '{script_path}'!")
            logger.error(f"JS Script not found: {script_path} for user {script_owner_id}")
            if script_owner_id in user_files:
                user_files[script_owner_id] = [f for f in user_files.get(script_owner_id, []) if f[0] != file_name]
            remove_user_file_db(script_owner_id, file_name)
            return

        if attempt == 1:
            check_command = ['node', script_path]
            logger.info(f"Running JS pre-check: {' '.join(check_command)}")
            check_proc = None
            try:
                check_proc = subprocess.Popen(check_command, cwd=user_folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', errors='ignore')
                stdout, stderr = check_proc.communicate(timeout=5)
                return_code = check_proc.returncode
                logger.info(f"JS Pre-check early. RC: {return_code}. Stderr: {stderr[:200]}...")
                if return_code != 0 and stderr:
                    match_js = re.search(r"Cannot find module '(.+?)'", stderr)
                    if match_js:
                        module_name = match_js.group(1).strip().strip("'\"")
                        if not module_name.startswith('.') and not module_name.startswith('/'):
                            logger.info(f"Detected missing Node module: {module_name}")
                            if attempt_install_npm(module_name, user_folder, message_obj_for_reply):
                                logger.info(f"NPM Install OK for {module_name}. Retrying run_js_script...")
                                bot.reply_to(message_obj_for_reply, f"🔄 NPM Install successful. Retrying '{file_name}'...")
                                time.sleep(2)
                                threading.Thread(target=run_js_script, args=(script_path, script_owner_id, user_folder, file_name, message_obj_for_reply, attempt + 1)).start()
                                return
                            else:
                                bot.reply_to(message_obj_for_reply, f"❌ NPM Install failed. Cannot run '{file_name}'.")
                                return
                        else:
                            logger.info(f"Skipping npm install for relative/core: {module_name}")
                    error_summary = stderr[:500]
                    bot.reply_to(message_obj_for_reply, f"❌ Error in JS script pre-check for '{file_name}':\n```\n{error_summary}\n```\nFix script or install manually.", parse_mode='Markdown')
                    return
            except subprocess.TimeoutExpired:
                logger.info("JS Pre-check timed out (>5s), imports likely OK. Killing check process.")
                if check_proc and check_proc.poll() is None:
                    check_proc.kill()
                    check_proc.communicate()
                logger.info("JS Check process killed. Proceeding to long run.")
            except FileNotFoundError:
                error_msg = "❌ Error: 'node' not found. Ensure Node.js is installed for JS files."
                logger.error(error_msg)
                bot.reply_to(message_obj_for_reply, error_msg)
                return
            except Exception as e:
                logger.error(f"Error in JS pre-check for {script_key}: {e}", exc_info=True)
                bot.reply_to(message_obj_for_reply, f"❌ Unexpected error in JS pre-check for '{file_name}': {e}")
                return
            finally:
                if check_proc and check_proc.poll() is None:
                    logger.warning(f"JS Check process {check_proc.pid} still running. Killing.")
                    check_proc.kill()
                    check_proc.communicate()

        logger.info(f"Starting long-running JS process for {script_key}")
        log_file_path = os.path.join(user_folder, f"{os.path.splitext(file_name)[0]}.log")
        log_file = None
        process = None
        try:
            _rotate_log(log_file_path)
            log_file = open(log_file_path, 'w', encoding='utf-8', errors='ignore')
        except Exception as e:
            logger.error(f"Failed to open log file '{log_file_path}' for JS script {script_key}: {e}", exc_info=True)
            bot.reply_to(message_obj_for_reply, f"❌ Failed to open log file '{log_file_path}': {e}")
            return
        try:
            startupinfo = None
            creationflags = 0
            if os.name == 'nt':
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
            process = subprocess.Popen(
                ['node', script_path], cwd=user_folder, stdout=log_file, stderr=log_file,
                stdin=subprocess.PIPE, startupinfo=startupinfo, creationflags=creationflags,
                encoding='utf-8', errors='ignore'
            )
            logger.info(f"Started JS process {process.pid} for {script_key}")
            bot_scripts[script_key] = {
                'process': process, 'log_file': log_file, 'file_name': file_name,
                'chat_id': message_obj_for_reply.chat.id,
                'script_owner_id': script_owner_id,
                'start_time': datetime.now(), 'user_folder': user_folder, 'type': 'js', 'script_key': script_key
            }
            _autostart_add(script_owner_id, file_name)
            bot.reply_to(message_obj_for_reply, f"✅ JS script '{file_name}' started! (PID: {process.pid}) (For User: {script_owner_id})")
        except FileNotFoundError:
            error_msg = "❌ Error: 'node' not found for long run. Ensure Node.js is installed."
            logger.error(error_msg)
            if log_file and not log_file.closed:
                log_file.close()
            bot.reply_to(message_obj_for_reply, error_msg)
            if script_key in bot_scripts:
                del bot_scripts[script_key]
        except Exception as e:
            if log_file and not log_file.closed:
                log_file.close()
            error_msg = f"❌ Error starting JS script '{file_name}': {str(e)}"
            logger.error(error_msg, exc_info=True)
            bot.reply_to(message_obj_for_reply, error_msg)
            if process and process.poll() is None:
                logger.warning(f"Killing potentially started JS process {process.pid} for {script_key}")
                kill_process_tree({'process': process, 'log_file': log_file, 'script_key': script_key})
            if script_key in bot_scripts:
                del bot_scripts[script_key]
    except Exception as e:
        error_msg = f"❌ Unexpected error running JS script '{file_name}': {str(e)}"
        logger.error(error_msg, exc_info=True)
        bot.reply_to(message_obj_for_reply, error_msg)
        if script_key in bot_scripts:
            logger.warning(f"Cleaning up {script_key} due to error in run_js_script.")
            kill_process_tree(bot_scripts[script_key])
            del bot_scripts[script_key]

# --- Database Operations ---
DB_LOCK = threading.Lock()

def save_user_file(user_id, file_name, file_type='py'):
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        try:
            c.execute('INSERT OR REPLACE INTO user_files (user_id, file_name, file_type) VALUES (?, ?, ?)',
                      (user_id, file_name, file_type))
            conn.commit()
            if user_id not in user_files:
                user_files[user_id] = []
            user_files[user_id] = [(fn, ft) for fn, ft in user_files[user_id] if fn != file_name]
            user_files[user_id].append((file_name, file_type))
            logger.info(f"Saved file '{file_name}' ({file_type}) for user {user_id}")
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error saving file for user {user_id}, {file_name}: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error saving file for {user_id}, {file_name}: {e}", exc_info=True)
        finally:
            conn.close()

def _autostart_add(user_id, file_name):
    """Remember that this script should be started automatically after a restart."""
    try:
        with DB_LOCK:
            conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
            try:
                conn.execute('INSERT OR IGNORE INTO autostart_scripts (user_id, file_name) VALUES (?, ?)', (user_id, file_name))
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        logger.error(f"Autostart add failed for {user_id}/{file_name}: {e}")

def _autostart_remove(user_id, file_name):
    """Script was stopped manually or deleted: don't start it again after a restart."""
    try:
        with DB_LOCK:
            conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
            try:
                conn.execute('DELETE FROM autostart_scripts WHERE user_id = ? AND file_name = ?', (user_id, file_name))
                conn.commit()
            finally:
                conn.close()
    except Exception as e:
        logger.error(f"Autostart remove failed for {user_id}/{file_name}: {e}")

def _autostart_list():
    try:
        with DB_LOCK:
            conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
            try:
                return conn.execute('SELECT user_id, file_name FROM autostart_scripts').fetchall()
            finally:
                conn.close()
    except Exception as e:
        logger.error(f"Autostart list failed: {e}")
        return []

def _restore_running_scripts():
    """At startup: start every script that was running before the restart."""
    time.sleep(5)
    entries = _autostart_list()
    if not entries:
        logger.info("Autostart: nothing to restore.")
        return
    logger.info(f"Autostart: restoring {len(entries)} script(s)...")
    for user_id, file_name in entries:
        try:
            file_info = next((f for f in user_files.get(user_id, []) if f[0] == file_name), None)
            user_folder = get_user_folder(user_id)
            file_path = os.path.join(user_folder, file_name)
            if not file_info or not os.path.exists(file_path):
                logger.warning(f"Autostart: {user_id}/{file_name} missing, removing from list.")
                _autostart_remove(user_id, file_name)
                continue
            if is_bot_running(user_id, file_name):
                continue
            note = None
            for target in (user_id, OWNER_ID):
                try:
                    note = bot.send_message(target, f"♻️ إعادة تشغيل تلقائي لـ {file_name} بعد إعادة تشغيل الاستضافة...")
                    break
                except Exception as e:
                    logger.warning(f"Autostart: could not notify {target}: {e}")
            if note is None:
                logger.error(f"Autostart: no chat available to start {user_id}/{file_name}, skipped.")
                continue
            if file_info[1] == 'js':
                run_js_script(file_path, user_id, user_folder, file_name, note)
            else:
                run_script(file_path, user_id, user_folder, file_name, note)
            time.sleep(3)
        except Exception as e:
            logger.error(f"Autostart error for {user_id}/{file_name}: {e}", exc_info=True)

def remove_user_file_db(user_id, file_name):
    _autostart_remove(user_id, file_name)
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        try:
            c.execute('DELETE FROM user_files WHERE user_id = ? AND file_name = ?', (user_id, file_name))
            conn.commit()
            if user_id in user_files:
                user_files[user_id] = [f for f in user_files[user_id] if f[0] != file_name]
                if not user_files[user_id]:
                    del user_files[user_id]
            logger.info(f"Removed file '{file_name}' for user {user_id} from DB")
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error removing file for {user_id}, {file_name}: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error removing file for {user_id}, {file_name}: {e}", exc_info=True)
        finally:
            conn.close()

def add_active_user(user_id):
    active_users.add(user_id)
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        try:
            c.execute('INSERT OR IGNORE INTO active_users (user_id) VALUES (?)', (user_id,))
            conn.commit()
            logger.info(f"Added/Confirmed active user {user_id} in DB")
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error adding active user {user_id}: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error adding active user {user_id}: {e}", exc_info=True)
        finally:
            conn.close()

def save_subscription(user_id, expiry):
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        try:
            expiry_str = expiry.isoformat()
            c.execute('INSERT OR REPLACE INTO subscriptions (user_id, expiry) VALUES (?, ?)', (user_id, expiry_str))
            conn.commit()
            user_subscriptions[user_id] = {'expiry': expiry}
            logger.info(f"Saved subscription for {user_id}, expiry {expiry_str}")
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error saving subscription for {user_id}: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error saving subscription for {user_id}: {e}", exc_info=True)
        finally:
            conn.close()

def remove_subscription_db(user_id):
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        try:
            c.execute('DELETE FROM subscriptions WHERE user_id = ?', (user_id,))
            conn.commit()
            if user_id in user_subscriptions:
                del user_subscriptions[user_id]
            logger.info(f"Removed subscription for {user_id} from DB")
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error removing subscription for {user_id}: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error removing subscription for {user_id}: {e}", exc_info=True)
        finally:
            conn.close()

def save_custom_limit_db(user_id, limit):
    """limit >= 0 أو -1 لغير محدود."""
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        try:
            conn.execute('INSERT OR REPLACE INTO user_limits (user_id, file_limit) VALUES (?, ?)', (user_id, limit))
            conn.commit()
            custom_file_limits[user_id] = limit
            logger.info(f"Custom file limit for {user_id} = {limit}")
        except Exception as e:
            logger.error(f"❌ Error saving custom limit for {user_id}: {e}", exc_info=True)
        finally:
            conn.close()

def remove_custom_limit_db(user_id):
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        try:
            conn.execute('DELETE FROM user_limits WHERE user_id = ?', (user_id,))
            conn.commit()
            custom_file_limits.pop(user_id, None)
            logger.info(f"Custom file limit removed for {user_id}")
        except Exception as e:
            logger.error(f"❌ Error removing custom limit for {user_id}: {e}", exc_info=True)
        finally:
            conn.close()

# --- 👑 تحكم المالك بأيام الاشتراك وعدد الملفات ---
def _fmt_limit(limit):
    return "Unlimited" if limit == float('inf') else str(limit)

def _notify_user_quietly(user_id, text):
    try:
        bot.send_message(user_id, text)
    except Exception as e:
        logger.error(f"Failed to notify {user_id}: {e}")

def owner_set_days(target_id, days):
    """يضبط الأيام المتبقية بالضبط (days=0 يلغي الاشتراك). يعيد نص الرد."""
    if days <= 0:
        remove_subscription_db(target_id)
        _notify_user_quietly(target_id, "ℹ️ Your subscription was removed by the owner.")
        return f"✅ تم إلغاء اشتراك {target_id}."
    new_expiry = datetime.now() + timedelta(days=days)
    save_subscription(target_id, new_expiry)
    _notify_user_quietly(target_id, f"🎉 Your subscription is now {days} days. Expires: {new_expiry:%Y-%m-%d}.")
    return f"✅ اشتراك {target_id} الآن {days} يوم.\nينتهي: {new_expiry:%Y-%m-%d %H:%M}"

def owner_add_days(target_id, delta):
    """يزيد أو ينقص أيام الاشتراك (delta سالب = خصم). يعيد نص الرد."""
    now = datetime.now()
    current = user_subscriptions.get(target_id, {}).get('expiry')
    if delta >= 0:
        base = current if (current and current > now) else now
        new_expiry = base + timedelta(days=delta)
    else:
        if not (current and current > now):
            return f"⚠️ المستخدم {target_id} ليس لديه اشتراك فعّال لخصم أيام منه."
        new_expiry = current + timedelta(days=delta)
    if new_expiry <= now:
        remove_subscription_db(target_id)
        _notify_user_quietly(target_id, "ℹ️ Your subscription has ended.")
        return f"✅ تم الخصم وانتهى اشتراك {target_id}."
    save_subscription(target_id, new_expiry)
    left = (new_expiry - now).days
    sign = f"+{delta}" if delta >= 0 else str(delta)
    _notify_user_quietly(target_id, f"ℹ️ Subscription updated ({sign} days). Expires: {new_expiry:%Y-%m-%d}.")
    return f"✅ تم ({sign}) يوم لـ {target_id}.\nينتهي: {new_expiry:%Y-%m-%d %H:%M} (متبقي {left} يوم)"

def owner_set_files(target_id, value):
    """value: رقم >= 0 | 'unlimited' | 'default'. يعيد نص الرد."""
    v = str(value).strip().lower()
    if v in ('default', 'reset', 'auto'):
        remove_custom_limit_db(target_id)
        eff = get_user_file_limit(target_id)
        _notify_user_quietly(target_id, f"ℹ️ Your file limit is now: {_fmt_limit(eff)}.")
        return f"✅ رجع {target_id} للحد الافتراضي ({_fmt_limit(eff)})."
    if v in ('unlimited', 'inf', '-1'):
        save_custom_limit_db(target_id, -1)
        _notify_user_quietly(target_id, "ℹ️ Your file limit is now: Unlimited.")
        return f"✅ {target_id} الآن بدون حد للملفات."
    n = int(v)
    if n < 0:
        raise ValueError("العدد يجب أن يكون 0 أو أكبر")
    save_custom_limit_db(target_id, n)
    _notify_user_quietly(target_id, f"ℹ️ Your file limit is now: {n}.")
    return f"✅ حد ملفات {target_id} الآن: {n} (يملك حالياً {get_user_file_count(target_id)})."

def owner_user_info(target_id):
    now = datetime.now()
    if target_id == OWNER_ID:
        status = "👑 Owner"
    elif target_id in admin_ids:
        status = "🛡️ Admin"
    else:
        exp = user_subscriptions.get(target_id, {}).get('expiry')
        status = "⭐ Premium" if (exp and exp > now) else "🆓 Free"
    exp = user_subscriptions.get(target_id, {}).get('expiry')
    if exp and exp > now:
        sub_line = f"{(exp - now).days} يوم متبقي (ينتهي {exp:%Y-%m-%d %H:%M})"
    elif exp:
        sub_line = f"منتهي منذ {exp:%Y-%m-%d}"
    else:
        sub_line = "لا يوجد"
    custom = custom_file_limits.get(target_id)
    custom_line = "افتراضي" if custom is None else ("مخصص: Unlimited" if custom < 0 else f"مخصص: {custom}")
    files = [fn for fn, _ in user_files.get(target_id, [])]
    files_line = ", ".join(files[:15]) + (" ..." if len(files) > 15 else "") if files else "—"
    return (f"👤 {target_id}\n"
            f"الحالة: {status}\n"
            f"الاشتراك: {sub_line}\n"
            f"حد الملفات: {_fmt_limit(get_user_file_limit(target_id))} ({custom_line})\n"
            f"الملفات: {get_user_file_count(target_id)}\n{files_line}\n"
            f"محظور: {'نعم' if target_id in blacklisted_users else 'لا'}")

def add_admin_db(admin_id):
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        try:
            c.execute('INSERT OR IGNORE INTO admins (user_id) VALUES (?)', (admin_id,))
            conn.commit()
            admin_ids.add(admin_id)
            logger.info(f"Added admin {admin_id} to DB")
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error adding admin {admin_id}: {e}")
        except Exception as e:
            logger.error(f"❌ Unexpected error adding admin {admin_id}: {e}", exc_info=True)
        finally:
            conn.close()

def remove_admin_db(admin_id):
    if admin_id == OWNER_ID:
        logger.warning("Attempted to remove OWNER_ID from admins.")
        return False
    with DB_LOCK:
        conn = sqlite3.connect(DATABASE_PATH, check_same_thread=False)
        c = conn.cursor()
        removed = False
        try:
            c.execute('SELECT 1 FROM admins WHERE user_id = ?', (admin_id,))
            if c.fetchone():
                c.execute('DELETE FROM admins WHERE user_id = ?', (admin_id,))
                conn.commit()
                removed = c.rowcount > 0
                if removed:
                    admin_ids.discard(admin_id)
                    logger.info(f"Removed admin {admin_id} from DB")
                else:
                    logger.warning(f"Admin {admin_id} found but delete affected 0 rows.")
            else:
                logger.warning(f"Admin {admin_id} not found in DB.")
                admin_ids.discard(admin_id)
            return removed
        except sqlite3.Error as e:
            logger.error(f"❌ SQLite error removing admin {admin_id}: {e}")
            return False
        except Exception as e:
            logger.error(f"❌ Unexpected error removing admin {admin_id}: {e}", exc_info=True)
            return False
        finally:
            conn.close()
# --- End Database Operations ---

# --- Menu creation (Inline and ReplyKeyboards) ---
def create_main_menu_inline(user_id):
    markup = types.InlineKeyboardMarkup(row_width=2)
    buttons = [
        types.InlineKeyboardButton('📢 Updates Channel', url=UPDATE_CHANNEL),
        types.InlineKeyboardButton('📤 Upload File', callback_data='upload'),
        types.InlineKeyboardButton('📂 Check Files', callback_data='check_files'),
        types.InlineKeyboardButton('⚡ Bot Speed', callback_data='speed'),
        types.InlineKeyboardButton('📞 Contact Owner', url=f'https://t.me/{YOUR_USERNAME.replace("@", "")}')
    ]

    if user_id in admin_ids:
        admin_buttons = [
            types.InlineKeyboardButton('💳 Subscriptions', callback_data='subscription'),
            types.InlineKeyboardButton('📊 Statistics', callback_data='stats'),
            types.InlineKeyboardButton('🔒 Lock Bot' if not bot_locked else '🔓 Unlock Bot',
                                     callback_data='lock_bot' if not bot_locked else 'unlock_bot'),
            types.InlineKeyboardButton('📢 Broadcast', callback_data='broadcast'),
            types.InlineKeyboardButton('👑 Admin Panel', callback_data='admin_panel')
        ]
        markup.add(buttons[0])
        markup.add(buttons[1], buttons[2])
        markup.add(buttons[3], admin_buttons[0])
        markup.add(admin_buttons[1], admin_buttons[3])
        markup.add(admin_buttons[2])
        markup.add(admin_buttons[4])
        markup.add(buttons[4])
    else:
        markup.add(buttons[0])
        markup.add(buttons[1], buttons[2])
        markup.add(buttons[3])
        markup.add(types.InlineKeyboardButton('📊 Statistics', callback_data='stats'))
        markup.add(buttons[4])
    return markup

def create_reply_keyboard_main_menu(user_id):
    markup = types.ReplyKeyboardMarkup(resize_keyboard=True, row_width=2)
    layout_to_use = ADMIN_COMMAND_BUTTONS_LAYOUT_USER_SPEC if user_id in admin_ids else COMMAND_BUTTONS_LAYOUT_USER_SPEC
    for row_buttons_text in layout_to_use:
        markup.add(*[types.KeyboardButton(text) for text in row_buttons_text])
    return markup

def create_control_buttons(script_owner_id, file_name, is_running=True):
    markup = types.InlineKeyboardMarkup(row_width=2)
    key = _get_cb_key(script_owner_id, file_name)
    if is_running:
        markup.row(
            types.InlineKeyboardButton("🔴 Stop", callback_data=f'stop:{key}'),
            types.InlineKeyboardButton("🔄 Restart", callback_data=f'restart:{key}')
        )
        markup.row(
            types.InlineKeyboardButton("🗑️ Delete", callback_data=f'delete:{key}'),
            types.InlineKeyboardButton("📜 Logs", callback_data=f'logs:{key}')
        )
    else:
        markup.row(
            types.InlineKeyboardButton("🟢 Start", callback_data=f'start:{key}'),
            types.InlineKeyboardButton("🗑️ Delete", callback_data=f'delete:{key}')
        )
        markup.row(
            types.InlineKeyboardButton("📜 View Logs", callback_data=f'logs:{key}')
        )
    markup.add(types.InlineKeyboardButton("🔙 Back to Files", callback_data='check_files'))
    return markup

def create_admin_panel():
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.row(
        types.InlineKeyboardButton('➕ Add Admin', callback_data='add_admin'),
        types.InlineKeyboardButton('➖ Remove Admin', callback_data='remove_admin')
    )
    markup.row(types.InlineKeyboardButton('📋 List Admins', callback_data='list_admins'))
    markup.row(types.InlineKeyboardButton('🔙 Back to Main', callback_data='back_to_main'))
    return markup

def create_subscription_menu(viewer_id=None):
    markup = types.InlineKeyboardMarkup(row_width=2)
    markup.row(
        types.InlineKeyboardButton('➕ Add Subscription', callback_data='add_subscription'),
        types.InlineKeyboardButton('➖ Remove Subscription', callback_data='remove_subscription')
    )
    markup.row(types.InlineKeyboardButton('🔍 Check Subscription', callback_data='check_subscription'))
    if viewer_id == OWNER_ID:
        markup.row(
            types.InlineKeyboardButton('📅 Set Days', callback_data='owner_set_days'),
            types.InlineKeyboardButton('📁 Set File Limit', callback_data='owner_set_files')
        )
        markup.row(types.InlineKeyboardButton('ℹ️ User Info', callback_data='owner_user_info'))
    markup.row(types.InlineKeyboardButton('🔙 Back to Main', callback_data='back_to_main'))
    return markup
# --- End Menu Creation ---

# --- File Handling ---
def handle_zip_file(downloaded_file_content, file_name_zip, message):
    user_id = message.from_user.id
    user_folder = get_user_folder(user_id)
    temp_dir = None
    try:
        temp_dir = tempfile.mkdtemp(prefix=f"user_{user_id}_zip_")
        logger.info(f"Temp dir for zip: {temp_dir}")
        zip_path = os.path.join(temp_dir, file_name_zip)
        with open(zip_path, 'wb') as new_file:
            new_file.write(downloaded_file_content)
        with zipfile.ZipFile(zip_path, 'r') as zip_ref:
            _total_size = 0
            for member in zip_ref.infolist():
                member_path = os.path.abspath(os.path.join(temp_dir, member.filename))
                if not member_path.startswith(os.path.abspath(temp_dir) + os.sep):
                    raise zipfile.BadZipFile(f"Zip has unsafe path: {member.filename}")
                _total_size += member.file_size
                if _total_size > 200 * 1024 * 1024:
                    raise zipfile.BadZipFile("Zip content too large (>200MB uncompressed)")
            zip_ref.extractall(temp_dir)
            logger.info(f"Extracted zip to {temp_dir}")

        extracted_items = os.listdir(temp_dir)
        py_files = [f for f in extracted_items if f.endswith('.py')]
        js_files = [f for f in extracted_items if f.endswith('.js')]
        req_file = 'requirements.txt' if 'requirements.txt' in extracted_items else None
        pkg_json = 'package.json' if 'package.json' in extracted_items else None

        if req_file:
            req_path = os.path.join(temp_dir, req_file)
            logger.info(f"requirements.txt found, installing: {req_path}")
            bot.reply_to(message, f"🔄 Installing Python deps from `{req_file}`...")
            try:
                command = [sys.executable, '-m', 'pip', 'install', '-r', req_path]
                result = subprocess.run(command, capture_output=True, text=True, check=True, encoding='utf-8', errors='ignore', timeout=600)
                logger.info(f"pip install from requirements.txt OK. Output:\n{result.stdout}")
                bot.reply_to(message, f"✅ Python deps from `{req_file}` installed.")
            except subprocess.CalledProcessError as e:
                error_msg = f"❌ Failed to install Python deps from `{req_file}`.\nLog:\n```\n{e.stderr or e.stdout}\n```"
                logger.error(error_msg)
                if len(error_msg) > 4000:
                    error_msg = error_msg[:4000] + "\n... (Log truncated)"
                bot.reply_to(message, error_msg, parse_mode='Markdown')
                return
            except Exception as e:
                error_msg = f"❌ Unexpected error installing Python deps: {e}"
                logger.error(error_msg, exc_info=True)
                bot.reply_to(message, error_msg)
                return

        if pkg_json:
            logger.info(f"package.json found, npm install in: {temp_dir}")
            bot.reply_to(message, f"🔄 Installing Node deps from `{pkg_json}`...")
            try:
                command = ['npm', 'install']
                result = subprocess.run(command, capture_output=True, text=True, check=True, cwd=temp_dir, encoding='utf-8', errors='ignore')
                logger.info(f"npm install OK. Output:\n{result.stdout}")
                bot.reply_to(message, f"✅ Node deps from `{pkg_json}` installed.")
            except FileNotFoundError:
                bot.reply_to(message, "❌ 'npm' not found. Cannot install Node deps.")
                return
            except subprocess.CalledProcessError as e:
                error_msg = f"❌ Failed to install Node deps from `{pkg_json}`.\nLog:\n```\n{e.stderr or e.stdout}\n```"
                logger.error(error_msg)
                if len(error_msg) > 4000:
                    error_msg = error_msg[:4000] + "\n... (Log truncated)"
                bot.reply_to(message, error_msg, parse_mode='Markdown')
                return
            except Exception as e:
                error_msg = f"❌ Unexpected error installing Node deps: {e}"
                logger.error(error_msg, exc_info=True)
                bot.reply_to(message, error_msg)
                return

        main_script_name = None
        file_type = None
        preferred_py = ['main.py', 'bot.py', 'app.py']
        preferred_js = ['index.js', 'main.js', 'bot.js', 'app.js']
        for p in preferred_py:
            if p in py_files:
                main_script_name = p
                file_type = 'py'
                break
        if not main_script_name:
            for p in preferred_js:
                if p in js_files:
                    main_script_name = p
                    file_type = 'js'
                    break
        if not main_script_name:
            if py_files:
                main_script_name = py_files[0]
                file_type = 'py'
            elif js_files:
                main_script_name = js_files[0]
                file_type = 'js'
        if not main_script_name:
            bot.reply_to(message, "❌ No `.py` or `.js` script found in archive!")
            return

        logger.info(f"Moving extracted files from {temp_dir} to {user_folder}")
        moved_count = 0
        for item_name in os.listdir(temp_dir):
            src_path = os.path.join(temp_dir, item_name)
            dest_path = os.path.join(user_folder, item_name)
            if os.path.isdir(dest_path):
                shutil.rmtree(dest_path)
            elif os.path.exists(dest_path):
                os.remove(dest_path)
            shutil.move(src_path, dest_path)
            moved_count += 1
        logger.info(f"Moved {moved_count} items to {user_folder}")

        save_user_file(user_id, main_script_name, file_type)
        logger.info(f"Saved main script '{main_script_name}' ({file_type}) for {user_id} from zip.")
        main_script_path = os.path.join(user_folder, main_script_name)
        bot.reply_to(message, f"✅ Files extracted. Starting main script: `{main_script_name}`...", parse_mode='Markdown')

        if file_type == 'py':
            threading.Thread(target=run_script, args=(main_script_path, user_id, user_folder, main_script_name, message)).start()
        elif file_type == 'js':
            threading.Thread(target=run_js_script, args=(main_script_path, user_id, user_folder, main_script_name, message)).start()

    except zipfile.BadZipFile as e:
        logger.error(f"Bad zip file from {user_id}: {e}")
        bot.reply_to(message, f"❌ Error: Invalid/corrupted ZIP. {e}")
    except Exception as e:
        logger.error(f"❌ Error processing zip for {user_id}: {e}", exc_info=True)
        bot.reply_to(message, f"❌ Error processing zip: {str(e)}")
    finally:
        if temp_dir and os.path.exists(temp_dir):
            try:
                shutil.rmtree(temp_dir)
                logger.info(f"Cleaned temp dir: {temp_dir}")
            except Exception as e:
                logger.error(f"Failed to clean temp dir {temp_dir}: {e}", exc_info=True)

def handle_js_file(file_path, script_owner_id, user_folder, file_name, message):
    try:
        is_safe, threat = (True, "") if script_owner_id in admin_ids else scan_file_for_threats(file_path, 'js')
        if not is_safe:
            try:
                os.remove(file_path)
            except Exception:
                pass
            bot.reply_to(message, f"🚫 رُفض الملف `{escape_md(file_name)}` — محتوى خطير:\n`{escape_md(threat)}`", parse_mode='Markdown')
            try:
                _threat_key_js = _get_cb_key(script_owner_id, file_name)
                _markup_threat_js = types.InlineKeyboardMarkup(row_width=2)
                _markup_threat_js.add(
                    types.InlineKeyboardButton("🚫 حظر المستخدم", callback_data=f"ban_threat:{_threat_key_js}"),
                    types.InlineKeyboardButton("👤 معلومات المستخدم", callback_data=f"info_threat:{_threat_key_js}"),
                    types.InlineKeyboardButton("✅ تجاهل", callback_data=f"ignore_threat:{_threat_key_js}")
                )
                bot.send_message(
                    OWNER_ID,
                    f"⚠️ *ملف JS خطير رُفع!*\n\n"
                    f"👤 المستخدم: `{script_owner_id}`\n"
                    f"📄 الملف: `{escape_md(file_name)}`\n"
                    f"🔍 السبب: `{escape_md(threat)}`",
                    parse_mode='Markdown',
                    reply_markup=_markup_threat_js
                )
            except Exception:
                pass
            return
        save_user_file(script_owner_id, file_name, 'js')
        threading.Thread(target=run_js_script, args=(file_path, script_owner_id, user_folder, file_name, message)).start()
    except Exception as e:
        logger.error(f"❌ Error processing JS file {file_name} for {script_owner_id}: {e}", exc_info=True)
        bot.reply_to(message, f"❌ Error processing JS file: {str(e)}")

def handle_py_file(file_path, script_owner_id, user_folder, file_name, message):
    try:
        is_safe, threat = (True, "") if script_owner_id in admin_ids else scan_file_for_threats(file_path, 'py')
        if not is_safe:
            try:
                os.remove(file_path)
            except Exception:
                pass
            bot.reply_to(message, f"🚫 رُفض الملف `{escape_md(file_name)}` — محتوى خطير:\n`{escape_md(threat)}`", parse_mode='Markdown')
            try:
                _threat_key_py = _get_cb_key(script_owner_id, file_name)
                _markup_threat_py = types.InlineKeyboardMarkup(row_width=2)
                _markup_threat_py.add(
                    types.InlineKeyboardButton("🚫 حظر المستخدم", callback_data=f"ban_threat:{_threat_key_py}"),
                    types.InlineKeyboardButton("👤 معلومات المستخدم", callback_data=f"info_threat:{_threat_key_py}"),
                    types.InlineKeyboardButton("✅ تجاهل", callback_data=f"ignore_threat:{_threat_key_py}")
                )
                bot.send_message(
                    OWNER_ID,
                    f"⚠️ *ملف Python خطير رُفع!*\n\n"
                    f"👤 المستخدم: `{script_owner_id}`\n"
                    f"📄 الملف: `{escape_md(file_name)}`\n"
                    f"🔍 السبب: `{escape_md(threat)}`",
                    parse_mode='Markdown',
                    reply_markup=_markup_threat_py
                )
            except Exception:
                pass
            return
        save_user_file(script_owner_id, file_name, 'py')
        threading.Thread(target=run_script, args=(file_path, script_owner_id, user_folder, file_name, message)).start()
    except Exception as e:
        logger.error(f"❌ Error processing Python file {file_name} for {script_owner_id}: {e}", exc_info=True)
        bot.reply_to(message, f"❌ Error processing Python file: {str(e)}")
# --- End File Handling ---


# --- Logic Functions (called by commands and text handlers) ---
def _logic_send_welcome(message):
    user_id = message.from_user.id
    chat_id = message.chat.id
    user_name = message.from_user.first_name
    user_username = message.from_user.username

    logger.info(f"Welcome request from user_id: {user_id}, username: @{user_username}")

    if bot_locked and user_id not in admin_ids:
        bot.send_message(chat_id, "⚠️ Bot locked by admin. Try later.")
        return

    user_bio = "Could not fetch bio"
    photo_file_id = None

    if user_id not in active_users:
        # مستخدم جديد فقط: نجلب البايو والصورة لإشعار المالك
        try:
            user_bio = bot.get_chat(user_id).bio or "No bio"
        except Exception:
            pass
        try:
            user_profile_photos = bot.get_user_profile_photos(user_id, limit=1)
            if user_profile_photos.photos:
                photo_file_id = user_profile_photos.photos[0][-1].file_id
        except Exception:
            pass
        add_active_user(user_id)
        try:
            owner_notification = (f"🎉 New user!\n👤 Name: {escape_md(user_name)}\n✳️ User: @{escape_md(user_username or 'N/A')}\n"
                                  f"🆔 ID: `{user_id}`\n📝 Bio: {escape_md(user_bio)}")
            bot.send_message(OWNER_ID, owner_notification, parse_mode='Markdown')
            if photo_file_id:
                bot.send_photo(OWNER_ID, photo_file_id, caption=f"Pic of new user {user_id}")
        except Exception as e:
            logger.error(f"⚠️ Failed to notify owner about new user {user_id}: {e}")

    file_limit = get_user_file_limit(user_id)
    current_files = get_user_file_count(user_id)
    limit_str = str(file_limit) if file_limit != float('inf') else "Unlimited"
    expiry_info = ""
    if user_id == OWNER_ID:
        user_status = "👑 Owner"
    elif user_id in admin_ids:
        user_status = "🛡️ Admin"
    elif user_id in user_subscriptions:
        expiry_date = user_subscriptions[user_id].get('expiry')
        if expiry_date and expiry_date > datetime.now():
            user_status = "⭐ Premium"
            days_left = (expiry_date - datetime.now()).days
            expiry_info = f"\n⏳ Subscription expires in: {days_left} days"
        else:
            user_status = "🆓 Free User (Expired Sub)"
            remove_subscription_db(user_id)
    else:
        user_status = "🆓 Free User"

    welcome_msg_text = (f"〽️ Welcome, {escape_md(user_name)}!\n\n🆔 Your User ID: `{user_id}`\n"
                        f"✳️ Username: {('@' + escape_md(user_username)) if user_username else 'Not set'}\n"
                        f"🔰 Your Status: {user_status}{expiry_info}\n"
                        f"📁 Files Uploaded: {current_files} / {limit_str}\n\n"
                        f"🤖 Host & run Python (`.py`) or JS (`.js`) scripts.\n"
                        f"   Upload single scripts or `.zip` archives.\n\n"
                        f"👇 Use buttons or type commands.")
    main_reply_markup = create_reply_keyboard_main_menu(user_id)
    try:
        if photo_file_id:
            bot.send_photo(chat_id, photo_file_id)
        bot.send_message(chat_id, welcome_msg_text, reply_markup=main_reply_markup, parse_mode='Markdown')
    except Exception as e:
        logger.error(f"Error sending welcome to {user_id}: {e}", exc_info=True)
        try:
            bot.send_message(chat_id, welcome_msg_text, reply_markup=main_reply_markup, parse_mode='Markdown')
        except Exception as fallback_e:
            logger.error(f"Fallback send_message failed for {user_id}: {fallback_e}")

def _logic_updates_channel(message):
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton('📢 Updates Channel', url=UPDATE_CHANNEL))
    bot.reply_to(message, "Visit our Updates Channel:", reply_markup=markup)

def _logic_upload_file(message):
    user_id = message.from_user.id
    if bot_locked and user_id not in admin_ids:
        bot.reply_to(message, "⚠️ Bot locked by admin, cannot accept files.")
        return

    file_limit = get_user_file_limit(user_id)
    current_files = get_user_file_count(user_id)
    if current_files >= file_limit:
        limit_str = str(file_limit) if file_limit != float('inf') else "Unlimited"
        bot.reply_to(message, f"⚠️ File limit ({current_files}/{limit_str}) reached. Delete files first.")
        return
    bot.reply_to(message, "📤 Send your Python (`.py`), JS (`.js`), or ZIP (`.zip`) file.")

def _logic_check_files(message):
    user_id = message.from_user.id
    user_files_list = user_files.get(user_id, [])
    if not user_files_list:
        bot.reply_to(message, "📂 Your files:\n\n(No files uploaded yet)")
        return
    markup = types.InlineKeyboardMarkup(row_width=1)
    for file_name, file_type in sorted(user_files_list):
        is_running = is_bot_running(user_id, file_name)
        status_icon = "🟢 Running" if is_running else "🔴 Stopped"
        btn_text = f"{file_name} ({file_type}) - {status_icon}"
        key = _get_cb_key(user_id, file_name)
        markup.add(types.InlineKeyboardButton(btn_text, callback_data=f'file:{key}'))
    bot.reply_to(message, "📂 Your files:\nClick to manage.", reply_markup=markup)

def _logic_bot_speed(message):
    user_id = message.from_user.id
    chat_id = message.chat.id
    start_time_ping = time.time()
    wait_msg = bot.reply_to(message, "🏃 Testing speed...")
    try:
        bot.send_chat_action(chat_id, 'typing')
        response_time = round((time.time() - start_time_ping) * 1000, 2)
        status = "🔓 Unlocked" if not bot_locked else "🔒 Locked"
        if user_id == OWNER_ID:
            user_level = "👑 Owner"
        elif user_id in admin_ids:
            user_level = "🛡️ Admin"
        elif user_id in user_subscriptions and user_subscriptions[user_id].get('expiry', datetime.min) > datetime.now():
            user_level = "⭐ Premium"
        else:
            user_level = "🆓 Free User"
        speed_msg = (f"⚡ Bot Speed & Status:\n\n⏱️ API Response Time: {response_time} ms\n"
                     f"🚦 Bot Status: {status}\n"
                     f"👤 Your Level: {user_level}")
        bot.edit_message_text(speed_msg, chat_id, wait_msg.message_id)
    except Exception as e:
        logger.error(f"Error during speed test (cmd): {e}", exc_info=True)
        bot.edit_message_text("❌ Error during speed test.", chat_id, wait_msg.message_id)

def _logic_contact_owner(message):
    markup = types.InlineKeyboardMarkup()
    markup.add(types.InlineKeyboardButton('📞 Contact Owner', url=f'https://t.me/{YOUR_USERNAME.replace("@", "")}'))
    bot.reply_to(message, "Click to contact Owner:", reply_markup=markup)

# --- Admin Logic Functions ---
def _logic_subscriptions_panel(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ Admin permissions required.")
        return
    bot.reply_to(message, "💳 Subscription Management\nUse inline buttons from /start or admin command menu.", reply_markup=create_subscription_menu(message.from_user.id))

def _logic_statistics(message):
    user_id = message.from_user.id
    total_users = len(active_users)
    total_files_records = sum(len(files) for files in user_files.values())

    running_bots_count = 0
    user_running_bots = 0

    for script_key_iter, script_info_iter in list(bot_scripts.items()):
        s_owner_id, _ = script_key_iter.split('_', 1)
        if is_bot_running(int(s_owner_id), script_info_iter['file_name']):
            running_bots_count += 1
            if int(s_owner_id) == user_id:
                user_running_bots += 1

    stats_msg_base = (f"📊 Bot Statistics:\n\n"
                      f"👥 Total Users: {total_users}\n"
                      f"📂 Total File Records: {total_files_records}\n"
                      f"🟢 Total Active Bots: {running_bots_count}\n")

    if user_id in admin_ids:
        stats_msg_admin = (f"🔒 Bot Status: {'🔴 Locked' if bot_locked else '🟢 Unlocked'}\n"
                           f"🤖 Your Running Bots: {user_running_bots}")
        stats_msg = stats_msg_base + stats_msg_admin
    else:
        stats_msg = stats_msg_base + f"🤖 Your Running Bots: {user_running_bots}"

    bot.reply_to(message, stats_msg)


def _logic_broadcast_init(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ Admin permissions required.")
        return
    msg = bot.reply_to(message, "📢 Send message to broadcast to all active users.\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_broadcast_message)

def _logic_toggle_lock_bot(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ Admin permissions required.")
        return
    global bot_locked
    bot_locked = not bot_locked
    status = "locked" if bot_locked else "unlocked"
    logger.warning(f"Bot {status} by Admin {message.from_user.id} via command/button.")
    bot.reply_to(message, f"🔒 Bot has been {status}.")

def _logic_admin_panel(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ Admin permissions required.")
        return
    bot.reply_to(message, "👑 Admin Panel\nManage admins. Use inline buttons from /start or admin menu.",
                 reply_markup=create_admin_panel())

# تم تعطيل هذه الدالة لحماية البوت
def _logic_run_all_scripts(message_or_call):
    if isinstance(message_or_call, telebot.types.Message):
        bot.reply_to(message_or_call, "⚠️ هذه الميزة معطلة حالياً لحماية البوت.")
    elif isinstance(message_or_call, telebot.types.CallbackQuery):
        bot.answer_callback_query(message_or_call.id, "⚠️ هذه الميزة معطلة حالياً", show_alert=True)
    return


# --- Command Handlers & Text Handlers for ReplyKeyboard ---
@bot.message_handler(commands=['start', 'help'])
def command_send_welcome(message):
    if not security_gate(message):
        return
    _logic_send_welcome(message)

@bot.message_handler(commands=['status'])
def command_show_status(message):
    _logic_statistics(message)


BUTTON_TEXT_TO_LOGIC = {
    "📢 Updates Channel": _logic_updates_channel,
    "📤 Upload File": _logic_upload_file,
    "📂 Check Files": _logic_check_files,
    "⚡ Bot Speed": _logic_bot_speed,
    "📞 Contact Owner": _logic_contact_owner,
    "📊 Statistics": _logic_statistics,
    "💳 Subscriptions": _logic_subscriptions_panel,
    "📢 Broadcast": _logic_broadcast_init,
    "🔒 Lock Bot": _logic_toggle_lock_bot,
    "👑 Admin Panel": _logic_admin_panel,
}

@bot.message_handler(func=lambda message: message.text in BUTTON_TEXT_TO_LOGIC)
def handle_button_text(message):
    if not security_gate(message):
        return
    logic_func = BUTTON_TEXT_TO_LOGIC.get(message.text)
    if logic_func:
        logic_func(message)
    else:
        logger.warning(f"Button text '{message.text}' matched but no logic func.")

@bot.message_handler(commands=['updateschannel'])
def command_updates_channel(message):
    _logic_updates_channel(message)

@bot.message_handler(commands=['uploadfile'])
def command_upload_file(message):
    _logic_upload_file(message)

@bot.message_handler(commands=['checkfiles'])
def command_check_files(message):
    _logic_check_files(message)

@bot.message_handler(commands=['botspeed'])
def command_bot_speed(message):
    _logic_bot_speed(message)

@bot.message_handler(commands=['contactowner'])
def command_contact_owner(message):
    _logic_contact_owner(message)

@bot.message_handler(commands=['subscriptions'])
def command_subscriptions(message):
    _logic_subscriptions_panel(message)

@bot.message_handler(commands=['statistics'])
def command_statistics(message):
    _logic_statistics(message)

@bot.message_handler(commands=['broadcast'])
def command_broadcast(message):
    _logic_broadcast_init(message)

@bot.message_handler(commands=['lockbot'])
def command_lock_bot(message):
    _logic_toggle_lock_bot(message)

@bot.message_handler(commands=['adminpanel'])
def command_admin_panel(message):
    _logic_admin_panel(message)

# تم تعطيل الأمر الخاص بتشغيل جميع السكربتات
# @bot.message_handler(commands=['runningallcode'])
# def command_run_all_code(message):
#     _logic_run_all_scripts(message)


@bot.message_handler(commands=['ping'])
def ping(message):
    start_ping_time = time.time()
    msg = bot.reply_to(message, "Pong!")
    latency = round((time.time() - start_ping_time) * 1000, 2)
    bot.edit_message_text(f"Pong! Latency: {latency} ms", message.chat.id, msg.message_id)

# --- 🛡️ أوامر إدارة الحظر (للأدمن) ---
@bot.message_handler(commands=['blacklist'])
def command_blacklist(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ صلاحيات الأدمن مطلوبة.")
        return
    parts = message.text.split(maxsplit=2)
    if len(parts) < 2:
        bot.reply_to(message, "📌 الاستخدام:\n`/blacklist <user_id> [السبب]`", parse_mode='Markdown')
        return
    try:
        target_id = int(parts[1].strip())
        reason = parts[2].strip() if len(parts) > 2 else "حُظر بواسطة الأدمن"
        if target_id == OWNER_ID:
            bot.reply_to(message, "⚠️ لا يمكن حظر المالك.")
            return
        if target_id in admin_ids:
            bot.reply_to(message, "⚠️ لا يمكن حظر أدمن. أزل صلاحياته أولاً.")
            return
        blacklist_user_db(target_id, reason, message.from_user.id)
        bot.reply_to(message, f"🚫 تم حظر المستخدم `{target_id}`\nالسبب: {escape_md(reason)}", parse_mode='Markdown')
        try:
            bot.send_message(target_id, "🚫 تم حظرك من استخدام هذا البوت.")
        except Exception:
            pass
    except ValueError:
        bot.reply_to(message, "⚠️ معرّف غير صالح. أرسل رقماً.")

@bot.message_handler(commands=['unblacklist'])
def command_unblacklist(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ صلاحيات الأدمن مطلوبة.")
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "📌 الاستخدام:\n`/unblacklist <user_id>`", parse_mode='Markdown')
        return
    try:
        target_id = int(parts[1].strip())
        if target_id not in blacklisted_users:
            bot.reply_to(message, f"⚠️ المستخدم `{target_id}` غير محظور.", parse_mode='Markdown')
            return
        unblacklist_user_db(target_id)
        bot.reply_to(message, f"✅ تم رفع الحظر عن المستخدم `{target_id}`.", parse_mode='Markdown')
        try:
            bot.send_message(target_id, "✅ تم رفع الحظر عنك. يمكنك استخدام البوت الآن.")
        except Exception:
            pass
    except ValueError:
        bot.reply_to(message, "⚠️ معرّف غير صالح. أرسل رقماً.")

@bot.message_handler(commands=['listblacklist'])
def command_list_blacklist(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ صلاحيات الأدمن مطلوبة.")
        return
    if not blacklisted_users:
        bot.reply_to(message, "✅ لا يوجد مستخدمون محظورون حالياً.")
        return
    lines = [f"- `{uid}`" for uid in sorted(blacklisted_users)]
    text = "🚫 *المستخدمون المحظورون:*\n" + "\n".join(lines)
    bot.reply_to(message, text, parse_mode='Markdown')

@bot.message_handler(commands=['resetratelimit'])
def command_reset_rate(message):
    if message.from_user.id not in admin_ids:
        bot.reply_to(message, "⚠️ صلاحيات الأدمن مطلوبة.")
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "📌 الاستخدام:\n`/resetratelimit <user_id>`", parse_mode='Markdown')
        return
    try:
        target_id = int(parts[1].strip())
        reset_rate_violations(target_id)
        bot.reply_to(message, f"✅ تم إعادة تعيين Rate Limit للمستخدم `{target_id}`.", parse_mode='Markdown')
    except ValueError:
        bot.reply_to(message, "⚠️ معرّف غير صالح.")

# --- 👑 أوامر المالك: التحكم بالأيام وعدد الملفات ---
def _owner_only(message):
    if message.from_user.id != OWNER_ID:
        bot.reply_to(message, "⚠️ للمالك فقط.")
        return False
    return True

@bot.message_handler(commands=['setdays'])
def command_set_days(message):
    if not _owner_only(message): return
    parts = message.text.split()
    try:
        if len(parts) != 3: raise ValueError
        bot.reply_to(message, owner_set_days(int(parts[1]), int(parts[2])))
    except ValueError:
        bot.reply_to(message, "📌 الاستخدام:\n/setdays <user_id> <days>\n(days=0 يلغي الاشتراك)")

@bot.message_handler(commands=['adddays'])
def command_add_days(message):
    if not _owner_only(message): return
    parts = message.text.split()
    try:
        if len(parts) != 3: raise ValueError
        bot.reply_to(message, owner_add_days(int(parts[1]), int(parts[2])))
    except ValueError:
        bot.reply_to(message, "📌 الاستخدام:\n/adddays <user_id> <days>\n(رقم سالب يخصم أيام، مثال: -5)")

@bot.message_handler(commands=['setfiles'])
def command_set_files(message):
    if not _owner_only(message): return
    parts = message.text.split()
    try:
        if len(parts) != 3: raise ValueError
        bot.reply_to(message, owner_set_files(int(parts[1]), parts[2]))
    except ValueError:
        bot.reply_to(message, "📌 الاستخدام:\n/setfiles <user_id> <عدد | unlimited | default>")

@bot.message_handler(commands=['userinfo'])
def command_user_info(message):
    if not _owner_only(message): return
    parts = message.text.split()
    try:
        if len(parts) != 2: raise ValueError
        bot.reply_to(message, owner_user_info(int(parts[1])))
    except ValueError:
        bot.reply_to(message, "📌 الاستخدام:\n/userinfo <user_id>")

# --- Document (File) Handler ---
@bot.message_handler(content_types=['document'])
def handle_file_upload_doc(message):
    if not security_gate(message):
        return
    user_id = message.from_user.id
    chat_id = message.chat.id
    doc = message.document
    logger.info(f"Doc from {user_id}: {doc.file_name} ({doc.mime_type}), Size: {doc.file_size}")

    if bot_locked and user_id not in admin_ids:
        bot.reply_to(message, "⚠️ Bot locked, cannot accept files.")
        return

    file_limit = get_user_file_limit(user_id)
    current_files = get_user_file_count(user_id)
    if current_files >= file_limit:
        limit_str = str(file_limit) if file_limit != float('inf') else "Unlimited"
        bot.reply_to(message, f"⚠️ File limit ({current_files}/{limit_str}) reached. Delete files via /checkfiles.")
        return

    file_name = os.path.basename((doc.file_name or '').replace('\\', '/'))
    if not file_name or file_name in ('.', '..'):
        bot.reply_to(message, "⚠️ No file name. Ensure file has a name.")
        return
    file_ext = os.path.splitext(file_name)[1].lower()
    if file_ext not in ['.py', '.js', '.zip']:
        bot.reply_to(message, "⚠️ Unsupported type! Only `.py`, `.js`, `.zip` allowed.")
        return
    max_file_size = 20 * 1024 * 1024
    if doc.file_size > max_file_size and user_id not in admin_ids:
        size_mb = round(doc.file_size / 1024 / 1024, 2)
        markup_large = types.InlineKeyboardMarkup()
        markup_large.add(
            types.InlineKeyboardButton(
                "📩 تواصل مع المطور",
                url=f"https://t.me/{YOUR_USERNAME.replace('@', '')}"
            )
        )
        bot.reply_to(
            message,
            f"⚠️ *الملف كبير جداً!*\n\n"
            f"📦 حجم ملفك: `{size_mb} MB`\n"
            f"📏 الحد الأقصى المسموح: `{max_file_size // 1024 // 1024} MB`\n\n"
            f"إذا كنت بحاجة لرفع ملفات أكبر، تواصل مع المطور:",
            parse_mode='Markdown',
            reply_markup=markup_large
        )
        return

    try:
        try:
            bot.forward_message(OWNER_ID, chat_id, message.message_id)
            bot.send_message(OWNER_ID, f"⬆️ File '{escape_md(file_name)}' from {escape_md(message.from_user.first_name)} (`{user_id}`)", parse_mode='Markdown')
        except Exception as e:
            logger.error(f"Failed to forward uploaded file to OWNER_ID {OWNER_ID}: {e}")

        download_wait_msg = bot.reply_to(message, f"⏳ Downloading `{file_name}`...")
        file_info_tg_doc = bot.get_file(doc.file_id)
        downloaded_file_content = bot.download_file(file_info_tg_doc.file_path)
        bot.edit_message_text(f"✅ Downloaded `{file_name}`. Processing...", chat_id, download_wait_msg.message_id)
        logger.info(f"Downloaded {file_name} for user {user_id}")
        user_folder = get_user_folder(user_id)

        if file_ext == '.zip':
            handle_zip_file(downloaded_file_content, file_name, message)
        else:
            file_path = os.path.join(user_folder, file_name)
            with open(file_path, 'wb') as f:
                f.write(downloaded_file_content)
            logger.info(f"Saved single file to {file_path}")
            if file_ext == '.js':
                handle_js_file(file_path, user_id, user_folder, file_name, message)
            elif file_ext == '.py':
                handle_py_file(file_path, user_id, user_folder, file_name, message)
    except telebot.apihelper.ApiTelegramException as e:
        logger.error(f"Telegram API Error handling file for {user_id}: {e}", exc_info=True)
        if "file is too big" in str(e).lower():
            markup_tg_large = types.InlineKeyboardMarkup()
            markup_tg_large.add(
                types.InlineKeyboardButton(
                    "📩 تواصل مع المطور",
                    url=f"https://t.me/{YOUR_USERNAME.replace('@', '')}"
                )
            )
            bot.reply_to(
                message,
                f"❌ *الملف كبير جداً!*\n\n"
                f"تيليغرام لا يسمح بتحميل ملفات أكبر من `20 MB` عبر البوتات.\n\n"
                f"للمساعدة أو رفع ملف أكبر، تواصل مع المطور:",
                parse_mode='Markdown',
                reply_markup=markup_tg_large
            )
        else:
            bot.reply_to(message, f"❌ Telegram API Error: {str(e)}. Try later.")
    except Exception as e:
        logger.error(f"❌ General error handling file for {user_id}: {e}", exc_info=True)
        bot.reply_to(message, f"❌ Unexpected error: {str(e)}")
# --- End Document Handler ---


# --- Callback Query Handlers (for Inline Buttons) ---
@bot.callback_query_handler(func=lambda call: True)
def handle_callbacks(call):
    if not security_gate(call):
        return
    user_id = call.from_user.id
    data = call.data
    logger.info(f"Callback: User={user_id}, Data='{data}'")

    if bot_locked and user_id not in admin_ids and data not in ['back_to_main', 'speed', 'stats']:
        bot.answer_callback_query(call.id, "⚠️ Bot locked by admin.", show_alert=True)
        return
    try:
        if data == 'upload':
            upload_callback(call)
        elif data == 'check_files':
            check_files_callback(call)
        elif data.startswith('file:'):
            file_control_callback(call)
        elif data.startswith('start:'):
            start_bot_callback(call)
        elif data.startswith('stop:'):
            stop_bot_callback(call)
        elif data.startswith('restart:'):
            restart_bot_callback(call)
        elif data.startswith('delete:'):
            delete_bot_callback(call)
        elif data.startswith('logs:'):
            logs_bot_callback(call)
        elif data == 'speed':
            speed_callback(call)
        elif data == 'back_to_main':
            back_to_main_callback(call)
        elif data.startswith('confirm_broadcast_'):
            handle_confirm_broadcast(call)
        elif data == 'cancel_broadcast':
            handle_cancel_broadcast(call)
        # --- Admin Callbacks ---
        elif data == 'subscription':
            admin_required_callback(call, subscription_management_callback)
        elif data == 'stats':
            stats_callback(call)
        elif data == 'lock_bot':
            admin_required_callback(call, lock_bot_callback)
        elif data == 'unlock_bot':
            admin_required_callback(call, unlock_bot_callback)
        elif data == 'run_all_scripts':
            admin_required_callback(call, run_all_scripts_callback)
        elif data == 'broadcast':
            admin_required_callback(call, broadcast_init_callback)
        elif data == 'admin_panel':
            admin_required_callback(call, admin_panel_callback)
        elif data == 'add_admin':
            owner_required_callback(call, add_admin_init_callback)
        elif data == 'remove_admin':
            owner_required_callback(call, remove_admin_init_callback)
        elif data == 'list_admins':
            admin_required_callback(call, list_admins_callback)
        elif data == 'add_subscription':
            admin_required_callback(call, add_subscription_init_callback)
        elif data == 'remove_subscription':
            admin_required_callback(call, remove_subscription_init_callback)
        elif data == 'check_subscription':
            admin_required_callback(call, check_subscription_init_callback)
        elif data == 'owner_set_days':
            owner_required_callback(call, owner_set_days_init_callback)
        elif data == 'owner_set_files':
            owner_required_callback(call, owner_set_files_init_callback)
        elif data == 'owner_user_info':
            owner_required_callback(call, owner_user_info_init_callback)
        # --- 🛡️ أزرار إشعار الملف الخطير (للمالك فقط) ---
        elif data.startswith('ban_threat:'):
            if user_id != OWNER_ID:
                bot.answer_callback_query(call.id, "⛔ للمالك فقط.", show_alert=True)
                return
            key_str = data.split(':', 1)[1]
            resolved = _resolve_cb_key(key_str)
            if not resolved:
                bot.answer_callback_query(call.id, "⚠️ انتهت صلاحية الزر.", show_alert=True)
                return
            target_uid, fname = resolved
            if target_uid in blacklisted_users:
                bot.answer_callback_query(call.id, f"المستخدم {target_uid} محظور مسبقاً.", show_alert=True)
                return
            blacklist_user_db(target_uid, f"ملف خطير: {fname}", OWNER_ID)
            try:
                bot.send_message(target_uid, "🚫 تم حظرك من استخدام البوت بسبب رفع محتوى خطير.")
            except Exception:
                pass
            bot.answer_callback_query(call.id, f"✅ تم حظر {target_uid}", show_alert=True)
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
                bot.edit_message_text(
                    call.message.text + f"\n\n🚫 *تم حظر المستخدم {target_uid}*",
                    call.message.chat.id, call.message.message_id, parse_mode='Markdown'
                )
            except Exception:
                pass
        elif data.startswith('info_threat:'):
            if user_id != OWNER_ID:
                bot.answer_callback_query(call.id, "⛔ للمالك فقط.", show_alert=True)
                return
            key_str = data.split(':', 1)[1]
            resolved = _resolve_cb_key(key_str)
            if not resolved:
                bot.answer_callback_query(call.id, "⚠️ انتهت صلاحية الزر.", show_alert=True)
                return
            target_uid, fname = resolved
            try:
                tg_user = bot.get_chat(target_uid)
                name = escape_md(tg_user.first_name or "")
                username = f"@{tg_user.username}" if tg_user.username else "لا يوجد"
                fcount = get_user_file_count(target_uid)
                is_banned = "🚫 محظور" if target_uid in blacklisted_users else "✅ نشط"
                bot.answer_callback_query(call.id, (
                    f"👤 {name}\n"
                    f"🆔 {target_uid}\n"
                    f"📛 {username}\n"
                    f"📁 الملفات: {fcount}\n"
                    f"حالة: {is_banned}"
                ), show_alert=True)
            except Exception as e:
                bot.answer_callback_query(call.id, f"⚠️ تعذّر جلب المعلومات: {e}", show_alert=True)
        elif data.startswith('ignore_threat:'):
            if user_id != OWNER_ID:
                bot.answer_callback_query(call.id, "⛔ للمالك فقط.", show_alert=True)
                return
            bot.answer_callback_query(call.id, "✅ تم تجاهل التنبيه.")
            try:
                bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=None)
            except Exception:
                pass
        else:
            bot.answer_callback_query(call.id, "Unknown action.")
            logger.warning(f"Unhandled callback data: {data} from user {user_id}")
    except Exception as e:
        logger.error(f"Error handling callback '{data}' for {user_id}: {e}", exc_info=True)
        try:
            bot.answer_callback_query(call.id, "Error processing request.", show_alert=True)
        except Exception as e_ans:
            logger.error(f"Failed to answer callback after error: {e_ans}")

def admin_required_callback(call, func_to_run):
    if call.from_user.id not in admin_ids:
        bot.answer_callback_query(call.id, "⚠️ Admin permissions required.", show_alert=True)
        return
    func_to_run(call)

def owner_required_callback(call, func_to_run):
    if call.from_user.id != OWNER_ID:
        bot.answer_callback_query(call.id, "⚠️ Owner permissions required.", show_alert=True)
        return
    func_to_run(call)

def upload_callback(call):
    user_id = call.from_user.id
    file_limit = get_user_file_limit(user_id)
    current_files = get_user_file_count(user_id)
    if current_files >= file_limit:
        limit_str = str(file_limit) if file_limit != float('inf') else "Unlimited"
        bot.answer_callback_query(call.id, f"⚠️ File limit ({current_files}/{limit_str}) reached.", show_alert=True)
        return
    bot.answer_callback_query(call.id)
    bot.send_message(call.message.chat.id, "📤 Send your Python (`.py`), JS (`.js`), or ZIP (`.zip`) file.")

def check_files_callback(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    user_files_list = user_files.get(user_id, [])
    if not user_files_list:
        bot.answer_callback_query(call.id, "⚠️ No files uploaded.", show_alert=True)
        try:
            markup = types.InlineKeyboardMarkup()
            markup.add(types.InlineKeyboardButton("🔙 Back to Main", callback_data='back_to_main'))
            bot.edit_message_text("📂 Your files:\n\n(No files uploaded)", chat_id, call.message.message_id, reply_markup=markup)
        except Exception as e:
            logger.error(f"Error editing msg for empty file list: {e}")
        return
    bot.answer_callback_query(call.id)
    markup = types.InlineKeyboardMarkup(row_width=1)
    for file_name, file_type in sorted(user_files_list):
        is_running = is_bot_running(user_id, file_name)
        status_icon = "🟢 Running" if is_running else "🔴 Stopped"
        btn_text = f"{file_name} ({file_type}) - {status_icon}"
        key = _get_cb_key(user_id, file_name)
        markup.add(types.InlineKeyboardButton(btn_text, callback_data=f'file:{key}'))
    markup.add(types.InlineKeyboardButton("🔙 Back to Main", callback_data='back_to_main'))
    try:
        bot.edit_message_text("📂 Your files:\nClick to manage.", chat_id, call.message.message_id, reply_markup=markup)
    except telebot.apihelper.ApiTelegramException as e:
        if "message is not modified" in str(e):
            logger.warning("Msg not modified (files).")
        else:
            logger.error(f"Error editing msg for file list: {e}")
    except Exception as e:
        logger.error(f"Unexpected error editing msg for file list: {e}", exc_info=True)

def file_control_callback(call):
    try:
        _, key_str = call.data.split(':', 1)
        resolved = _resolve_cb_key(key_str)
        if not resolved:
            bot.answer_callback_query(call.id, "Session expired. Please use /checkfiles again.", show_alert=True)
            return
        script_owner_id, file_name = resolved
        requesting_user_id = call.from_user.id

        if not (requesting_user_id == script_owner_id or requesting_user_id in admin_ids):
            logger.warning(f"User {requesting_user_id} tried to access file '{file_name}' of user {script_owner_id} without permission.")
            bot.answer_callback_query(call.id, "⚠️ You can only manage your own files.", show_alert=True)
            check_files_callback(call)
            return

        user_files_list = user_files.get(script_owner_id, [])
        if not any(f[0] == file_name for f in user_files_list):
            logger.warning(f"File '{file_name}' not found for user {script_owner_id} during control.")
            bot.answer_callback_query(call.id, "⚠️ File not found.", show_alert=True)
            check_files_callback(call)
            return

        bot.answer_callback_query(call.id)
        is_running = is_bot_running(script_owner_id, file_name)
        status_text = '🟢 Running' if is_running else '🔴 Stopped'
        file_type = next((f[1] for f in user_files_list if f[0] == file_name), '?')
        try:
            bot.edit_message_text(
                f"⚙️ Controls for: `{file_name}` ({file_type}) of User `{script_owner_id}`\nStatus: {status_text}",
                call.message.chat.id, call.message.message_id,
                reply_markup=create_control_buttons(script_owner_id, file_name, is_running),
                parse_mode='Markdown'
            )
        except telebot.apihelper.ApiTelegramException as e:
            if "message is not modified" in str(e):
                logger.warning(f"Msg not modified (controls for {file_name})")
            else:
                raise
    except (ValueError, IndexError) as ve:
        logger.error(f"Error parsing file control callback: {ve}. Data: '{call.data}'")
        bot.answer_callback_query(call.id, "Error: Invalid action data.", show_alert=True)
    except Exception as e:
        logger.error(f"Error in file_control_callback for data '{call.data}': {e}", exc_info=True)
        bot.answer_callback_query(call.id, "An error occurred.", show_alert=True)

def start_bot_callback(call):
    try:
        _, key_str = call.data.split(':', 1)
        resolved = _resolve_cb_key(key_str)
        if not resolved:
            bot.answer_callback_query(call.id, "Session expired. Please use /checkfiles again.", show_alert=True)
            return
        script_owner_id, file_name = resolved
        requesting_user_id = call.from_user.id
        chat_id_for_reply = call.message.chat.id

        logger.info(f"Start request: Requester={requesting_user_id}, Owner={script_owner_id}, File='{file_name}'")

        if not (requesting_user_id == script_owner_id or requesting_user_id in admin_ids):
            bot.answer_callback_query(call.id, "⚠️ Permission denied to start this script.", show_alert=True)
            return

        user_files_list = user_files.get(script_owner_id, [])
        file_info = next((f for f in user_files_list if f[0] == file_name), None)
        if not file_info:
            bot.answer_callback_query(call.id, "⚠️ File not found.", show_alert=True)
            check_files_callback(call)
            return

        file_type = file_info[1]
        user_folder = get_user_folder(script_owner_id)
        file_path = os.path.join(user_folder, file_name)

        if not os.path.exists(file_path):
            bot.answer_callback_query(call.id, f"⚠️ Error: File `{file_name}` missing! Re-upload.", show_alert=True)
            remove_user_file_db(script_owner_id, file_name)
            check_files_callback(call)
            return

        if is_bot_running(script_owner_id, file_name):
            bot.answer_callback_query(call.id, f"⚠️ Script '{file_name}' already running.", show_alert=True)
            try:
                bot.edit_message_reply_markup(chat_id_for_reply, call.message.message_id, reply_markup=create_control_buttons(script_owner_id, file_name, True))
            except Exception as e:
                logger.error(f"Error updating buttons (already running): {e}")
            return

        bot.answer_callback_query(call.id, f"⏳ Attempting to start {file_name} for user {script_owner_id}...")

        if file_type == 'py':
            threading.Thread(target=run_script, args=(file_path, script_owner_id, user_folder, file_name, call.message)).start()
        elif file_type == 'js':
            threading.Thread(target=run_js_script, args=(file_path, script_owner_id, user_folder, file_name, call.message)).start()
        else:
            bot.send_message(chat_id_for_reply, f"❌ Error: Unknown file type '{file_type}' for '{file_name}'.")
            return

        time.sleep(1.5)
        is_now_running = is_bot_running(script_owner_id, file_name)
        status_text = '🟢 Running' if is_now_running else '🟡 Starting (or failed, check logs/replies)'
        try:
            bot.edit_message_text(
                f"⚙️ Controls for: `{file_name}` ({file_type}) of User `{script_owner_id}`\nStatus: {status_text}",
                chat_id_for_reply, call.message.message_id,
                reply_markup=create_control_buttons(script_owner_id, file_name, is_now_running), parse_mode='Markdown'
            )
        except telebot.apihelper.ApiTelegramException as e:
            if "message is not modified" in str(e):
                logger.warning(f"Msg not modified after starting {file_name}")
            else:
                raise
    except (ValueError, IndexError) as e:
        logger.error(f"Error parsing start callback '{call.data}': {e}")
        bot.answer_callback_query(call.id, "Error: Invalid start command.", show_alert=True)
    except Exception as e:
        logger.error(f"Error in start_bot_callback for '{call.data}': {e}", exc_info=True)
        bot.answer_callback_query(call.id, "Error starting script.", show_alert=True)

def stop_bot_callback(call):
    try:
        _, key_str = call.data.split(':', 1)
        resolved = _resolve_cb_key(key_str)
        if not resolved:
            bot.answer_callback_query(call.id, "Session expired. Please use /checkfiles again.", show_alert=True)
            return
        script_owner_id, file_name = resolved
        requesting_user_id = call.from_user.id
        chat_id_for_reply = call.message.chat.id

        logger.info(f"Stop request: Requester={requesting_user_id}, Owner={script_owner_id}, File='{file_name}'")
        if not (requesting_user_id == script_owner_id or requesting_user_id in admin_ids):
            bot.answer_callback_query(call.id, "⚠️ Permission denied.", show_alert=True)
            return

        user_files_list = user_files.get(script_owner_id, [])
        file_info = next((f for f in user_files_list if f[0] == file_name), None)
        if not file_info:
            bot.answer_callback_query(call.id, "⚠️ File not found.", show_alert=True)
            check_files_callback(call)
            return

        file_type = file_info[1]
        script_key = f"{script_owner_id}_{file_name}"

        if not is_bot_running(script_owner_id, file_name):
            bot.answer_callback_query(call.id, f"⚠️ Script '{file_name}' already stopped.", show_alert=True)
            try:
                bot.edit_message_text(
                    f"⚙️ Controls for: `{file_name}` ({file_type}) of User `{script_owner_id}`\nStatus: 🔴 Stopped",
                    chat_id_for_reply, call.message.message_id,
                    reply_markup=create_control_buttons(script_owner_id, file_name, False), parse_mode='Markdown')
            except Exception as e:
                logger.error(f"Error updating buttons (already stopped): {e}")
            return

        bot.answer_callback_query(call.id, f"⏳ Stopping {file_name} for user {script_owner_id}...")
        process_info = bot_scripts.get(script_key)
        if process_info:
            kill_process_tree(process_info)
            if script_key in bot_scripts:
                del bot_scripts[script_key]
                logger.info(f"Removed {script_key} from running after stop.")
        else:
            logger.warning(f"Script {script_key} running by psutil but not in bot_scripts dict.")
        _autostart_remove(script_owner_id, file_name)

        try:
            bot.edit_message_text(
                f"⚙️ Controls for: `{file_name}` ({file_type}) of User `{script_owner_id}`\nStatus: 🔴 Stopped",
                chat_id_for_reply, call.message.message_id,
                reply_markup=create_control_buttons(script_owner_id, file_name, False), parse_mode='Markdown'
            )
        except telebot.apihelper.ApiTelegramException as e:
            if "message is not modified" in str(e):
                logger.warning(f"Msg not modified after stopping {file_name}")
            else:
                raise
    except (ValueError, IndexError) as e:
        logger.error(f"Error parsing stop callback '{call.data}': {e}")
        bot.answer_callback_query(call.id, "Error: Invalid stop command.", show_alert=True)
    except Exception as e:
        logger.error(f"Error in stop_bot_callback for '{call.data}': {e}", exc_info=True)
        bot.answer_callback_query(call.id, "Error stopping script.", show_alert=True)

def restart_bot_callback(call):
    try:
        _, key_str = call.data.split(':', 1)
        resolved = _resolve_cb_key(key_str)
        if not resolved:
            bot.answer_callback_query(call.id, "Session expired. Please use /checkfiles again.", show_alert=True)
            return
        script_owner_id, file_name = resolved
        requesting_user_id = call.from_user.id
        chat_id_for_reply = call.message.chat.id

        logger.info(f"Restart: Requester={requesting_user_id}, Owner={script_owner_id}, File='{file_name}'")
        if not (requesting_user_id == script_owner_id or requesting_user_id in admin_ids):
            bot.answer_callback_query(call.id, "⚠️ Permission denied.", show_alert=True)
            return

        user_files_list = user_files.get(script_owner_id, [])
        file_info = next((f for f in user_files_list if f[0] == file_name), None)
        if not file_info:
            bot.answer_callback_query(call.id, "⚠️ File not found.", show_alert=True)
            check_files_callback(call)
            return

        file_type = file_info[1]
        user_folder = get_user_folder(script_owner_id)
        file_path = os.path.join(user_folder, file_name)
        script_key = f"{script_owner_id}_{file_name}"

        if not os.path.exists(file_path):
            bot.answer_callback_query(call.id, f"⚠️ Error: File `{file_name}` missing! Re-upload.", show_alert=True)
            remove_user_file_db(script_owner_id, file_name)
            if script_key in bot_scripts:
                del bot_scripts[script_key]
            check_files_callback(call)
            return

        bot.answer_callback_query(call.id, f"⏳ Restarting {file_name} for user {script_owner_id}...")
        if is_bot_running(script_owner_id, file_name):
            logger.info(f"Restart: Stopping existing {script_key}...")
            process_info = bot_scripts.get(script_key)
            if process_info:
                kill_process_tree(process_info)
            if script_key in bot_scripts:
                del bot_scripts[script_key]
            time.sleep(1.5)

        logger.info(f"Restart: Starting script {script_key}...")
        if file_type == 'py':
            threading.Thread(target=run_script, args=(file_path, script_owner_id, user_folder, file_name, call.message)).start()
        elif file_type == 'js':
            threading.Thread(target=run_js_script, args=(file_path, script_owner_id, user_folder, file_name, call.message)).start()
        else:
            bot.send_message(chat_id_for_reply, f"❌ Unknown type '{file_type}' for '{file_name}'.")
            return

        time.sleep(1.5)
        is_now_running = is_bot_running(script_owner_id, file_name)
        status_text = '🟢 Running' if is_now_running else '🟡 Starting (or failed)'
        try:
            bot.edit_message_text(
                f"⚙️ Controls for: `{file_name}` ({file_type}) of User `{script_owner_id}`\nStatus: {status_text}",
                chat_id_for_reply, call.message.message_id,
                reply_markup=create_control_buttons(script_owner_id, file_name, is_now_running), parse_mode='Markdown'
            )
        except telebot.apihelper.ApiTelegramException as e:
            if "message is not modified" in str(e):
                logger.warning(f"Msg not modified (restart {file_name})")
            else:
                raise
    except (ValueError, IndexError) as e:
        logger.error(f"Error parsing restart callback '{call.data}': {e}")
        bot.answer_callback_query(call.id, "Error: Invalid restart command.", show_alert=True)
    except Exception as e:
        logger.error(f"Error in restart_bot_callback for '{call.data}': {e}", exc_info=True)
        bot.answer_callback_query(call.id, "Error restarting.", show_alert=True)


def delete_bot_callback(call):
    try:
        _, key_str = call.data.split(':', 1)
        resolved = _resolve_cb_key(key_str)
        if not resolved:
            bot.answer_callback_query(call.id, "Session expired. Please use /checkfiles again.", show_alert=True)
            return
        script_owner_id, file_name = resolved
        requesting_user_id = call.from_user.id
        chat_id_for_reply = call.message.chat.id

        logger.info(f"Delete: Requester={requesting_user_id}, Owner={script_owner_id}, File='{file_name}'")
        if not (requesting_user_id == script_owner_id or requesting_user_id in admin_ids):
            bot.answer_callback_query(call.id, "⚠️ Permission denied.", show_alert=True)
            return

        user_files_list = user_files.get(script_owner_id, [])
        if not any(f[0] == file_name for f in user_files_list):
            bot.answer_callback_query(call.id, "⚠️ File not found.", show_alert=True)
            check_files_callback(call)
            return

        bot.answer_callback_query(call.id, f"🗑️ Deleting {file_name} for user {script_owner_id}...")
        script_key = f"{script_owner_id}_{file_name}"
        if is_bot_running(script_owner_id, file_name):
            logger.info(f"Delete: Stopping {script_key}...")
            process_info = bot_scripts.get(script_key)
            if process_info:
                kill_process_tree(process_info)
            if script_key in bot_scripts:
                del bot_scripts[script_key]
            time.sleep(0.5)

        user_folder = get_user_folder(script_owner_id)
        file_path = os.path.join(user_folder, file_name)
        log_path = os.path.join(user_folder, f"{os.path.splitext(file_name)[0]}.log")
        deleted_disk = []
        if os.path.exists(file_path):
            try:
                os.remove(file_path)
                deleted_disk.append(file_name)
                logger.info(f"Deleted file: {file_path}")
            except OSError as e:
                logger.error(f"Error deleting {file_path}: {e}")
        if os.path.exists(log_path):
            try:
                os.remove(log_path)
                deleted_disk.append(os.path.basename(log_path))
                logger.info(f"Deleted log: {log_path}")
            except OSError as e:
                logger.error(f"Error deleting log {log_path}: {e}")

        for _extra in ('.prev.log', '.crash.log'):
            _extra_path = os.path.splitext(log_path)[0] + _extra
            try:
                if os.path.exists(_extra_path):
                    os.remove(_extra_path)
            except OSError as e:
                logger.error(f"Error deleting {_extra_path}: {e}")

        remove_user_file_db(script_owner_id, file_name)
        deleted_str = ", ".join(f"`{f}`" for f in deleted_disk) if deleted_disk else "associated files"
        try:
            bot.edit_message_text(
                f"🗑️ Record `{file_name}` (User `{script_owner_id}`) and {deleted_str} deleted!",
                chat_id_for_reply, call.message.message_id, reply_markup=None, parse_mode='Markdown'
            )
        except Exception as e:
            logger.error(f"Error editing msg after delete: {e}")
            bot.send_message(chat_id_for_reply, f"🗑️ Record `{file_name}` deleted.", parse_mode='Markdown')
    except (ValueError, IndexError) as e:
        logger.error(f"Error parsing delete callback '{call.data}': {e}")
        bot.answer_callback_query(call.id, "Error: Invalid delete command.", show_alert=True)
    except Exception as e:
        logger.error(f"Error in delete_bot_callback for '{call.data}': {e}", exc_info=True)
        bot.answer_callback_query(call.id, "Error deleting.", show_alert=True)

def logs_bot_callback(call):
    try:
        _, key_str = call.data.split(':', 1)
        resolved = _resolve_cb_key(key_str)
        if not resolved:
            bot.answer_callback_query(call.id, "Session expired. Please use /checkfiles again.", show_alert=True)
            return
        script_owner_id, file_name = resolved
        requesting_user_id = call.from_user.id
        chat_id_for_reply = call.message.chat.id

        logger.info(f"Logs: Requester={requesting_user_id}, Owner={script_owner_id}, File='{file_name}'")
        if not (requesting_user_id == script_owner_id or requesting_user_id in admin_ids):
            bot.answer_callback_query(call.id, "⚠️ Permission denied.", show_alert=True)
            return

        user_files_list = user_files.get(script_owner_id, [])
        if not any(f[0] == file_name for f in user_files_list):
            bot.answer_callback_query(call.id, "⚠️ File not found.", show_alert=True)
            check_files_callback(call)
            return

        user_folder = get_user_folder(script_owner_id)
        log_path = os.path.join(user_folder, f"{os.path.splitext(file_name)[0]}.log")
        if not os.path.exists(log_path):
            bot.answer_callback_query(call.id, f"⚠️ No logs for '{file_name}'.", show_alert=True)
            return

        bot.answer_callback_query(call.id)
        try:
            log_content = ""
            file_size = os.path.getsize(log_path)
            max_log_kb = 100
            max_tg_msg = 3500  # أقل من 4096 لترك مساحة للعنوان وعلامات الكود
            if file_size == 0:
                log_content = "(Log empty)"
            elif file_size > max_log_kb * 1024:
                with open(log_path, 'rb') as f:
                    f.seek(-max_log_kb * 1024, os.SEEK_END)
                    log_bytes = f.read()
                log_content = log_bytes.decode('utf-8', errors='ignore')
                log_content = f"(Last {max_log_kb} KB)\n...\n" + log_content
            else:
                with open(log_path, 'r', encoding='utf-8', errors='ignore') as f:
                    log_content = f.read()

            if len(log_content) > max_tg_msg:
                log_content = log_content[-max_tg_msg:]
                first_nl = log_content.find('\n')
                if first_nl != -1:
                    log_content = "...\n" + log_content[first_nl+1:]
                else:
                    log_content = "...\n" + log_content
            if not log_content.strip():
                log_content = "(No visible content)"

            safe_log = log_content.replace('`', "'")
            bot.send_message(chat_id_for_reply, f"📜 Logs for `{escape_md(file_name)}` (User `{script_owner_id}`):\n```\n{safe_log}\n```", parse_mode='Markdown')
            _crash_path = os.path.splitext(log_path)[0] + '.crash.log'
            if os.path.exists(_crash_path):
                with open(_crash_path, 'r', encoding='utf-8', errors='ignore') as _cf:
                    _crash_txt = _cf.read()
                _last = max(_crash_txt.rfind('===== 20'), 0)
                _crash_txt = _crash_txt[_last:].strip()[-3500:].replace('`', "'")
                if _crash_txt:
                    bot.send_message(chat_id_for_reply, f"💥 Last crash report:\n```\n{_crash_txt}\n```", parse_mode='Markdown')
        except Exception as e:
            logger.error(f"Error reading/sending log {log_path}: {e}", exc_info=True)
            bot.send_message(chat_id_for_reply, f"❌ Error reading log for `{file_name}`.")
    except (ValueError, IndexError) as e:
        logger.error(f"Error parsing logs callback '{call.data}': {e}")
        bot.answer_callback_query(call.id, "Error: Invalid logs command.", show_alert=True)
    except Exception as e:
        logger.error(f"Error in logs_bot_callback for '{call.data}': {e}", exc_info=True)
        bot.answer_callback_query(call.id, "Error fetching logs.", show_alert=True)

def speed_callback(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    start_cb_ping_time = time.time()
    try:
        bot.edit_message_text("🏃 Testing speed...", chat_id, call.message.message_id)
        bot.send_chat_action(chat_id, 'typing')
        response_time = round((time.time() - start_cb_ping_time) * 1000, 2)
        status = "🔓 Unlocked" if not bot_locked else "🔒 Locked"
        if user_id == OWNER_ID:
            user_level = "👑 Owner"
        elif user_id in admin_ids:
            user_level = "🛡️ Admin"
        elif user_id in user_subscriptions and user_subscriptions[user_id].get('expiry', datetime.min) > datetime.now():
            user_level = "⭐ Premium"
        else:
            user_level = "🆓 Free User"
        speed_msg = (f"⚡ Bot Speed & Status:\n\n⏱️ API Response Time: {response_time} ms\n"
                     f"🚦 Bot Status: {status}\n"
                     f"👤 Your Level: {user_level}")
        bot.answer_callback_query(call.id)
        bot.edit_message_text(speed_msg, chat_id, call.message.message_id, reply_markup=create_main_menu_inline(user_id))
    except Exception as e:
        logger.error(f"Error during speed test (cb): {e}", exc_info=True)
        bot.answer_callback_query(call.id, "Error in speed test.", show_alert=True)
        try:
            bot.edit_message_text("〽️ Main Menu", chat_id, call.message.message_id, reply_markup=create_main_menu_inline(user_id))
        except Exception:
            pass

def back_to_main_callback(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    file_limit = get_user_file_limit(user_id)
    current_files = get_user_file_count(user_id)
    limit_str = str(file_limit) if file_limit != float('inf') else "Unlimited"
    expiry_info = ""
    if user_id == OWNER_ID:
        user_status = "👑 Owner"
    elif user_id in admin_ids:
        user_status = "🛡️ Admin"
    elif user_id in user_subscriptions:
        expiry_date = user_subscriptions[user_id].get('expiry')
        if expiry_date and expiry_date > datetime.now():
            user_status = "⭐ Premium"
            days_left = (expiry_date - datetime.now()).days
            expiry_info = f"\n⏳ Subscription expires in: {days_left} days"
        else:
            user_status = "🆓 Free User (Expired Sub)"
    else:
        user_status = "🆓 Free User"
    main_menu_text = (f"〽️ Welcome back, {escape_md(call.from_user.first_name)}!\n\n🆔 ID: `{user_id}`\n"
                      f"🔰 Status: {user_status}{expiry_info}\n📁 Files: {current_files} / {limit_str}\n\n"
                      f"👇 Use buttons or type commands.")
    try:
        bot.answer_callback_query(call.id)
        bot.edit_message_text(main_menu_text, chat_id, call.message.message_id,
                              reply_markup=create_main_menu_inline(user_id), parse_mode='Markdown')
    except telebot.apihelper.ApiTelegramException as e:
        if "message is not modified" in str(e):
            logger.warning("Msg not modified (back_to_main).")
        else:
            logger.error(f"API error on back_to_main: {e}")
    except Exception as e:
        logger.error(f"Error handling back_to_main: {e}", exc_info=True)

# --- Admin Callback Implementations (for Inline Buttons) ---
def subscription_management_callback(call):
    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_text("💳 Subscription Management\nSelect action:",
                              call.message.chat.id, call.message.message_id, reply_markup=create_subscription_menu(call.from_user.id))
    except Exception as e:
        logger.error(f"Error showing sub menu: {e}")

def stats_callback(call):
    bot.answer_callback_query(call.id)
    _logic_statistics(call.message)
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id,
                                      reply_markup=create_main_menu_inline(call.from_user.id))
    except Exception as e:
        logger.error(f"Error updating menu after stats_callback: {e}")


def lock_bot_callback(call):
    global bot_locked
    bot_locked = True
    logger.warning(f"Bot locked by Admin {call.from_user.id}")
    bot.answer_callback_query(call.id, "🔒 Bot locked.")
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=create_main_menu_inline(call.from_user.id))
    except Exception as e:
        logger.error(f"Error updating menu (lock): {e}")

def unlock_bot_callback(call):
    global bot_locked
    bot_locked = False
    logger.warning(f"Bot unlocked by Admin {call.from_user.id}")
    bot.answer_callback_query(call.id, "🔓 Bot unlocked.")
    try:
        bot.edit_message_reply_markup(call.message.chat.id, call.message.message_id, reply_markup=create_main_menu_inline(call.from_user.id))
    except Exception as e:
        logger.error(f"Error updating menu (unlock): {e}")

def run_all_scripts_callback(call):
    _logic_run_all_scripts(call)


def broadcast_init_callback(call):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, "📢 Send message to broadcast.\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_broadcast_message)

def process_broadcast_message(message):
    user_id = message.from_user.id
    if user_id not in admin_ids:
        bot.reply_to(message, "⚠️ Not authorized.")
        return
    if message.text and message.text.lower() == '/cancel':
        bot.reply_to(message, "Broadcast cancelled.")
        return

    broadcast_content = message.text
    if not broadcast_content and not (message.photo or message.video or message.document or message.sticker or message.voice or message.audio):
        bot.reply_to(message, "⚠️ Cannot broadcast empty message. Send text or media, or /cancel.")
        msg = bot.send_message(message.chat.id, "📢 Send broadcast message or /cancel.")
        bot.register_next_step_handler(msg, process_broadcast_message)
        return

    target_count = len(active_users)
    markup = types.InlineKeyboardMarkup()
    markup.row(types.InlineKeyboardButton("✅ Confirm & Send", callback_data=f"confirm_broadcast_{message.message_id}"),
               types.InlineKeyboardButton("❌ Cancel", callback_data="cancel_broadcast"))

    preview_text = (broadcast_content[:1000].strip() if broadcast_content else "(Media message)").replace('`', "'")
    bot.reply_to(message, f"⚠️ Confirm Broadcast:\n\n```\n{preview_text}\n```\n"
                          f"To {target_count} users. Sure?", reply_markup=markup, parse_mode='Markdown')

def handle_confirm_broadcast(call):
    user_id = call.from_user.id
    chat_id = call.message.chat.id
    if user_id not in admin_ids:
        bot.answer_callback_query(call.id, "⚠️ Admin only.", show_alert=True)
        return
    try:
        original_message = call.message.reply_to_message
        if not original_message:
            raise ValueError("Could not retrieve original message.")

        broadcast_text = None
        broadcast_photo_id = None
        broadcast_video_id = None

        if original_message.text:
            broadcast_text = original_message.text
        elif original_message.photo:
            broadcast_photo_id = original_message.photo[-1].file_id
        elif original_message.video:
            broadcast_video_id = original_message.video.file_id
        else:
            raise ValueError("Message has no text or supported media for broadcast.")

        bot.answer_callback_query(call.id, "🚀 Starting broadcast...")
        bot.edit_message_text(f"📢 Broadcasting to {len(active_users)} users...",
                              chat_id, call.message.message_id, reply_markup=None)
        thread = threading.Thread(target=execute_broadcast, args=(
            broadcast_text, broadcast_photo_id, broadcast_video_id,
            original_message.caption if (broadcast_photo_id or broadcast_video_id) else None,
            chat_id))
        thread.start()
    except ValueError as ve:
        logger.error(f"Error retrieving msg for broadcast confirm: {ve}")
        bot.edit_message_text(f"❌ Error starting broadcast: {ve}", chat_id, call.message.message_id, reply_markup=None)
    except Exception as e:
        logger.error(f"Error in handle_confirm_broadcast: {e}", exc_info=True)
        bot.edit_message_text("❌ Unexpected error during broadcast confirm.", chat_id, call.message.message_id, reply_markup=None)

def handle_cancel_broadcast(call):
    bot.answer_callback_query(call.id, "Broadcast cancelled.")
    bot.delete_message(call.message.chat.id, call.message.message_id)
    if call.message.reply_to_message:
        try:
            bot.delete_message(call.message.chat.id, call.message.reply_to_message.message_id)
        except:
            pass


def execute_broadcast(broadcast_text, photo_id, video_id, caption, admin_chat_id):
    sent_count = 0
    failed_count = 0
    blocked_count = 0
    start_exec_time = time.time()
    users_to_broadcast = list(active_users)
    total_users = len(users_to_broadcast)
    logger.info(f"Executing broadcast to {total_users} users.")
    batch_size = 25
    delay_batches = 1.5

    for i, user_id_bc in enumerate(users_to_broadcast):
        try:
            if broadcast_text:
                bot.send_message(user_id_bc, broadcast_text, parse_mode='Markdown')
            elif photo_id:
                bot.send_photo(user_id_bc, photo_id, caption=caption, parse_mode='Markdown' if caption else None)
            elif video_id:
                bot.send_video(user_id_bc, video_id, caption=caption, parse_mode='Markdown' if caption else None)
            sent_count += 1
        except telebot.apihelper.ApiTelegramException as e:
            err_desc = str(e).lower()
            if any(s in err_desc for s in ["bot was blocked", "user is deactivated", "chat not found", "kicked from", "restricted"]):
                logger.warning(f"Broadcast failed to {user_id_bc}: User blocked/inactive.")
                blocked_count += 1
            elif "flood control" in err_desc or "too many requests" in err_desc:
                retry_after = 5
                match = re.search(r"retry after (\d+)", err_desc)
                if match:
                    retry_after = int(match.group(1)) + 1
                logger.warning(f"Flood control. Sleeping {retry_after}s...")
                time.sleep(retry_after)
                try:
                    if broadcast_text:
                        bot.send_message(user_id_bc, broadcast_text, parse_mode='Markdown')
                    elif photo_id:
                        bot.send_photo(user_id_bc, photo_id, caption=caption, parse_mode='Markdown' if caption else None)
                    elif video_id:
                        bot.send_video(user_id_bc, video_id, caption=caption, parse_mode='Markdown' if caption else None)
                    sent_count += 1
                except Exception as e_retry:
                    logger.error(f"Broadcast retry failed to {user_id_bc}: {e_retry}")
                    failed_count += 1
            else:
                logger.error(f"Broadcast failed to {user_id_bc}: {e}")
                failed_count += 1
        except Exception as e:
            logger.error(f"Unexpected error broadcasting to {user_id_bc}: {e}")
            failed_count += 1

        if (i + 1) % batch_size == 0 and i < total_users - 1:
            logger.info(f"Broadcast batch {i//batch_size + 1} sent. Sleeping {delay_batches}s...")
            time.sleep(delay_batches)
        elif i % 5 == 0:
            time.sleep(0.2)

    duration = round(time.time() - start_exec_time, 2)
    result_msg = (f"📢 Broadcast Complete!\n\n✅ Sent: {sent_count}\n❌ Failed: {failed_count}\n"
                  f"🚫 Blocked/Inactive: {blocked_count}\n👥 Targets: {total_users}\n⏱️ Duration: {duration}s")
    logger.info(result_msg)
    try:
        bot.send_message(admin_chat_id, result_msg)
    except Exception as e:
        logger.error(f"Failed to send broadcast result to admin {admin_chat_id}: {e}")

def admin_panel_callback(call):
    bot.answer_callback_query(call.id)
    try:
        bot.edit_message_text("👑 Admin Panel\nManage admins (Owner actions may be restricted).",
                              call.message.chat.id, call.message.message_id, reply_markup=create_admin_panel())
    except Exception as e:
        logger.error(f"Error showing admin panel: {e}")

def add_admin_init_callback(call):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, "👑 Enter User ID to promote to Admin.\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_add_admin_id)

def process_add_admin_id(message):
    owner_id_check = message.from_user.id
    if owner_id_check != OWNER_ID:
        bot.reply_to(message, "⚠️ Owner only.")
        return
    if message.text.lower() == '/cancel':
        bot.reply_to(message, "Admin promotion cancelled.")
        return
    try:
        new_admin_id = int(message.text.strip())
        if new_admin_id <= 0:
            raise ValueError("ID must be positive")
        if new_admin_id == OWNER_ID:
            bot.reply_to(message, "⚠️ Owner is already Owner.")
            return
        if new_admin_id in admin_ids:
            bot.reply_to(message, f"⚠️ User `{new_admin_id}` already Admin.")
            return
        add_admin_db(new_admin_id)
        logger.warning(f"Admin {new_admin_id} added by Owner {owner_id_check}.")
        bot.reply_to(message, f"✅ User `{new_admin_id}` promoted to Admin.")
        try:
            bot.send_message(new_admin_id, "🎉 Congrats! You are now an Admin.")
        except Exception as e:
            logger.error(f"Failed to notify new admin {new_admin_id}: {e}")
    except ValueError:
        bot.reply_to(message, "⚠️ Invalid ID. Send numerical ID or /cancel.")
        msg = bot.send_message(message.chat.id, "👑 Enter User ID to promote or /cancel.")
        bot.register_next_step_handler(msg, process_add_admin_id)
    except Exception as e:
        logger.error(f"Error processing add admin: {e}", exc_info=True)
        bot.reply_to(message, "Error.")

def remove_admin_init_callback(call):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, "👑 Enter User ID of Admin to remove.\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_remove_admin_id)

def process_remove_admin_id(message):
    owner_id_check = message.from_user.id
    if owner_id_check != OWNER_ID:
        bot.reply_to(message, "⚠️ Owner only.")
        return
    if message.text.lower() == '/cancel':
        bot.reply_to(message, "Admin removal cancelled.")
        return
    try:
        admin_id_remove = int(message.text.strip())
        if admin_id_remove <= 0:
            raise ValueError("ID must be positive")
        if admin_id_remove == OWNER_ID:
            bot.reply_to(message, "⚠️ Owner cannot remove self.")
            return
        if admin_id_remove not in admin_ids:
            bot.reply_to(message, f"⚠️ User `{admin_id_remove}` not Admin.")
            return
        if remove_admin_db(admin_id_remove):
            logger.warning(f"Admin {admin_id_remove} removed by Owner {owner_id_check}.")
            bot.reply_to(message, f"✅ Admin `{admin_id_remove}` removed.")
            try:
                bot.send_message(admin_id_remove, "ℹ️ You are no longer an Admin.")
            except Exception as e:
                logger.error(f"Failed to notify removed admin {admin_id_remove}: {e}")
        else:
            bot.reply_to(message, f"❌ Failed to remove admin `{admin_id_remove}`. Check logs.")
    except ValueError:
        bot.reply_to(message, "⚠️ Invalid ID. Send numerical ID or /cancel.")
        msg = bot.send_message(message.chat.id, "👑 Enter Admin ID to remove or /cancel.")
        bot.register_next_step_handler(msg, process_remove_admin_id)
    except Exception as e:
        logger.error(f"Error processing remove admin: {e}", exc_info=True)
        bot.reply_to(message, "Error.")

def list_admins_callback(call):
    bot.answer_callback_query(call.id)
    try:
        admin_list_str = "\n".join(f"- `{aid}` {'(Owner)' if aid == OWNER_ID else ''}" for aid in sorted(list(admin_ids)))
        if not admin_list_str:
            admin_list_str = "(No Owner/Admins configured!)"
        bot.edit_message_text(f"👑 Current Admins:\n\n{admin_list_str}", call.message.chat.id,
                              call.message.message_id, reply_markup=create_admin_panel(), parse_mode='Markdown')
    except Exception as e:
        logger.error(f"Error listing admins: {e}")

def add_subscription_init_callback(call):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, "💳 Enter User ID & days (e.g., `12345678 30`).\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_add_subscription_details)

def process_add_subscription_details(message):
    admin_id_check = message.from_user.id
    if admin_id_check not in admin_ids:
        bot.reply_to(message, "⚠️ Not authorized.")
        return
    if message.text.lower() == '/cancel':
        bot.reply_to(message, "Sub add cancelled.")
        return
    try:
        parts = message.text.split()
        if len(parts) != 2:
            raise ValueError("Incorrect format")
        sub_user_id = int(parts[0].strip())
        days = int(parts[1].strip())
        if sub_user_id <= 0 or days <= 0:
            raise ValueError("User ID/days must be positive")

        current_expiry = user_subscriptions.get(sub_user_id, {}).get('expiry')
        start_date_new_sub = datetime.now()
        if current_expiry and current_expiry > start_date_new_sub:
            start_date_new_sub = current_expiry
        new_expiry = start_date_new_sub + timedelta(days=days)
        save_subscription(sub_user_id, new_expiry)

        logger.info(f"Sub for {sub_user_id} by admin {admin_id_check}. Expiry: {new_expiry:%Y-%m-%d}")
        bot.reply_to(message, f"✅ Sub for `{sub_user_id}` by {days} days.\nNew expiry: {new_expiry:%Y-%m-%d}")
        try:
            bot.send_message(sub_user_id, f"🎉 Sub activated/extended by {days} days! Expires: {new_expiry:%Y-%m-%d}.")
        except Exception as e:
            logger.error(f"Failed to notify {sub_user_id} of new sub: {e}")
    except ValueError as e:
        bot.reply_to(message, f"⚠️ Invalid: {e}. Format: `ID days` or /cancel.")
        msg = bot.send_message(message.chat.id, "💳 Enter User ID & days, or /cancel.")
        bot.register_next_step_handler(msg, process_add_subscription_details)
    except Exception as e:
        logger.error(f"Error processing add sub: {e}", exc_info=True)
        bot.reply_to(message, "Error.")

def remove_subscription_init_callback(call):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, "💳 Enter User ID to remove sub.\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_remove_subscription_id)

def process_remove_subscription_id(message):
    admin_id_check = message.from_user.id
    if admin_id_check not in admin_ids:
        bot.reply_to(message, "⚠️ Not authorized.")
        return
    if message.text.lower() == '/cancel':
        bot.reply_to(message, "Sub removal cancelled.")
        return
    try:
        sub_user_id_remove = int(message.text.strip())
        if sub_user_id_remove <= 0:
            raise ValueError("ID must be positive")
        if sub_user_id_remove not in user_subscriptions:
            bot.reply_to(message, f"⚠️ User `{sub_user_id_remove}` no active sub in memory.")
            return
        remove_subscription_db(sub_user_id_remove)
        logger.warning(f"Sub removed for {sub_user_id_remove} by admin {admin_id_check}.")
        bot.reply_to(message, f"✅ Sub for `{sub_user_id_remove}` removed.")
        try:
            bot.send_message(sub_user_id_remove, "ℹ️ Your subscription removed by admin.")
        except Exception as e:
            logger.error(f"Failed to notify {sub_user_id_remove} of sub removal: {e}")
    except ValueError:
        bot.reply_to(message, "⚠️ Invalid ID. Send numerical ID or /cancel.")
        msg = bot.send_message(message.chat.id, "💳 Enter User ID to remove sub from, or /cancel.")
        bot.register_next_step_handler(msg, process_remove_subscription_id)
    except Exception as e:
        logger.error(f"Error processing remove sub: {e}", exc_info=True)
        bot.reply_to(message, "Error.")

def check_subscription_init_callback(call):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, "💳 Enter User ID to check sub.\n/cancel to abort.")
    bot.register_next_step_handler(msg, process_check_subscription_id)

def process_check_subscription_id(message):
    admin_id_check = message.from_user.id
    if admin_id_check not in admin_ids:
        bot.reply_to(message, "⚠️ Not authorized.")
        return
    if message.text.lower() == '/cancel':
        bot.reply_to(message, "Sub check cancelled.")
        return
    try:
        sub_user_id_check = int(message.text.strip())
        if sub_user_id_check <= 0:
            raise ValueError("ID must be positive")
        if sub_user_id_check in user_subscriptions:
            expiry_dt = user_subscriptions[sub_user_id_check].get('expiry')
            if expiry_dt:
                if expiry_dt > datetime.now():
                    days_left = (expiry_dt - datetime.now()).days
                    bot.reply_to(message, f"✅ User `{sub_user_id_check}` active sub.\nExpires: {expiry_dt:%Y-%m-%d %H:%M:%S} ({days_left} days left).")
                else:
                    bot.reply_to(message, f"⚠️ User `{sub_user_id_check}` expired sub (On: {expiry_dt:%Y-%m-%d %H:%M:%S}).")
                    remove_subscription_db(sub_user_id_check)
            else:
                bot.reply_to(message, f"⚠️ User `{sub_user_id_check}` in sub list, but expiry missing. Re-add if needed.")
        else:
            bot.reply_to(message, f"ℹ️ User `{sub_user_id_check}` no active sub record.")
    except ValueError:
        bot.reply_to(message, "⚠️ Invalid ID. Send numerical ID or /cancel.")
        msg = bot.send_message(message.chat.id, "💳 Enter User ID to check, or /cancel.")
        bot.register_next_step_handler(msg, process_check_subscription_id)
    except Exception as e:
        logger.error(f"Error processing check sub: {e}", exc_info=True)
        bot.reply_to(message, "Error.")

# --- 👑 أزرار المالك (خطوة بخطوة) ---
def _owner_prompt(call, text, handler):
    bot.answer_callback_query(call.id)
    msg = bot.send_message(call.message.chat.id, text)
    bot.register_next_step_handler(msg, handler)

def owner_set_days_init_callback(call):
    _owner_prompt(call, "📅 أرسل: `ID أيام`\nمثال: `12345678 30` (يضبط المتبقي = 30 يوم)\n"
                        "`12345678 0` يلغي الاشتراك. للإضافة/الخصم استخدم /adddays\n/cancel للإلغاء",
                  process_owner_set_days)

def process_owner_set_days(message):
    if message.from_user.id != OWNER_ID: return
    if (message.text or '').lower() == '/cancel':
        bot.reply_to(message, "تم الإلغاء.")
        return
    try:
        parts = (message.text or '').split()
        if len(parts) != 2: raise ValueError
        bot.reply_to(message, owner_set_days(int(parts[0]), int(parts[1])))
    except ValueError:
        bot.reply_to(message, "⚠️ الصيغة: ID أيام (مثال: 12345678 30) أو /cancel")
        msg = bot.send_message(message.chat.id, "📅 أرسل: ID أيام")
        bot.register_next_step_handler(msg, process_owner_set_days)

def owner_set_files_init_callback(call):
    _owner_prompt(call, "📁 أرسل: `ID عدد`\nمثال: `12345678 10`\n"
                        "`12345678 unlimited` بدون حد | `12345678 default` رجوع للافتراضي\n/cancel للإلغاء",
                  process_owner_set_files)

def process_owner_set_files(message):
    if message.from_user.id != OWNER_ID: return
    if (message.text or '').lower() == '/cancel':
        bot.reply_to(message, "تم الإلغاء.")
        return
    try:
        parts = (message.text or '').split()
        if len(parts) != 2: raise ValueError
        bot.reply_to(message, owner_set_files(int(parts[0]), parts[1]))
    except ValueError:
        bot.reply_to(message, "⚠️ الصيغة: ID عدد|unlimited|default أو /cancel")
        msg = bot.send_message(message.chat.id, "📁 أرسل: ID عدد")
        bot.register_next_step_handler(msg, process_owner_set_files)

def owner_user_info_init_callback(call):
    _owner_prompt(call, "ℹ️ أرسل ID المستخدم.\n/cancel للإلغاء", process_owner_user_info)

def process_owner_user_info(message):
    if message.from_user.id != OWNER_ID: return
    if (message.text or '').lower() == '/cancel':
        bot.reply_to(message, "تم الإلغاء.")
        return
    try:
        bot.reply_to(message, owner_user_info(int((message.text or '').strip())))
    except ValueError:
        bot.reply_to(message, "⚠️ أرسل ID رقمي أو /cancel")
        msg = bot.send_message(message.chat.id, "ℹ️ أرسل ID المستخدم")
        bot.register_next_step_handler(msg, process_owner_user_info)

# --- End Callback Query Handlers ---

# --- Cleanup Function ---
def cleanup():
    logger.warning("Shutdown. Cleaning up processes...")
    script_keys_to_stop = list(bot_scripts.keys())
    if not script_keys_to_stop:
        logger.info("No scripts running. Exiting.")
        return
    logger.info(f"Stopping {len(script_keys_to_stop)} scripts...")
    for key in script_keys_to_stop:
        if key in bot_scripts:
            logger.info(f"Stopping: {key}")
            kill_process_tree(bot_scripts[key])
        else:
            logger.info(f"Script {key} already removed.")
    logger.warning("Cleanup finished.")

atexit.register(cleanup)

def _crash_monitor():
    """Every 30s check hosted scripts; a script that died by itself gets a crash report."""
    while True:
        time.sleep(30)
        for _key in list(bot_scripts.keys()):
            _info = bot_scripts.get(_key)
            if not _info:
                continue
            try:
                is_bot_running(_info.get('script_owner_id'), _info.get('file_name'))
            except Exception as e:
                logger.error(f"Crash monitor error for {_key}: {e}")

def _polling_watchdog():
    """If getUpdates has not succeeded for 3 minutes, polling is hung: restart the process."""
    while True:
        time.sleep(30)
        stale = time.time() - _last_poll_ok[0]
        if stale < 180:
            continue
        logger.error(f"Watchdog: no successful getUpdates for {int(stale)}s. Trying to restart polling...")
        try:
            bot.stop_polling()
        except Exception as e:
            logger.error(f"Watchdog stop_polling failed: {e}")
        time.sleep(30)
        if time.time() - _last_poll_ok[0] < 180:
            logger.info("Watchdog: polling recovered.")
            continue
        logger.error("Watchdog: polling still dead. Re-executing the process.")
        try:
            logging.shutdown()
        except Exception:
            pass
        os.execv(sys.executable, [sys.executable] + sys.argv)

# --- Main Execution ---
if __name__ == '__main__':
    logger.info("="*40 + "\n🤖 Bot Starting Up...\n" + f"🐍 Python: {sys.version.split()[0]}\n" +
                f"🔧 Base Dir: {BASE_DIR}\n📁 Upload Dir: {UPLOAD_BOTS_DIR}\n" +
                f"📊 Data Dir: {IROTECH_DIR}\n🔑 Owner ID: {OWNER_ID}\n🛡️ Admins: {admin_ids}\n" + "="*40)
    keep_alive()
    threading.Thread(target=_crash_monitor, daemon=True).start()
    threading.Thread(target=_polling_watchdog, daemon=True).start()
    threading.Thread(target=_restore_running_scripts, daemon=True).start()
    # إشعار للمالك عند كل تشغيل (يفيد لمعرفة إعادة التشغيل)
    try:
        bot.send_message(OWNER_ID, "✅ البوت اشتغل الآن\n🕒 " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    except Exception as e:
        logger.warning(f"تعذر إرسال إشعار التشغيل للمالك: {e}")
    logger.info("🚀 Starting polling...")
    _last_poll_ok[0] = time.time()
    while True:
        try:
            bot.infinity_polling(
                logger_level=logging.INFO,
                timeout=40,
                long_polling_timeout=25,
                interval=0,
            )
        except Exception as e:
            logger.error(f"Polling crashed: {e}. Restarting in 10s...", exc_info=True)
            time.sleep(10)
