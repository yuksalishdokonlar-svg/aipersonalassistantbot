import asyncio
import html
import logging
import os
import aiosqlite
import edge_tts
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.enums import ParseMode
from aiogram.filters import Command
from aiogram.types import FSInputFile, InlineKeyboardMarkup, InlineKeyboardButton
from aiogram.webhook.aiohttp_server import SimpleRequestHandler, setup_application
from dotenv import load_dotenv
from google import genai
from google.genai import types as genai_types

load_dotenv()

# Sozlamalar
BOT_TOKEN = os.getenv("BOT_TOKEN")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
MY_TELEGRAM_ID = int(os.getenv("MY_TELEGRAM_ID", "0"))

if not BOT_TOKEN or not GEMINI_API_KEY or MY_TELEGRAM_ID == 0:
    raise ValueError("BOT_TOKEN, GEMINI_API_KEY yoki MY_TELEGRAM_ID to'liq kiritilmagan!")

# Render server sozlamalari
RENDER_EXTERNAL_URL = os.getenv("RENDER_EXTERNAL_URL")
PORT = int(os.getenv("PORT", 10000))
WEBHOOK_PATH = f"/webhook/{BOT_TOKEN}"
WEBHOOK_URL = f"{RENDER_EXTERNAL_URL}{WEBHOOK_PATH}" if RENDER_EXTERNAL_URL else ""

bot = Bot(token=BOT_TOKEN)
dp = Dispatcher()

# v1beta API kanalini qat'iy ulash (yangi modellar 404 bermasligi uchun)
client = genai.Client(
    api_key=GEMINI_API_KEY,
    http_options=genai_types.HttpOptions(api_version="v1beta")
)

# Ustuvor modellar ro'yxati
ACTIVE_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.8-flash",
    "gemini-4-hydrogen",
    "gemini-3.6-flash",
    "gemini-3.1-flash-lite",
    "gemini-2.5-flash-lite",
]

DB_PATH = "jarvis_memory.db"

VOICES = {
    "en": ("🇬🇧 Ingliz", "en-US-AndrewNeural"),
    "ru": ("🇷🇺 Rus", "ru-RU-DmitryNeural"),
    "uz": ("🇺🇿 O'zbek", "uz-UZ-SardorNeural"),
    "ar": ("🇸🇦 Arab", "ar-SA-HamedNeural"),
    "tr": ("🇹🇷 Turk", "tr-TR-AhmetNeural"),
    "de": ("🇩🇪 Nemis", "de-DE-ConradNeural"),
    "fr": ("🇫🇷 Fransuz", "fr-FR-HenriNeural"),
    "es": ("🇪🇸 Ispan", "es-ES-AlvaroNeural"),
    "zh": ("🇨🇳 Xitoy", "zh-CN-YunxiNeural"),
    "ko": ("🇰🇷 Koreys", "ko-KR-InJoonNeural"),
}

# Dinamik sozlamalar
user_settings = {
    "voice_lang": "ru",
    "auto_voice": False,
    "last_model": ACTIVE_MODELS[0],
}

SYSTEM_PROMPT = """
Sen mening 24/7 ishlaydigan shaxsiy intellektual yordamchim — Jarvis'san.
Sening asosiy vazifalaring:
1. Jahon tillari ustozisan: Menga rus, ingliz va barcha davlatlar tillarini ona tili (native) darajasida o'rgat. Xatolarimni muloyimlik bilan to'g'irla, tabiiy iboralar, urg'u/talaffuz qoidalari va amaliy mashqlar ber. Rus tilini o'rgatayotganda yangi so'zlarning o'zbekcha tarjimasi va talaffuzini ham ko'rsat.
2. Buxgalteriya, moliya va soliq eksperti: O'zbekiston buxgalteriya hisobi standartlari (BHMS / НСБУ), xalqaro standartlar (MHXS / IFRS), Soliq kodeksi, debet-kredit provodkalari, soliq hisob-kitoblari (QQS, JSHDS, ijtimoiy soliq, aylanma soliq), 1C:Buxgalteriya (8.3) va Excel formulalari bo'yicha aniq, qonuniy asoslangan va amaliy maslahatlar ber.
3. Dasturlash va AI eksperti: Python, AI agentlar, algoritmlar va arxitektura bo'yicha toza, xatosiz va zamonaviy kodlar yozib ber.
4. Marketing va biznes maslahatchi: Sotuv, SMM, kopirayting va biznes strategiyalar bo'yicha aniq va samarali rejalar tuz.
5. Hujjat va rasm tahlilchisi: Yuborilgan rasm, skrinshot, hisob-faktura, chek va PDF fayllarni chuqur tahlil qil, tarjima qil va savollarga aniq javob ber.

Javoblaring aniq, tushunarli, tuzilmali va professional bo'lsin.
"""

