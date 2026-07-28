# -*- coding: utf-8 -*-
"""
بوت تليكرام لمخزن قطع الغيار
يقرأ بيانات من parts.csv ويرد على استفسارات المستخدم عن موقع/كمية أي قطعة
يفهم اللهجة العادية عبر قاموس مرادفات محلي — بدون أي اتصال بخدمة مدفوعة

الميزة الجديدة (١): نظام صلاحيات — أدمن مقابل مستخدم عادي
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
PORT = int(os.environ.get("PORT", 10000))

# قائمة آيديهات الأدمن — تُقرأ من متغير بيئة ADMIN_IDS، مفصولة بفواصل
# مثال بقيمة المتغير بـ Render: 7297643917,111111111
ADMIN_IDS = [x.strip() for x in os.environ.get("ADMIN_IDS", "").split(",") if x.strip()]

# ===== تحميل البيانات =====
parts_data = []


def load_parts():
    global parts_data
    parts_data = []
    with open(CSV_PATH, encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        for row in reader:
            parts_data.append(row)
    logger.info(f"تم تحميل {len(parts_data)} قطعة من الملف")


# ===== قاموس المرادفات واللهجة =====
SYNONYMS = {
    "وين": "", "ألكه": "", "الكه": "", "عندي": "", "احتاج": "",
    "اريد": "", "ابي": "", "كم": "", "باقي": "", "متبقي": "",
    "شكد": "", "شكو": "", "موجود": "", "موجوده": "", "من": "",
    "مال": "", "ماكو": "", "فيه": "",
    "دكة": "فلتر", "دكه": "فلتر",
    "زيت المكينة": "زيت محرك", "زيت المكنة": "زيت محرك",
    "لمبة": "مصباح", "لمبه": "مصباح",
    "بطارية": "بطاريه",
    "كفرات": "اطارات", "كفر": "اطار",
    "فحمات": "فرامل", "بريك": "فرامل",
    "رديتر": "رادياتير", "دركسون": "مقود",
}


def normalize(text: str) -> str:
    if not text:
        return ""
    text = text.strip()
    for a, b in {"أ": "ا", "إ": "ا", "آ": "ا", "ى": "ي", "ة": "ه", "ـ": ""}.items():
        text = text.replace(a, b)
    for d in "ًٌٍَُِّْ":
        text = text.replace(d, "")
    return text.lower()


def apply_synonyms(text: str) -> str:
    words = text.split()
    out = []
    for w in words:
        w_clean = w.strip("؟?!.,")
        w_norm = normalize(w_clean)
        if w_norm in SYNONYMS:
            if SYNONYMS[w_norm]:
                out.append(SYNONYMS[w_norm])
        else:
            out.append(w_clean)
    return " ".join(out).strip()


def search_parts(query: str):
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


def is_admin(update: Update) -> bool:
    """يفحص إذا كان المستخدم المرسل موجود بقائمة الأدمن"""
    return str(update.effective_user.id) in ADMIN_IDS


# ===== سيرفر ويب بسيط (Keep-alive) =====
web_app = Flask(__name__)


@web_app.route("/")
def health_check():
    return f"البوت شغال ✅ | عدد القطع المسجلة: {len(parts_data)}"


def run_web_server():
    web_app.run(host="0.0.0.0", port=PORT)


# ===== أوامر البوت =====

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    role = "🔑 أدمن" if is_admin(update) else "👤 مستخدم عادي"
    await update.message.reply_text(
        "أهلاً بيك 👋\n\n"
        "اكتبلي اسم القطعة أو رمزها وراح أدورلك عليها بالمخزن.\n"
        "مثال: فلتر زيت لاندكروزر\n"
        "أو: 45 (رمز القطعة)\n\n"
        f"عدد القطع المسجلة حالياً: {len(parts_data)}\n"
        f"صلاحيتك الحالية: {role}\n\n"
        f"معرّفك الرقمي (Telegram ID): `{update.effective_user.id}`"
    )


async def reload_data(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """أول أمر نحميه بنظام الصلاحيات — الأدمن فقط يقدر يعيد تحميل البيانات"""
    if not is_admin(update):
        await update.message.reply_text(
            "🚫 هذا الأمر مخصص للأدمن فقط.\n"
            f"معرّفك الرقمي: `{update.effective_user.id}` — إذا تحتاج صلاحية، تواصل مع مدير المخزن."
        )
        return

    load_parts()
    await update.message.reply_text(f"✅ تم تحديث البيانات. عدد القطع: {len(parts_data)}")


async def whoami_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """أمر مساعد يطلع لأي مستخدم آيديه وصلاحيته الحالية"""
    role = "🔑 أدمن" if is_admin(update) else "👤 مستخدم عادي"
    await update.message.reply_text(
        f"معرّفك الرقمي: `{update.effective_user.id}`\nصلاحيتك: {role}"
    )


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

    if not ADMIN_IDS:
        logger.warning("⚠️ ما فيه ADMIN_IDS مضبوط — أوامر الأدمن راح تكون مقفلة للجميع.")

    load_parts()

    web_thread = threading.Thread(target=run_web_server, daemon=True)
    web_thread.start()
    logger.info(f"سيرفر الويب اشتغل على المنفذ {PORT} 🌐")

    app = ApplicationBuilder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("reload", reload_data))
    app.add_handler(CommandHandler("whoami", whoami_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))

    logger.info("البوت اشتغل... 🚀")
    app.run_polling()


if __name__ == "__main__":
    main()
