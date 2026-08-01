document.addEventListener('DOMContentLoaded', async () => {
  const promptInput = document.getElementById('promptInput');
  const saveBtn = document.getElementById('saveBtn');
  const status = document.getElementById('status');

  // پرامپت پیش‌فرض در صورت خالی بودن حافظه
  const defaultPrompt = `تو یک دیکشنری هوشمند هستی. کلمه یا عبارت "{text}" را بررسی کن. فقط یک JSON معتبر برگردان شامل دو کلید: "meaning" (معنی فارسی روان) و "example" (یک مثال کوتاه انگلیسی). هیچ متن اضافه یا قالب‌بندی مارک‌داون مثل \`\`\`json در جواب نباشد.`;

  // خواندن پرامپت ذخیره شده از حافظه
  chrome.storage.local.get(['customPrompt'], (result) => {
    promptInput.value = result.customPrompt || defaultPrompt;
  });

  // ذخیره پرامپت جدید با کلیک روی دکمه
  saveBtn.addEventListener('click', () => {
    const newPrompt = promptInput.value;
    chrome.storage.local.set({ customPrompt: newPrompt }, () => {
      saveBtn.classList.remove('saved');
      void saveBtn.offsetWidth; // ری‌استارت انیمیشن در صورت کلیک‌های پیاپی
      saveBtn.classList.add('saved');

      status.textContent = '✅ با موفقیت ذخیره شد!';
      status.classList.add('show');
      setTimeout(() => {
        status.classList.remove('show');
        setTimeout(() => { status.textContent = ''; }, 250);
      }, 1800);
    });
  });
});