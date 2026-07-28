# -*- coding: utf-8 -*-
"""
بوت تليكرام لمخزن قطع الغيار — نسخة مجانية 100%
يقرا بيانات من parts.csv ويرد على استفسارات المستخدم عن موقع/كمية أي قطعة
يفهم اللهجة العادية عبر قاموس مرادفات محلي — بدون أي اتصال بخدمة AI مدفوعة
"""

import csv
import os
import logging
import threading
from difflib import SequenceMatcher

from flask import Flask
from telegram import Update
from telegram.ext import (
    ApplicationBuilder,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO,
)
logger = logging.getLogger(__name__)

# ===== الإعدادات =====
BOT_TOKEN = os.environ.get("BOT_TOKEN")
CSV_PATH = os.path.join(os.path.dirname(__file__), "parts.csv")
MAX_RESULTS = 8
PORT = int(os.environ.get("PORT", 10000))  # Render يعطينا رقم المنفذ تلقائيًا بمتغير PORT

# ===== سيرفر ويب بسيط (عشان UptimeRobot و Render يشوفون نشاط HTTP) =====
web_app = Flask(__name__)


@web_app.route("/")
def health_check():
    return f"البوت شغال ✅ | عدد القطع المسجلة: {len(parts_data)}"


def run_web_server():
    """يشغّل سيرفر Flask بخيط منفصل بالتوازي مع البوت"""
    web_app.run(host="0.0.0.0", port=PORT)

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


# ===== قاموس المرادفات واللهجة =====
# ضيف هني أي كلمة عامية تسمعها بالمخزن وترجمتها للكلمة الرسمية بملف الاكسل
# المفتاح = الكلمة العامية (بدون تشكيل)، القيمة = الكلمة الرسمية أو "" لحذفها كحشو

SYNONYMS = {
    "وين": "",
    "ألكه": "",
    "الكه": "",
    "عندي": "",
    "احتاج": "",
    "اريد": "",
    "ابي": "",
    "كم": "",
    "باقي": "",
    "متبقي": "",
    "شكد": "",
    "شكو": "",
    "موجود": "",
    "موجوده": "",
    "من": "",
    "مال": "",
    "ماكو": "",
    "فيه": "",

    "دكة": "فلتر",
    "دكه": "فلتر",
    "زيت المكينة": "زيت محرك",
    "زيت المكنة": "زيت محرك",
    "لمبة": "مصباح",
    "لمبه": "مصباح",
    "بطارية": "بطاريه",
    "كفرات": "اطارات",
    "كفر": "اطار",
    "فحمات": "فرامل",
    "بريك": "فرامل",
    "رديتر": "رادياتير",
    "دركسون": "مقود",
}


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


def apply_synonyms(text: str) -> str:
    """يستبدل الكلمات العامية بمرادفاتها الرسمية، ويحذف كلمات الحشو"""
    words = text.split()
    result_words = []
    for w in words:
        w_clean = w.strip("؟?!.,")
        w_norm = normalize(w_clean)
        if w_norm in SYNONYMS:
            replacement = SYNONYMS[w_norm]
            if replacement:
                result_words.append(replacement)
        else:
            result_words.append(w_clean)
    return " ".join(result_words).strip()


def search_parts(query: str):
    """
    يدور عن القطعة بأربع مراحل:
    0) تطبيق قاموس المرادفات لتنظيف الجملة
    1) تطابق تام بالرمز (code)
    2) تطابق جزئي بالاسم
    3) تشابه تقريبي (fuzzy)
    """
    cleaned_query = apply_synonyms(query)
    search_text = cleaned_query if cleaned_query else query

    q_norm = normalize(search_text)
    if not q_norm:
        return []

    if search_text.strip().isdigit():
        code_matches = [p for p in parts_data if str(p.get("code", "")).strip() == search_text.strip()]
        if code_matches:
            return code_matches[:MAX_RESULTS]

    query_words = q_norm.split()
    contains_matches = []
    for p in parts_data:
        name_norm = normalize(p.get("name", ""))
        if all(w in name_norm for w in query_words):
            contains_matches.append(p)
    if contains_matches:
        contains_matches.sort(key=lambda p: len(p.get("name", "")))
        return contains_matches[:MAX_RESULTS]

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
        "اكتبلي شنو تحتاج بلهجتك العادية وراح أفهمها وأدورلك عليها.\n"
        "مثال: وين ألكه فلتر الزيت مال اللاندكروزر؟\n"
        "أو: 45 (رمز القطعة)\n\n"
        f"عدد القطع المسجلة حالياً: {len(parts_data)}"
    )


async def reload_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    load_parts()
    await update.message.reply_text(f"✅ تم تحديث البيانات. عدد القطع: {len(parts_data)}")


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

    # نشغّل سيرفر الويب بخيط منفصل (Thread) عشان يشتغل بالتوازي مع البوت
    # هذا يخلي Render يشوف نشاط HTTP، وأيضًا يسمح لـ UptimeRobot يزور الرابط
    web_thread = threading.Thread(target=run_web_server, daemon=True)
    web_thread.start()
    logger.info(f"سيرفر الويب اشتغل على المنفذ {PORT} 🌐")

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reload", reload_data))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("البوت اشتغل... 🚀")
    app.run_polling()


if __name__ == "__main__":
    main()
