# VITRINO AI STUDIO — 1-qism: Backend

Mustaqil (VITRINO asosiy saytidan alohida) AI video montaj platformasining **backend** qismi.
Pullik AI API yo'q, API key talab qilinmaydi. Barcha ishlov FFmpeg + numpy (+ ixtiyoriy lokal Whisper/Ollama) bilan.

> **Holat:** bu arxivda faqat **Backend (FastAPI + baza + autentifikatsiya + admin + media + tahlil + AI Director + timeline + render)** bor.
> **Frontend (Next.js interfeysi, timeline muharriri, admin panel UI) — keyingi bosqichda.** Hozircha backend REST API orqali ishlaydi.

## O'rnatish (macOS / Linux)

```bash
# 1) VITRINO AI papkangizga kiring va arxivni oching (boshqa fayllarga tegmaydi — alohida vitrino-ai-studio/ papka yaratiladi)
cd "/yo'l/VITRINO AI"
unzip vitrino-ai-studio-backend.zip

# 2) O'rnatish (Python venv, kutubxonalar, FFmpeg tekshiruvi, .env, baza, birinchi admin)
cd vitrino-ai-studio
bash scripts/install.sh

# 3) Ishga tushirish
bash scripts/run-backend.sh        # http://127.0.0.1:8000
```

Talablar: **Python 3.10+**, **FFmpeg** (skript Homebrew/apt bilan o'zi o'rnatishni taklif qiladi: `brew install ffmpeg`).

Boshqa buyruqlar:

