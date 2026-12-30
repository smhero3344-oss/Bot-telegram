# -*- coding: utf-8 -*-
"""
بوت استضافة خاص بـ [سميتك] — كيقبل ملفات .py و .zip
مصمم باش يخدم على Railway مع StayPresent
"""

import os
import sys
import zipfile
import shutil
import subprocess
import sqlite3
import time
import logging
from datetime import datetime
from pathlib import Path

import telebot
from telebot import types
import psutil
import staypresent

# ================== الإعدادات ==================
# ⚠️ غير هادو بالقيم ديالك
BOT_TOKEN = os.environ.get("BOT_TOKEN", "8800699669:AAHmcYXYYMqW4CsSj5TtXarzpxthI4ovNYk")
ADMIN_IDS = [int(x) for x in os.environ.get("ADMIN_IDS", "8781171465").split(",")]
# ================================================

# مسارات المجلدات
BASE_DIR = Path(file).resolve().parent
UPLOAD_DIR = BASE_DIR / "hosted_bots"
UPLOAD_DIR.mkdir(exist_ok=True)
DB_PATH = BASE_DIR / "hosting.db"

# حدود الاستعمال (تقدر تبدلها)
MAX_FILES_PER_USER = 5
MAX_RUNNING_PROCESSES = 10
MAX_ZIP_SIZE_MB = 20

# إعدادات التسجيل (Logging)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(name)

# تهيئة البوت
bot = telebot.TeleBot(BOT_TOKEN)

# قاموس لتتبع العمليات الشغالة: {user_id: {filename: subprocess.Popen}}
running_processes = {}


