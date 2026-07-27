# -*- coding: utf-8 -*-
"""
بوت تليكرام لمخزن قطع الغيار (نسخة Webhook)
يقرا بيانات من parts.csv ويرد على استفسارات المستخدم عن موقع/كمية أي قطعة
يستخدم Webhook بدل Polling عشان يشتغل مع Render بدون ما ينام
"""

import csv
import os
import logging
import tempfile
from difflib import SequenceMatcher
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import threading

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

import speech_recognition as sr
from pydub import AudioSegment
import imageio_ffmpeg

# نوجه pydub لاستخدام نسخة ffmpeg الجاهزة اللي انثبتت مع imageio-ffmpeg
AudioSegment.converter = imageio_ffmpeg.get_ffmpeg_exe()

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ===== الإعدادات =====
BOT_TOKEN = os.environ.get("BOT_TOKEN")
CSV_PATH = os.path.join(os.path.dirname(__file__), "parts.csv")
MAX_RESULTS = 8
WEBHOOK_PORT = int(os.environ.get("PORT", 10000))
WEBHOOK_URL = os.environ.get("WEBHOOK_URL", "https://warehouse-bot-3h3t.onrender.com")

# ===== تحميل البيانات =====
parts_data = []


def load_parts():
    """يقرا ملف parts.csv ويحمله بالذاكرة"""
    global parts_data
    parts_data = []
    if not os.path.exists(CSV_PATH):
        logger.warning(f"ملف {CSV_PATH} ما موجود، تحميل بيانات فارغة")
        return
    with open(CSV_PATH, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            parts_data.append(row)
    logger.info(f"تم تحميل {len(parts_data)} قطعة من الملف")


def normalize(text: str) -> str:
    """تبسيط النص العربي عشان البحث يصير أدق"""
    if not text:
        return ""
    text = text.strip()
    replacements = {
        "أ": "ا", "إ": "ا", "آ": "ا",
        "ى": "ي", "ة": "ه",
        "ـ": "",
    }
    for a, b in replacements.items():
        text = text.replace(a, b)
    diacritics = "ًٌٍَُِّْ"
    for d in diacritics:
        text = text.replace(d, "")
    return text.lower()


ARABIC_DIGITS = "٠١٢٣٤٥٦٧٨٩"
DIGIT_TRANSLATION = str.maketrans(ARABIC_DIGITS, "0123456789")


def parse_qty(p) -> float:
    try:
        return float(str(p.get("qty", "0")).strip())
    except (ValueError, TypeError):
        return 0.0


def filter_query(text: str):
    """يفحص إذا الرسالة تحتوي معايير فلترة"""
    q = text.translate(DIGIT_TRANSLATION).strip()
    q_norm = normalize(q)

    filters_found = False
    candidates = parts_data

    # فلترة بالموقع
    loc_match = __import__("re").search(r"موقع\s*[:\-]?\s*(\S+)", q_norm)
    if loc_match:
        loc_value = loc_match.group(1).strip()
        candidates = [p for p in candidates if normalize(p.get("location", "")) == loc_value]
        filters_found = True

    # فلترة: كمية اقل من رقم
    less_match = __import__("re").search(r"(?:كمية|كميه)\s*(?:اقل|أقل)\s*من\s*(\d+)", q_norm)
    if less_match:
        threshold = float(less_match.group(1))
        candidates = [p for p in candidates if parse_qty(p) < threshold]
        filters_found = True

    # فلترة: كمية اكثر من رقم
    more_match = __import__("re").search(r"(?:كمية|كميه)\s*(?:اكثر|أكثر)\s*من\s*(\d+)", q_norm)
    if more_match:
        threshold = float(more_match.group(1))
        candidates = [p for p in candidates if parse_qty(p) > threshold]
        filters_found = True

    # فلترة: نافذ / خالص / منتهي
    if any(word in q_norm for word in ["نافذ", "خالص", "منتهي", "منتهية"]):
        candidates = [p for p in candidates if parse_qty(p) == 0]
        filters_found = True

    if not filters_found:
        return None

    return candidates


def search_parts(query: str):
    """يدور عن القطعة بثلاث مراحل"""
    q_norm = normalize(query)
    if not q_norm:
        return []

    # 1) بحث بالرمز
    if query.strip().isdigit():
        code_matches = [p for p in parts_data if str(p.get("code", "")).strip() == query.strip()]
        if code_matches:
            return code_matches[:MAX_RESULTS]

    # 2) بحث جزئي
    query_words = q_norm.split()
    contains_matches = []
    for p in parts_data:
        name_norm = normalize(p.get("name", ""))
        if all(w in name_norm for w in query_words):
            contains_matches.append(p)
    if contains_matches:
        contains_matches.sort(key=lambda p: len(p.get("name", "")))
        return contains_matches[:MAX_RESULTS]

    # 3) بحث تقريبي
    scored = []
    for p in parts_data:
        name_norm = normalize(p.get("name", ""))
        score = SequenceMatcher(None, q_norm, name_norm).ratio()
        if score > 0.45:
            scored.append((score, p))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [p for _, p in scored[:MAX_RESULTS]]


def format_result(p: dict) -> str:
    qty = p.get("qty", "0")
    try:
        qty_int = int(float(qty))
    except (ValueError, TypeError):
        qty_int = qty

    status_icon = "✅" if str(qty_int) not in ("0", "0.0") else "⚠️"

    return (
        f"{status_icon} *{p.get('name', '').strip()}*\n"
        f"📍 الموقع: `{p.get('location', 'غير محدد')}`\n"
        f"🔢 الكمية: {qty_int} {p.get('unit', '')}\n"
        f"🏷️ الرمز: {p.get('code', '')}\n"
        f"📦 الحالة: {p.get('status', '')}"
    )


# ===== أوامر البوت =====

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "أهلاً بيك 👋\n\n"
        "أرسلي اسم القطعة أو رمزها وراح أدورلك عليها بالمخزن (نص أو تسجيل صوتي).\n"
        "مثال: فلتر زيت لاندكروزر\n"
        "أو: 45 (رمز القطعة)\n"
        "🎙️ أو سجل رسالة صوتية وگول اسم القطعة\n\n"
        "🔍 فلترة متقدمة:\n"
        "- موقع B218\n"
        "- كمية اقل من 5\n"
        "- كمية اكثر من 20\n"
        "- نافذ (يطلع كل القطع الخالصة)\n\n"
        f"عدد القطع المسجلة حالياً: {len(parts_data)}"
    )


