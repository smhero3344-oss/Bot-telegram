import asyncio
import datetime
import html
import json
import os
import re
import shutil
import sys
import zipfile
from pathlib import Path

from aiogram import Bot, Dispatcher, F
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

BOT_TOKEN = "9050797767:AAHEAKnDKAOGEnqBJfkv_CBU4IiIne9afAc"
ADMIN_IDS = [8781171465]

WORK_DIR = Path("hosted_bots").resolve()
WORK_DIR.mkdir(parents=True, exist_ok=True)

bot = Bot(token=BOT_TOKEN, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
dp = Dispatcher()
PROCS: dict[str, dict] = {}

# ============ SCHEDULER (جديد) ============
SCHED_LAST_RUN: dict[str, str] = {}   # name -> "YYYY-MM-DD"


def is_admin(msg: Message) -> bool:
    return msg.from_user and msg.from_user.id in ADMIN_IDS


def clean_name(name: str) -> str:
    name = re.sub(r"[^a-zA-Z0-9_-]", "_", name.strip())
    return name[:35] or "bot"


def find_main(project: Path) -> str | None:
    cands = ("main.py", "bot.py", "app.py", "run.py", "startup.py")
    for c in cands:
        if (project / c).is_file():
            return c
    for c in cands:
        matches = sorted(
            [p for p in project.rglob(c) if ".venv" not in str(p) and "__MACOSX" not in str(p)],
            key=lambda p: len(p.parts)
        )
        if matches:
            return str(matches[0].relative_to(project))
    for p in sorted(project.rglob("*.py"), key=lambda p: len(p.parts)):
        if p.name not in ("__init__.py", "config.py") and ".venv" not in str(p):
            return str(p.relative_to(project))
    return None


def safe_extract(zip_path: Path, dest: Path):
    dest.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            name = info.filename.replace("\\", "/")
            if ".." in name or name.startswith("/"):
                continue
            target = (dest / name).resolve()
            if not str(target).startswith(str(dest.resolve())):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)


def flatten_if_single_dir(project: Path):
    items = [p for p in project.iterdir() if p.name != "__MACOSX"]
    if len(items) == 1 and items[0].is_dir():
        inner = items[0]
        for child in inner.iterdir():
            shutil.move(str(child), str(project / child.name))
        inner.rmdir()


def load_env_file(project: Path) -> dict:
    extra = {}
    for env_p in [project / ".env"] + list(project.rglob(".env")):
        if env_p.is_file():
            for line in env_p.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                extra[k.strip()] = v.strip().strip('"').strip("'")
            break
    return extra


def read_meta(project: Path) -> dict:
    meta_p = project / ".meta.json"
    if not meta_p.is_file():
        return {}
    try:
        return json.loads(meta_p.read_text(encoding="utf-8"))
    except Exception:
        return {}


def write_meta(project: Path, meta: dict):
    (project / ".meta.json").write_text(
        json.dumps(meta, ensure_ascii=False), encoding="utf-8"
    )


async def install_reqs(project: Path, status: Message) -> bool:
    req = project / "requirements.txt"
    if not req.is_file():
        found = [p for p in project.rglob("requirements.txt") if ".venv" not in str(p)]
        if not found:
            return True
        req = found[0]

    await status.edit_text(f"📦 كنثبت المكتبات ({req.relative_to(project)})...")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "pip", "install", "--no-cache-dir", "-r", str(req),
        cwd=str(req.parent),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        tail = html.escape(out.decode(errors="ignore")[-1000:])
        await status.edit_text(f"❌ فشل تثبيت المكتبات:\n<pre>{tail}</pre>")
        return False
    return True


