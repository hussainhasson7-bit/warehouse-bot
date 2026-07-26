# -*- coding: utf-8 -*-
"""
بوت تليكرام لمخزن قطع الغيار
يقرا بيانات من parts.csv ويرد على استفسارات المستخدم عن موقع/كمية أي قطعة
"""

import csv
import os
import logging
import tempfile
from difflib import SequenceMatcher

from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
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
BOT_TOKEN = os.environ.get("BOT_TOKEN")  # التوكن ياخذه من متغير بيئة (Environment Variable)
CSV_PATH = os.path.join(os.path.dirname(__file__), "parts.csv")
MAX_RESULTS = 8  # أقصى عدد نتائج نرجعها بكل بحث

# ===== تحميل البيانات =====
parts_data = []


def load_parts():
    """يقرا ملف parts.csv ويحمله بالذاكرة"""
    global parts_data
    parts_data = []
    with open(CSV_PATH, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            parts_data.append(row)
    logger.info(f"تم تحميل {len(parts_data)} قطعة من الملف")


def normalize(text: str) -> str:
    """تبسيط النص العربي عشان البحث يصير أدق (إزالة تشكيل، توحيد أشكال الألف والياء والتاء)"""
    if not text:
        return ""
    text = text.strip()
    replacements = {
        "أ": "ا", "إ": "ا", "آ": "ا",
        "ى": "ي", "ة": "ه",
        "ـ": "",  # تطويل
    }
    for a, b in replacements.items():
        text = text.replace(a, b)
    # حذف التشكيل
    diacritics = "ًٌٍَُِّْ"
    for d in diacritics:
        text = text.replace(d, "")
    return text.lower()


def search_parts(query: str):
    """
    يدور عن القطعة بثلاث مراحل:
    1) تطابق تام بالرمز (code)
    2) تطابق جزئي بالاسم (كل كلمات البحث موجودة بالاسم)
    3) تشابه تقريبي (fuzzy) لو ما لقى شي بالمرحلتين فوق
    """
    q_norm = normalize(query)
    if not q_norm:
        return []

    # 1) بحث بالرمز
    if query.strip().isdigit():
        code_matches = [p for p in parts_data if str(p.get("code", "")).strip() == query.strip()]
        if code_matches:
            return code_matches[:MAX_RESULTS]

    # 2) بحث جزئي - كل كلمة بالسؤال لازم تكون موجودة بالاسم
    query_words = q_norm.split()
    contains_matches = []
    for p in parts_data:
        name_norm = normalize(p.get("name", ""))
        if all(w in name_norm for w in query_words):
            contains_matches.append(p)
    if contains_matches:
        # رتبها: الأقرب بالطول أول (الاسم الأقصر يعني تطابق أدق)
        contains_matches.sort(key=lambda p: len(p.get("name", "")))
        return contains_matches[:MAX_RESULTS]

    # 3) بحث تقريبي (fuzzy) لو مافيه نتايج مباشرة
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
        f"عدد القطع المسجلة حالياً: {len(parts_data)}"
    )


async def reload_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """أمر لإعادة تحميل البيانات لو تحدّث ملف الإكسل (يشتغل بس لو حدّثت parts.csv بالسيرفر)"""
    load_parts()
    await update.message.reply_text(f"✅ تم تحديث البيانات. عدد القطع: {len(parts_data)}")


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """يستقبل رسالة صوتية، يحولها لنص، وبعدها يسوي نفس البحث العادي"""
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


def main():
    if not BOT_TOKEN:
        raise RuntimeError(
            "لازم تحط توكن البوت بمتغير البيئة BOT_TOKEN قبل التشغيل."
        )

    load_parts()

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reload", reload_data))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("البوت اشتغل... 🚀")
    app.run_polling()


if __name__ == "__main__":
    main()