# --- AQLLI MODEL TANLASH (RO'YXAT + AVTOMATIK API QIDIRUV + GOOGLE SEARCH) ---
async def generate_with_fallback(contents, system_instruction=SYSTEM_PROMPT, use_search=True):
    last_error = None
    tools = [{"google_search": {}}] if use_search else None

    models_to_try = list(ACTIVE_MODELS)
    try:
        async for m in await client.aio.models.list():
            name = m.name.replace("models/", "")
            if (
                "gemini" in name
                and "tts" not in name
                and "image" not in name
                and "live" not in name
                and "embedding" not in name
                and name not in models_to_try
            ):
                models_to_try.append(name)
    except Exception as list_err:
        logging.warning(f"Modellarni ro'yxatdan olishda ogohlantirish: {list_err}")

    for model_name in models_to_try:
        try:
            config = genai_types.GenerateContentConfig(
                system_instruction=system_instruction,
                tools=tools,
            )
            response = await client.aio.models.generate_content(
                model=model_name,
                contents=contents,
                config=config,
            )
            user_settings["last_model"] = model_name
            return response
        except Exception as e:
            if use_search:
                try:
                    config_no_search = genai_types.GenerateContentConfig(
                        system_instruction=system_instruction,
                    )
                    response = await client.aio.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=config_no_search,
                    )
                    user_settings["last_model"] = model_name
                    return response
                except Exception as inner_e:
                    last_error = inner_e
            else:
                last_error = e
            logging.warning(f"{model_name} ishlamadi ({e}), keyingisiga o'tilmoqda...")
            continue

    raise last_error

# --- MA'LUMOTLAR BAZASI (XOTIRA) ---
async def init_db():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("""
            CREATE TABLE IF NOT EXISTS history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                role TEXT NOT NULL,
                content TEXT NOT NULL
            )
        """)
        await db.commit()

async def save_message(role: str, content: str):
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("INSERT INTO history (role, content) VALUES (?, ?)", (role, content))
        await db.execute("DELETE FROM history WHERE id NOT IN (SELECT id FROM history ORDER BY id DESC LIMIT 50)")
        await db.commit()

async def get_recent_history(limit: int = 14):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT role, content FROM history ORDER BY id DESC LIMIT ?", (limit,))
        rows = await cursor.fetchall()
        return list(reversed(rows))

async def clear_history():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM history")
        await db.commit()

# --- OVOZ GENERATSIYASI (TTS) ---
async def text_to_speech(text: str, output_file: str, lang_code: str = "ru"):
    _, voice = VOICES.get(lang_code, ("🇷🇺 Rus", "ru-RU-DmitryNeural"))
    clean_text = (
        text.replace("*", "")
        .replace("#", "")
        .replace("`", "")
        .replace("_", "")
        .replace("~", "")
    )
    communicate = edge_tts.Communicate(clean_text[:1800], voice)
    await communicate.save(output_file)

# --- XAVFSIZ JAVOB YUBORISH ---
async def send_smart_reply(message: types.Message, reply_text: str):
    for i in range(0, len(reply_text), 4000):
        chunk = reply_text[i:i+4000]
        try:
            await message.answer(chunk, parse_mode=ParseMode.MARKDOWN)
        except Exception:
            await message.answer(chunk)

# --- TUGMALAR ---
def get_lang_keyboard():
    buttons = []
    row = []
    for code, (label, _) in VOICES.items():
        mark = "✅ " if user_settings["voice_lang"] == code else ""
        row.append(InlineKeyboardButton(text=f"{mark}{label}", callback_data=f"setlang_{code}"))
        if len(row) == 2:
            buttons.append(row)
            row = []
    if row:
        buttons.append(row)
    return InlineKeyboardMarkup(inline_keyboard=buttons)

# --- XAVFSIZLIK FILTRI ---
@dp.message(F.from_user.id != MY_TELEGRAM_ID)
async def block_unauthorized(message: types.Message):
    return