async def start_bot(name: str) -> tuple[bool, str]:
    project = WORK_DIR / name
    if not project.is_dir():
        return False, "❌ البوت ما موجودش."

    info = PROCS.get(name)
    if info and info.get("proc") and info["proc"].returncode is None:
        return False, "⚠️ البوت خدام من قبل."

    meta = read_meta(project)
    main_file = (info or {}).get("main") or meta.get("main") or find_main(project)
    main_path = project / main_file if main_file else None
    if not main_file or not main_path or not main_path.is_file():
        return False, f"❌ ما لقيتش ملف رئيسي. استعمل:\n<code>/setmain {name} tcp-vip/main.py</code>"

    cwd = main_path.parent
    env = os.environ.copy()
    env.update(load_env_file(project))
    env["PYTHONPATH"] = str(cwd) + os.pathsep + env.get("PYTHONPATH", "")

    log_file = open(project / "bot.log", "ab")
    proc = await asyncio.create_subprocess_exec(
        sys.executable, "-u", str(main_path),
        cwd=str(cwd),
        stdout=log_file,
        stderr=asyncio.subprocess.STDOUT,
        env=env,
    )
    log_file.close()

    PROCS[name] = {"proc": proc, "main": main_file}
    meta["main"] = main_file
    meta["auto"] = True
    write_meta(project, meta)

    await asyncio.sleep(1.5)
    if proc.returncode is not None:
        return False, f"❌ طاح فوراً (كود {proc.returncode}). شوف:\n<code>/logs {name}</code>"

    return True, f"🚀 تشغل <code>{name}</code> (PID {proc.pid})"


async def stop_proc(name: str) -> bool:
    info = PROCS.get(name)
    if not info or not info.get("proc") or info["proc"].returncode is not None:
        return False
    info["proc"].terminate()
    try:
        await asyncio.wait_for(info["proc"].wait(), timeout=5)
    except asyncio.TimeoutError:
        info["proc"].kill()
    info["proc"] = None
    return True


# ============ SCHEDULER LOOP (جديد) ============
async def scheduler_loop():
    """كل 30 ثانية يقيس الوقت. إلا كان وقت مطابق لـ schedule، يعاود يشعل البوت."""
    while True:
        try:
            now = datetime.datetime.now()
            current_hm = now.strftime("%H:%M")
            today = now.strftime("%Y-%m-%d")

            for d in WORK_DIR.iterdir():
                if not d.is_dir():
                    continue
                meta = read_meta(d)
                sched = (meta.get("schedule") or "").strip()
                if not sched or sched != current_hm:
                    continue
                if SCHED_LAST_RUN.get(d.name) == today:
                    continue

                SCHED_LAST_RUN[d.name] = today
                print(f"[SCHED] restarting {d.name} at {current_hm}", flush=True)

                try:
                    with open(d / "bot.log", "a", encoding="utf-8") as f:
                        f.write(f"\n=== [SCHEDULED] auto-restart @ {now.isoformat()} ===\n")
                except Exception:
                    pass

                await stop_proc(d.name)
                await start_bot(d.name)
        except Exception as e:
            print(f"[SCHED] error: {e}", flush=True)

        await asyncio.sleep(30)


# ============ COMMANDS ============
@dp.message(Command("start", "help"))
async def cmd_start(msg: Message):
    if not is_admin(msg):
        return await msg.answer("🚫 غير الأدمن.")
    await msg.answer(
        "🖥 صيفط ملف <b>.zip</b> ← من بعد <code>/run الاسم</code>\n\n"
        "⏰ <b>الجدولة:</b>\n"
        "<code>/schedule الاسم HH:MM</code>\n"
        "<code>/unschedule الاسم</code>\n"
        "<code>/schedules</code>"
    )


