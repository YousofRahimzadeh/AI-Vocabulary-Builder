# AI Vocabulary Builder — Telegram Bot

A private, single-user Telegram bot that builds your English vocabulary:

- **Smart agent mode (default):** just talk to the bot in English or Persian. One Gemini structured-JSON call decides what to say (warm, interactive Persian tutor), which important words to auto-save, and up to 3 follow-up buttons (e.g. «مثال بیشتر», «مترادف و متضاد», «کوئیز از این کلمه‌ها»). Saved words appear as a compact «ذخیره شد: …» line with a «برگردون» undo button. The bot remembers durable facts about you in a long-term memory (viewable/clearable with `/memory`) and uses your recent + due words for spaced-repetition nudges.
- **Classic mode (still available via `/mode`):** send an English **word, phrase, or paragraph** (optionally with a short instruction like «ترجمه کن و کلمه‌های سختش رو ذخیره کن»). The bot asks Gemini for a structured JSON result, shows the Persian meaning/translation and examples, and saves the vocabulary items to SQLite. For paragraphs, you pick which items to save with inline buttons.
- Duplicate words update the existing entry instead of creating a copy.
- Reviews are scheduled with **FSRS-5** (Free Spaced Repetition Scheduler v5) via the official Python `fsrs` library.
- A daily quiz is sent automatically at a configurable time (default **08:00 Asia/Tehran**), and `/quiz` starts one on demand.
- `/stats` (or `/progress`) shows your progress: totals, FSRS states, due counts, reviews, accuracy, streaks, retention, and a 7-day due forecast.

## Requirements