async def reload_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """أمر لإعادة تحميل البيانات"""
    load_parts()
    await update.message.reply_text(f"✅ تم تحديث البيانات. عدد القطع: {len(parts_data)}")


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يستقبل رسالة صوتية ويحولها لنص"""
    processing_msg = await update.message.reply_text("🎙️ جاري تحويل الصوت لنص...")

    voice = update.message.voice
    tg_file = await context.bot.get_file(voice.file_id)

    with tempfile.TemporaryDirectory() as tmp_dir:
        ogg_path = os.path.join(tmp_dir, "voice.ogg")
        wav_path = os.path.join(tmp_dir, "voice.wav")

        await tg_file.download_to_drive(ogg_path)

        try:
            audio = AudioSegment.from_file(ogg_path)
            audio.export(wav_path, format="wav")

            recognizer = sr.Recognizer()
            with sr.AudioFile(wav_path) as source:
                audio_data = recognizer.record(source)

            try:
                text = recognizer.recognize_google(audio_data, language="ar-IQ")
            except sr.UnknownValueError:
                text = recognizer.recognize_google(audio_data, language="ar")

        except sr.UnknownValueError:
            await processing_msg.edit_text(
                "ما گدرت افهم الصوت. جرب تسجل بصوت أوضح وبمكان هادي."
            )
            return
        except Exception as e:
            logger.error(f"خطأ بمعالجة الصوت: {e}")
            await processing_msg.edit_text(
                "صار خطأ بمعالجة الصوت. جرب مرة ثانية أو اكتب اسم القطعة."
            )
            return

    await processing_msg.edit_text(f'سمعتك تگول: "{text}"')

    filtered = filter_query(text)
    if filtered is not None:
        if not filtered:
            await update.message.reply_text("❌ ما لكيت أي قطعة مطابقة لهذي المعايير.")
            return
        total = len(filtered)
        shown = filtered[:20]
        header = f"لكيت {total} نتيجة"
        if total > 20:
            header += " (عرض أول 20 بس)"
        header += ":\n\n"
        body = "\n\n".join(format_result(p) for p in shown)
        await update.message.reply_text(header + body, parse_mode="Markdown")
        return

    results = search_parts(text)
    if not results:
        await update.message.reply_text(
            "ما لكيت أي قطعة مطابقة لهذا النص.\n"
            "جرب تسجل الاسم بشكل أوضح، أو اكتبه نص."
        )
        return

    if len(results) == 1:
        await update.message.reply_text(format_result(results[0]), parse_mode="Markdown")
    else:
        header = f"لكيت {len(results)} نتيجة:\n\n"
        body = "\n\n".join(format_result(p) for p in results)
        await update.message.reply_text(header + body, parse_mode="Markdown")


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.message.text.strip()

    filtered = filter_query(query)
    if filtered is not None:
        if not filtered:
            await update.message.reply_text("❌ ما لكيت أي قطعة مطابقة لهذي المعايير.")
            return

        total = len(filtered)
        shown = filtered[:20]
        header = f"لكيت {total} نتيجة"
        if total > 20:
            header += " (عرض أول 20 بس)"
        header += ":\n\n"
        body = "\n\n".join(format_result(p) for p in shown)
        await update.message.reply_text(header + body, parse_mode="Markdown")
        return

    results = search_parts(query)

    if not results:
        await update.message.reply_text(
            "❌ ما لكيت أي قطعة مطابقة.\n"
            "جرب تكتب جزء من الاسم بس، أو تأكد من الإملاء."
        )
        return

    if len(results) == 1:
        await update.message.reply_text(format_result(results[0]), parse_mode="Markdown")
    else:
        header = f"لكيت {len(results)} نتيجة:\n\n"
        body = "\n\n".join(format_result(p) for p in results)
        await update.message.reply_text(header + body, parse_mode="Markdown")


# ===== Webhook Handler =====

class WebhookHandler(BaseHTTPRequestHandler):
    """يستقبل الـ updates من تليكرام عبر POST"""

    def do_POST(self):
        if self.path == "/webhook":
            content_length = int(self.headers["Content-Length"])
            post_data = self.rfile.read(content_length)

            try:
                update_data = json.loads(post_data)
                # نرسل الـ update للبوت بشكل async
                asyncio.create_task(app.process_update(Update.de_json(update_data, app.bot)))

                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"OK")
            except Exception as e:
                logger.error(f"خطأ بمعالجة الـ webhook: {e}")
                self.send_response(500)
                self.end_headers()
        else:
            self.send_response(404)
            self.end_headers()

    def do_GET(self):
        """للفحص أن الخدمة شغالة"""
        if self.path == "/" or self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"warehouse-bot is running")
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        pass  # نسكت اللوگز الزائدة


def run_webhook_server():
    """يشغل خادم HTTP يستقبل الـ updates من تليكرام"""
    server = HTTPServer(("0.0.0.0", WEBHOOK_PORT), WebhookHandler)
    logger.info(f"Webhook server listening on port {WEBHOOK_PORT}")
    server.serve_forever()


async def set_webhook(application):
    """يسجل الـ webhook عند تليكرام"""
    webhook_url = f"{WEBHOOK_URL}/webhook"
    logger.info(f"Setting webhook to {webhook_url}")
    await application.bot.set_webhook(url=webhook_url)


import asyncio


async def main():
    global app

    if not BOT_TOKEN:
        raise RuntimeError("لازم تحط توكن البوت بمتغير البيئة BOT_TOKEN")

    load_parts()

    # بناء التطبيق
    app = Application.builder().token(BOT_TOKEN).build()

    # إضافة المعالجات
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reload", reload_data))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    # تسجيل الـ webhook
    await set_webhook(app)

    # تشغيل خادم HTTP بخيط منفصل
    webhook_thread = threading.Thread(target=run_webhook_server, daemon=True)
    webhook_thread.start()

    logger.info("البوت اشتغل مع Webhook... 🚀")

    # نبقى البرنامج شغال
    await asyncio.sleep(float("inf"))


if __name__ == "__main__":
    asyncio.run(main())