@dp.message(Command("list"))
async def cmd_list(msg: Message):
    if not is_admin(msg):
        return
    dirs = sorted([p for p in WORK_DIR.iterdir() if p.is_dir()])
    if not dirs:
        return await msg.answer("📭 ما كاين حتى بوت. صيفط <code>.zip</code>.")
    lines = ["📂 <b>البوتات:</b>\n"]
    for d in dirs:
        info = PROCS.get(d.name, {})
        proc = info.get("proc")
        state = "🟢 خدام" if (proc and proc.returncode is None) else "🔴 واقف"
        meta = read_meta(d)
        main = info.get("main") or meta.get("main") or find_main(d) or "?"
        sched = meta.get("schedule")
        sched_txt = f" ⏰{sched}" if sched else ""
        lines.append(f"• <code>{d.name}</code> — {state}{sched_txt} (<code>{html.escape(main)}</code>)")
    await msg.answer("\n".join(lines))


@dp.message(Command("run"))
async def cmd_run(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/run الاسم</code>")
    ok, text = await start_bot(clean_name(command.args))
    await msg.answer(text)


@dp.message(Command("stop"))
async def cmd_stop(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/stop الاسم</code>")
    name = clean_name(command.args)
    await msg.answer(f"🛑 وقفت <code>{name}</code>" if await stop_proc(name) else "⚠️ واقف أصلاً.")


@dp.message(Command("restart"))
async def cmd_restart(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/restart الاسم</code>")
    name = clean_name(command.args)
    await stop_proc(name)
    ok, text = await start_bot(name)
    await msg.answer(text)


@dp.message(Command("logs"))
async def cmd_logs(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/logs الاسم</code>")
    log_path = WORK_DIR / clean_name(command.args) / "bot.log"
    if not log_path.is_file():
        return await msg.answer("📭 ما كاين لوغ.")
    text = log_path.read_text(encoding="utf-8", errors="ignore")[-3000:].strip() or "فارغ"
    await msg.answer(f"📜 <b>اللوغات:</b>\n<pre>{html.escape(text)}</pre>")


@dp.message(Command("setmain"))
async def cmd_setmain(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/setmain الاسم tcp-vip/main.py</code>")
    parts = command.args.split(maxsplit=1)
    if len(parts) < 2:
        return await msg.answer("❌ <code>/setmain الاسم tcp-vip/main.py</code>")
    name = clean_name(parts[0])
    main_file = parts[1].strip()
    project = WORK_DIR / name
    if not (project / main_file).is_file():
        return await msg.answer("❌ الملف ما كاينش.")
    PROCS.setdefault(name, {})["main"] = main_file
    meta = read_meta(project)
    meta["main"] = main_file
    meta["auto"] = True
    write_meta(project, meta)
    await msg.answer(f"✅ الملف الرئيسي: <code>{html.escape(main_file)}</code>")


@dp.message(Command("delete"))
async def cmd_delete(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/delete الاسم</code>")
    name = clean_name(command.args)
    await stop_proc(name)
    PROCS.pop(name, None)
    SCHED_LAST_RUN.pop(name, None)
    shutil.rmtree(WORK_DIR / name, ignore_errors=True)
    await msg.answer(f"🗑 تمسح <code>{name}</code>")


# ============ SCHEDULE COMMANDS (جديد) ============
@dp.message(Command("schedule"))
async def cmd_schedule(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/schedule الاسم HH:MM</code>\nمثال: <code>/schedule mybot 03:00</code>")
    parts = command.args.split()
    if len(parts) < 2:
        return await msg.answer("❌ <code>/schedule الاسم HH:MM</code>")
    name = clean_name(parts[0])
    time_str = parts[1].strip()
    if not re.match(r"^\d{1,2}:\d{2}$", time_str):
        return await msg.answer("❌ الصيغة: HH:MM (مثال 03:00)")
    h, m = map(int, time_str.split(":"))
    if not (0 <= h < 24 and 0 <= m < 60):
        return await msg.answer("❌ الوقت غير صحيح.")
    time_str = f"{h:02d}:{m:02d}"

    project = WORK_DIR / name
    if not project.is_dir():
        return await msg.answer("❌ البوت ما موجودش.")

    meta = read_meta(project)
    meta["schedule"] = time_str
    meta["auto"] = True
    write_meta(project, meta)
    await msg.answer(
        f"⏰ ✅ <code>{name}</code> غادي يتعاود تشغيلو كل نهار على <b>{time_str}</b>."
    )


@dp.message(Command("unschedule"))
async def cmd_unschedule(msg: Message, command: CommandObject):
    if not is_admin(msg) or not command.args:
        return await msg.answer("❌ <code>/unschedule الاسم</code>")
    name = clean_name(command.args.split()[0])
    project = WORK_DIR / name
    if not project.is_dir():
        return await msg.answer("❌ البوت ما موجودش.")
    meta = read_meta(project)
    if "schedule" not in meta:
        return await msg.answer(f"ℹ️ <code>{name}</code> ما عندو جدولة أصلاً.")
    meta.pop("schedule", None)
    write_meta(project, meta)
    SCHED_LAST_RUN.pop(name, None)
    await msg.answer(f"🗑 ✅ حيدت الجدولة من <code>{name}</code>.")


@dp.message(Command("schedules"))
async def cmd_schedules(msg: Message):
    if not is_admin(msg):
        return
    dirs = sorted([p for p in WORK_DIR.iterdir() if p.is_dir()])
    lines = []
    for d in dirs:
        meta = read_meta(d)
        sched = meta.get("schedule")
        if sched:
            lines.append(f"• <code>{d.name}</code> — ⏰ <b>{sched}</b>")
    if not lines:
        return await msg.answer("📭 ما كاين حتى بوت مبرمج. استعمل <code>/schedule</code>.")
    await msg.answer("⏰ <b>البوتات المبرمجة:</b>\n" + "\n".join(lines))


@dp.message(F.document)
async def on_document(msg: Message):
    if not is_admin(msg):
        return
    doc = msg.document
    filename = doc.file_name or "bot.zip"
    if not filename.endswith((".zip", ".py")):
        return await msg.answer("❌ صيفط <code>.zip</code> ولا <code>.py</code>.")
    status = await msg.answer("⏳ كنحمل...")
    try:
        tg_file = await bot.get_file(doc.file_id)
        raw = await bot.download_file(tg_file.file_path)
        data = raw.getvalue()

        base_name = clean_name(Path(filename).stem)
        project = WORK_DIR / base_name
        project.mkdir(parents=True, exist_ok=True)

        if filename.endswith(".zip"):
            zp = project / "upload.zip"
            zp.write_bytes(data)
            await status.edit_text("📦 كنفك الـ zip...")
            safe_extract(zp, project)
            zp.unlink(missing_ok=True)
            flatten_if_single_dir(project)
        else:
            (project / filename).write_bytes(data)

        if not await install_reqs(project, status):
            return

        main_file = find_main(project)
        if main_file:
            PROCS.setdefault(base_name, {})["main"] = main_file
            meta = read_meta(project)
            meta["main"] = main_file
            meta["auto"] = True
            write_meta(project, meta)

        await status.edit_text(
            f"✅ <b>ترفع!</b>\n📛 <code>{base_name}</code>\n📄 <code>{html.escape(main_file or 'ما لقيتش')}</code>\n\n"
            f"شغلو: <code>/run {base_name}</code>\n"
            f"جدول: <code>/schedule {base_name} 03:00</code>"
        )
    except Exception as e:
        await status.edit_text(f"❌ خطأ: <code>{html.escape(str(e)[:300])}</code>")


async def auto_start_all():
    for d in WORK_DIR.iterdir():
        if not d.is_dir():
            continue
        meta = read_meta(d)
        if meta.get("auto") and meta.get("main") and (d / meta["main"]).is_file():
            PROCS.setdefault(d.name, {})["main"] = meta["main"]
            await start_bot(d.name)


async def main():
    print("🚀 Bot Hosting Manager started", flush=True)
    await auto_start_all()
    asyncio.create_task(scheduler_loop())   # ← الجدولة كتخدم فـ الخلفية
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