- Python 3.10+ (tested with Python 3.14)
- A Telegram bot token from [@BotFather](https://t.me/BotFather)
- A Google Gemini API key from [Google AI Studio](https://aistudio.google.com/apikey)

## Setup

1. Create a bot with **@BotFather** (`/newbot`) and copy the token.
2. Get a Gemini API key from Google AI Studio.
3. Create a virtual environment and install dependencies:

   ```bash
   cd Telegram_bot
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   ```

4. Copy `.env.example` to `.env` and fill in your values:

   ```bash
   cp .env.example .env
   ```

   ```dotenv
   TELEGRAM_BOT_TOKEN=your-telegram-bot-token-here
   GEMINI_API_KEY=your-gemini-api-key-here
   OWNER_TELEGRAM_ID=
   QUIZ_TIME=08:00
   TZ=Asia/Tehran
   GEMINI_MODEL=gemini-3.8-flash
   GEMINI_TIMEOUT_SECONDS=30
   # HTTPS_PROXY=http://127.0.0.1:7890   # only if Gemini needs a proxy (see below)
   AGENT_MODE=smart
   CONTEXT_MESSAGES=16
   DESIRED_RETENTION=0.9
   DAILY_NEW_LIMIT=10
   QUIZ_SIZE=10
   DB_PATH=data/vocab.db
   ```

   `.env` is gitignored. Never commit it. The bot never logs or echoes the token or API key.

5. Run the bot:

   ```bash
   python bot.py
   ```

6. Open your bot in Telegram and send `/start`.
   - If `OWNER_TELEGRAM_ID` is set, only that Telegram user can use the bot.
   - If it is empty, the **first `/start` claims ownership** and stores the owner id in the database. Every other user is rejected.

## Environment variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `TELEGRAM_BOT_TOKEN` | yes | — | Bot token from BotFather |
| `GEMINI_API_KEY` | yes | — | Google Gemini API key |
| `OWNER_TELEGRAM_ID` | no | empty | Numeric Telegram user id of the owner. If empty, first `/start` claims ownership |
| `QUIZ_TIME` | no | `08:00` | Daily quiz time in 24h `HH:MM`, interpreted in `TZ` |
| `TZ` | no | `Asia/Tehran` | Timezone used for scheduling and daily stats |
| `GEMINI_MODEL` | no | `gemini-3.8-flash` | Gemini model name (e.g. `gemini-3.6-flash`, `gemini-2.5-flash`) |
| `GEMINI_TIMEOUT_SECONDS` | no | `30` | Per-request timeout for Gemini calls (1–600 seconds). A timed-out call is retried once, then the friendly Persian error is sent |
| `HTTPS_PROXY` / `HTTP_PROXY` / `ALL_PROXY` | no | empty | Proxy URL(s) for Gemini traffic. Exported into the environment at startup before the Gemini client is built (httpx honors them). Logged as `proxy: set (...)` or `proxy: none` |
| `AGENT_MODE` | no | `smart` | Default reply mode: `smart` (interactive agent) or `classic` (translate & save). `/mode` overrides it and stores the choice in `settings` |
| `CONTEXT_MESSAGES` | no | `16` | Number of recent conversation exchanges (user + assistant) kept in context for smart mode (0–50) |
| `DESIRED_RETENTION` | no | `0.9` | FSRS-5 desired retention (0.5–0.99) |
| `DAILY_NEW_LIMIT` | no | `10` | Max new cards introduced per day |
| `QUIZ_SIZE` | no | `10` | Max questions per quiz |
| `DB_PATH` | no | `data/vocab.db` | SQLite file path (relative paths resolve inside `Telegram_bot/`) |

## اگر در ایران هستید (پروکسی و تایم‌اوت Gemini)

ممکن است اتصال مستقیم به Gemini از ایران برقرار نشود (در تست واقعی، اتصال مستقیم روی Google IP گیر می‌کرد و Telegram از پروکسی محلی رد می‌شد). برای همین:

1. در فایل `.env` خط پروکسی محلی‌تان را از حالت کامنت خارج کنید و آدرس واقعی پروکسی را بگذارید (مثلاً کلش یا هر پروکسی محلی دیگری):

   ```dotenv
   HTTPS_PROXY=http://127.0.0.1:7890
   HTTP_PROXY=http://127.0.0.1:7890
   # ALL_PROXY=socks5://127.0.0.1:7890
   ```

   ربات این متغیرها را در شروع کار داخل `os.environ` می‌گذارد (قبل از ساخته‌شدن کلاینت Gemini) و در لاگ یک خط `proxy: set (HTTPS_PROXY)` یا `proxy: none` چاپ می‌کند. اگر پروکسی‌تان SOCKS5 است، `socksio` در `requirements.txt` هست و `ALL_PROXY=socks5://...` کار می‌کند.

2. تایم‌اوت درخواست‌های Gemini به‌صورت پیش‌فرض ۳۰ ثانیه است (`GEMINI_TIMEOUT_SECONDS=30`). اگر شبکه کند است می‌توانید بیشترش کنید (حداکثر ۶۰۰). با تایم‌اوت، به‌جای گیرکردن چند دقیقه‌ای، حداکثر بعد از دو تلاش پیام خطای فارسی «❌ متأسفانه در ارتباط با هوش مصنوعی خطایی پیش آمد...» فرستاده می‌شود.

3. در ترمینال، نتیجه هر تماس با Gemini در سطح INFO لاگ می‌شود: `Gemini call ok in 2.3s` یا `Gemini call failed in 30.0s: ReadTimeout: ...` تا علت خطا بدون traceback مشخص باشد.

## Commands

| Command | Description |
| --- | --- |
| *(plain text)* | Smart mode: one agentic Gemini call replies, auto-saves the words it judges important (with «برگردون» undo), offers up to 3 follow-up buttons, and updates long-term memory. Classic mode: translate/explain and save a word/phrase/paragraph |
| `/mode` | Switch between «حالت هوشمند» (smart, default) and «حالت ساده» (classic) with inline buttons; stored in `settings` |
| `/memory` | Show the active long-term memory notes with a «پاک کردن» button per note and «پاک کردن همه‌شان» |
| `/quiz` | Start a review quiz now (or resume an active one) |
| `/stats`, `/progress` | Progress view: totals, FSRS states, due today, reviews today/7 days, accuracy today/overall, current & longest streak, 30-day retention + FSRS predicted retention, 7-day due forecast |
| `/list [page]` | Paginated list of saved words with state and next due date |
| `/search <query>` | Search words and Persian meanings |
| `/delete <word or id>` | Delete a word after inline confirmation |
| `/export [csv\|json]` | Send a CSV (UTF-8 with BOM) or JSON export of all words |
| `/schedule HH:MM` | Change the daily quiz time and reschedule the job |
| `/pause` | Pause scheduled daily quizzes |
| `/resume` | Resume scheduled daily quizzes (sends today's quiz if it is due and was not sent) |
| `/cancel` | Cancel the active quiz / pending paragraph selection |
| `/help` | Show the command list |

## حالت هوشمند (Agent mode) و حافظه

حالت پیش‌فرض «هوشمند» است (`AGENT_MODE=smart`). در این حالت برای هر پیام متنی، ربات **یک** درخواست ساختاریافته JSON به Gemini می‌فرستد که شامل این فیلدهاست:

- `reply` — پاسخ گرم و تعاملی به فارسی (بدون HTML/Markdown، متن ساده)؛ ربات خودش تصمیم می‌گیرد چه بگوید، ترجمه/معنی را کجا داخل جواب بیاورد و چه سؤالی بپرسد.
- `save` — کلمه‌هایی که خود مدل تشخیص می‌دهد ارزش ذخیره‌دارند (حداکثر ۸ مورد در هر پیام). ربات آن‌ها را خودکار ذخیره می‌کند و در انتهای پاسخ یک خط کوتاه «💾 ذخیره شد: word — معنی، …» نشان می‌دهد. فقط کلمه‌هایی ذخیره می‌شوند که واقعاً در متن کاربر یا پاسخ مدل آمده باشند.
- `followups` — حداکثر ۳ دکمه شیشه‌ای برای قدم بعدی (مثل «مثال بیشتر»، «مترادف و متضاد»، «در جمله به‌کار ببر»، «کوئیز از این کلمه‌ها»). زدن هر دکمه آن را به‌عنوان پیام بعدی کاربر می‌فرستد؛ دکمه‌های کوئیز/آزمون مستقیماً آزمون را با `QuizService` شروع می‌کنند. اگر مدل `quiz_request: true` برگرداند (مثلاً کاربر بگوید «از کلماتم کوئیز بگیر») هم آزمون شروع می‌شود.
- `remember` — حداکثر ۳ یادداشت کوتاه و ماندگار درباره کاربر (سطح، علاقه‌ها، اشتباه‌های تکرارشونده، سلیقه‌ها). یادداشت‌های مشابه به‌جای اضافه‌شدن، در همان ردیف به‌روزرسانی می‌شوند و سقف ۲۰ یادداشت فعال است.
- `forget` — لیست شناسه یادداشت‌هایی که مدل تشخیص می‌دهد قدیمی/غلط‌اند و باید غیرفعال شوند. اگر از سقف ۲۰ رد شود، قدیمی‌ترین‌ها بی‌صدا کنار گذاشته می‌شوند و چیزی به کاربر نشان داده نمی‌شود.
- `quiz_request` — اگر کاربر درخواست آزمون از کلماتش کرده باشد.

**برگردون (Undo):** هر پیام یک دکمه «↩️ برگردون» دارد. اگر یک کلمه ذخیره شده باشد، همان را برمی‌گرداند (کلمه تازه‌اضافه‌شده حذف می‌شود؛ کلمه به‌روزرسانی‌شده به معنی/مثال/وضعیت FSRS قبلی‌اش برمی‌گردد). اگر چند کلمه ذخیره شده باشد، با زدن «برگردون» دکمه‌های جداگانه برای هر کلمه + «برگردون همه» + «لغو» نمایش داده می‌شود.

**حافظه و زمینه (Context):**
- پنجره گفتگو: ۱۶ تبادل آخر (پیام کاربر + پاسخ ربات) با `CONTEXT_MESSAGES` (پیش‌فرض ۱۶) در جدول `conversation` نگه داشته می‌شود و قدیمی‌ها کوتاه می‌شوند.
- یادداشت‌های حافظه فعال (`user_memory`) در هر درخواست هوشمند به‌صورت لیست فشرده با شناسه تزریق می‌شوند (سقف حدود ۶۰۰ کاراکتر).
- زمینه واژگان: ۳۰ کلمه آخر ذخیره‌شده با معنی + حداکثر ۱۰ کلمه‌ای که الان از نظر FSRS سررسید مرورشان است، تا ربات بتواند در گفتگوی عادی یادآوری مرور را بگنجاند.
- `/memory` لیست یادداشت‌های فعال را با دکمه «🗑 پاک کردن» برای هر یادداشت و «🗑 پاک کردن همه‌شان» نشان می‌دهد.

**ایمنی و هزینه:**
- حداکثر یک درخواست agentic برای هر پیام (بدون حلقه چندمرحله‌ای)؛ تایم‌اوت `GEMINI_TIMEOUT_SECONDS` و لاگ `Gemini call ok/failed in X.Xs` مثل قبل است.
- اگر درخواست agentic خطا بدهد یا JSON نامعتبر برگردد، ربات خودکار به همان جریان کلاسیک ترجمه/ذخیره برمی‌گردد و در صورت خطای کلاسیک همان پیام‌های خطای فارسی قبلی را می‌فرستد.
- پاسخ‌ها همیشه متن ساده هستند (بدون parse_mode) تا مشکل تزریق HTML پیش نیاید.
- در حالت ساده (`/mode` → «حالت ساده» یا `AGENT_MODE=classic`) رفتار ربات دقیقاً مثل قبل است و از حافظه/زمینه هوشمند استفاده نمی‌کند.

## Quiz and FSRS-5

- **Library and version:** `fsrs==5.1.3` (pinned in `requirements.txt`). This is the FSRS-5 release of the official Python `fsrs` library: it uses the 19 FSRS-5 weights `w[0..18]` (`fsrs.DEFAULT_PARAMETERS`), passed explicitly to `Scheduler(parameters=...)`. Newer `fsrs` 6.x releases default to FSRS-6 (21 weights), so the version is pinned to keep FSRS-5 semantics.
- **Desired retention:** `DESIRED_RETENTION` (default `0.9`), passed to the scheduler.
- **Learning steps:** library defaults (1 minute, 10 minutes; relearning 10 minutes). A new card graded Good is due in 10 minutes; a second Good moves it to Review with a multi-day interval.
- **Card state stored per word:** `state` (`new` / `learning` / `review` / `relearning`), `stability`, `difficulty`, `due`, `reps`, `lapses`, `last_review`, plus the FSRS `step` needed to restore learning steps.
- **Review log:** every grade writes a row to `review_log` with `rating` (1=Again, 2=Hard, 3=Good, 4=Easy), `reviewed_at`, `elapsed_days`, `scheduled_days`, `correct`, `state_before`, `state_after`.
- **Rating mapping:** a correct multiple-choice answer maps to **Good**; a wrong answer maps to **Again**. After each answer the result message shows the next due date and offers inline override buttons **Again / Hard / Good / Easy**. Overriding restores the pre-review card state, replaces the review-log row, and re-grades with the chosen rating (no duplicate log entries).
- **Question types:** multiple choice with inline buttons, alternating English → Persian meaning and Persian meaning → English word. Distractors come from your other saved words. If only one word exists, the question shows a «نمایش پاسخ» button and lets you self-grade Again/Good.
- **Selection:** cards with `due <= now` (learning/review/relearning) plus new cards up to `DAILY_NEW_LIMIT` per local day (new cards already introduced today count against the limit). Combined list is ordered by due date and capped at `QUIZ_SIZE`.
- **Quiz state:** active sessions are persisted in SQLite (`quiz_sessions`), so a restart mid-quiz does not lose progress; `/quiz` resumes the current question.

## Daily schedule and sleep resilience

- The daily quiz is a PTB `JobQueue` job (`run_daily`) at `QUIZ_TIME` in `TZ`, with `misfire_grace_time=6h`, `coalesce=True`, `max_instances=1`.
- On startup, if today's quiz time has already passed and today's quiz has not been sent yet (and quizzes are not paused), the bot sends it immediately (catch-up).
- `last_quiz_date` in `settings` prevents duplicate daily quizzes.
- `/pause` and `/resume` toggle scheduled quizzes; `/schedule HH:MM` updates the stored time and reschedules the job.

## Progress view

`/stats` (alias `/progress`) shows:

- total words saved and counts by FSRS state (new / learning / review / relearning)
- words due today (and how many are ready to review now)
- reviews done today and in the last 7 days
- accuracy (correct vs wrong) today and overall
- current streak and longest streak of days with at least one review
- estimated retention: actual recall rate over the last 30 days and average FSRS predicted retention
- 7-day due forecast with text bars, e.g. `یکشنبه ▇▇▇ 3`

After each quiz finishes, the completion message includes a one-line summary (`score`, `streak`, `words due tomorrow`) and the same line is appended to `daily_stats.summary` for that local day. `daily_stats` is stored in SQLite and survives restarts; review counts/accuracy/streaks are computed from `review_log`.

## Storage

SQLite (stdlib `sqlite3`), default file `data/vocab.db` (gitignored):

- `words` — word, display_word, meaning, example, part_of_speech, pronunciation, source, created_at, updated_at, FSRS fields (`state`, `stability`, `difficulty`, `due`, `reps`, `lapses`, `last_review`, `step`), `correct_count`, `wrong_count`
- `review_log` — word_id, rating, reviewed_at, elapsed_days, scheduled_days, correct, state_before, state_after
- `settings` — key/value: `owner_id`, `quiz_time`, `quiz_paused`, `last_quiz_date`, `mode`
- `daily_stats` — per local date: reviews, correct, wrong, quiz_score, quiz_total, summary, updated_at
- `quiz_sessions` — active/completed quiz sessions (questions, current index, answers, pre-review snapshots for override)
- `user_memory` — long-term memory notes: id, note, created_at, updated_at, active
- `conversation` — smart-mode chat history per chat_id (role, content, created_at), trimmed to the context window
- `saved_batches` — per-message auto-saved items with pre-save snapshots for «برگردون» undo
- `followups` — follow-up button labels per message (callback ids)

## Tests

Tests use pytest with a temporary SQLite database and a mocked Gemini client; no network calls are made.

```bash
cd Telegram_bot
source .venv/bin/activate
pytest -q
```

Coverage includes: FSRS-5 scheduling (new card Good → future due date, Again shortens, stability grows on repeated Good, Again on review card → relearning + lapse), due/new-card selection and daily new limit, rating mapping, override re-grading without duplicate logs, paragraph extraction parsing, code-fence stripping and retry-once behavior, add/dedupe, search/delete, schedule config parsing and `/schedule` rescheduling, owner restriction and first-`/start` claim, stats calculations (streaks, accuracy, due counts, forecast, retention, daily_stats persistence), handler-level quiz flow, `GEMINI_TIMEOUT_SECONDS` parsing and `HttpOptions(timeout=ms)` wiring, proxy env parsing/export into `os.environ` at startup, INFO-level AI call outcome logging, agentic JSON parsing (missing keys, caps, non-appearing word filtering), memory note save/merge/cap/forget, `/memory` listing and clearing, vocab context selection (30 recent + 10 due), 16-exchange context window and trimming, smart-mode auto-save + undo restoring FSRS state, multi-item undo selection, fallback to classic on agent failure, `/mode` toggle persistence, follow-up button wiring, and `quiz_request`/quiz follow-up starting a quiz.

## Security notes

- Single-user bot: only the owner (from `OWNER_TELEGRAM_ID` or the first `/start`) can use commands, messages, and inline buttons; other users are rejected.
- Secrets are read only from environment variables / `.env` (gitignored); nothing is hardcoded. The old stub's hardcoded token was removed — revoke that old token in BotFather if it was ever shared.
- The bot does not log or echo the bot token or Gemini API key.

## What was not verified live

This build was verified with automated tests using a mocked Gemini client and a temporary SQLite database, plus a local application-build check. The Gemini timeout and proxy behavior were additionally verified against local sockets with the pinned SDK: a hanging local server triggered `ReadTimeout` at the configured timeout, and a local proxy listener received `CONNECT generativelanguage.googleapis.com:443` when `HTTPS_PROXY` was set. It was **not** run against the real Telegram Bot API or the real Gemini API because no live bot token / Gemini key was used. Live checks to do on first run: `/start` ownership claim, sending a real word and paragraph to Gemini (with the proxy configured if needed), the typing indicator, inline quiz buttons, the scheduled 08:00 quiz firing/catch-up, smart-mode reply quality/JSON shape from the live model, follow-up buttons, undo, and `/memory`.
