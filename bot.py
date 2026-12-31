import os
import re
import glob
import math
import time
import shutil
import asyncio
import threading
import subprocess
import psutil
from flask import Flask
from pyrogram import Client, filters
from pyrogram.types import Message, InlineKeyboardMarkup, InlineKeyboardButton, CallbackQuery
from pyrogram.enums import ParseMode

# ---------------- CONFIGURATION ----------------
API_ID = int(os.environ.get("API_ID", "0"))
API_HASH = os.environ.get("API_HASH", "")
BOT_TOKEN = os.environ.get("BOT_TOKEN", "")
DEFAULT_SPLIT_SECONDS = int(os.environ.get("SPLIT_SECONDS", "30"))

BOT_START_TIME = time.time()

# Per-user settings in memory
user_split_durations = {}
user_custom_filenames = {}

# Active tasks tracking (for Cancel, TStats & Refresh buttons)
active_tasks = {}

# Temporary working directory
TEMP_DIR = "downloads"
os.makedirs(TEMP_DIR, exist_ok=True)

app = Client(
    "video_splitter_bot",
    api_id=API_ID,
    api_hash=API_HASH,
    bot_token=BOT_TOKEN
)

# ---------------- FLASK KEEP-ALIVE SERVER (FOR RENDER) ----------------
web_app = Flask(__name__)

@web_app.route("/")
def home():
    return "Telegram Video Splitter Bot is Running!", 200

def run_flask():
    port = int(os.environ.get("PORT", 8080))
    web_app.run(host="0.0.0.0", port=port)

# ---------------- FORMAT & STATS HELPERS ----------------
def human_readable_size(size_bytes: float) -> str:
    if size_bytes <= 0:
        return "0B"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while size_bytes >= 1024 and idx < len(units) - 1:
        size_bytes /= 1024.0
        idx += 1
    return f"{size_bytes:.2f}{units[idx]}"

