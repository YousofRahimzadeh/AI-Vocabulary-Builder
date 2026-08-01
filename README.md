# 🧠 AI Vocabulary Builder — Chrome Extension

> Select any word or phrase on any webpage and get an instant AI-powered translation and example — right above the text you selected.

A lightweight Chrome extension that connects directly to the **Gemini API** and shows a small floating popup with the meaning and a usage example. The prompt sent to the AI is fully customizable from the extension's settings.

---

## 📁 Project Structure

| File | Purpose |
|---|---|
| `manifest.json` | Manifest V3 config & permissions |
| `background.js` | Talks directly to the Gemini API and handles the response |
| `content.js` | Detects the selected text, positions the popup, renders the result |
| `content.style.css` | Styling & animations for the floating popup |
| `popup.html` / `popup.js` | The extension's settings page for editing the prompt |

---

## 🔑 Step 1 — Get a Free Gemini API Key

1. Go to [aistudio.google.com/app/apikey](https://aistudio.google.com/app/apikey) and sign in with your Google account.
2. If it's your first time in AI Studio, you may be asked to accept the Terms of Service.
3. Click **Create API key**.
4. Create a new Google Cloud project, or pick an existing one.
5. Copy the generated key — it's a string starting with `AIza`.

> ⚠️ **Security notes**
> - Treat this key like a password. Never commit it to a public repo (GitHub, etc.).
> - Gemini's free tier is enough for personal use of this extension, but has request-per-minute and request-per-day limits. If you get an error, you may have hit that limit.
> - In this version of the extension, the key is hardcoded directly inside `background.js`. **This approach is fine for personal/local use only** — not for public distribution, since anyone who inspects the extension's code can read the key.

## 🛠️ Step 2 — Add Your Key to the Project

1. Open `background.js` in any text editor (VS Code, Notepad, etc.).
2. Find the first line:
   ```js
   const GEMINI_API_KEY = "YOUR_API_KEY_HERE";
   ```
3. Replace `YOUR_API_KEY_HERE` with the key you copied, then save the file.

## 📦 Step 3 — Install Locally on Chrome (Load Unpacked)

1. Download the project zip and **extract** it into a folder.
2. Open Chrome and go to:
   ```
   chrome://extensions
   ```
3. Toggle on **Developer mode** in the top-right corner.
4. Click **Load unpacked**.
5. Select the folder containing the project files (`manifest.json` and the rest).
6. The extension is now added — its icon should appear near the address bar.

> 💡 If you don't see the icon, click the puzzle-piece **Extensions** icon in the toolbar and pin it.

## ✅ Step 4 — Try It Out

1. Open any webpage (e.g. an article in English).
2. Select a word or phrase with your mouse.
3. A small popup appears right above the selection and shows the meaning + example after a moment.

## ✏️ Customizing the Prompt

1. Click the extension's icon in the Chrome toolbar.
2. Edit the default prompt however you like — keep the `{text}` placeholder, it gets replaced with the word the user selects.
3. Click **Save Changes**.

---

## 🔄 Reloading After Editing Files

If you manually edit any project file (the prompt, the API key, styling, etc.):

1. Go to `chrome://extensions`.
2. Click the Refresh (🔄) button on the extension's card — no need to remove and reinstall.

## 🩹 Quick Troubleshooting

| Issue | Likely fix |
|---|---|
| Popup never appears | Make sure the extension is **Enabled** on `chrome://extensions` |
| "Error processing AI response" message | Double-check your API key — it may be mistyped, expired, or disabled |
| Rate limit error | Wait a few minutes, or check your daily usage in the AI Studio dashboard |
| Popup styling isn't applied | Make sure the CSS filename exactly matches what's referenced in `manifest.json` |

---

<p align="center"><sub>Built with 🩵 for painless vocabulary learning while browsing.</sub></p>