| Buyruq | Vazifa |
|---|---|
| `bash scripts/test.sh` | Barcha testlar (33 ta, haqiqiy FFmpeg bilan) |
| `bash scripts/backup.sh [--media]` | Baza (va media) zaxirasi → `data/backups/` |
| `bash scripts/restore.sh <fayl.sqlite>` | Bazani tiklash (avval serverni to'xtating) |
| `cd backend && ./.venv/bin/python manage.py check` | FFmpeg, RAM, AI modellar holati |
| `cd backend && ./.venv/bin/python manage.py create-admin` | Qo'shimcha admin |
| `cd backend && ./.venv/bin/python manage.py reset-password <email>` | Parolni tiklash (server orqali) |

## Admin xavfsizligi

* Admin **ro'yxatdan o'tish orqali olinmaydi**: ro'yxatdan o'tgan hamma `user` roli oladi (so'rovdagi `role` maydoni e'tiborsiz).
* Birinchi admin faqat serverda `manage.py create-admin` bilan yaratiladi. Parol **terminalda yashirin kiritiladi** va faqat scrypt hash sifatida saqlanadi — kodda, `.env`da yoki logda yo'q.
* Rol **har so'rovda bazadan** o'qiladi (tokenga ishonilmaydi). Moderator — faqat ko'rish. Oxirgi adminni o'chirish/pasaytirish/bloklash mumkin emas. Har bir admin amali `admin_audit_logs` ga yoziladi.

## Nima ishlaydi (testlar bilan tasdiqlangan)

* **Auth:** ro'yxatdan o'tish, login/logout, email tasdiqlash, parol tiklash, scrypt hash, 5 xato urinishdan keyin 15 daqiqa qulf, rate limit, HttpOnly cookie sessiyalari, CSRF (token + Origin), parol o'zgarganda boshqa sessiyalar yopiladi.
* **Egalik:** har bir loyiha/fayl/render faqat egasiga ko'rinadi; begonaniki uchun `404` (mavjudligi ham oshkor qilinmaydi). Fayllar faqat avtorizatsiyali endpoint orqali beriladi; fayl nomi hech qachon server yo'li bo'lmaydi (yo'llar faqat tasodifiy ID dan yasaladi).
* **Media:** oqim bilan yuklash (RAM'ga yuklanmaydi), format/mazmun mosligi, buzilganlikni dekod bilan tekshirish, kvota va hajm limiti, thumbnail, davomiylik/o'lcham/FPS/audio, og'ir fayllar uchun 720p proxy, waveform, Range (video preview).
* **Tahlil (AI EMAS — algoritmlar):** FFmpeg sahna aniqlash (10 daqiqalik bo'laklar, checkpoint), sukunat, qora kadr, numpy kadr baholash (o'tkirlik/ekspozitsiya/kontrast/harakat), takroriy sahnalar (perceptual hash), beat grid, A/V sinxronlik (metadata asosida). Natijada `engine` maydoni qaysi vosita bajarganini ko'rsatadi.
* **AI Director:** 12 uslub, "3 variant", 14 bosqichli `pipeline` hisoboti (qaysi bosqich bajarilgan / mavjud emas), qarorlar tushuntirishi. Reja avtomatik tekshiruvdan (Edit Decision Engine) o'tadi.
* **Timeline:** JSON ko'rinishida, har bir clip uchun manba/in/out/start/trek/o'tish/effekt/ovoz/tezlik; noto'g'ri vaqt, mavjud bo'lmagan fayl, ustma-ust tushish, NaN va h.k. **saqlanmaydi va renderga yuborilmaydi**. Versiya (`rev`) bilan ziddiyat himoyasi.
* **Render:** H.264/H.265 (build qo'llab-quvvatlasa), 720p/1080p/4K (resurs mosligida), 24–60 FPS, ~90 soniyalik oynalarga bo'lingan render, har oyna checkpoint, bekor qilish/qayta urinish (tugaganlari qayta hisoblanmaydi), ffprobe bilan natijani tekshirish. **Tekshiruvdan o'tmaguncha yuklab bo'lmaydi**; fayl diskdan yo'qolsa "tayyor" deyilmaydi.
* **Admin API:** foydalanuvchilar (bloklash/rol/kvota/o'chirish), loyiha va render navbati, AI modellar (yoqish/o'chirish/sozlama), resurs monitoringi, xatolar/xavfsizlik/audit jurnallari, platforma sozlamalari, e'lonlar, shablon/trend CRUD, saqlash tozalash, baza zaxirasi.

## Halol cheklovlar (yashirilmaydi)

* **Whisper (nutq→matn)** va **Ollama (lokal LLM)** — **ixtiyoriy** va hozir **o'rnatilmagan**. Ular yo'q bo'lsa: subtitr *qo'shilmaydi* (reja ogohlantirish beradi), prompt kalit so'zlar orqali tahlil qilinadi. O'rnatish: `backend/.venv/bin/pip install -r backend/requirements-ai.txt`, so'ng admin panelda modelni yoqing va yuklab oling (bir martalik internet kerak). O'zbek tili Whisper'da qo'llab-quvvatlanadi, lekin kichik modellarda aniqlik past.
* **Vision-language** model ulanmagan — kadr *mazmuni* tushunilmaydi, faqat vizual metrikalar. Modul interfeysi tayyor (`VisionCaptioner`).
* Hozircha yo'q: silliq speed ramp, match cut, split screen, zoom transition, spiker ajratish, takroriy gaplarni topish, diagramma yaratish. Bular `not_available` ro'yxatida ochiq ko'rsatiladi.
* **Trendlar** internetdan avtomatik yangilanmaydi — admin qo'lda boshqaradi.
* **Yengil rejim:** RAM < 12 GB bo'lsa avtomatik yoqiladi (8 GB MacBook): bir vaqtda 1 render/tahlil, 4K va og'ir Whisper modellari o'chiq. Admin paneldan majburiy o'zgartirish mumkin.
* 45 daqiqalik loyiha arxitektura jihatidan qo'llab-quvvatlanadi (oynalar, checkpoint, oqimli o'qish), lekin **tezlik va maksimal davomiylik server resurslariga bog'liq**; testlarda 6–7 soniyalik real videolar bilan tekshirilgan, 45 daqiqalik to'liq sinov o'tkazilmagan.
* Email: SMTP sozlanmasa xat yuborilmaydi — havola faqat server konsoliga chiqadi va email tasdiqlash o'chiq bo'ladi.
* Fon ishchisi — bitta jarayon ichidagi thread'lar (`--workers 1`). Redis/Celery ga o'tish uchun `worker.run_analysis_job/run_render_job` mustaqil funksiyalar. DB: SQLite (migratsiyalar `backend/migrations/*.sql`, PostgreSQL ga o'tish keyin). Saqlash: lokal disk (`storage.py` — S3 uchun almashtiriladigan qatlam).
* Bazani tiklash xavfsizlik uchun faqat serverda (CLI) — admin API orqali emas.

## Tuzilma

```
vitrino-ai-studio/
├─ .env.example  .gitignore  README.md
├─ scripts/        install.sh  run-backend.sh  test.sh  backup.sh  restore.sh
└─ backend/
   ├─ manage.py                 (admin yaratish, backup/restore, check)
   ├─ requirements*.txt  pytest.ini
   ├─ migrations/001_init.sql   (jadvallar, FK, indekslar)
   ├─ app/
   │  ├─ main.py config.py db.py security.py deps.py core.py storage.py mailer.py
   │  ├─ timeline.py            (Edit Decision Engine: tekshirish + saqlash)
   │  ├─ styles.py              (12 uslub, rang, shablon, trend seed)
   │  ├─ worker.py              (navbat, checkpoint, uzilganni tiklash)
   │  ├─ director/planner.py    (AI Director rejalovchisi)
   │  ├─ services/              ff, media, analysis, render, subtitles, ai_models, resources
   │  └─ routers/               auth, media, projects, director, render, misc, admin
   └─ tests/                    (33 ta test)
```

## Zaxira va tiklash

```bash
bash scripts/backup.sh --media          # data/backups/vitrino-db-*.sqlite + vitrino-media-*.tar
# server to'xtatilgan holda:
bash scripts/restore.sh data/backups/vitrino-db-YYYYMMDD-HHMMSS.sqlite
tar -xf data/backups/vitrino-media-YYYYMMDD-HHMMSS.tar -C data/      # media (ixtiyoriy)
```

## Keyingi bosqichlar

2. Frontend: Next.js + TypeScript + Tailwind — login, dashboard, media kutubxonasi, montaj takliflari.
3. Professional timeline muharriri (preview, split/trim/move, undo/redo, subtitr muharriri).
4. Admin panel interfeysi.