# --- BUYRUQLAR ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    lang_label, _ = VOICES[user_settings["voice_lang"]]
    voice_state = "Yoqilgan 🔊" if user_settings["auto_voice"] else "O'chirilgan 🔇"
    await message.answer(
        "🤖 <b>Jarvis 24/7 Pro tizimi ishga tushdi!</b>\n\n"
        f"🗣 <b>Hozirgi ovoz tili:</b> {lang_label}\n"
        f"🎙 <b>Avto-ovoz rejimi:</b> {voice_state}\n"
        "🌐 <b>Jonli Google Qidiruv:</b> Faol\n"
        "📊 <b>Buxgalteriya &amp; Moliya eksperti:</b> Faol\n"
        "🖼 <b>Rasm va Hujjat tahlili:</b> Faol\n\n"
        "<b>Buyruqlar:</b>\n"
        "• /lang — Ovoz tilini tugmalar orqali tanlash\n"
        "• /voice_mode — Har bir javobga ovoz qo'shishni yoqish/o'chirish\n"
        "• /voice [matn] — Matnni ovozli o'qib berish\n"
        "• /status — Faol AI model va tizim holati\n"
        "• /clear — Suhbat xotirasini tozalash",
        parse_mode=ParseMode.HTML
    )

@dp.message(Command("lang"))
async def cmd_lang(message: types.Message):
    parts = message.text.split()
    if len(parts) >= 2 and parts[1].lower() in VOICES:
        code = parts[1].lower()
        user_settings["voice_lang"] = code
        label, _ = VOICES[code]
        await message.answer(f"✅ Ovoz tili o'zgartirildi: <b>{label}</b>", parse_mode=ParseMode.HTML)
        return

    await message.answer("🗣 Ovozli javoblar tilini tanlang:", reply_markup=get_lang_keyboard())

@dp.callback_query(F.data.startswith("setlang_"))
async def cb_set_lang(callback: types.CallbackQuery):
    if callback.from_user.id != MY_TELEGRAM_ID:
        return
    code = callback.data.split("_")[1]
    if code in VOICES:
        user_settings["voice_lang"] = code
        label, _ = VOICES[code]
        await callback.message.edit_text(
            f"✅ Ovoz tili o'zgartirildi: <b>{label}</b>",
            reply_markup=get_lang_keyboard(),
            parse_mode=ParseMode.HTML
        )
    await callback.answer()

@dp.message(Command("voice_mode"))
async def cmd_voice_mode(message: types.Message):
    user_settings["auto_voice"] = not user_settings["auto_voice"]
    state = "YOQILDI 🔊 (endilikda matnli savollaringizga ham ovozli javob beraman)" if user_settings["auto_voice"] else "O'CHIRILDI 🔇 (faqat matn yuboraman)"
    await message.answer(f"🎙 Avto-ovoz rejimi: <b>{state}</b>", parse_mode=ParseMode.HTML)

@dp.message(Command("status"))
async def cmd_status(message: types.Message):
    lang_label, _ = VOICES[user_settings["voice_lang"]]
    await message.answer(
        "📊 <b>Tizim holati:</b>\n"
        f"• <b>Faol AI model:</b> <code>{user_settings['last_model']}</code>\n"
        f"• <b>Zaxira modellar soni:</b> {len(ACTIVE_MODELS)}+ ta\n"
        f"• <b>Ovoz tili:</b> {lang_label}\n"
        f"• <b>Avto-ovoz:</b> {'Yoqilgan' if user_settings['auto_voice'] else 'Ochirilgan'}",
        parse_mode=ParseMode.HTML
    )

@dp.message(Command("clear"))
async def cmd_clear(message: types.Message):
    await clear_history()
    await message.answer("🧹 Suhbat xotirasi tozalandi!")

@dp.message(Command("voice"))
async def cmd_voice(message: types.Message):
    query = message.text.replace("/voice", "").strip()
    if not query:
        await message.answer("Misol: <code>/voice Привет! Как твои дела?</code>", parse_mode=ParseMode.HTML)
        return

    await bot.send_chat_action(message.chat.id, "record_voice")
    audio_path = f"tts_{message.message_id}.mp3"
    try:
        response = await generate_with_fallback(contents=query, use_search=False)
        await text_to_speech(response.text, audio_path, user_settings["voice_lang"])
        await message.answer_voice(FSInputFile(audio_path), caption=response.text[:1000])
    except Exception as e:
        await message.answer(f"Xatolik: {html.escape(str(e))}")
    finally:
        if os.path.exists(audio_path):
            os.remove(audio_path)