def format_time(seconds: float) -> str:
    seconds = int(max(0, seconds))
    mins, secs = divmod(seconds, 60)
    hrs, mins = divmod(mins, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m {secs}s"
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"

def get_bot_stats():
    cpu = psutil.cpu_percent(interval=None)
    ram = psutil.virtual_memory().percent
    disk = shutil.disk_usage("/")
    free_gb = human_readable_size(disk.free)
    free_pct = (disk.free / disk.total) * 100
    uptime = format_time(time.time() - BOT_START_TIME)
    return cpu, ram, free_gb, free_pct, uptime

def make_progress_bar(percentage: float, length: int = 10) -> str:
    filled = int((percentage / 100.0) * length)
    filled = max(0, min(length, filled))
    return "●" * filled + "○" * (length - filled)

def build_progress_ui(
    action: str,
    current: int,
    total: int,
    speed: float,
    elapsed: float,
    eta: float,
    user_name: str,
    task_id: str,
    file_name: str = ""
):
    percentage = (current * 100 / total) if total > 0 else 0
    bar = make_progress_bar(percentage, 10)
    cpu, ram, free_gb, free_pct, uptime = get_bot_stats()

    text = (
        f"<b>{action}:</b> <code>{file_name}</code>\n"
        f"<blockquote>"
        f"{bar} <b><code>{percentage:.2f}%</code></b>\n"
        f"<b>Size:</b> <b>{human_readable_size(current)}</b> / {human_readable_size(total)}\n"
        f"<b>Live:</b> 📌 {action} · ⚡ <b>{human_readable_size(speed)}/s</b>\n"
        f"<b>Time:</b> ⏳ <i>{format_time(elapsed)}</i> / <i>{format_time(eta)}</i>"
        f"</blockquote>\n"
        f"<blockquote expandable>"
        f"👤 <b>{user_name}</b> · ⚙️ <b>Task Specs</b>\n"
        f"📄 File: <code>{file_name}</code>"
        f"</blockquote>\n"
        f"<b>Bot Stats</b>\n"
        f"<blockquote>"
        f"🖥️ <b>CPU</b> · <i>{cpu:.1f}%</i> | 🧠 <b>RAM</b> · <i>{ram:.1f}%</i>\n"
        f"💾 <b>Free</b> · <i>{free_gb} [{free_pct:.1f}%]</i> | ⏱️ <b>UP</b> · <i>{uptime}</i>"
        f"</blockquote>"
    )

    buttons = InlineKeyboardMarkup([
        [InlineKeyboardButton("🔒 Cancel", callback_data=f"cancel_{task_id}")],
        [
            InlineKeyboardButton("📊 TStats", callback_data=f"tstats_{task_id}"),
            InlineKeyboardButton("🔄 Refresh", callback_data=f"refresh_{task_id}")
        ]
    ])
    return text, buttons

async def progress_callback(
    current: int,
    total: int,
    status_msg: Message,
    action: str,
    start_time: float,
    state: dict,
    task_id: str,
    user_name: str,
    file_name: str
):
    task = active_tasks.get(task_id)
    if task and task.get("cancelled"):
        raise asyncio.CancelledError("Task cancelled by user.")

    now = time.time()
    elapsed = max(now - start_time, 0.001)
    speed = current / elapsed
    eta = ((total - current) / speed) if speed > 0 else 0

    if task is not None:
        task.update({
            "action": action,
            "current": current,
            "total": total,
            "speed": speed,
            "elapsed": elapsed,
            "eta": eta,
            "file_name": file_name
        })

    if current != total and (now - state.get("last_update", 0)) < 4.0:
        return
    state["last_update"] = now

    text, buttons = build_progress_ui(
        action=action,
        current=current,
        total=total,
        speed=speed,
        elapsed=elapsed,
        eta=eta,
        user_name=user_name,
        task_id=task_id,
        file_name=file_name
    )
    try:
        await status_msg.edit_text(text, reply_markup=buttons, parse_mode=ParseMode.HTML)
    except Exception:
        pass

# ---------------- FILENAME & FFMPEG HELPERS ----------------
def sanitize_filename(name: str) -> str:
    base = os.path.splitext(name.strip())[0]
    base = re.sub(r'[\\/*?:"<>|]+', "_", base)
    base = re.sub(r"\s+", "_", base).strip("_")
    return base or "video"

def get_video_duration(file_path: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        file_path
    ]
    result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        return float(result.stdout.strip())
    except ValueError:
        return 0.0

def split_video_ffmpeg(input_path: str, output_dir: str, segment_time: int, base_name: str):
    output_pattern = os.path.join(output_dir, f"{base_name}_part_%03d.mp4")
    cmd = [
        "ffmpeg", "-y", "-i", input_path,
        "-c", "copy",
        "-map", "0:v:0",
        "-map", "0:a:0?",
        "-f", "segment",
        "-segment_time", str(segment_time),
        "-reset_timestamps", "1",
        output_pattern
    ]
    process = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if process.returncode != 0:
        raise RuntimeError(f"FFmpeg error: {process.stderr}")

    return sorted(glob.glob(os.path.join(output_dir, f"{base_name}_part_*.mp4")))

# ---------------- CALLBACK HANDLERS ----------------
@app.on_callback_query(filters.regex(r"^(cancel|tstats|refresh)_"))
async def handle_callbacks(client: Client, query: CallbackQuery):
    action, task_id = query.data.split("_", 1)
    task = active_tasks.get(task_id)

    if action == "cancel":
        if not task:
            await query.answer("Task already completed or expired.", show_alert=True)
            return
        task["cancelled"] = True
        await query.answer("🛑 Cancelling task...", show_alert=False)
        try:
            await query.message.edit_text("<b>❌ Task cancelled by user.</b>", parse_mode=ParseMode.HTML)
        except Exception:
            pass

    elif action == "tstats":
        cpu, ram, free_gb, free_pct, uptime = get_bot_stats()
        active_count = len(active_tasks)
        await query.answer(
            f"Active Tasks: {active_count}\nCPU: {cpu:.1f}% | RAM: {ram:.1f}%\nFree: {free_gb} ({free_pct:.1f}%)\nUP: {uptime}",
            show_alert=True
        )

    elif action == "refresh":
        if not task:
            await query.answer("No active progress for this task.", show_alert=False)
            return
        text, buttons = build_progress_ui(
            action=task.get("action", "Processing"),
            current=task.get("current", 0),
            total=task.get("total", 0),
            speed=task.get("speed", 0),
            elapsed=task.get("elapsed", 0),
            eta=task.get("eta", 0),
            user_name=task.get("user_name", "User"),
            task_id=task_id,
            file_name=task.get("file_name", "")
        )
        try:
            await query.message.edit_text(text, reply_markup=buttons, parse_mode=ParseMode.HTML)
            await query.answer("Refreshed!")
        except Exception:
            await query.answer("Already up to date.")

# ---------------- BOT HANDLERS ----------------
@app.on_message(filters.command("start") & filters.private)
async def start_cmd(client: Client, message: Message):
    uid = message.from_user.id
    split_sec = user_split_durations.get(uid, DEFAULT_SPLIT_SECONDS)
    custom_name = user_custom_filenames.get(uid, "Original Filename")
    await message.reply_text(
        f"<b>Namaskaram! Video Splitter Bot ready gaa undi.</b>\n\n"
        f"Naaku edaina <b>Movie, Web Series Video, leda Video File (MP4/MKV/AVI)</b> pampandi.\n"
        f"Nenu daanini starting nundi end varaku <b>{split_sec} seconds</b> parts gaa trim chesi line gaa pampisthanu.\n\n"
        f"<b>Current Settings:</b>\n"
        f"• Split Time: <code>{split_sec}s</code>\n"
        f"• Output Name Prefix: <code>{custom_name}</code>\n\n"
        f"<b>Commands:</b>\n"
        f"/settime <code>&lt;seconds&gt;</code> - Trim time marchukovadaniki (e.g., <code>/settime 30</code>)\n"
        f"/setname <code>&lt;name&gt;</code> - Custom output filename set cheyadaniki (e.g., <code>/setname Pushpa2</code>)\n"
        f"/resetname - Original filename ki reset cheyadaniki\n"
        f"/help - Usage details",
        parse_mode=ParseMode.HTML
    )

@app.on_message(filters.command("help") & filters.private)
async def help_cmd(client: Client, message: Message):
    await message.reply_text(
        "<b>Ela Vadali (How to use):</b>\n"
        "1. Direct gaa video leda video file (Document) bot ki forward/upload cheyandi.\n"
        "2. Default gaa <b>00:30 seconds</b> parts gaa cut avuthundi.\n"
        "3. Time marchali ante <code>/settime 45</code> ani pampandi.\n"
        "4. Custom output filename kavalante <code>/setname MyMovie</code> ani pampandi (<code>MyMovie_part_001.mp4</code>, <code>MyMovie_part_002.mp4</code>... laa vasthundi).\n"
        "5. Original filename mallii vadali ante <code>/resetname</code> ani pampandi.",
        parse_mode=ParseMode.HTML
    )

@app.on_message(filters.command("settime") & filters.private)
async def set_time_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Dayachesi seconds ivvandi. Example: <code>/settime 30</code>", parse_mode=ParseMode.HTML)
        return
    try:
        secs = int(message.command[1])
        if secs < 5 or secs > 3600:
            await message.reply_text("Seconds 5 nundi 3600 madhya undali.")
            return
        user_split_durations[message.from_user.id] = secs
        await message.reply_text(f"Success! Ippudu mee videos <b>{secs} seconds</b> parts gaa trim avuthayi.", parse_mode=ParseMode.HTML)
    except ValueError:
        await message.reply_text("Valid number ivvandi. Example: <code>/settime 30</code>", parse_mode=ParseMode.HTML)

@app.on_message(filters.command("setname") & filters.private)
async def set_name_cmd(client: Client, message: Message):
    if len(message.command) < 2:
        await message.reply_text("Dayachesi output filename ivvandi. Example: <code>/setname Kalki_2898AD</code>", parse_mode=ParseMode.HTML)
        return
    raw_name = " ".join(message.command[1:])
    clean_name = sanitize_filename(raw_name)
    user_custom_filenames[message.from_user.id] = clean_name
    await message.reply_text(
        f"Success! Mee output files <b><code>{clean_name}_part_001.mp4</code></b>, <b><code>{clean_name}_part_002.mp4</code></b>... ani save avuthayi.\n"
        f"Reset cheyadaniki <code>/resetname</code> pampandi.",
        parse_mode=ParseMode.HTML
    )

@app.on_message(filters.command("resetname") & filters.private)
async def reset_name_cmd(client: Client, message: Message):
    user_custom_filenames.pop(message.from_user.id, None)
    await message.reply_text("Output filename <b>original file name</b> ki reset ayyindi.", parse_mode=ParseMode.HTML)

@app.on_message((filters.video | filters.document) & filters.private)
async def handle_video(client: Client, message: Message):
    if message.document:
        mime = message.document.mime_type or ""
        fname = (message.document.file_name or "").lower()
        if not (mime.startswith("video/") or fname.endswith((".mp4", ".mkv", ".avi", ".mov", ".webm"))):
            await message.reply_text("Idi video file kaadu. Dayachesi valid video file (.mp4, .mkv, etc.) pampandi.")
            return

    user_id = message.from_user.id
    user_name = message.from_user.first_name or "User"
    split_sec = user_split_durations.get(user_id, DEFAULT_SPLIT_SECONDS)

    if user_id in user_custom_filenames:
        base_name = user_custom_filenames[user_id]
    else:
        orig_name = None
        if message.video and message.video.file_name:
            orig_name = message.video.file_name
        elif message.document and message.document.file_name:
            orig_name = message.document.file_name
        base_name = sanitize_filename(orig_name) if orig_name else f"video_{message.id}"

    task_id = f"{user_id}_{message.id}"
    active_tasks[task_id] = {
        "cancelled": False,
        "user_name": user_name,
        "action": "Downloading",
        "current": 0,
        "total": 0,
        "speed": 0,
        "elapsed": 0,
        "eta": 0,
        "file_name": f"{base_name}.mp4"
    }

    status_msg = await message.reply_text("<b>Preparing task...</b>", parse_mode=ParseMode.HTML)

    job_dir = os.path.join(TEMP_DIR, task_id)
    parts_dir = os.path.join(job_dir, "parts")
    os.makedirs(parts_dir, exist_ok=True)

    try:
        dl_start = time.time()
        dl_state = {"last_update": 0}
        input_path = await message.download(
            file_name=os.path.join(job_dir, "input_video.mp4"),
            progress=progress_callback,
            progress_args=(status_msg, "Downloading", dl_start, dl_state, task_id, user_name, f"{base_name}.mp4")
        )
        if active_tasks.get(task_id, {}).get("cancelled"):
            raise asyncio.CancelledError("Task cancelled by user.")
        if not input_path or not os.path.exists(input_path):
            await status_msg.edit_text("Video download avvaledu. Malli try cheyandi.")
            return

        duration = get_video_duration(input_path)
        est_parts = math.ceil(duration / split_sec) if duration > 0 else "?"
        cpu, ram, free_gb, free_pct, uptime = get_bot_stats()
        active_tasks[task_id]["action"] = f"Splitting ({split_sec}s)"
        split_text = (
            f"<b>Splitting:</b> <code>{base_name}.mp4</code>\n"
            f"<blockquote>"
            f"●●●●●○○○○○ <b><code>50.00%</code></b>\n"
            f"<b>Live:</b> 📌 FFmpeg Splitting · <b>{split_sec}s parts</b>\n"
            f"<b>Parts:</b> ~{est_parts} expected"
            f"</blockquote>\n"
            f"<blockquote expandable>"
            f"👤 <b>{user_name}</b> · ⚙️ <b>Task Specs</b>\n"
            f"📄 Output: <code>{base_name}_part_XXX.mp4</code>"
            f"</blockquote>\n"
            f"<b>Bot Stats</b>\n"
            f"<blockquote>"
            f"🖥️ <b>CPU</b> · <i>{cpu:.1f}%</i> | 🧠 <b>RAM</b> · <i>{ram:.1f}%</i>\n"
            f"💾 <b>Free</b> · <i>{free_gb} [{free_pct:.1f}%]</i> | ⏱️ <b>UP</b> · <i>{uptime}</i>"
            f"</blockquote>"
        )
        await status_msg.edit_text(split_text, parse_mode=ParseMode.HTML)

        parts = await asyncio.to_thread(split_video_ffmpeg, input_path, parts_dir, split_sec, base_name)

        if not parts:
            await status_msg.edit_text("Video trim cheyadam lo problem vachindi.")
            return

        total_parts = len(parts)

        for idx, part_path in enumerate(parts, start=1):
            if active_tasks.get(task_id, {}).get("cancelled"):
                raise asyncio.CancelledError("Task cancelled by user.")

            part_filename = os.path.basename(part_path)
            caption = f"<b>{part_filename}</b>\nPart {idx} / {total_parts} ({split_sec}s)"
            ul_start = time.time()
            ul_state = {"last_update": 0}

            await client.send_video(
                chat_id=message.chat.id,
                video=part_path,
                file_name=part_filename,
                caption=caption,
                parse_mode=ParseMode.HTML,
                supports_streaming=True,
                progress=progress_callback,
                progress_args=(status_msg, f"Uploading {idx}/{total_parts}", ul_start, ul_state, task_id, user_name, part_filename)
            )
            await asyncio.sleep(1.5)

        await status_msg.edit_text(
            f"<b>Done!</b> Mottham <b>{total_parts} parts</b> (<code>{base_name}_part_001.mp4</code> ... <code>{total_parts:03d}</code>) pampinchadam poorthayyindi.",
            parse_mode=ParseMode.HTML
        )

    except asyncio.CancelledError:
        await status_msg.edit_text("<b>❌ Task cancelled by user.</b>", parse_mode=ParseMode.HTML)
    except Exception as e:
        await status_msg.edit_text(f"<b>Error vachindi:</b>\n<code>{str(e)}</code>", parse_mode=ParseMode.HTML)

    finally:
        active_tasks.pop(task_id, None)
        if os.path.exists(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)

# ---------------- MAIN ----------------
if __name__ == "__main__":
    if not API_ID or not API_HASH or not BOT_TOKEN:
        print("ERROR: API_ID, API_HASH, and BOT_TOKEN environment variables must be set!")
    flask_thread = threading.Thread(target=run_flask, daemon=True)
    flask_thread.start()
    print("Starting Telegram Video Splitter Bot...")
    app.run()
```[cite: 20]