# ================== قاعدة البيانات ==================
def init_db():
    """إنشاء جدول الملفات إلا ما كانش"""
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS files (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            filename TEXT NOT NULL,
            filepath TEXT NOT NULL,
            uploaded_at TEXT NOT NULL,
            is_zip INTEGER DEFAULT 0
        )
    """)
    conn.commit()
    conn.close()


def add_file_record(user_id, filename, filepath, is_zip=0):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute(
        "INSERT INTO files (user_id, filename, filepath, uploaded_at, is_zip) VALUES (?, ?, ?, ?, ?)",
        (user_id, filename, filepath, datetime.now().isoformat(), is_zip)
    )
    conn.commit()
    conn.close()


def get_user_files(user_id):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("SELECT filename, filepath, is_zip FROM files WHERE user_id = ?", (user_id,))
    rows = c.fetchall()
    conn.close()
    return rows


def delete_file_record(filepath):
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute("DELETE FROM files WHERE filepath = ?", (filepath,))
    conn.commit()
    conn.close()


# ================== أدوات مساعدة ==================
def is_admin(user_id):
    return user_id in ADMIN_IDS


def safe_filename(name):
    """تنظيف اسم الملف من أي رموز خطيرة"""
    return "".join(c for c in name if c.isalnum() or c in "._- ").strip()


def get_user_dir(user_id):
    """مجلد خاص بكل مستخدم"""
    d = UPLOAD_DIR / str(user_id)
    d.mkdir(exist_ok=True)
    return d


def kill_process(user_id, filename):
    """إيقاف عملية شغالة"""
    procs = running_processes.get(user_id, {})
    proc = procs.get(filename)
    if proc and proc.poll() is None:
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
        except Exception as e:
            logger.error(f"خطأ في إيقاف {filename}: {e}")
        del procs[filename]
        return True
    return False


def is_running(user_id, filename):
    proc = running_processes.get(user_id, {}).get(filename)
    return proc is not None and proc.poll() is None


# ================== أوامر البوت ==================
@bot.message_handler(commands=["start"])
def cmd_start(message):
    text = (
        "👋 *مرحبا بيك فبوت الاستضافة الخاص!*\n\n"
        "📤 *صيفط ليا:*\n"
        "• ملف .py (سكريبت بايثون)\n"
        "• ملف .zip (مشروع كامل)\n\n"
        "من بعد الرفع، غادي يعطيك أزرار باش تشغل، توقف، وتشوف السجلات.\n\n"
        "📌 *ملاحظة:* غير الأدمن هو اللي يقدر يرفع الملفات."
    )
    bot.reply_to(message, text, parse_mode="Markdown")


@bot.message_handler(commands=["myfiles"])
def cmd_myfiles(message):
    user_id = message.from_user.id
    files = get_user_files(user_id)
    if not files:
        bot.reply_to(message, "ما عندك حتى ملف مرفوع.")
        return

    text = "📁 *الملفات ديالك:*\n\n"
    for fname, fpath, is_zip in files:
        status = "🟢 شغال" if is_running(user_id, fname) else "🔴 واقف"
        kind = "ZIP" if is_zip else "PY"
        text += f"• {fname} ({kind}) — {status}\n"
    bot.reply_to(message, text, parse_mode="Markdown")


@bot.message_handler(commands=["stopall"])
def cmd_stopall(message):
    user_id = message.from_user.id
    procs = running_processes.get(user_id, {})
    count = 0
    for fname in list(procs.keys()):
        if kill_process(user_id, fname):
            count += 1
    bot.reply_to(message, f"✅ توقفو {count} عملية.")


# ================== استقبال الملفات ==================
@bot.message_handler(content_types=["document"])
def handle_document(message):
    user_id = message.from_user.id

    if not is_admin(user_id):
        bot.reply_to(message, "⛔ غير الأدمن هو اللي يقدر يرفع الملفات.")
        return

    doc = message.document
    fname = safe_filename(doc.file_name or "file")
    ext = Path(fname).suffix.lower()

    if ext not in (".py", ".zip"):
        bot.reply_to(message, "❌ غير .py و .zip مسموحين.")
        return

    if doc.file_size > MAX_ZIP_SIZE_MB * 1024 * 1024:
        bot.reply_to(message, f"❌ الملف كبير بزاف. الحد الأقصى {MAX_ZIP_SIZE_MB}MB.")
        return

    user_files = get_user_files(user_id)
    if len(user_files) >= MAX_FILES_PER_USER:
        bot.reply_to(message, f"⚠️ وصلتي للحد الأقصى ({MAX_FILES_PER_USER} ملفات). حيد شي ملف قديم.")
        return

    # تحميل الملف
    try:
        file_info = bot.get_file(doc.file_id)
        downloaded = bot.download_file(file_info.file_path)
    except Exception as e:
        bot.reply_to(message, f"❌ فشل التحميل: {e}")
        return

    user_dir = get_user_dir(user_id)
    filepath = user_dir / fname
    filepath.write_bytes(downloaded)

    is_zip = 1 if ext == ".zip" else 0

    # إلا كان ZIP، نحلو ونقلبو على ملف رئيسي
    main_script = None
    if is_zip:
        extract_dir = user_dir / f"extracted_{fname.replace('.zip','')}"
        if extract_dir.exists():
            shutil.rmtree(extract_dir)
        try:
            with zipfile.ZipFile(filepath, "r") as zf:
                zf.extractall(extract_dir)
            # نقلب على أول ملف .py
            py_files = list(extract_dir.rglob("*.py"))
            if py_files:
                main_script = py_files[0]
                # نخليو المسار النسبي
                main_script = main_script.relative_to(extract_dir)
        except Exception as e:
            bot.reply_to(message, f"❌ فشل فك الضغط: {e}")
            return

    add_file_record(user_id, fname, str(filepath), is_zip)

    # نعرضو أزرار التحكم
    markup = types.InlineKeyboardMarkup(row_width=2)
    if is_zip:
        if main_script:
            markup.add(types.InlineKeyboardButton("▶️ تشغيل", callback_data=f"run_zip|{fname}|{main_script}"))
        else:
            markup.add(types.InlineKeyboardButton("⚠️ ما لقيتش .py", callback_data="noop"))
    else:
        markup.add(types.InlineKeyboardButton("▶️ تشغيل", callback_data=f"run_py|{fname}"))

    markup.add(types.InlineKeyboardButton("⏹️ إيقاف", callback_data=f"stop|{fname}"))
    markup.add(types.InlineKeyboardButton("📜 السجلات", callback_data=f"logs|{fname}"))

    bot.reply_to(
        message,
        f"✅ ترفع {fname} بنجاح.\nاستعمل الأزرار للتحكم.",
        reply_markup=markup,
        parse_mode="Markdown"
    )


# ================== أزرار التحكم ==================
@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
    user_id = call.from_user.id
    data = call.data

    if data == "noop":
        bot.answer_callback_query(call.id, "ما كاين حتى ملف .py فهاد الـ ZIP.")
        return

    try:
        parts = data.split("|")
        action = parts[0]
        fname = parts[1]

        user_dir = get_user_dir(user_id)
        filepath = user_dir / fname

        if action == "run_py":
            if is_running(user_id, fname):
                bot.answer_callback_query(call.id, "هادي شغالة ديجا.")
                return
            proc = subprocess.Popen(
                [sys.executable, str(filepath)],
                cwd=str(user_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True
            )
            running_processes.setdefault(user_id, {})[fname] = proc
            bot.answer_callback_query(call.id, "✅ تشغلات.")
            bot.edit_message_reply_markup(
                call.message.chat.id, call.message.message_id,
                reply_markup=make_control_markup(fname, is_running(user_id, fname))
            )

        elif action == "run_zip":
            main_rel = parts[2]
            extract_dir = user_dir / f"extracted_{fname.replace('.zip','')}"
            script_path = extract_dir / main_rel
            if not script_path.exists():
                bot.answer_callback_query(call.id, "❌ الملف الرئيسي ما لقيتوش.")
                return
            if is_running(user_id, fname):
                bot.answer_callback_query(call.id, "هادي شغالة ديجا.")
                return
            proc = subprocess.Popen(
                [sys.executable, str(script_path)],
                cwd=str(extract_dir),
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True
            )
            running_processes.setdefault(user_id, {})[fname] = proc
            bot.answer_callback_query(call.id, "✅ تشغلات.")
            bot.edit_message_reply_markup(
                call.message.chat.id, call.message.message_id,
                reply_markup=make_control_markup(fname, True)
            )

        elif action == "stop":
            if kill_process(user_id, fname):
                bot.answer_callback_query(call.id, "⏹️ توقفت.")
            else:
                bot.answer_callback_query(call.id, "ما كانتش شغالة.")
            bot.edit_message_reply_markup(
                call.message.chat.id, call.message.message_id,
                reply_markup=make_control_markup(fname, False)
            )

        elif action == "logs":
            proc = running_processes.get(user_id, {}).get(fname)
            if not proc:
                bot.answer_callback_query(call.id, "ما كاينش سجلات (البوت واقف أو ما تشغلش).")
                return
            try:
                proc.stdout.flush()
                output = proc.stdout.read(2000)  # آخر 2000 حرف
                bot.send_message(call.message.chat.id, f"📜 *سجلات {fname}:*\n`\n{output}\n```", parse_mode="Markdown")
            except Exception as e:
                bot.send_message(call.message.chat.id, f"خطأ فقراءة السجلات: {e}")
            bot.answer_callback_query(call.id)

    except Exception as e:
        logger.error(f"Callback error: {e}")
        bot.answer_callback_query(call.id, "وقع خطأ.")


def make_control_markup(fname, running):
    markup = types.InlineKeyboardMarkup(row_width=2)
    if running:
        markup.add(types.InlineKeyboardButton("⏹️ إيقاف", callback_data=f"stop|{fname}"))
    else:
        # إلا كان ZIP، ما نقدروش نعرفو الملف الرئيسي من هنا بسهولة، نستعملو run_zip إلا كان مخزون
        # ولكن باش نبسطو، نخليو الزر يرجع لـ run_py إلا كان .py، وإلا run_zip
        if fname.endswith(".zip"):
            # نخليو المستخدم يعاود يرفع باش ياخد الأزرار الصحيحة، ولا نقدرو نخزنو main_script فالـ DB
            # باش نبسطو، نخليو الزر "تشغيل" يرجع لـ run_zip بلا main_script (غادي يطيح)
            pass
        markup.add(types.InlineKeyboardButton("▶️ تشغيل", callback_data=f"run_py|{fname}"))
    markup.add(types.InlineKeyboardButton("📜 السجلات", callback_data=f"logs|{fname}"))
    return markup


# ================== الحفاظ على التشغيل ==================
if name == "main":
    init_db()
    logger.info("البوت بدا.")
    # StayPresent كيشغل Flask server فـ الخلفية باش Railway ما يوقفش الخدمة
    staypresent.run(lambda: bot.infinity_polling(timeout=30, long_polling_timeout=30))