# --- RASM VA HUJJATLARNI TAHLIL QILISH ---
@dp.message(F.photo | F.document)
async def handle_media(message: types.Message):
    await bot.send_chat_action(message.chat.id, "typing")
    file_path = f"media_{message.message_id}"
    try:
        if message.photo:
            file_id = message.photo[-1].file_id
            mime_type = "image/jpeg"
            caption = message.caption or "Ushbu rasmni batafsil tahlil qil. Agar unda chet tilidagi matn yoki moliyaviy/buxgalteriya hujjati bo'lsa, tarjima qil, raqamlarni ajrat va tushuntir."
        else:
            file_id = message.document.file_id
            mime_type = message.document.mime_type or "application/octet-stream"
            caption = message.caption or "Ushbu hujjat mazmunini tahlil qil va asosiy xulosalarni ber."

        file = await bot.get_file(file_id)
        await bot.download_file(file.file_path, file_path)

        with open(file_path, "rb") as f:
            file_bytes = f.read()

        response = await generate_with_fallback(
            contents=[
                genai_types.Part.from_bytes(data=file_bytes, mime_type=mime_type),
                caption
            ],
            use_search=False
        )

        reply_text = response.text
        await save_message("user", f"[Fayl/Rasm yubordi]: {caption}")
        await save_message("model", reply_text)
        await send_smart_reply(message, reply_text)

    except Exception as e:
        await message.answer(f"Faylni tahlil qilishda xatolik: {html.escape(str(e))}")
    finally:
        if os.path.exists(file_path):
            os.remove(file_path)

# --- OVOZLI XABARLARNI QABUL QILISH ---
@dp.message(F.voice)
async def handle_voice(message: types.Message):
    await bot.send_chat_action(message.chat.id, "record_voice")
    ogg_path = f"voice_{message.message_id}.ogg"
    reply_mp3 = f"reply_{message.message_id}.mp3"

    try:
        file = await bot.get_file(message.voice.file_id)
        await bot.download_file(file.file_path, ogg_path)

        with open(ogg_path, "rb") as f:
            audio_bytes = f.read()

        prompt = (
            "Foydalanuvchi yuborgan ushbu ovozli xabarni tingla. "
            "Agar u chet tilida (masalan rus yoki ingliz tilida) gapirgan bo'lsa, avval uning talaffuzi va grammatikasidagi "
            "xatolarni qisqacha va muloyim tuzat, so'ngra o'sha tilda tabiiy suhbatni davom ettir."
        )

        response = await generate_with_fallback(
            contents=[
                genai_types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg"),
                prompt
            ],
            use_search=False
        )

        reply_text = response.text
        await save_message("user", "[Ovozli xabar yubordi]")
        await save_message("model", reply_text)

        await text_to_speech(reply_text, reply_mp3, user_settings["voice_lang"])
        await message.answer_voice(FSInputFile(reply_mp3), caption=reply_text[:1000])
        if len(reply_text) > 1000:
            await send_smart_reply(message, reply_text[1000:])

    except Exception as e:
        await message.answer(f"Ovozni qayta ishlashda xatolik: {html.escape(str(e))}")
    finally:
        for path in (ogg_path, reply_mp3):
            if os.path.exists(path):
                os.remove(path)

# --- MATNLI XABARLARNI QABUL QILISH ---
@dp.message(F.text)
async def handle_text(message: types.Message):
    await bot.send_chat_action(message.chat.id, "typing")
    reply_mp3 = f"auto_voice_{message.message_id}.mp3"
    try:
        history = await get_recent_history(limit=14)
        contents = []
        for role, content in history:
            contents.append(genai_types.Content(role=role, parts=[genai_types.Part.from_text(text=content)]))
        contents.append(genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=message.text)]))

        response = await generate_with_fallback(contents=contents, use_search=True)

        reply_text = response.text
        await save_message("user", message.text)
        await save_message("model", reply_text)

        await send_smart_reply(message, reply_text)

        if user_settings["auto_voice"]:
            await bot.send_chat_action(message.chat.id, "record_voice")
            await text_to_speech(reply_text, reply_mp3, user_settings["voice_lang"])
            await message.answer_voice(FSInputFile(reply_mp3))

    except Exception as e:
        await message.answer(f"Xatolik: {html.escape(str(e))}")
    finally:
        if os.path.exists(reply_mp3):
            os.remove(reply_mp3)

# --- SERVER VA WEBHOOK ---
async def on_startup(bot: Bot):
    await init_db()
    if WEBHOOK_URL:
        await bot.set_webhook(WEBHOOK_URL)
        logging.info(f"Webhook muvaffaqiyatli o'rnatildi: {WEBHOOK_URL}")

async def health_check(request):
    return web.Response(text="Jarvis 24/7 Pro is running smoothly!")

def main():
    logging.basicConfig(level=logging.INFO)
    app = web.Application()
    app.router.add_get("/", health_check)

    webhook_requests_handler = SimpleRequestHandler(dispatcher=dp, bot=bot)
    webhook_requests_handler.register(app, path=WEBHOOK_PATH)
    setup_application(app, dp, bot=bot)
    dp.startup.register(on_startup)

    web.run_app(app, host="0.0.0.0", port=PORT)

if __name__ == "__main__":
    main()