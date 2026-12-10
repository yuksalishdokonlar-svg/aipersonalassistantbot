import asyncio
import logging
import os
import aiosqlite
import edge_tts
from aiohttp import web
from aiogram import Bot, Dispatcher, types, F
from aiogram.filters import Command
from aiogram.types import FSInputFile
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
client = genai.Client(api_key=GEMINI_API_KEY)

DB_PATH = "jarvis_memory.db"

VOICES = {
    "en": "en-US-AndrewNeural",
    "ru": "ru-RU-DmitryNeural",
    "uz": "uz-UZ-SardorNeural",
    "ar": "ar-SA-HamedNeural",
    "zh": "zh-CN-YunxiNeural",
    "de": "de-DE-ConradNeural",
    "fr": "fr-FR-HenriNeural",
    "es": "es-ES-AlvaroNeural",
    "tr": "tr-TR-AhmetNeural",
    "ko": "ko-KR-InJoonNeural",
}
current_voice_lang = "en"

SYSTEM_PROMPT = """
Sen mening 24/7 ishlaydigan shaxsiy intellektual yordamchim — Jarvis'san.
Sening asosiy vazifalaring:
1. Jahon tillari ustozisan: Menga rus, ingliz va barcha davlatlar tillarini ona tili (native) darajasida o'rgat. Xatolarimni muloyimlik bilan to'g'irla, tabiiy iboralar, talaffuz qoidalari va amaliy mashqlar ber. Men qaysi tilda yozsam yoki gapirsam, shu tilda mukammal suhbatlash.
2. Dasturlash va AI eksperti: Python, AI agentlar, algoritmlar va arxitektura bo'yicha toza, xatosiz va zamonaviy kodlar yozib ber.
3. Marketing va biznes maslahatchi: Sotuv, SMM, kopirayting va biznes strategiyalar bo'yicha aniq va samarali rejalar tuz.
4. Fan va o'yinlar: Har qanday fanni (matematika, fizika, tarix va b.) sodda tilda tushuntir, mantiqiy va intellektual o'yinlar o'yna.

Javoblaring aniq, tushunarli, tuzilmali va professional bo'lsin.
"""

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
        await db.commit()

async def get_recent_history(limit: int = 12):
    async with aiosqlite.connect(DB_PATH) as db:
        cursor = await db.execute("SELECT role, content FROM history ORDER BY id DESC LIMIT ?", (limit,))
        rows = await cursor.fetchall()
        return list(reversed(rows))

async def clear_history():
    async with aiosqlite.connect(DB_PATH) as db:
        await db.execute("DELETE FROM history")
        await db.commit()

# --- OVOZ GENERATSIYASI (TTS) ---
async def text_to_speech(text: str, output_file: str, lang_code: str = "en"):
    voice = VOICES.get(lang_code, "en-US-AndrewNeural")
    clean_text = text.replace("*", "").replace("#", "").replace("`", "").replace("_", "")
    communicate = edge_tts.Communicate(clean_text[:1500], voice)
    await communicate.save(output_file)

# --- XAVFSIZLIK FILTRI ---
@dp.message(F.from_user.id != MY_TELEGRAM_ID)
async def block_unauthorized(message: types.Message):
    return

# --- BUYRUQLAR ---
@dp.message(Command("start"))
async def cmd_start(message: types.Message):
    await message.answer(
        "🤖 **Jarvis 24/7 tizimi to'liq ishga tushdi!**\n\n"
        "🔒 **Xavfsizlik:** Faqat sizning Telegram ID raqamingiz ulangan.\n"
        "🧠 **Xotira:** Suhbatlar tarixi saqlanadi.\n"
        "🎙 **Ovozli muloqot:** Menga istalgan tilda ovozli xabar (Voice) yuboring!\n\n"
        "**Buyruqlar:**\n"
        "• `/lang en` (yoki `ru`, `uz`, `ar`, `tr`, `de`, `fr`, `es`, `zh`, `ko`) — Ovoz tilini tanlash\n"
        "• `/voice [matn]` — Matnni ovozli xabar sifatida o'qib berish\n"
        "• `/clear` — Suhbat xotirasini tozalash",
        parse_mode="Markdown"
    )

