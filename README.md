# Telegram Video Splitter Bot (Final v3)

A Telegram bot built with **Pyrogram + FFmpeg + psutil** that splits any movie, web series, or video file into custom-duration parts (default 30 seconds) from start to end and sends them sequentially.

## Features
- Supports both Telegram **Videos** and **Documents/Files** (`.mp4`, `.mkv`, `.avi`, `.mov`, `.webm`) up to **2GB**.
- **Styled Live Progress Card**: Orange/dark progress bar, `Size / Live / Time`, expandable `Task Specs`, and live `Bot Stats` (CPU, RAM, Free disk, Uptime).
- **Interactive Buttons**: `Cancel`, `TStats`, and `Refresh`.
- **Custom Duration**: `/settime <seconds>` (5 to 3600 seconds; default `30`).
- **Custom Output Filename**: `/setname <name>` and `/resetname`.
- Built-in Flask keep-alive server for Render Web Service deployment.

## Commands
- `/start` — Check bot status and current settings
- `/settime <seconds>` — Change split duration (e.g., `/settime 30`, `/settime 60`)
- `/setname <name>` — Set custom output filename prefix (e.g., `/setname Pushpa2`)
- `/resetname` — Reset output filename back to the original file name
- `/help` — Show usage instructions

## Environment Variables
- `API_ID`: From https://my.telegram.org
- `API_HASH`: From https://my.telegram.org
- `BOT_TOKEN`: From @BotFather on Telegram
- `SPLIT_SECONDS`: Default `30`
- `PORT`: Default `8080`