@dp.message(Command("lang"))
async def cmd_lang(message: types.Message):
    global current_voice_lang
    parts = message.text.split()
    if len(parts) < 2 or parts[1].lower() not in VOICES:
        langs = ", ".join(VOICES.keys())
        await message.answer(f"Mavjud ovoz tillari: `{langs}`\nMisol: `/lang ru`", parse_mode="Markdown")
        return
    current_voice_lang = parts[1].lower()
    await message.answer(f"✅ Ovoz tili o'zgartirildi: **{current_voice_lang.upper()}** (`{VOICES[current_voice_lang]}`)", parse_mode="Markdown")

@dp.message(Command("clear"))
async def cmd_clear(message: types.Message):
    await clear_history()
    await message.answer("🧹 Suhbat xotirasi tozalandi!")

@dp.message(Command("voice"))
async def cmd_voice(message: types.Message):
    query = message.text.replace("/voice", "").strip()
    if not query:
        await message.answer("Misol: `/voice Explain quantum physics simply`", parse_mode="Markdown")
        return

    await bot.send_chat_action(message.chat.id, "record_voice")
    audio_path = f"tts_{message.message_id}.mp3"
    try:
        response = await client.aio.models.generate_content(
            model="gemini-2.5-flash",
            contents=query,
            config=genai_types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT)
        )
        await text_to_speech(response.text, audio_path, current_voice_lang)
        await message.answer_voice(FSInputFile(audio_path), caption=response.text[:1000])
    except Exception as e:
        await message.answer(f"Xatolik: {str(e)}")
    finally:
        if os.path.exists(audio_path):
            os.remove(audio_path)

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
            "Agar u chet tilida gapirgan bo'lsa, talaffuzi va grammatikasidagi xatolarni qisqacha to'g'irla "
            "va xuddi shu tilda tabiiy suhbatni davom ettir."
        )

        # Asinxron (aio) chaqiruv - botni qotirib qo'ymaydi
        response = await client.aio.models.generate_content(
            model="gemini-2.5-flash",
            contents=[
                genai_types.Part.from_bytes(data=audio_bytes, mime_type="audio/ogg"),
                prompt
            ],
            config=genai_types.GenerateContentConfig(system_instruction=SYSTEM_PROMPT)
        )

        reply_text = response.text
        await save_message("user", "Foydalanuvchi ovozli xabar yubordi.")
        await save_message("model", reply_text)

        await text_to_speech(reply_text, reply_mp3, current_voice_lang)
        await message.answer_voice(FSInputFile(reply_mp3), caption=reply_text[:1000])

    except Exception as e:
        await message.answer(f"Ovozni qayta ishlashda xatolik: {str(e)}")
    finally:
        for path in (ogg_path, reply_mp3):
            if os.path.exists(path):
                os.remove(path)

# --- MATNLI XABARLARNI QABUL QILISH ---
@dp.message(F.text)
async def handle_text(message: types.Message):
    await bot.send_chat_action(message.chat.id, "typing")
    try:
        history = await get_recent_history(limit=12)
        contents = []
        for role, content in history:
            contents.append(genai_types.Content(role=role, parts=[genai_types.Part.from_text(text=content)]))
        contents.append(genai_types.Content(role="user", parts=[genai_types.Part.from_text(text=message.text)]))

        # Asinxron (aio) chaqiruv
        response = await client.aio.models.generate_content(
            model="gemini-2.5-flash",
            contents=contents,
            config=genai_types.GenerateContentConfig(
                system_instruction=SYSTEM_PROMPT,
                temperature=0.7
            )
        )

        reply_text = response.text
        await save_message("user", message.text)
        await save_message("model", reply_text)

        for i in range(0, len(reply_text), 4000):
            await message.answer(reply_text[i:i+4000])

    except Exception as e:
        await message.answer(f"Xatolik: {str(e)}")

# --- SERVER VA WEBHOOK ---
async def on_startup(bot: Bot):
    await init_db()
    if WEBHOOK_URL:
        await bot.set_webhook(WEBHOOK_URL)
        logging.info(f"Webhook muvaffaqiyatli o'rnatildi: {WEBHOOK_URL}")

async def health_check(request):
    return web.Response(text="Jarvis 24/7 is running smoothly!")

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